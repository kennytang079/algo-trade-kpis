import unittest

from algo_trade.fixture import fixture
from algo_trade.replay import Decision, Instrument, Observation, Replay


class ReplayTests(unittest.TestCase):
    def test_fixture_reconciles_and_excludes_late_revision(self):
        def run():
            ledger = []
            instruments, observations, decisions = fixture()
            result = Replay(instruments, 1_000_000_000, 10, 250_000, ledger.append).run(
                observations, decisions, 100)
            return ledger, result

        ledger, result = run()
        self.assertEqual((ledger, result), run())
        self.assertEqual(result["cash_micro"], 1_007_000_000)
        self.assertEqual(result["equity_micro"], result["cash_micro"])
        self.assertEqual(result["positions"], {})
        fills = [row for row in ledger if row["status"] == "filled"]
        self.assertEqual([row["at_ms"] for row in fills], [30, 70])
        self.assertEqual(fills[0]["cash_micro"], 797_500_000)
        self.assertEqual(fills[0]["equity_micro"], 998_500_000)
        self.assertEqual(ledger[0]["signals"][0].value, 2)
        self.assertIn("missing_quote", [row["status"] for row in ledger])
        self.assertIn("stale_quote", [row["status"] for row in ledger])
        self.assertIn("signal_below_minimum", [row["status"] for row in ledger])

    def test_option_multiplier_and_displayed_size(self):
        ledger = []
        inst = {"CALL": Instrument("option", 100, "XYZ", 100, 50_000_000, "call")}
        rows = [Observation(at, at, 0, "quote", "CALL", bid, ask, size, size)
                for at, bid, ask, size in [(0, 10, 12, 2), (11, 10, 12, 1),
                                           (12, 10, 12, 2), (21, 15, 17, 2)]]
        decisions = [Decision("buy", 10, "CALL", 2, 20, 20),
                     Decision("sell", 20, "CALL", 0, 20, 25)]
        result = Replay(inst, 10_000, 0, 5, ledger.append).run(rows, decisions, 200)
        fills = [row for row in ledger if row["status"] == "filled"]
        self.assertEqual([row["at_ms"] for row in fills], [12, 21])
        self.assertEqual(result["cash_micro"], 10_580)

    def test_fills_share_capital_in_stable_instrument_order(self):
        ledger = []
        inst = {key: Instrument("stock") for key in ("A", "B")}
        rows = [Observation(at, at, 0, "quote", key, 5, 6, 10, 10)
                for at in (0, 2) for key in inst]
        decisions = [Decision(key, 1, key, 1, 5, 4) for key in reversed(inst)]
        result = Replay(inst, 10, 0, 0, ledger.append).run(rows, decisions, 5)
        self.assertEqual(result["positions"], {"A": 1})
        self.assertEqual(ledger[-1]["status"], "insufficient_cash")

    def test_option_must_be_closed_before_expiry(self):
        inst = {"CALL": Instrument("option", 100, "XYZ", 5, 50_000_000, "call")}
        quotes = [Observation(at, at, 0, "quote", "CALL", 10, 12, 2, 2) for at in (0, 2, 5)]
        decisions = [Decision("open", 1, "CALL", 1, 5, 4), Decision("close", 3, "CALL", 0, 5, 6)]
        with self.assertRaisesRegex(ValueError, "closing options before expiry"):
            Replay(inst, 10_000, 0, 0, lambda _: None).run(quotes, decisions, 7)

    def test_bar_open_model_is_explicit_and_costs_each_side(self):
        ledger = []
        inst = {"IEF": Instrument("etf")}
        rows = [Observation(at, at, 0, "bar_open", "IEF", value=price)
                for at, price in [(0, 100_000_000), (1, 100_000_000), (2, 101_000_000)]]
        decisions = [Decision("buy", 0, "IEF", 2, 1, 2), Decision("sell", 1, "IEF", 0, 1, 3)]
        with self.assertRaisesRegex(ValueError, "explicit cost model"):
            Replay(inst, 1_000_000_000, 1, 0, ledger.append).run(rows, decisions, 3)
        result = Replay(inst, 1_000_000_000, 1, 0, ledger.append, bar_open_cost_bps=2).run(rows, decisions, 3)
        fills = [row for row in ledger if row["status"] == "filled"]
        self.assertEqual([row["at_ms"] for row in fills], [1, 2])
        self.assertEqual([row["modeled_cost_micro"] for row in fills], [40_000, 40_400])
        self.assertEqual(result["cash_micro"], 1_001_919_600)


if __name__ == "__main__":
    unittest.main()
