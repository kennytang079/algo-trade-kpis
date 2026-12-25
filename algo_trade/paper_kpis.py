"""Render and optionally publish sanitized, realized forward-test metrics."""

import base64
import json
import re
import subprocess
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tempfile import NamedTemporaryFile

from .fomc import MICRO
from .fomc_features import SHADOW_MEETING, SHADOW_THRESHOLD_PP
from .paper_daily import equity_changes, read_portfolio


REHEARSAL_FILE = "rehearsal.json"
REHEARSAL_ARCHIVE = "rehearsals"


def atomic_write(path, content, *, private=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        temporary.chmod(0o600 if private else 0o644)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def leg_cost(price, quantity, bps):
    return (price * quantity * bps / 10_000).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def shadow_pnl(state, shares, bps):
    if not state.get("signal") or not state.get("entry_quote") or not state.get("exit_quote"):
        return None
    return midpoint_pnl(state["entry_quote"], state["exit_quote"], shares, bps)


def midpoint_pnl(entry_quote, exit_quote, shares, bps):
    entry = Decimal(entry_quote["mid"])
    exit_at = Decimal(exit_quote["mid"])
    return (exit_at - entry) * shares - leg_cost(entry, shares, bps) - leg_cost(exit_at, shares, bps)


def broker_pnl(state):
    buy = state.get("entry_intent", {}).get("order", {})
    sells = [intent.get("order", {}) for intent in state.get("exit_intents", [])]
    shares = buy.get("filled_shares", 0)
    if not shares or sum(sell.get("filled_shares", 0) for sell in sells) != shares:
        return None
    proceeds = sum(Decimal(sell["avg_price"]) * sell["filled_shares"] for sell in sells if sell.get("filled_shares"))
    return proceeds - Decimal(buy["avg_price"]) * shares


def stats(values, starting_cash):
    wins = [value for value in values if value > 0]
    losses = [value for value in values if value < 0]
    equity = peak = starting_cash
    drawdown = Decimal(0)
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak - equity) / peak)
    total = sum(values, Decimal(0))
    return {"trades": len(values), "wins": len(wins), "losses": len(losses),
            "breakeven": len(values) - len(wins) - len(losses), "total": total,
            "avg_win": sum(wins) / len(wins) if wins else None,
            "avg_loss": sum(losses) / len(losses) if losses else None,
            "expectancy": total / len(values) if values else None,
            "win_pct": Decimal(len(wins)) / len(values) * 100 if values else None,
            "profit_factor": sum(wins, Decimal(0)) / -sum(losses) if losses else None,
            "drawdown_pct": drawdown * 100 if values else None}


def dollars(value):
    if value is None:
        return "—"
    return f"{'−' if value < 0 else ''}${abs(value):,.2f}"


def pct(value, decimals=1):
    return "—" if value is None else f"{value:.{decimals}f}%"


def daily_section(portfolio, target):
    lines = ["## Daily paper portfolio equity", ""]
    if portfolio is None:
        lines.extend([f"Starting cash target is {dollars(target)}. Alpaca paper account verification is pending.", ""])
        return lines
    lines.extend([f"Started on {portfolio['started_at'][:10]} with {dollars(Decimal(portfolio['starting_equity']))} "
                  "in verified Alpaca paper equity.", "",
                  "| Trading date | Closing equity | Daily change | Daily return | Since start |",
                  "| --- | ---: | ---: | ---: | ---: |"])
    for day, equity, change, daily_return, cumulative in equity_changes(portfolio):
        lines.append(f"| {day} | {dollars(equity)} | {dollars(change)} | {pct(daily_return, 3)} | {dollars(cumulative)} |")
    lines.extend(["", "Daily change is measured from the previous recorded trading session's close. The first "
                  "session uses starting equity. Missing marks leave daily change blank, and weekends and exchange "
                  "holidays have no rows. This account-level equity change includes the effects of any external activity.", ""])
    return lines


def rehearsal_section(rehearsals):
    if not rehearsals:
        return []
    rows = []
    for rehearsal in rehearsals:
        status = rehearsal["status"].replace("_", " ")
        pnl = rehearsal.get("always_long_net_usd")
        result = None if pnl is None else Decimal(pnl)
        rows.append(f"| {rehearsal['date']} | {status} | {rehearsal['shares']} | "
                    f"{rehearsal['cost_bps']} bps | {dollars(result)} | "
                    f"{dollars(Decimal(0) if result is not None else None)} |")
    return [
        "## Non-FOMC rehearsals", "",
        "Read-only IEF quote capture with simulated always-long and flat baselines.", "",
        "| Date | Status | IEF shares | Cost per side | Always-long net P&L | Flat P&L |",
        "| --- | --- | ---: | ---: | ---: | ---: |", *rows, "",
        "Rehearsal results are excluded from the FOMC performance totals and account equity.", "",
    ]


def render(states, protocol, portfolio=None, rehearsals=()):
    candidate_label = f"{SHADOW_THRESHOLD_PP}-point candidate · shadow"
    results = {name: [] for name in ("Odds strategy · shadow", candidate_label, "Always-long · shadow", "Flat · shadow",
                                    "Odds strategy · Alpaca paper fills")}
    status_counts = Counter()
    windows, closed_paper, eligible, matched = [], 0, 0, 0
    submitted, entry_filled = 0, 0
    matched_edge = Decimal(0)
    candidate_matched, feature_count = 0, 0
    candidate_edge, candidate_vs_frozen = Decimal(0), Decimal(0)
    for state in states:
        shadow = shadow_pnl(state, protocol.shares, protocol.primary_cost_bps)
        paper = broker_pnl(state)
        signal = state.get("signal", {})
        decision = state.get("shadow_1_5", {})
        candidate_pnl = None
        frozen_pnl = None
        status = state["status"]
        status_counts[status] += 1
        eligible += bool(signal)
        feature_count += bool(state.get("ml_features"))
        if "entry_intent" in state:
            submitted += 1
            entry_filled += bool(state["entry_intent"].get("order", {}).get("filled_shares"))
        if shadow is not None:
            matched += 1
            results["Always-long · shadow"].append(shadow)
            frozen_pnl = shadow if signal["long"] else Decimal(0)
            if signal["long"]:
                results["Odds strategy · shadow"].append(shadow)
            else:
                matched_edge -= shadow
            if decision:
                candidate_matched += 1
                candidate_pnl = shadow if decision["long"] else Decimal(0)
                if decision["long"]:
                    results[candidate_label].append(shadow)
                candidate_edge += candidate_pnl - shadow
                candidate_vs_frozen += candidate_pnl - frozen_pnl
        if paper is not None:
            closed_paper += 1
            results["Odds strategy · Alpaca paper fills"].append(paper)
        windows.append(f"| {state['meeting']} | {status.replace('_', ' ')} | "
                       f"{('Long' if signal['long'] else 'Cash') if signal else '—'} | "
                       f"{('Long' if decision['long'] else 'Cash') if decision else '—'} | "
                       f"{dollars(frozen_pnl)} | {dollars(candidate_pnl)} | "
                       f"{dollars(shadow)} | {dollars(Decimal(0) if shadow is not None else None)} | {dollars(paper)} |")

    cash = Decimal(protocol.starting_cash_micro) / MICRO
    table = []
    for label, values in results.items():
        s = stats(values, cash)
        profit_factor = f"{s['profit_factor']:.2f}" if s["profit_factor"] is not None else "—"
        table.append(f"| {label} | {s['trades']} | {s['wins']} | {s['losses']} | {s['breakeven']} | "
                     f"{pct(s['win_pct'])} | {dollars(s['total'])} | {dollars(s['expectancy'])} | "
                     f"{dollars(s['avg_win'])} | {dollars(s['avg_loss'])} | {profit_factor} | {pct(s['drawdown_pct'], 3)} |")
    fill_rate = pct(Decimal(entry_filled) / submitted * 100) if submitted else "—"
    statuses = ", ".join(f"{key.replace('_', ' ')} ({value})" for key, value in sorted(status_counts.items()))
    candidate_comparison = (
        f"Candidate versus flat {dollars(sum(results[candidate_label], Decimal(0)))}. "
        f"Versus always-long {dollars(candidate_edge)}. Versus the original shadow rule {dollars(candidate_vs_frozen)}."
        if candidate_matched else "Awaiting a matched candidate window."
    )
    return "\n".join([
        "# FOMC IEF paper-trading KPIs", "",
        "Forward results only. The historical 2024–2026 study recorded two odds-strategy trades, "
        "a 50% win rate, and $0.19 net at the primary modeled cost.", "", *daily_section(portfolio, cash),
        *rehearsal_section(rehearsals),
        "## Forward performance", "",
        f"The {SHADOW_MEETING} test compares a strict {SHADOW_THRESHOLD_PP}-percentage-point shadow threshold "
        "with the original 1-point rule. Alpaca paper orders use the original rule.", "",
        "| Portfolio | Closed trades | Wins | Losses | Break-even | Win % | P&L | Avg. P&L | Avg. win | Avg. loss | Profit factor | Max drawdown |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        *table, "",
        f"- Watched meetings: {len(states)}. Valid odds pairs: {eligible}. Matched shadow windows: {matched}.",
        f"- Broker entry intents: {submitted}. Entries with a fill: {entry_filled}. Entry fill rate: {fill_rate}. "
        f"Closed broker round trips: {closed_paper}.",
        f"- Matched shadow odds strategy minus always-long P&L: {dollars(matched_edge) if matched else '—'}.",
        f"- Candidate matched windows: {candidate_matched}. {candidate_comparison}",
        f"- Private pre-entry ML feature records: {feature_count}.",
        f"- Recorded session statuses are {statuses or 'empty'}.", "",
        "Win rate is wins divided by completed round trips, including break-even trades in the denominator. "
        "Profit factor is gross winning P&L divided by absolute gross losing P&L. Drawdown uses realized end-of-window equity "
        f"from ${cash:,.0f} and excludes intraday mark-to-market dips. Shadow P&L uses captured IEX midpoints less "
        f"{protocol.primary_cost_bps} bps per side. Alpaca P&L uses its simulated fills before additional modeled costs.", "",
        "Positive shadow P&L against flat and a positive matched P&L difference against always-long are the forward "
        "performance comparisons. Review the trade count, costs, drawdown, and missing-window rate alongside win rate.", "",
        "## Meeting log", "",
        "| Meeting | Capture status | Original rule | Candidate | Original shadow P&L | Candidate shadow P&L | "
        "Always-long shadow P&L | Flat P&L | Alpaca paper P&L |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |", *windows, "",
        "Generated from local paper-run records. Credentials, account and order identifiers, and pre-entry data stay local.", "",
    ])


def gh_publish(repo, content):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", repo):
        raise ValueError("Use a GitHub owner/repository name")
    endpoint = f"repos/{repo}/contents/PAPER_KPIS.md"
    existing = subprocess.run(["gh", "api", endpoint], capture_output=True, text=True, timeout=20)
    payload = {"message": "Update the FOMC paper KPI tracker", "content": base64.b64encode(content.encode()).decode()}
    if existing.returncode == 0:
        file = json.loads(existing.stdout)
        if base64.b64decode(file["content"]).decode() == content:
            print(file["html_url"])
            return
        payload["sha"] = file["sha"]
    elif "HTTP 404" not in existing.stderr:
        raise ValueError("GitHub could not read the KPI tracker with the current gh login")
    saved = subprocess.run(["gh", "api", "--method", "PUT", endpoint, "--input", "-"],
                           input=json.dumps(payload), capture_output=True, text=True, timeout=20)
    if saved.returncode:
        raise ValueError("GitHub did not accept the KPI update; check the repository and gh write access")
    print(json.loads(saved.stdout)["content"]["html_url"])


def update_report(state_dir, output, protocol, *, repo=None):
    states = [json.loads(file.read_text()) for file in sorted(state_dir.glob("????-??-??.json"))]
    archives = sorted((state_dir / REHEARSAL_ARCHIVE).glob("????-??-??.json"))
    active = state_dir / REHEARSAL_FILE
    paths = [*archives, active] if active.exists() else archives
    rehearsals = {}
    for path in paths:
        record = json.loads(path.read_text())
        rehearsals[record["date"]] = record
    content = render(states, protocol, read_portfolio(state_dir),
                     [rehearsals[day] for day in sorted(rehearsals)])
    atomic_write(output, content)
    if repo:
        try:
            gh_publish(repo, content)
        except subprocess.TimeoutExpired:
            raise ValueError("GitHub KPI update did not respond in time") from None
