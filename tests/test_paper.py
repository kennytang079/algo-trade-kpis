import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from algo_trade.fomc import EASTERN, Protocol
from algo_trade.paper import ForwardRun, fresh_quote, qualified
from algo_trade.paper_api import ApiError, PAPER, PaperBroker
from algo_trade.paper_kpis import render


class FakePaperBroker:
    def __init__(self, now):
        self.now = now
        self.orders = {}
        self.writes = []
        self.shares = 0

    def latest_quote(self):
        return {"t": self.now().isoformat(), "bp": "96.00", "ap": "96.02"}

    def order(self, client_id):
        return self.orders.get(client_id)

    def is_open(self):
        return True

    def position(self):
        return self.shares

    def open_orders(self):
        return []

    def place(self, client_id, side, shares):
        self.writes.append((client_id, side, shares))
        self.shares += shares if side == "buy" else -shares
        row = {"id": f"broker-id-{side}", "client_order_id": client_id, "side": side, "symbol": "IEF",
               "qty": str(shares), "filled_qty": str(shares), "status": "filled",
               "filled_avg_price": "96.03" if side == "buy" else "96.13"}
        self.orders[client_id] = row
        if side == "buy":
            raise ApiError(None, "POST", "/v2/orders")  # The broker accepted it before the network failed.
        return row


class ForwardPaperTest(unittest.TestCase):
    def setUp(self):
        self.release = datetime(2027, 1, 27, 14, tzinfo=EASTERN)
        self.protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
        self.now = self.release - timedelta(hours=1)
        self.broker = FakePaperBroker(lambda: self.now)
        self.close = self.release + timedelta(hours=2)

    def test_frozen_threshold_and_quote_age(self):
        self.assertFalse(qualified({"mid": "0.51"}, {"mid": "0.50"}, self.protocol))
        self.assertTrue(qualified({"mid": "0.515"}, {"mid": "0.50"}, self.protocol))
        quote = {"t": self.now.isoformat(), "bp": 96, "ap": 97}
        self.assertIsNone(fresh_quote(quote, self.now + timedelta(seconds=1), self.now + timedelta(seconds=2)))
        self.assertIsNone(fresh_quote(quote, self.now, self.now + timedelta(seconds=11)))
        self.assertEqual(fresh_quote(quote, self.now, self.now + timedelta(seconds=2))["mid"], "96.5")

    def test_forward_round_trip_reconciles_timeout_and_reuses_client_id(self):
        state = {"meeting": "2027-01-27", "status": "waiting", "submit": True}
        with patch("algo_trade.paper.market_for", return_value="KXFEDDECISION-27JAN-C25"), \
             patch("algo_trade.paper.cutoff_candle", side_effect=[{"mid": "0.500"}, {"mid": "0.515"}]):
            runner = ForwardRun(self.broker, self.release, date(2027, 1, 26), self.protocol,
                                state, lambda: None, clock_fn=lambda: self.now)
            self.assertFalse(runner.tick(self.close))
        self.now = runner.entry
        self.assertFalse(runner.tick(self.close))
        self.assertFalse(runner.tick(self.close))
        self.assertEqual(len(self.broker.writes), 1)
        self.now = runner.exit
        self.assertFalse(runner.tick(self.close))
        self.assertTrue(runner.tick(self.close))
        self.assertEqual(self.broker.shares, 0)
        self.assertEqual([(side, shares) for _, side, shares in self.broker.writes], [("buy", 100), ("sell", 100)])
        markdown = render([state], self.protocol)
        self.assertIn("| Odds strategy · Alpaca paper fills | 1 | 1 | 0 | 0 | 100.0% | $10.00 |", markdown)
        self.assertIn("| Always-long · shadow | 1 | 0 | 1 | 0 | 0.0% | −$3.84 |", markdown)
        self.assertEqual(state["ml_features"]["values"]["odds_change_pp"], "1.500")
        self.assertFalse(state["shadow_1_5"]["long"])
        self.assertIn("| 2027-01-27 | complete | Long | Cash | −$3.84 | $0.00 |", markdown)
        self.assertIn("Candidate matched windows: 1.", markdown)
        self.assertNotIn("KXFEDDECISION-27JAN-C25", markdown)
        self.assertNotIn("broker-id", markdown)
        self.assertNotIn("fomc-ief-20270127-buy", markdown)

    def test_candidate_long_is_shadow_only_and_uses_pre_cutoff_features(self):
        state = {"meeting": "2027-01-27", "status": "waiting", "submit": False}
        runner = ForwardRun(self.broker, self.release, date(2027, 1, 26), self.protocol,
                            state, lambda: None, clock_fn=lambda: self.now)
        self.now = runner.cutoff - timedelta(minutes=9)
        runner.tick(self.close)
        self.now = runner.cutoff - timedelta(seconds=25)
        runner.tick(self.close)
        self.assertEqual(set(state["ml_ief_quotes"]), {"early", "near_cutoff"})
        for snapshot in state["ml_ief_quotes"].values():
            self.assertLess(datetime.fromisoformat(snapshot["received_at"]), runner.cutoff)
        self.now = runner.cutoff
        with patch("algo_trade.paper.market_for", return_value="KXFEDDECISION-27JAN-C25"), \
             patch("algo_trade.paper.cutoff_candle",
                   side_effect=[{"mid": "0.50", "bid": "0.49", "ask": "0.51", "end_epoch": 1},
                                {"mid": "0.52", "bid": "0.51", "ask": "0.53", "end_epoch": 2}]):
            runner.tick(self.close)
        self.assertTrue(state["shadow_1_5"]["long"])
        self.assertLess(datetime.fromisoformat(state["shadow_1_5"]["decided_at"]), runner.entry)
        self.assertEqual(state["signal"]["current"]["bid"], "0.51")
        self.now = runner.entry
        runner.tick(self.close)
        self.now = runner.exit
        self.assertTrue(runner.tick(self.close))
        self.assertEqual(self.broker.writes, [])
        self.assertNotIn("entry_quote", state["ml_features"])

    def test_missed_entry_and_other_ief_holdings_block_new_orders(self):
        state = {"meeting": "2027-01-27", "status": "waiting", "submit": True, "signal": {"long": True}}
        runner = ForwardRun(self.broker, self.release, date(2027, 1, 26), self.protocol,
                            state, lambda: None, clock_fn=lambda: self.now)
        self.now = runner.entry
        self.broker.shares = 1
        with self.assertRaisesRegex(ValueError, "unrelated IEF"):
            runner.tick(self.close)
        self.broker.shares = 0
        self.now = runner.entry + timedelta(minutes=1)
        self.assertFalse(runner.tick(self.close))
        self.assertEqual(self.broker.writes, [])

    def test_read_only_default_and_paper_endpoint(self):
        dry = PaperBroker(credentials=("example", "example"))
        with self.assertRaisesRegex(ValueError, "submit-paper-orders"):
            dry.place("id", "buy", 100)
        broker = PaperBroker(allow_orders=True, credentials=("example", "example"))
        with patch("algo_trade.paper_api.request") as request:
            broker.place("id", "buy", 100)
            self.assertEqual(request.call_args.args[:2], (PAPER, "/v2/orders"))
            self.assertEqual(request.call_args.kwargs["payload"]["extended_hours"], False)
        with self.assertRaisesRegex(ValueError, "1–100 IEF shares"):
            broker.place("too-large", "buy", 101)
