import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from algo_trade.fomc import run
from algo_trade.fomc_ml import fit, predict, train


class FomcMLTest(unittest.TestCase):
    def test_fit_handles_constant_features(self):
        model = fit([[0.1, 0.0]] * 3, [-5.0, 0.0, 2.0])
        self.assertEqual(predict(model, [0.2, 5.0]), -1.0)

    def test_walk_forward_from_backtest(self):
        research = Path(__file__).resolve().parents[1] / "research"
        inventory = research / "fomc-2024-2026-coverage.csv"
        bars = research / "ief-fomc-2024-2026-minute-opens.csv"
        if not (inventory.is_file() and bars.is_file()):
            self.skipTest("Requires the local 2024–2026 FOMC inventory and IEF minute-open extract")
        with tempfile.TemporaryDirectory() as work, redirect_stdout(StringIO()):
            output = Path(work) / "replay"
            run(inventory, bars, research / "fomc-2024-2026-config.json", output, {})
            model, report = train(output)
        self.assertEqual(model["fit_meetings"], 15)
        self.assertEqual(model["features"], ("market_probability", "odds_change_pp"))
        self.assertEqual(report["out_of_sample_meetings"], 7)
        for size, row in enumerate(report["walk_forward"], start=8):
            self.assertEqual(row["fit_meetings"], size)
            self.assertLess(row["trained_through"], row["meeting"])
        self.assertEqual(report["trading_by_bps_per_side"][2]["always_long"]["trades"], 7)
