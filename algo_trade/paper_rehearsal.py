"""Schedule or move a read-only IEF rehearsal outside the FOMC sample."""

import argparse
import fcntl
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .fomc import EASTERN, Protocol
from .paper import ENTRY_GRACE, clock, fresh_quote, paper_credentials, schedule
from .paper_api import ApiError, PaperBroker
from .paper_kpis import REHEARSAL_ARCHIVE, REHEARSAL_FILE, atomic_write, midpoint_pnl, update_report


PACIFIC = ZoneInfo("America/Los_Angeles")
SERVICE_LOCK = ".service.lock"
SERVICE_STATUS = "service-status.json"


def arm(day, protocol, broker, now):
    if any(at.date() == day for at in schedule(Path("research/fomc-paper-schedule.json"))):
        raise ValueError("Use the original watcher on a scheduled FOMC date")
    anchor = datetime(day.year, day.month, day.day, 14, tzinfo=EASTERN)
    cutoff, entry, _, exit_at = protocol.times(anchor)
    start = cutoff - timedelta(minutes=10)
    if now >= start:
        raise ValueError(f"Choose a future session or schedule today before {start.astimezone(PACIFIC):%I:%M %p Pacific}")
    broker.account()
    session, _ = broker.session_and_previous(day)
    opened = datetime.fromisoformat(f"{day}T{session['open']}").replace(tzinfo=EASTERN)
    closed = datetime.fromisoformat(f"{day}T{session['close']}").replace(tzinfo=EASTERN)
    if not opened < start < entry < exit_at < closed:
        raise ValueError("Rehearsal times must fit inside the confirmed Alpaca session")
    broker.latest_quote()
    return {"date": day.isoformat(), "status": "armed", "start_at": start.isoformat(),
            "entry_at": entry.isoformat(), "exit_at": exit_at.isoformat(),
            "shares": protocol.shares, "cost_bps": protocol.primary_cost_bps}


def save_record(path, record):
    atomic_write(path, json.dumps(record, indent=2, sort_keys=True) + "\n", private=True)


def missed_capture(plan, now):
    for side in ("entry", "exit"):
        if side + "_quote" not in plan and now >= datetime.fromisoformat(plan[side + "_at"]) + ENTRY_GRACE:
            return f"missing_{side}_quote"
    return None


def schedule_rehearsal(day, state_dir, credentials, protocol, output, *, clock_fn=clock):
    path = state_dir / REHEARSAL_FILE
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / SERVICE_LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("The paper service is busy. Try again after this check or rehearsal finishes.") from None
        now = clock_fn()
        previous = json.loads(path.read_text()) if path.exists() else None
        if previous and previous["date"] == day.isoformat():
            if previous["status"] in {"armed", "running"} and missed_capture(previous, now):
                raise ValueError("This rehearsal's capture window has passed. Choose another trading date.")
            return previous
        if previous and previous["status"] == "running":
            if now < datetime.fromisoformat(previous["exit_at"]) + ENTRY_GRACE:
                raise ValueError("An active rehearsal already captured its entry. Let it finish before moving it.")
        broker = PaperBroker(credentials=paper_credentials(credentials))
        plan = arm(day, protocol, broker, now)
        if previous:
            if previous["status"] in {"armed", "running"}:
                previous["status"] = missed_capture(previous, now) or "rescheduled"
            archive_day = date.fromisoformat(previous["date"]).isoformat()
            save_record(state_dir / REHEARSAL_ARCHIVE / f"{archive_day}.json", previous)
        save_record(path, plan)
        status = state_dir / SERVICE_STATUS
        service = json.loads(status.read_text()) if status.exists() else {}
        save_record(status, {**service, "publish_pending": True})
        update_report(state_dir, output, protocol)
        return plan


def capture(broker, at, clock_fn, sleep):
    deadline = at + ENTRY_GRACE
    while (now := clock_fn()) < deadline:
        if now < at:
            sleep(min(30, (at - now).total_seconds()))
            continue
        try:
            quote = broker.latest_quote()
            received = clock_fn()
            if received < deadline and (snapshot := fresh_quote(quote, at, received)):
                return snapshot
        except ApiError as exc:
            if exc.status not in {None, 429, 500, 502, 503, 504}:
                raise
        if (remaining := (deadline - clock_fn()).total_seconds()) > 0:
            sleep(min(2, remaining))
    return None


def run_due(state_dir, credentials, note, *, clock_fn=clock, sleep=time.sleep):
    path = state_dir / REHEARSAL_FILE
    if not path.exists():
        return
    plan = json.loads(path.read_text())
    now = clock_fn()
    if plan["status"] not in {"armed", "running"} or now.date().isoformat() < plan["date"]:
        return
    if now < datetime.fromisoformat(plan["start_at"]):
        return
    note(publish_pending=True)

    def save(status):
        plan["status"] = status
        save_record(path, plan)

    entry = datetime.fromisoformat(plan["entry_at"])
    exit_at = datetime.fromisoformat(plan["exit_at"])
    if status := missed_capture(plan, now):
        save(status)
        return

    broker = PaperBroker(credentials=paper_credentials(credentials))
    for side, at in (("entry", entry), ("exit", exit_at)):
        field = side + "_quote"
        if field in plan:
            continue
        if (snapshot := capture(broker, at, clock_fn, sleep)) is None:
            save(f"missing_{side}_quote")
            return
        plan[field] = snapshot
        if side == "entry":
            save("running")
    plan["always_long_net_usd"] = str(midpoint_pnl(plan["entry_quote"], plan["exit_quote"],
                                                  plan["shares"], plan["cost_bps"]))
    save("complete")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, help="Trading date. Defaults to today in Pacific Time.")
    parser.add_argument("--state-dir", type=Path, default=Path("runs/paper"))
    parser.add_argument("--credentials", type=Path, default=Path("runs/alpaca-paper-credentials.json"))
    parser.add_argument("--kpis", type=Path, default=Path("PAPER_KPIS.md"))
    args = parser.parse_args(argv)
    try:
        protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
        day = args.date or clock().astimezone(PACIFIC).date()
        plan = schedule_rehearsal(day, args.state_dir, args.credentials, protocol, args.kpis)
        start = datetime.fromisoformat(plan["start_at"]).astimezone(PACIFIC)
        exit_at = datetime.fromisoformat(plan["exit_at"]).astimezone(PACIFIC)
        print(f"Rehearsal {plan['status'].replace('_', ' ')} on {start:%A, %B %d, %Y} "
              f"from {start:%I:%M %p} through {exit_at:%I:%M %p} Pacific.")
    except (ApiError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Paper rehearsal: {exc}\n")


if __name__ == "__main__":
    main()
