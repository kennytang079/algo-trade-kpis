import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from algo_trade.__main__ import main
from algo_trade.benchmark import generate
from algo_trade.parquet import connect


class ParquetReplayTest(unittest.TestCase):
    def test_cli_replay_matches_across_query_windows(self):
        with tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()):
            root = Path(root)
            data = root / "data"
            generate(data, stocks=2, options=2, ticks=70)
            shards = root / "shards"
            shards.mkdir()
            with connect("128MB", 1, root / "spill") as connection:
                for partition in (0, 1):
                    connection.sql("""
                        SELECT * FROM read_parquet(?) WHERE (available_at_ms // 60000) % 2 = ?
                    """, params=[str(data / "quotes.parquet"), partition]).write_parquet(
                        str(shards / f"part-{partition}.parquet"))
            for hours, source in ((1, shards), (24, data)):
                result = root / str(hours)
                self.assertEqual(main(["run", "--config", str(data / "config.json"),
                                       "--data", str(source / "*.parquet"), "--output", str(result),
                                       "--window-hours", str(hours)]), 0)
            self.assertEqual((root / "1" / "ledger.jsonl").read_bytes(), (root / "24" / "ledger.jsonl").read_bytes())
            summary, reference = [json.loads((root / str(hours) / "summary.json").read_text()) for hours in (1, 24)]
            self.assertEqual(len(summary.pop("inputs")["parquet"]), 2)
            self.assertEqual(len(reference.pop("inputs")["parquet"]), 1)
            self.assertEqual(summary, reference)
            self.assertEqual(summary["observations"], 280)
            self.assertEqual(summary["fills"], 8)
            self.assertEqual(summary["positions"], {})


if __name__ == "__main__":
    unittest.main()
