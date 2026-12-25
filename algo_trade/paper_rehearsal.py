"""Schedule one read-only IEF rehearsal outside the FOMC sample."""

import argparse
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from .fomc import EASTERN, Protocol
from .paper import ENTRY_GRACE, clock, fresh_quote, paper_credentials, schedule
from .paper_api import ApiError, PaperBroker
from .paper_kpis import REHEARSAL_FILE, atomic_write, midpoint_pnl


def arm(day, protocol, broker):
    if day <= clock().date():
        raise ValueError("Choose a future trading date for the rehearsal")
    if any(at.date() == day for at in schedule(Path("research/fomc-paper-schedule.json"))):
        raise ValueError("Use the original watcher on a scheduled FOMC date")
    broker.account()
    session, _ = broker.session_and_previous(day)
    anchor = datetime(day.year, day.month, day.day, 14, tzinfo=EASTERN)
    cutoff, entry, _, exit_at = protocol.times(anchor)
    start = cutoff - timedelta(minutes=10)
    opened = datetime.fromisoformat(f"{day}T{session['open']}").replace(tzinfo=EASTERN)
    closed = datetime.fromisoformat(f"{day}T{session['close']}").replace(tzinfo=EASTERN)
    if not opened < start < entry < exit_at < closed:
        raise ValueError("Rehearsal times must fit inside the confirmed Alpaca session")
    broker.latest_quote()
    return {"date": day.isoformat(), "status": "armed", "start_at": start.isoformat(),
            "entry_at": entry.isoformat(), "exit_at": exit_at.isoformat(),
            "shares": protocol.shares, "cost_bps": protocol.primary_cost_bps}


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
        atomic_write(path, json.dumps(plan, indent=2, sort_keys=True) + "\n", private=True)

    entry = datetime.fromisoformat(plan["entry_at"])
    exit_at = datetime.fromisoformat(plan["exit_at"])
    if "entry_quote" not in plan and now >= entry + ENTRY_GRACE:
        save("missing_entry_quote")
        return
    if "exit_quote" not in plan and now >= exit_at + ENTRY_GRACE:
        save("missing_exit_quote")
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
        save("running")
    plan["always_long_net_usd"] = str(midpoint_pnl(plan["entry_quote"], plan["exit_quote"],
                                                  plan["shares"], plan["cost_bps"]))
    save("complete")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--state-dir", type=Path, default=Path("runs/paper"))
    parser.add_argument("--credentials", type=Path, default=Path("runs/alpaca-paper-credentials.json"))
    args = parser.parse_args(argv)
    path = args.state_dir / REHEARSAL_FILE
    try:
        if path.exists():
            plan = json.loads(path.read_text())
            if plan["date"] != args.date.isoformat():
                raise ValueError("A rehearsal already exists in this state directory")
        else:
            protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
            broker = PaperBroker(credentials=paper_credentials(args.credentials))
            plan = arm(args.date, protocol, broker)
            atomic_write(path, json.dumps(plan, indent=2, sort_keys=True) + "\n", private=True)
        print(f"Rehearsal {plan['status']} | {plan['start_at']} through {plan['exit_at']} | {path}")
    except (ApiError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Paper rehearsal: {exc}\n")


if __name__ == "__main__":
    main()
