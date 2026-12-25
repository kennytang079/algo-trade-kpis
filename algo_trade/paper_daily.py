"""Track Alpaca's closing paper-account equity for each completed session."""

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from .fomc import EASTERN, MICRO


PORTFOLIO_FILE = "portfolio.json"
HISTORY_DELAY = timedelta(minutes=20)


def account_fingerprint(account_id):
    return hashlib.sha256(account_id.encode()).hexdigest()


def initialize(broker, protocol, now):
    account = broker.account_details()
    starting = Decimal(protocol.starting_cash_micro) / MICRO
    actual_cash = Decimal(account["cash"])
    actual_equity = Decimal(account["equity"])
    if actual_cash != starting or actual_equity != starting or broker.positions():
        raise ValueError(f"The connected paper account is not at the requested default of ${starting:,.2f} "
                         f"(cash ${actual_cash:,.2f}, equity ${actual_equity:,.2f}). Choose a fresh paper account.")
    return {"account_hash": account_fingerprint(account["id"]), "started_at": now.isoformat(),
            "starting_equity": str(starting), "sessions": {}}


def history_date(epoch):
    timestamp = datetime.fromtimestamp(epoch, timezone.utc)
    if timestamp.time() == time(0):
        return timestamp.date().isoformat()
    return timestamp.astimezone(EASTERN).date().isoformat()


def merge_daily(portfolio, calendar, data, now):
    if data["timeframe"] != "1D" or len(data["timestamp"]) != len(data["equity"]):
        raise ValueError("Invalid daily equity response from Alpaca")
    day = now.astimezone(EASTERN).date()
    eligible = set()
    for session in calendar:
        session_day = date.fromisoformat(session["date"])
        close = datetime.combine(session_day, time.fromisoformat(session["close"]), EASTERN)
        if session_day <= day and now >= close + HISTORY_DELAY:
            eligible.add(session["date"])
    new = {}
    for stamp, equity in zip(data["timestamp"], data["equity"]):
        label = history_date(stamp)
        if label not in eligible or equity is None:
            continue
        amount = Decimal(str(equity))
        if amount.is_finite() and amount > 0:
            if label in new:
                raise ValueError("Alpaca returned duplicate daily equity for a session")
            new[label] = str(amount)
    sessions = {**portfolio["sessions"], **{key: portfolio["sessions"].get(key) for key in eligible}, **new}
    return {**portfolio, "sessions": sessions}


def refresh(broker, portfolio, now):
    account = broker.account_details()
    if portfolio["account_hash"] != account_fingerprint(account["id"]):
        raise ValueError("The paper account changed. Keep the original account for this portfolio history.")
    start = datetime.fromisoformat(portfolio["started_at"]).astimezone(EASTERN).date()
    day = now.astimezone(EASTERN).date()
    days = portfolio["sessions"]
    # Include the first missing session and the most recent known session for revised broker marks.
    pending = [date.fromisoformat(label) for label, value in days.items() if value is None]
    begin = min(pending, default=date.fromisoformat(max(days)) if days else start)
    calendar = broker.calendar(begin, day)
    since = datetime.combine(begin, time(0), EASTERN)
    data = broker.portfolio_history(since, now) if calendar else {"timeframe": "1D", "timestamp": [], "equity": []}
    return merge_daily(portfolio, calendar, data, now)


def read_portfolio(state_dir):
    path = state_dir / PORTFOLIO_FILE
    return json.loads(path.read_text()) if path.is_file() else None


def equity_changes(portfolio):
    starting = Decimal(portfolio["starting_equity"])
    previous = starting
    for day, raw in sorted(portfolio["sessions"].items()):
        equity = Decimal(raw) if raw is not None else None
        change = equity - previous if equity is not None and previous is not None else None
        change_pct = 100 * change / previous if change is not None else None
        cumulative = equity - starting if equity is not None else None
        yield day, equity, change, change_pct, cumulative
        previous = equity
