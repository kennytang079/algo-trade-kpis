import argparse
import glob
import hashlib
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

from .fixture import fixture
from .replay import Decision, Instrument, Replay, SignalRule


def positive_int(value):
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return result


def manifest_entry(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"path": str(path), "size_bytes": path.stat().st_size, "sha256": digest}


def replay(output, config, instruments, rows, decisions, source):
    output.mkdir(parents=True)
    with (output / "ledger.jsonl").open("x") as stream:
        def record(row):
            stream.write(json.dumps(row, default=asdict, sort_keys=True) + "\n")

        engine = Replay(instruments, config["starting_cash_micro"], config["latency_ms"],
                        config["fee_micro_per_unit"], record)
        started = time.perf_counter()
        result = engine.run(rows, decisions, config["end_ms"])
    elapsed = time.perf_counter() - started
    summary = {**result, "dataset_id": config["dataset_id"], "inputs": source,
               "instruments": len(instruments), "start_ms": config["start_ms"],
               "end_ms": config["end_ms"], "starting_cash_micro": config["starting_cash_micro"],
               "latency_ms": config["latency_ms"], "fee_micro_per_unit": config["fee_micro_per_unit"],
               "net_pnl_micro": result["equity_micro"] - config["starting_cash_micro"]}
    (output / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(f"Replayed {result['observations']:,} observations across {len(instruments):,} instruments "
          f"with {result['fills']:,} fills in {elapsed:.2f}s")
    print(f"Net P&L (USD): {summary['net_pnl_micro'] / 1_000_000:,.6f}")
    print(f"Report: {output / 'summary.json'}")


def run_parquet(args):
    from . import parquet

    config_path = args.config.resolve()
    config = json.loads(config_path.read_text())
    instruments = {key: Instrument(**fields) for key, fields in config["instruments"].items()}
    decisions = []
    signal_keys = set()
    for entry in config["decisions"]:
        fields = dict(entry)
        rules = {key: SignalRule(**rule) for key, rule in fields.pop("signals", {}).items()}
        decisions.append(Decision(**fields, signals=rules))
        signal_keys.update(rules)
    start, end = config["start_ms"], config["end_ms"]
    if not start < end or any(decision.at_ms < start for decision in decisions):
        raise ValueError("Run dates must be ordered and include all decision times")
    files = set()
    for pattern in args.data:
        matches = [Path(path).resolve() for path in glob.glob(pattern, recursive=True)]
        if not matches or any(not path.is_file() for path in matches):
            raise ValueError(f"Input pattern must match Parquet files: {pattern}")
        files.update(matches)
    files = sorted(files)
    source = {"config": manifest_entry(config_path), "parquet": [manifest_entry(path) for path in files],
              "duckdb_version": parquet.duckdb.__version__}
    with parquet.connect(args.memory_limit, args.threads, args.output / "spill") as connection:
        rows = parquet.observations(connection, [str(path) for path in files], start, end,
                                    args.window_hours * 3_600_000, sorted(instruments), sorted(signal_keys))
        replay(args.output, config, instruments, rows, decisions, source)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Point-in-time stock, ETF, and option quote replay")
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("fixture", help="replay the audited synthetic fixture")
    sample.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("run", help="replay a Parquet dataset")
    run.add_argument("--data", action="append", required=True, help="file or quoted recursive glob")
    run.add_argument("--config", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--memory-limit", default="512MB")
    run.add_argument("--threads", type=positive_int, default=4)
    run.add_argument("--window-hours", type=positive_int, default=24)
    fomc = commands.add_parser("fomc", help="replay the historical IEF FOMC event study")
    fomc.add_argument("--inventory", type=Path, required=True)
    fomc.add_argument("--bars", type=Path, required=True)
    fomc.add_argument("--config", type=Path, required=True)
    fomc.add_argument("--output", type=Path, required=True)
    benchmark = commands.add_parser("generate-benchmark", help="write a synthetic Parquet workload")
    benchmark.add_argument("--output", type=Path, required=True)
    benchmark.add_argument("--stocks", type=positive_int, default=2000)
    benchmark.add_argument("--options", type=positive_int, default=3000)
    benchmark.add_argument("--ticks", type=positive_int, default=400)
    args = parser.parse_args(argv)
    try:
        if args.command == "fixture":
            instruments, rows, decisions = fixture()
            config = {"dataset_id": "replay-fixture-v1", "start_ms": 0, "end_ms": 100,
                      "starting_cash_micro": 1_000_000_000, "latency_ms": 10, "fee_micro_per_unit": 250_000}
            replay(args.output, config, instruments, rows, decisions,
                   {"fixture": manifest_entry(Path(__file__).with_name("fixture.py"))})
        elif args.command == "run":
            run_parquet(args)
        elif args.command == "fomc":
            from .fomc import run as run_fomc

            manifest = {name: manifest_entry(getattr(args, name).resolve())
                        for name in ("inventory", "bars", "config")}
            run_fomc(args.inventory, args.bars, args.config, args.output, manifest)
        else:
            from .benchmark import generate

            if args.ticks < 4:
                parser.error("generate-benchmark requires at least four ticks")
            generate(args.output, args.stocks, args.options, args.ticks)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"Replay error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
