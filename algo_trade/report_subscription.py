"""Apply Gmail opt-out and opt-in commands before the scheduled report is sent."""

import argparse
import fcntl
import json
import re
import sys
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path

from .paper_kpis import atomic_write


def address(header):
    return parseaddr(header)[1].casefold()


def milliseconds(date):
    value = datetime.fromisoformat(date)
    if value.utcoffset() is None:
        raise ValueError("Subscription timestamps require a time zone")
    return int(value.timestamp() * 1_000)


def command(text):
    return text.strip().strip(".!?").strip().casefold()


def first_new_line(body):
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(">") or re.match(r"^(on\b.*\bwrote:|[-\s]*original message|begin forwarded message)", line, re.I):
            return ""
        return command(line)
    return ""


def decision(message, recipient, mailbox, report_subject):
    if address(message["sender"]) != recipient or mailbox not in {address(value) for value in message["to"]}:
        return None
    if mailbox == recipient and "SENT" not in message["labels"]:
        return None
    subject = message["subject"].strip()
    reply_subject = re.sub(r"^(?:re:\s*)+", "", subject, flags=re.I)
    if message.get("report_thread") and reply_subject.casefold() == report_subject.casefold():
        if first_new_line(message["text"]) in {"stop", "unsubscribe"}:
            return False
    if first_new_line(message["text"]) == "start" or (not message["text"].strip() and command(subject) == "start"):
        return True
    return None


def preference(config, state=None):
    recipient = address(config["recipient"])
    if not recipient or "@" not in recipient:
        raise ValueError("The weekly report needs a recipient address")
    since = milliseconds(config["commands_since"])
    if state is None:
        state = {"recipient": recipient, "subscribed": True, "last_command": None}
    if state["recipient"] != recipient:
        raise ValueError("The subscription state is for a different report recipient")
    return state, since


def apply_messages(config, state, mailbox, messages):
    state, since = preference(config, state)
    mailbox = address(mailbox)
    if "@" not in mailbox:
        raise ValueError("Identify the Gmail address sending the weekly report")
    if state.get("mailbox", mailbox) != mailbox:
        raise ValueError("The subscription state is for a different sending mailbox")
    newest = tuple(state["last_command"][:3]) if state["last_command"] else None
    selected = state["subscribed"]
    for message in messages:
        at = message["received_ms"]
        if not isinstance(at, int) or not message["id"]:
            raise ValueError("Use Gmail's message ID and received time in milliseconds")
        if at < since:
            continue
        choice = decision(message, state["recipient"], mailbox, config["subject"])
        if choice is None:
            continue
        # If two conflicting commands share a timestamp, honor the opt-out.
        cursor = (at, int(not choice), message["id"])
        if newest is None or cursor > newest:
            newest, selected = cursor, choice
    return {**state, "mailbox": mailbox, "subscribed": selected,
            "last_command": list(newest) if newest else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the Saturday report Gmail subscription preference")
    parser.add_argument("action", choices=("status", "apply"))
    parser.add_argument("--config", type=Path, default=Path("research/saturday-report-delivery.json"))
    parser.add_argument("--state", type=Path, default=Path("runs/saturday-report-subscription.json"))
    parser.add_argument("--mailbox", help="The connected Gmail sending address for apply")
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text())
        args.state.parent.mkdir(parents=True, exist_ok=True)
        with args.state.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            saved = json.loads(args.state.read_text()) if args.state.exists() else None
            state, since = preference(config, saved)
            if args.action == "apply":
                if not args.mailbox:
                    raise ValueError("Set --mailbox to the connected Gmail sending address")
                messages = json.load(sys.stdin)
                if not isinstance(messages, list):
                    raise ValueError("Pass a JSON array of matched Gmail message records")
                state = apply_messages(config, state, args.mailbox, messages)
                atomic_write(args.state, json.dumps(state, sort_keys=True) + "\n", private=True)
            timestamp = state["last_command"][0] if state["last_command"] else since
            print(json.dumps({"recipient": state["recipient"], "subject": config["subject"],
                              "subscribed": state["subscribed"], "search_after_seconds": timestamp // 1_000 - 1,
                              "mailbox": state.get("mailbox")}))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(1, f"Subscription check failed: {exc}\n")


if __name__ == "__main__":
    main()
