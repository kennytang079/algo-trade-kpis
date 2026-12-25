"""Scheduled paper-only watch and daily account reporting for one chosen FOMC date."""

import argparse
import fcntl
import json
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .fomc import EASTERN, Protocol
from .paper import clock, paper_credentials, run_watch, schedule
from .paper_api import ApiError, PaperBroker, market_for
from .paper_daily import PORTFOLIO_FILE, account_fingerprint, initialize, read_portfolio, refresh
from .paper_kpis import atomic_write, update_report
from .paper_rehearsal import SERVICE_LOCK, SERVICE_STATUS, run_due


def save_state(path, obj):
    atomic_write(path, json.dumps(obj, indent=2, sort_keys=True) + "\n", private=True)


def due_to_refresh(previous, now):
    if now.time() < time(16, 20):
        return False
    return previous is None or now >= previous + timedelta(minutes=15)


def watch_window(release, protocol, now):
    cutoff, _, _, _ = protocol.times(release)
    first = cutoff - timedelta(minutes=10)
    last = datetime.combine(release.date(), time(16), EASTERN)
    return first <= now < last


def service_tick(args, release, protocol, previous, note):
    now = clock()
    portfolio = read_portfolio(args.state_dir)
    watching = watch_window(release, protocol, now) and previous.get("watch_status") != "recorded"
    last_attempt = previous.get("daily_attempt_at")
    settled_through = previous.get("daily_checked_on")
    refresh_due = settled_through != now.date().isoformat() and due_to_refresh(
        datetime.fromisoformat(last_attempt) if last_attempt else None, now)
    if portfolio and not watching and not refresh_due and not previous.get("publish_pending"):
        return
    credentials = paper_credentials(args.credentials)
    broker = PaperBroker(allow_orders=watching, credentials=credentials)
    if portfolio is None:
        broker.account()
        broker.latest_quote()
        broker.session_and_previous(release.date())
        ticker = market_for(release.date())
        if not ticker:
            raise ValueError("The configured FOMC contract is unavailable")
        portfolio = initialize(broker, protocol, now)
        save_state(args.state_dir / PORTFOLIO_FILE, portfolio)
        note(connection="verified", publish_pending=True)

    if watching:
        account = broker.account()
        if account_fingerprint(account) != portfolio["account_hash"]:
            raise ValueError("The watcher and daily report must use the same Alpaca paper account")
        note(watch_status="running")
        try:
            run_watch(args, release, protocol, broker, account)
        finally:
            note(publish_pending=True)
        note(watch_status="recorded")
    elif refresh_due:
        note(daily_attempt_at=now.isoformat())
        updated = refresh(broker, portfolio, now)
        if updated != portfolio:
            save_state(args.state_dir / PORTFOLIO_FILE, updated)
            note(publish_pending=True)
        if all(value is not None for value in updated["sessions"].values()):
            note(daily_checked_on=now.date().isoformat())

    if previous.get("publish_pending"):
        update_report(args.state_dir, args.kpis, protocol, repo=args.github_repo)
        note(publish_pending=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run a scheduled Alpaca Paper service tick")
    parser.add_argument("--meeting", type=date.fromisoformat, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path("runs/paper"))
    parser.add_argument("--credentials", type=Path, default=Path("runs/alpaca-paper-credentials.json"))
    parser.add_argument("--kpis", type=Path, default=Path("PAPER_KPIS.md"))
    parser.add_argument("--github-repo", required=True)
    args = parser.parse_args(argv)
    args.submit_paper_orders = True
    path = args.state_dir / SERVICE_STATUS
    args.state_dir.mkdir(parents=True, exist_ok=True)
    with (args.state_dir / SERVICE_LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = json.loads(path.read_text()) if path.exists() else {}

        def note(**details):
            state.update(details, updated_at=clock().isoformat(), meeting=args.meeting.isoformat())
            save_state(path, state)

        try:
            if state.get("meeting", args.meeting.isoformat()) != args.meeting.isoformat():
                raise ValueError("Use a fresh service status for a different FOMC date")
            protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
            if protocol.instrument != "IEF" or protocol.shares != 100:
                raise ValueError("The scheduled watcher requires the frozen 100-share IEF rule")
            release = next((at for at in schedule(Path("research/fomc-paper-schedule.json"))
                            if at.date() == args.meeting), None)
            if release is None:
                raise ValueError("Meeting is absent from the FOMC announcements schedule")
            # Rehearsal errors should not prevent the scheduled FOMC or daily-equity work.
            try:
                run_due(args.state_dir, args.credentials, note)
            except (ApiError, KeyError, OSError, ValueError) as exc:
                print(f"Paper rehearsal: {exc}", file=sys.stderr, flush=True)
            service_tick(args, release, protocol, state, note)
            note(status="armed", error=None)
        except (ApiError, KeyError, OSError, ValueError) as exc:
            message = str(exc)
            if state.get("error") != message:
                print(f"Paper service: {message}", file=sys.stderr, flush=True)
            note(status="waiting" if "API_KEY_ID" in message else "attention", error=message)


if __name__ == "__main__":
    main()
