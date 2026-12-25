"""Fit and walk-forward test a research-only model on matched IEF FOMC windows."""

import argparse
import csv
import hashlib
import json
from datetime import datetime, timedelta
from decimal import InvalidOperation
from pathlib import Path
from statistics import mean, pstdev

from .drawdown import equity_path, max_drawdown, read_pnl
from .fomc import MICRO
from .fomc_features import FEATURE_VERSION, MODEL_FEATURES, odds_inputs
from .paper_kpis import atomic_write


WARMUP = 8
RIDGE_PENALTY = 1.0


def load_features(run):
    with (run / "meetings.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    days = [row["meeting"] for row in rows]
    if len(set(days)) != len(days):
        raise ValueError("Expected one historical row per meeting")
    features = {}
    for row in rows:
        if row["eligible"] != "True":
            continue
        current, prior, cutoff, entry = [datetime.fromisoformat(row[name]) for name in
                                       ("market_candle_end_utc", "prior_candle_end_utc", "cutoff_utc", "entry_utc")]
        if not (prior.date() < current.date() and current + timedelta(minutes=1) <= cutoff < entry):
            raise ValueError(f"Invalid as-of odds timestamps for {row['meeting']}")
        values = odds_inputs(row["market_probability"], row["prior_probability"])
        if values["odds_change_pp"] * 10_000 != int(row["odds_change_micro"]):
            raise ValueError(f"Inconsistent odds features for {row['meeting']}")
        features[row["meeting"]] = [float(values[name]) for name in MODEL_FEATURES]
    return days, features


def fit(features, targets):
    # Solve the two-variable ridge normal equations on standardized inputs.
    first, second = zip(*features, strict=True)
    centers = [mean(first), mean(second)]
    scales = [pstdev(first) or 1.0, pstdev(second) or 1.0]
    x = [(value - centers[0]) / scales[0] for value in first]
    z = [(value - centers[1]) / scales[1] for value in second]
    intercept = mean(targets)
    y = [value - intercept for value in targets]
    xx = sum(value * value for value in x) + RIDGE_PENALTY
    zz = sum(value * value for value in z) + RIDGE_PENALTY
    xz = sum(a * b for a, b in zip(x, z, strict=True))
    xy = sum(a * b for a, b in zip(x, y, strict=True))
    zy = sum(a * b for a, b in zip(z, y, strict=True))
    determinant = xx * zz - xz * xz
    return {"intercept": intercept, "centers": centers, "scales": scales,
            "coefficients": [(zz * xy - xz * zy) / determinant, (xx * zy - xz * xy) / determinant]}


def predict(model, features):
    return model["intercept"] + sum(weight * (value - center) / scale for value, center, scale, weight in
                                   zip(features, model["centers"], model["scales"], model["coefficients"], strict=True))


def trading_metrics(picks, outcomes, initial_micro):
    trades = [outcome for take, outcome in zip(picks, outcomes, strict=True) if take]
    path = equity_path(trades, initial_micro)
    return {"trades": len(trades), "net_usd": sum(trades) / MICRO,
            "win_pct": 100 * sum(value > 0 for value in trades) / len(trades) if trades else None,
            "max_realized_drawdown_pct": max_drawdown(path) * 100}


def train(run):
    observed, features_by_day = load_features(run)
    years = {int(day[:4]) for day in observed}
    protocol, days, primary = read_pnl(run, years)
    if set(days) != features_by_day.keys() or len(days) <= WARMUP:
        raise ValueError(f"Need matched features and fills for more than {WARMUP} meetings")
    features = [features_by_day[day] for day in days]
    targets = [net / MICRO for net in primary["always_long"]]
    predictions = []
    for i in range(WARMUP, len(days)):
        model = fit(features[:i], targets[:i])
        estimate = predict(model, features[i])
        predictions.append({"meeting": days[i], "trained_through": days[i - 1],
                            "fit_meetings": i, "ridge_estimate_net_usd": estimate,
                            "mean_estimate_net_usd": mean(targets[:i]), "realized_long_net_usd": targets[i],
                            "model_long": estimate > 0})
    picks = {"ridge": [row["model_long"] for row in predictions],
             "original_1pp": [value is not None for value in primary["odds_change"][WARMUP:]],
             "candidate_1_5pp": [row[1] > 1.5 for row in features[WARMUP:]],
             "always_long": [True] * len(predictions), "flat": [False] * len(predictions)}
    results = {}
    for bps in protocol["sensitivity_cost_bps"]:
        _, cost_days, pnl = read_pnl(run, years, cost_bps=bps)
        if cost_days != days:
            raise ValueError("Cost scenarios must use identical meeting windows")
        results[bps] = {
            name: trading_metrics(flags, pnl["always_long"][WARMUP:], protocol["starting_cash_micro"])
            for name, flags in picks.items()
        }
    artifact = {"status": "offline_research", "feature_version": FEATURE_VERSION, "features": MODEL_FEATURES,
                "model": "two-feature ridge regression", "ridge_penalty": RIDGE_PENALTY,
                "dataset_id": protocol["dataset_id"], "target_cost_bps_per_side": protocol["primary_cost_bps"],
                "target": "Net USD for always-long IEF at the frozen entry, exit, and sizing",
                "long_if_predicted_net_usd_gt": 0, "fit_meetings": len(days), "trained_through": days[-1],
                "replay_sha256": {name: hashlib.sha256((run / name).read_bytes()).hexdigest()
                                  for name in ("summary.json", "meetings.csv", "ledger.jsonl")},
                **fit(features, targets)}
    report = {"scheduled_meetings": len(observed), "matched_meetings": len(days),
              "warmup_meetings": WARMUP, "out_of_sample_meetings": len(predictions),
              "ridge_mae_usd": mean(abs(row["ridge_estimate_net_usd"] - row["realized_long_net_usd"])
                                    for row in predictions),
              "mean_mae_usd": mean(abs(row["mean_estimate_net_usd"] - row["realized_long_net_usd"])
                                   for row in predictions),
              "trading_by_bps_per_side": results, "walk_forward": predictions}
    return artifact, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=Path("runs/fomc-2024-2026"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        model, report = train(args.run)
        args.output.mkdir(parents=True, exist_ok=False)
        for filename, data in (("model.json", model), ("walk-forward.json", report)):
            atomic_write(args.output / filename, json.dumps(data, indent=2, allow_nan=False) + "\n", private=True)
        print(f"Fit on {model['fit_meetings']} meetings. Walk-forward scored {report['out_of_sample_meetings']}.")
        print(f"Ridge MAE: ${report['ridge_mae_usd']:.2f}. Expanding-mean MAE: ${report['mean_mae_usd']:.2f}.")
        for name, row in report["trading_by_bps_per_side"][model["target_cost_bps_per_side"]].items():
            print(f"{name}: {row['trades']} trades, net USD {row['net_usd']:+.2f}")
        print(f"Offline model and evaluation: {args.output}")
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation) as error:
        parser.exit(1, f"FOMC training: {error}\n")


if __name__ == "__main__":
    main()
