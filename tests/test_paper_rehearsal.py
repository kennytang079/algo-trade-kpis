import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from algo_trade.fomc import EASTERN
from algo_trade.paper_kpis import REHEARSAL_FILE, rehearsal_section
from algo_trade.paper_rehearsal import run_due


class PaperRehearsalTest(unittest.TestCase):
    def test_rehearsal_records_fresh_midpoints_and_never_writes_orders(self):
        start = datetime(2026, 12, 28, 12, 50, tzinfo=EASTERN)
        entry = start + timedelta(minutes=11)
        exit_at = start + timedelta(minutes=100)
        now = start
        plan = {"date": start.date().isoformat(), "status": "armed",
                "start_at": start.isoformat(), "entry_at": entry.isoformat(), "exit_at": exit_at.isoformat(),
                "shares": 100, "cost_bps": 2}
        broker = Mock()

        def sleep(seconds):
            nonlocal now
            now += timedelta(seconds=seconds)

        def quote():
            mid = 90 if now < exit_at else 91
            return {"t": now.isoformat(), "bp": mid - 0.02, "ap": mid + 0.02}

        broker.latest_quote.side_effect = quote
        note = Mock()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / REHEARSAL_FILE
            path.write_text(json.dumps(plan))
            with patch("algo_trade.paper_rehearsal.PaperBroker", return_value=broker) as factory:
                run_due(path.parent, path.parent / "credentials.json", note, clock_fn=lambda: now, sleep=sleep)
                run_due(path.parent, path.parent / "credentials.json", note, clock_fn=lambda: now, sleep=sleep)
            final = json.loads(path.read_text())
        factory.assert_called_once_with(credentials=None)
        note.assert_called_once_with(publish_pending=True)
        self.assertEqual(final["status"], "complete")
        self.assertEqual(final["always_long_net_usd"], "96.380000")
        self.assertEqual(broker.latest_quote.call_count, 2)
        broker.place.assert_not_called()
        self.assertIn("$96.38", "\n".join(rehearsal_section(final)))
