"""Generate a deterministic mixed-universe workload for the normal run command."""

import json
from dataclasses import asdict

from .parquet import connect
from .replay import Decision, Instrument


def generate(directory, stocks, options, ticks):
    directory.mkdir(parents=True)
    count = stocks + options
    minute = 60_000
    start = 1_750_000_000_000
    end = start + ticks * minute
    quotes = directory / "quotes.parquet"
    with connect("512MB", 4, directory / "spill") as connection:
        relation = connection.sql("""
            SELECT ? + tick * 60000 AS available_at_ms, available_at_ms AS observed_at_ms,
                   0::BIGINT AS sequence, 'quote' AS kind, printf('I%08d', id) AS key,
                   (CASE WHEN id < ? THEN 100000000 ELSE 2000000 END)
                     + id % 101 * 10000 + tick % 29 * 10000 AS bid_micro,
                   bid_micro + 20000 AS ask_micro, 100::BIGINT AS bid_size,
                   100::BIGINT AS ask_size, NULL::BIGINT AS value
              FROM range(?) AS ticks(tick), range(?) AS instruments(id)
             ORDER BY available_at_ms, key
        """, params=[start, stocks, ticks, count])
        relation.write_parquet(str(quotes), compression="zstd", row_group_size=122_880)

    instruments = {}
    decisions = []
    for index in range(count):
        key = f"I{index:08d}"
        instrument = Instrument("stock") if index < stocks else Instrument(
            "option", 100, f"I{index % stocks:08d}", end + minute, 100_000_000, "call")
        instruments[key] = asdict(instrument)
        exit_at = end - 2 * minute
        decisions.extend([
            asdict(Decision(f"{key}-entry", start, key, 1, minute, start + 2 * minute)),
            asdict(Decision(f"{key}-exit", exit_at, key, 0, minute, end)),
        ])
    config = {"dataset_id": "synthetic-benchmark-v1", "start_ms": start, "end_ms": end,
              "starting_cash_micro": count * 1_000_000_000, "latency_ms": 1,
              "fee_micro_per_unit": 10_000, "instruments": instruments, "decisions": decisions}
    (directory / "config.json").write_text(json.dumps(config) + "\n")
