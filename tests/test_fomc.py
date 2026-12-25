import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from algo_trade.__main__ import main


class FomcBaselineTest(unittest.TestCase):
    def test_matched_sample_and_december_trade(self):
        research = Path(__file__).resolve().parents[1] / "research"
        inventory = research / "fomc-2025-coverage.csv"
        bars = research / "ief-fomc-2025-minute-opens.csv"
        if not (inventory.is_file() and bars.is_file()):
            self.skipTest("Requires the local 2025 FOMC inventory and IEF minute-open extract")
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            output = Path(directory) / "run"
            self.assertEqual(main(["fomc", "--inventory", str(inventory), "--bars", str(bars),
                                   "--config", str(research / "fomc-2025-config.json"), "--output", str(output)]), 0)
            summary = json.loads((output / "summary.json").read_text())
            self.assertEqual(summary["trade_eligible_meetings"], 5)
            self.assertAlmostEqual(summary["forecast_scores"]["market"]["brier"], 0.001555)
            with (output / "meetings.csv").open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([row["meeting"] for row in rows if row["skip_reason"] == "missing_odds"],
                             ["2025-01-29", "2025-03-19", "2025-07-30"])
            self.assertEqual(rows[-1]["entry_utc"], "2025-12-10T18:01:00+00:00")
            self.assertEqual(rows[-1]["exit_utc"], "2025-12-10T19:30:00+00:00")
            primary = {row["strategy"]: row for row in summary["strategies"] if row["cost_bps_per_side"] == 2}
            self.assertEqual(primary["odds_change"]["round_trips"], 1)
            self.assertEqual(primary["odds_change"]["net_pnl_micro"], -12_859_002)
            self.assertEqual(primary["flat"]["net_pnl_micro"], 0)
            self.assertEqual(primary["always_long"]["round_trips"], 5)
            self.assertEqual(primary["always_long"]["net_pnl_micro"], -19_807_118)
