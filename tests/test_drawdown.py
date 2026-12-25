import tempfile
import unittest
from pathlib import Path

from algo_trade.drawdown import equity_path, max_drawdown, percentiles, resample_strategy, simulate


class DrawdownTest(unittest.TestCase):
    def test_drawdown_includes_initial_equity_and_uses_running_peak(self):
        path = equity_path([-10, 25, -23, 12], 100)
        self.assertEqual(path, (100, 90, 115, 92, 104))
        self.assertAlmostEqual(max_drawdown(path), 0.2)
        self.assertEqual(percentiles([3, 1, 4, 2], [0.5, 0.75]), [2.5, 3.25])

    def test_seed_and_permutation_reconcile(self):
        pnl = [15, -10, 0, 7]
        paths = list(simulate(pnl, 100, 40, 81, "permutation"))
        self.assertEqual(paths, list(simulate(pnl, 100, 40, 81, "permutation")))
        self.assertEqual({path[-1] for path in paths}, {112})
        self.assertGreater(len({max_drawdown(path) for path in paths}), 1)
        for path in simulate(pnl, 100, 10, 81, "blocks_of_two"):
            self.assertEqual(len(path), len(pnl) + 1)

    def test_inactive_meetings_do_not_count_as_realized_trades(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            report = resample_strategy([None] * 15 + [5, -4], 100, 10, 51, 90,
                                       output, "odds_change", False)
            self.assertFalse(report["simulated"])
            self.assertEqual(report["closed_trades"], 2)
            self.assertEqual(list(output.iterdir()), [])
