"""Compare a threshold candidate against the frozen FOMC rule and both baselines."""

import argparse
import csv
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .drawdown import read_pnl
from .fomc import MICRO, Protocol
from .paper_kpis import dollars, pct, shadow_pnl, stats


def compare(windows, threshold, starting_cash):
    # A cash decision contributes zero P&L and is excluded from round-trip statistics.
    pnl = {"frozen": [], "candidate": [], "always_long": [], "flat": []}
    for change, frozen, long in windows:
        pnl["frozen"].append(frozen)
        pnl["candidate"].append(long if change > threshold else None)
        pnl["always_long"].append(long)
        pnl["flat"].append(None)
    return {name: stats([value for value in series if value is not None], starting_cash)
            for name, series in pnl.items()}


def historical_windows(run, changes, bps):
    years = {int(day[:4]) for day in changes}
    _, days, pnl = read_pnl(run, years, cost_bps=bps)
    for day, frozen, long in zip(days, pnl["odds_change"], pnl["always_long"], strict=True):
        yield (changes[day], Decimal(frozen) / MICRO if frozen is not None else None,
               Decimal(long) / MICRO)


def forward_windows(states, protocol, bps):
    for state in states:
        long = shadow_pnl(state, protocol.shares, bps)
        if long is None:
            continue
        signal = state["signal"]
        delta = (Decimal(signal["current"]["mid"]) - Decimal(signal["prior"]["mid"])) * MICRO
        if signal["long"] != (delta > protocol.odds_change_min_micro):
            raise ValueError(f"Forward signal on {state['meeting']} does not match the supplied frozen protocol")
        yield delta, long if signal["long"] else None, long


def cost_report(bps, windows, threshold, starting_cash):
    if not windows:
        return
    summary = compare(windows, threshold, starting_cash)
    candidate = summary["candidate"]["total"]
    print(f"  {bps} bps per side ({len(windows)} matched meetings)")
    for name, row in summary.items():
        factor = row["profit_factor"]
        profit_factor = f"{factor:.2f}" if factor is not None else "—"
        drawdown = row["drawdown_pct"] or Decimal(0)
        print(f"    {name:<12} trades={row['trades']:>2}  P&L={dollars(row['total']):>9}  "
              f"win={pct(row['win_pct']):>6}  P&L/trade={dollars(row['expectancy']):>8}  "
              f"profit factor={profit_factor:>5}  drawdown={pct(drawdown, 3):>7}")
    print(f"    Candidate minus frozen: {dollars(candidate - summary['frozen']['total'])}. "
          f"Candidate minus always-long: {dollars(candidate - summary['always_long']['total'])}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--threshold-pp", type=Decimal, required=True, help="Candidate odds increase in percentage points")
    parser.add_argument("--run", type=Path, default=Path("runs/fomc-2024-2026"))
    parser.add_argument("--state-dir", type=Path, default=Path("runs/paper"))
    parser.add_argument("--config", type=Path, default=Path("research/fomc-2024-2026-config.json"))
    args = parser.parse_args(argv)
    if not args.threshold_pp.is_finite() or not Decimal(0) <= args.threshold_pp < 100:
        parser.error("Candidate threshold must be a finite percentage point value in [0, 100)")
    threshold = args.threshold_pp * 10_000
    try:
        historical = Protocol(**json.loads((args.run / "summary.json").read_text())["protocol"])
        forward = Protocol(**json.loads(args.config.read_text()))
        with (args.run / "meetings.csv").open(newline="") as stream:
            meetings = list(csv.DictReader(stream))
        changes = {row["meeting"]: int(row["odds_change_micro"]) for row in meetings if row["eligible"] == "True"}
        if not changes:
            raise ValueError("The replay must contain at least one matched meeting")
        if not args.state_dir.is_dir():
            raise ValueError(f"Paper-state directory does not exist: {args.state_dir}")
        states = [json.loads(path.read_text()) for path in sorted(args.state_dir.glob("????-??-??.json"))]

        print(f"Candidate: odds rise strictly more than {args.threshold_pp} percentage points.")
        print(f"Historical replay: {len(changes)}/{len(meetings)} matched meetings (minute-open fills).")
        for bps in historical.sensitivity_cost_bps:
            windows = list(historical_windows(args.run, changes, bps))
            cost_report(bps, windows, threshold, Decimal(historical.starting_cash_micro) / MICRO)

        matched = len(list(forward_windows(states, forward, forward.primary_cost_bps)))
        print(f"Forward replay: {matched}/{len(states)} recorded meetings matched (shadow midpoint fills).")
        if not matched:
            print("  No matched forward results are available.")
        for bps in forward.sensitivity_cost_bps:
            windows = list(forward_windows(states, forward, bps))
            cost_report(bps, windows, threshold, Decimal(forward.starting_cash_micro) / MICRO)
        print("Retrospective comparison only. Refer to STRATEGY_ADAPTATION.md for the promotion criteria.")
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
