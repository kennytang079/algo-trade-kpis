"""Resample realized FOMC window P&L without changing the strategy or sizing."""

import argparse
import csv
import hashlib
import json
import random
from collections import defaultdict
from itertools import accumulate
from pathlib import Path


MICRO = 1_000_000
QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)
MIN_TRADES = 10
MIN_EACH_SIGN = 2
STRATEGIES = ("odds_change", "always_long", "flat")


def read_pnl(run, years, *, cost_bps=None):
    protocol = json.loads((run / "summary.json").read_text())["protocol"]
    if cost_bps is None:
        cost_bps = protocol["primary_cost_bps"]
    if cost_bps not in protocol["sensitivity_cost_bps"]:
        raise ValueError("Cost must be one of the replayed cost assumptions")
    with (run / "meetings.csv").open(newline="") as stream:
        meetings = sorted(row["meeting"] for row in csv.DictReader(stream)
                          if row["eligible"] == "True" and int(row["meeting"][:4]) in years)
    if not meetings or len(set(meetings)) != len(meetings):
        raise ValueError("The selected years must contain unique eligible meetings")
    selected = set(meetings)
    fills = defaultdict(list)
    with (run / "ledger.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            meeting = row["id"][:10]
            if (meeting not in selected or row["cost_bps_per_side"] != cost_bps
                    or row["status"] != "filled"):
                continue
            fills[row["strategy"], meeting].append(row)

    pnl = {}
    for strategy in STRATEGIES:
        series = []
        for meeting in meetings:
            legs = fills[strategy, meeting]
            if not legs:
                if strategy == "always_long":
                    raise ValueError(f"Missing always-long trade on eligible meeting {meeting}")
                series.append(None)
                continue
            if (strategy == "flat" or len(legs) != 2 or legs[0]["quantity"] <= 0
                    or legs[0]["quantity"] != -legs[1]["quantity"]):
                raise ValueError(f"Unpaired ledger fills in {strategy} on {meeting}")
            series.append(sum(-row["quantity"] * row["price_micro"] - row["fee_micro"]
                              - row.get("modeled_cost_micro", 0) for row in legs))
        pnl[strategy] = series
    return protocol, meetings, pnl


def equity_path(pnl, initial):
    return tuple(accumulate(pnl, initial=initial))


def max_drawdown(equity):
    return max((peak - balance) / peak for balance, peak in zip(equity, accumulate(equity, max)))


def percentiles(values, probabilities):
    samples = sorted(values)
    estimates = []
    for probability in probabilities:
        index = probability * (len(samples) - 1)
        lower = int(index)
        fraction = index - lower
        upper = min(lower + 1, len(samples) - 1)
        estimates.append(samples[lower] + fraction * (samples[upper] - samples[lower]))
    return estimates


def simulate(pnl, initial, count, seed, method):
    rng = random.Random(seed)
    steps = len(pnl)
    for _ in range(count):
        if method == "permutation":
            sampled = rng.sample(pnl, k=steps)
        elif method == "blocks_of_two":
            starts = rng.choices(range(steps - 1), k=(steps + 1) // 2)
            sampled = [value for index in starts for value in pnl[index:index + 2]][:steps]
        else:
            sampled = rng.choices(pnl, k=steps)
        yield equity_path(sampled, initial)


def metrics(paths, drawdowns, floor):
    median, p95 = percentiles(drawdowns, (0.5, 0.95))
    return {"median_max_drawdown_pct": median * 100, "p95_max_drawdown_pct": p95 * 100,
            "equity_floor_crossing_pct": 100 * sum(min(path) <= floor for path in paths) / len(paths)}


def write_csv(path, header, rows):
    with path.open("x", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def resample_strategy(series, starting_cash, count, seed, floor, output, strategy, make_plot):
    closed = [value for value in series if value is not None]
    wins = sum(value > 0 for value in closed)
    losses = sum(value < 0 for value in closed)
    pnl = [value if value is not None else 0 for value in series]
    historic = equity_path(pnl, starting_cash)
    report = {"closed_trades": len(closed), "wins": wins, "losses": losses,
              "observed_net_pnl_micro": historic[-1] - starting_cash,
              "observed_max_drawdown_pct": 100 * max_drawdown(historic), "simulated": False}
    if len(closed) < MIN_TRADES or min(wins, losses) < MIN_EACH_SIGN:
        report["reason"] = "Insufficient completed trades or variation for an exploratory cone"
        return report

    primary = list(simulate(pnl, starting_cash, count, seed, "bootstrap"))
    drawdowns = [max_drawdown(path) for path in primary]
    cone = [percentiles(step, QUANTILES) for step in zip(*primary)]
    report["simulated"] = True
    report["bootstrap"] = metrics(primary, drawdowns, floor)
    for method in ("permutation", "blocks_of_two", "bootstrap_check"):
        selected = "bootstrap" if method == "bootstrap_check" else method
        check_seed = seed + 1 if method == "bootstrap_check" else seed
        check_count = count * 2 if method == "bootstrap_check" else count
        paths = list(simulate(pnl, starting_cash, check_count, check_seed, selected))
        if selected == "permutation" and any(path[-1] != historic[-1] for path in paths):
            raise RuntimeError("Permutations must preserve terminal fixed-dollar P&L")
        report[method] = {**metrics(paths, [max_drawdown(path) for path in paths], floor),
                          "paths": check_count, "seed": check_seed}
    write_csv(output / f"{strategy}-cone.csv", ["windows", "observed_micro", "p05_micro", "p25_micro",
                                                "p50_micro", "p75_micro", "p95_micro"],
              ([index, historic[index], *values] for index, values in enumerate(cone)))
    write_csv(output / f"{strategy}-drawdowns.csv", ["max_drawdown_pct"], ((100 * d,) for d in drawdowns))
    if make_plot:
        from .fomc_plot import plot_drawdown

        plot_drawdown(output / f"{strategy}-drawdown.png", strategy, starting_cash, historic, cone,
                      primary[:12], drawdowns, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Resample net P&L on matched FOMC windows")
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--year", type=int, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--paths", type=int, default=10_000)
    parser.add_argument("--seed", type=int, default=20261209)
    parser.add_argument("--loss-limit-usd", type=int, default=100)
    parser.add_argument("--plot", action="store_true")
    args = parser.parse_args(argv)
    try:
        protocol, meetings, pnl = read_pnl(args.run, set(args.year))
        starting_cash = protocol["starting_cash_micro"]
        floor = starting_cash - args.loss_limit_usd * MICRO
        if args.paths <= 0 or not 0 < floor < starting_cash:
            raise ValueError("Use a positive path count and a loss limit between zero and starting cash")
        inputs = {}
        for name in ("summary.json", "meetings.csv", "ledger.jsonl"):
            with (args.run / name).open("rb") as stream:
                inputs[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        args.output.mkdir(parents=True)
        summaries = {strategy: resample_strategy(pnl[strategy], starting_cash, args.paths, args.seed,
                                                  floor, args.output, strategy, args.plot)
                     for strategy in STRATEGIES}
        report = {"input_run": str(args.run), "input_sha256": inputs, "years": sorted(set(args.year)),
                  "eligible_meetings": meetings, "starting_cash_micro": starting_cash,
                  "equity_floor_micro": floor, "primary_cost_bps": protocol["primary_cost_bps"],
                  "paths": args.paths, "seed": args.seed, "minimum_trades": MIN_TRADES,
                  "minimum_wins_and_losses_each": MIN_EACH_SIGN, "strategies": summaries}
        (args.output / "summary.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        for strategy, result in summaries.items():
            status = "simulated" if result["simulated"] else "historical only"
            print(f"{strategy}: {result['closed_trades']} closed trades, {status}")
        print(f"Report: {args.output / 'summary.json'}")
    except (KeyError, ValueError, OSError) as exc:
        parser.exit(1, f"Drawdown error: {exc}\n")


if __name__ == "__main__":
    main()
