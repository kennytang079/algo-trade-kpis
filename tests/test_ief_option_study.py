import runpy
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def load_study():
    path = Path(__file__).resolve().parents[1] / "research" / "ief-options-quantconnect.py"
    lean = SimpleNamespace(QCAlgorithm=object, QuoteBar=object, Resolution=object)
    with patch.dict("sys.modules", {"AlgorithmImports": lean}):
        return runpy.run_path(str(path))


class IefOptionStudyTest(unittest.TestCase):
    def test_strike_and_expiry_selection_uses_the_preentry_chain(self):
        study = load_study()
        chain = [SimpleNamespace(value=f"IEF   {expiry}C{strike * 1000:08d}")
                 for expiry in ("250117", "250124", "250207") for strike in (94, 95, 96)]
        selected = study["select_contracts"](chain, date(2025, 1, 8), Decimal("95.10"))
        self.assertEqual(selected["7-21D ATM"].expiry, date(2025, 1, 17))
        self.assertEqual(selected["7-21D ITM"].strike, 94)
        self.assertEqual(selected["7-21D OTM"].strike, 96)
        self.assertEqual(selected["22-42D ATM"].expiry, date(2025, 2, 7))

    def test_after_cost_result_and_unresolved_exit(self):
        study = load_study()
        quote = study["Quote"]
        buy = quote(Decimal("1.90"), Decimal("2.00"), 5, 5)
        sell = quote(Decimal("2.25"), Decimal("2.35"), 2, 5)
        trade = study["simulate_trade"](buy, sell)
        self.assertEqual(trade.debit, Decimal("401.30"))
        self.assertEqual(trade.pnl, Decimal("47.40"))
        self.assertEqual(trade.stress_pnl, Decimal("43.40"))
        self.assertEqual(study["simulate_trade"](buy, sell._replace(bid_size=1)).status, "unresolved_exit")
        self.assertEqual(study["simulate_trade"](buy, sell._replace(bid_size=1)).pnl, None)
        self.assertIsNone(study["quote_at_close"](SimpleNamespace(is_fill_forward=True)))

    def test_ranking_only_compares_identical_windows(self):
        study = load_study()
        candidates = study["CANDIDATES"]
        trade = study["Trade"]
        first, second = "2024-09-18", "2025-12-10"
        scored = {day: {name: trade("closed", Decimal(100), Decimal(1), Decimal(0))
                        for name in candidates} for day in (first, second)}
        scored[second][candidates[0]] = trade("unresolved_exit", Decimal(100), None, None)
        common, ranking = study["paired_summary"](scored, [first, second])
        self.assertEqual(common, [first])
        self.assertEqual(len(ranking), len(candidates))
        self.assertTrue(all(row[1] == Decimal(1) for row in ranking))
