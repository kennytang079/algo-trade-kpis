import json
import unittest
from decimal import Decimal
from pathlib import Path

from algo_trade.fomc import Protocol
from algo_trade.strategy_review import compare, forward_windows


class StrategyReviewTest(unittest.TestCase):
    def test_forward_candidate_scores_matched_windows_and_excludes_equality(self):
        config = Path(__file__).resolve().parents[1] / "research" / "fomc-2024-2026-config.json"
        protocol = Protocol(**json.loads(config.read_text()))
        states = [
            {
                "signal": {"prior": {"mid": "0.20"}, "current": {"mid": "0.215"}, "long": True},
                "entry_quote": {"mid": "100"}, "exit_quote": {"mid": "99"}
            },
            {
                "signal": {"prior": {"mid": "0.20"}, "current": {"mid": "0.22"}, "long": True},
                "entry_quote": {"mid": "100"}, "exit_quote": {"mid": "101"}
            },
            {"signal": {"prior": {"mid": "0.20"}, "current": {"mid": "0.22"}, "long": True},
             "entry_quote": {"mid": "100"}},
        ]
        windows = list(forward_windows(states, protocol, bps=2))
        self.assertEqual(len(windows), 2)
        results = compare(windows, threshold=15_000, starting_cash=Decimal("100000"))
        self.assertEqual(results["candidate"]["trades"], 1)
        self.assertEqual(results["candidate"]["total"], Decimal("95.98"))
        self.assertEqual(results["frozen"]["total"], Decimal("-8.00"))
        self.assertEqual(results["always_long"]["total"], Decimal("-8.00"))
        self.assertEqual(results["flat"]["total"], 0)
