"""Run the frozen FOMC rule in real time with an Alpaca paper-only connection."""

import argparse
import fcntl
import getpass
import hashlib
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from .fomc import EASTERN, MICRO, Protocol
from .fomc_features import FEATURE_VERSION, SHADOW_MEETING, SHADOW_THRESHOLD_PP, odds_inputs
from .paper_api import ApiError, PaperBroker, SYMBOL, TERMINAL_ORDERS, cutoff_candle, market_for
from .paper_kpis import atomic_write, update_report


ENTRY_GRACE = timedelta(seconds=30)
QUOTE_MAX_AGE = timedelta(seconds=10)


def clock():
    return datetime.now(EASTERN)


def schedule(path):
    data = json.loads(path.read_text())
    return sorted(datetime.fromisoformat(item).replace(tzinfo=EASTERN) for item in data["announcements_et"])


def paper_credentials(path):
    if os.environ.get("ALPACA_PAPER_API_KEY_ID") or os.environ.get("ALPACA_PAPER_API_SECRET_KEY"):
        return None
    if not path.exists():
        return None
    if path.stat().st_mode & 0o077:
        raise ValueError("Paper credentials file must be readable only by its owner (chmod 600)")
    contents = json.loads(path.read_text())
    return contents["key_id"], contents["secret_key"]


def fresh_quote(row, scheduled, received):
    stamp = datetime.fromisoformat(row["t"])
    bid, ask = Decimal(str(row["bp"])), Decimal(str(row["ap"]))
    if (not stamp.tzinfo or not (scheduled <= stamp <= received) or received - stamp > QUOTE_MAX_AGE
            or not (0 < bid <= ask)):
        return None
    return {"quote_at": stamp.isoformat(), "received_at": received.isoformat(), "bid": str(bid),
            "ask": str(ask), "mid": str((bid + ask) / 2)}


def qualified(current, prior, protocol):
    return (Decimal(current["mid"]) - Decimal(prior["mid"])) * MICRO > protocol.odds_change_min_micro


def order_view(row, intent, meeting, side):
    requested = Decimal(row["qty"])
    filled = Decimal(row["filled_qty"] or "0")
    if (row["symbol"] != SYMBOL or row["side"] != side or row["client_order_id"] != intent["client_id"]
            or requested != intent["shares"] or not 0 <= filled <= requested
            or filled != filled.to_integral_value()
            or (filled and (not row["filled_avg_price"] or Decimal(row["filled_avg_price"]) <= 0))):
        raise ValueError(f"Alpaca paper order data did not match its {meeting} {side} intent")
    return {"order_id": row["id"], "status": row["status"], "filled_shares": int(filled),
            "avg_price": row["filled_avg_price"], "submitted_at": row.get("submitted_at"),
            "filled_at": row.get("filled_at")}


class ForwardRun:
    def __init__(self, broker, release, prior, protocol, state, save, *, clock_fn=clock):
        self.broker = broker
        self.protocol = protocol
        self.state = state
        self.save = save
        self.clock = clock_fn
        self.cutoff, self.entry, _, self.exit = protocol.times(release)
        self.prior_cutoff = datetime.combine(prior, self.cutoff.timetz())
        self.prefix = "fomc-ief-" + release.strftime("%Y%m%d")

    def capture_signal(self):
        if "signal" in self.state:
            return
        ticker = market_for(self.cutoff.date())
        if "prior_candle" not in self.state:
            prior = cutoff_candle(ticker, self.prior_cutoff, self.protocol.odds_max_age_minutes)
            if prior:
                self.state["prior_candle"] = {**prior, "received_at": self.clock().isoformat()}
                self.save()
        current = cutoff_candle(ticker, self.cutoff, self.protocol.odds_max_age_minutes)
        prior = self.state.get("prior_candle")
        received = self.clock()
        if current and prior and received < self.entry:
            inputs = odds_inputs(current["mid"], prior["mid"])
            stamp = received.isoformat()
            self.state["signal"] = {"ticker": ticker, "current": {**current, "received_at": stamp}, "prior": prior,
                                    "captured_at": stamp, "long": qualified(current, prior, self.protocol)}
            self.state["ml_features"] = {
                "version": FEATURE_VERSION, "available_at": stamp, "cutoff_at": self.cutoff.isoformat(),
                "prior_cutoff_at": self.prior_cutoff.isoformat(), "entry_scheduled_at": self.entry.isoformat(),
                "values": {name: str(value) for name, value in inputs.items()},
            }
            if self.state["meeting"] == SHADOW_MEETING:
                self.state["shadow_1_5"] = {"long": inputs["odds_change_pp"] > SHADOW_THRESHOLD_PP,
                                             "decided_at": stamp}
            self.save()

    def capture_pre_cutoff_quote(self, now):
        if self.state["meeting"] != SHADOW_MEETING:
            return
        if now < self.cutoff - timedelta(minutes=5):
            name, start, end = "early", self.cutoff - timedelta(minutes=10), self.cutoff - timedelta(minutes=5)
        else:
            name, start, end = "near_cutoff", self.cutoff - timedelta(seconds=40), self.cutoff
        snapshots = self.state.get("ml_ief_quotes", {})
        if name in snapshots or not start <= now < min(end, self.cutoff - timedelta(seconds=10)):
            return
        try:
            row = self.broker.latest_quote()
            received = self.clock()
            # Feature quotes have a strict cutoff. Entry quotes are used only for outcomes.
            if received < end and (snapshot := fresh_quote(row, start, received)):
                self.state["ml_ief_quotes"] = {**snapshots, name: snapshot}
                self.save()
        except (ApiError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
            print(f"Optional pre-cutoff IEF snapshot unavailable: {exc}", file=sys.stderr)

    def capture_quote(self, side, at):
        field = side + "_quote"
        if field in self.state or self.clock() >= at + ENTRY_GRACE:
            return
        quote = self.broker.latest_quote()
        received = self.clock()
        if received < at + ENTRY_GRACE and (snapshot := fresh_quote(quote, at, received)):
            self.state[field] = snapshot
            self.save()

    def record_order(self, intent, row, side):
        snapshot = order_view(row, intent, self.state["meeting"], side)
        if snapshot != intent.get("order"):
            intent["order"] = snapshot
            self.save()
        return snapshot

    def reconcile(self, intent, side, submit_until):
        if intent.get("order", {}).get("status") in TERMINAL_ORDERS:
            return intent["order"]
        row = self.broker.order(intent["client_id"])
        if row is not None:
            return self.record_order(intent, row, side)
        if intent.get("order") or self.clock() >= submit_until:
            return intent.get("order")
        if not self.broker.is_open() or self.clock() >= submit_until:
            return None
        expected_position = intent["shares"] if side == "sell" else 0
        if self.broker.position() != expected_position or self.broker.open_orders():
            raise ValueError("IEF position or open orders changed before a paper order could be sent")
        if self.clock() >= submit_until:
            return None
        if not intent.get("attempted"):
            intent["attempted"] = True
            self.save()
        if self.clock() >= submit_until:
            return None
        try:
            row = self.broker.place(intent["client_id"], side, intent["shares"])
        except ApiError as exc:
            # After a timeout or duplicate-ID rejection, resolve the same intent by its stable ID.
            if exc.status not in {None, 422, 429, 500, 502, 503, 504}:
                raise
            row = self.broker.order(intent["client_id"])
        return self.record_order(intent, row, side) if row is not None else None

    def cancel_entry(self, order):
        try:
            self.broker.cancel(order["order_id"])
        except ApiError as exc:
            if exc.status != 422:
                raise

    def open_position(self):
        if not self.state.get("submit") or not self.state.get("signal", {}).get("long"):
            return
        if "entry_quote" not in self.state:
            return
        deadline = self.entry + ENTRY_GRACE
        if "entry_intent" not in self.state and self.clock() < deadline:
            if self.broker.position() or self.broker.open_orders():
                raise ValueError("Use a paper account with no unrelated IEF positions or open IEF orders")
            self.state["entry_intent"] = {"client_id": self.prefix + "-buy", "shares": self.protocol.shares}
            self.save()
        if intent := self.state.get("entry_intent"):
            self.reconcile(intent, "buy", deadline)

    def close_position(self, session_close):
        if not (intent := self.state.get("entry_intent")):
            return True
        order = self.reconcile(intent, "buy", self.entry + ENTRY_GRACE)
        if order is None:
            return not intent.get("attempted")
        if order["status"] not in TERMINAL_ORDERS:
            self.cancel_entry(order)
            return False
        exits = self.state.setdefault("exit_intents", [])
        for sell in exits:
            exit_order = self.reconcile(sell, "sell", session_close)
            if exit_order is None or exit_order["status"] not in TERMINAL_ORDERS:
                return False
        balance = order["filled_shares"] - sum(item["order"]["filled_shares"] for item in exits)
        if not 0 <= balance <= self.protocol.shares:
            raise ValueError("Unreconciled IEF paper fill quantity")
        if not balance:
            return True
        if len(exits) >= 3 or self.clock() >= session_close or not self.broker.is_open():
            return False
        if self.broker.position() != balance or self.broker.open_orders():
            raise ValueError("Paper position or open orders do not match the IEF quantity owned by this run")
        sell = {"client_id": f"{self.prefix}-sell-{len(exits) + 1}", "shares": balance}
        exits.append(sell)
        self.save()
        self.reconcile(sell, "sell", session_close)
        return False

    def tick(self, session_close):
        now = self.clock()
        if now < self.cutoff:
            self.capture_pre_cutoff_quote(now)
            return False
        if self.cutoff <= now < self.entry:
            self.capture_signal()
            return False
        if not self.state.get("signal"):
            self.state["status"] = "missed_signal" if now >= self.entry + ENTRY_GRACE else "missing_odds"
            self.save()
            return True
        if now < self.entry + ENTRY_GRACE:
            self.capture_quote("entry", self.entry)
            self.open_position()
            return False
        if "entry_quote" not in self.state and not self.state.get("entry_intent"):
            self.state["status"] = "missing_entry_quote"
            self.save()
            return True
        if now < self.exit:
            if intent := self.state.get("entry_intent"):
                entry = self.reconcile(intent, "buy", self.entry + ENTRY_GRACE)
                if entry is not None and entry["status"] not in TERMINAL_ORDERS:
                    self.cancel_entry(entry)
            return False
        # Brokerage closure still runs if an IEX shadow quote is unavailable.
        orders_closed = self.close_position(session_close)
        try:
            self.capture_quote("exit", self.exit)
        except ApiError as exc:
            print(f"Exit shadow quote unavailable: {exc}", file=sys.stderr)
        if orders_closed and ("exit_quote" in self.state or self.clock() >= self.exit + ENTRY_GRACE):
            self.state["status"] = "complete" if "exit_quote" in self.state else "missing_exit_quote"
            self.save()
            return True
        return False


def run_watch(args, release, protocol, broker, account):
    day = release.date()
    session, prior = broker.session_and_previous(day)
    close = datetime.combine(day, datetime.strptime(session["close"], "%H:%M").time(), EASTERN)
    start = datetime.combine(day, datetime.strptime(session["open"], "%H:%M").time(), EASTERN)
    cutoff, entry, _, exit_at = protocol.times(release)
    if not start < cutoff < entry < exit_at < close:
        raise ValueError("Configured FOMC window does not fit within this IEF session")
    args.state_dir.mkdir(parents=True, exist_ok=True)
    path = args.state_dir / f"{day}.json"
    account_hash = hashlib.sha256(account.encode()).hexdigest()
    with (args.state_dir / ".watch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another paper watcher is already running in this state directory") from None
        state = json.loads(path.read_text()) if path.exists() else {
            "meeting": day.isoformat(), "release_at": release.isoformat(), "status": "waiting",
            "account_hash": account_hash, "submit": args.submit_paper_orders}
        if (state["account_hash"] != account_hash or state["submit"] != args.submit_paper_orders
                or state["release_at"] != release.isoformat()):
            raise ValueError("An existing window must resume with its original paper account, mode, and release time")

        def save():
            atomic_write(path, json.dumps(state, indent=2, sort_keys=True) + "\n", private=True)
            update_report(args.state_dir, args.kpis, protocol)

        if state["status"] in {"complete", "missing_exit_quote", "missed_signal", "missing_odds", "missing_entry_quote"}:
            update_report(args.state_dir, args.kpis, protocol, repo=args.github_repo)
            print(f"{day} already recorded as {state['status']}")
            return
        if clock() >= close:
            raise ValueError("The configured session has ended. Reconcile any unresolved IEF paper order in Alpaca before the next run")
        if args.submit_paper_orders and "entry_intent" not in state and (broker.position() or broker.open_orders()):
            raise ValueError("Start with an IEF-flat paper account with no open IEF orders")
        save()
        runner = ForwardRun(broker, release, prior, protocol, state, save)
        print(f"Watching {day} | cut-odds cutoff {cutoff:%H:%M %Z} | entry {entry:%H:%M} | exit {exit_at:%H:%M}", flush=True)
        while clock() < close:
            try:
                if runner.tick(close):
                    print(f"{day}: {state['status']}")
                    if args.github_repo:
                        update_report(args.state_dir, args.kpis, protocol, repo=args.github_repo)
                    return
            except ApiError as exc:
                if exc.status in {400, 401, 403, 422}:
                    raise
                print(f"Retrying after {exc}", file=sys.stderr, flush=True)
            remaining = (cutoff - clock()).total_seconds()
            time.sleep(min(30, remaining) if remaining > 2 else 2)
        state["status"] = "unresolved_at_close"
        save()
        raise ValueError("Session closed before reconciliation. Check the Alpaca paper account for outstanding orders or positions")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Paper-only forward test for the frozen FOMC IEF rule")
    parser.add_argument("command", choices=("configure", "check", "watch", "report"))
    parser.add_argument("--meeting", type=date.fromisoformat)
    parser.add_argument("--state-dir", type=Path, default=Path("runs/paper"))
    parser.add_argument("--kpis", type=Path, default=Path("PAPER_KPIS.md"))
    parser.add_argument("--credentials", type=Path, default=Path("runs/alpaca-paper-credentials.json"))
    parser.add_argument("--submit-paper-orders", action="store_true")
    parser.add_argument("--github-repo", help="Optional owner/repo for publishing the sanitized report")
    args = parser.parse_args(argv)
    try:
        protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
        if protocol.instrument != SYMBOL or not 1 <= protocol.shares <= 100:
            raise ValueError("The paper runner supports only the frozen IEF exposure")
        if args.github_repo and args.command not in {"report", "watch"}:
            raise ValueError("Use report or watch to publish metrics")
        if args.command == "configure":
            if not sys.stdin.isatty():
                raise ValueError("Run configure in your Terminal to enter the paper keys privately")
            if args.credentials.exists():
                raise ValueError("A local paper credentials file already exists; choose a fresh path for replacement keys")
            key = getpass.getpass("Alpaca Paper API key ID: ").strip()
            secret = getpass.getpass("Alpaca Paper API secret: ").strip()
            broker = PaperBroker(credentials=(key, secret))
            broker.account()
            broker.latest_quote()
            atomic_write(args.credentials, json.dumps({"key_id": key, "secret_key": secret}) + "\n", private=True)
            print("Verified paper account and IEX data, then saved credentials in an owner-only local file.")
            return
        if args.command == "report":
            update_report(args.state_dir, args.kpis, protocol, repo=args.github_repo)
            print(args.kpis)
            return
        dates = schedule(Path("research/fomc-paper-schedule.json"))
        release = next((at for at in dates if (at.date() == args.meeting if args.meeting else
                        at.date() >= clock().date())), None)
        if release is None:
            raise ValueError("No matching announcement in the verified FOMC schedule")
        broker = PaperBroker(allow_orders=args.command == "watch" and args.submit_paper_orders,
                             credentials=paper_credentials(args.credentials))
        account = broker.account()
        if args.command == "check":
            broker.latest_quote()
            _, previous = broker.session_and_previous(release.date())
            ticker = market_for(release.date())
            print(f"Paper account and IEX data verified | {release:%Y-%m-%d %H:%M %Z} | prior session {previous}")
            print(f"Kalshi contract: {ticker or 'not listed yet'}")
            return
        run_watch(args, release, protocol, broker, account)
    except (ApiError, ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"Paper setup: {exc}\n")


if __name__ == "__main__":
    main()
