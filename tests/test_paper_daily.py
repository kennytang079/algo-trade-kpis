import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from algo_trade.fomc import EASTERN, Protocol
from algo_trade.paper_daily import equity_changes, initialize, merge_daily
from algo_trade.paper_kpis import render
from algo_trade.paper_service import due_to_refresh, watch_window


class PaperDailyTest(unittest.TestCase):
    def setUp(self):
        self.protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
        self.start = datetime(2027, 1, 27, 12, tzinfo=EASTERN)
        self.account = {"id": "paper-account", "cash": "100000.00", "equity": "100000.00"}
        self.broker = SimpleNamespace(account_details=lambda: self.account, positions=lambda: [])

    def test_default_requires_verified_cash_and_equity(self):
        opened = initialize(self.broker, self.protocol, self.start)
        self.assertEqual(Decimal(opened["starting_equity"]), Decimal(100_000))
        self.account["equity"] = "99999.99"
        with self.assertRaisesRegex(ValueError, "default of \\$100,000"):
            initialize(self.broker, self.protocol, self.start)

    def test_daily_gains_losses_and_calendar_gaps(self):
        portfolio = initialize(self.broker, self.protocol, self.start)
        sessions = [{"date": f"2027-01-{day}", "close": "16:00"} for day in (27, 28, 29)]
        epochs = [int(datetime(2027, 1, day, 0, tzinfo=timezone.utc).timestamp()) for day in (27, 28, 29)]
        now = datetime(2027, 1, 29, 16, 25, tzinfo=EASTERN)
        portfolio = merge_daily(portfolio, sessions, {"timeframe": "1D", "timestamp": epochs,
                                "equity": [100012.5, None, 99997.25]}, now)
        rows = list(equity_changes(portfolio))
        self.assertEqual(rows[0][2], Decimal("12.50"))
        self.assertIsNone(rows[-1][2])
        self.assertEqual(rows[-1][-1], Decimal("-2.75"))
        portfolio = merge_daily(portfolio, sessions, {"timeframe": "1D", "timestamp": epochs,
                                "equity": [100012.5, 99992.5, 99997.25]}, now)
        rows = list(equity_changes(portfolio))
        self.assertEqual([row[2] for row in rows], [Decimal("12.5"), Decimal("-20"), Decimal("4.75")])
        report = render([], self.protocol, portfolio)
        self.assertIn("| 2027-01-28 | $99,992.50 | −$20.00 |", report)
        self.assertNotIn("paper-account", report)

    def test_waits_for_finalized_close_and_only_watches_meeting_day(self):
        portfolio = initialize(self.broker, self.protocol, self.start)
        epoch = int(self.start.timestamp())
        sessions = [{"date": "2027-01-27", "close": "16:00"}]
        data = {"timeframe": "1D", "timestamp": [epoch], "equity": [100000]}
        self.assertEqual(merge_daily(portfolio, sessions, data, self.start.replace(hour=16))["sessions"], {})
        release = self.start.replace(hour=14)
        self.assertTrue(watch_window(release, self.protocol, self.start.replace(hour=12, minute=50)))
        self.assertFalse(watch_window(release, self.protocol, self.start + timedelta(days=1)))
        after_close = self.start.replace(hour=16, minute=25)
        self.assertTrue(due_to_refresh(None, after_close))
        self.assertFalse(due_to_refresh(after_close - timedelta(minutes=10), after_close))
