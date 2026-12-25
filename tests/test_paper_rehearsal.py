import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from algo_trade.fomc import EASTERN, Protocol
from algo_trade.paper_kpis import REHEARSAL_ARCHIVE, REHEARSAL_FILE, rehearsal_section
from algo_trade.paper_rehearsal import SERVICE_STATUS, main, run_due, schedule_rehearsal


class PaperRehearsalTest(unittest.TestCase):
    def test_default_date_uses_pacific_calendar(self):
        plan = {"status": "armed", "start_at": "2026-12-28T12:50:00-05:00", "exit_at": "2026-12-28T14:30:00-05:00"}
        with patch("algo_trade.paper_rehearsal.clock", return_value=datetime(2026, 12, 29, 1, tzinfo=EASTERN)), \
             patch("algo_trade.paper_rehearsal.schedule_rehearsal", return_value=plan) as schedule, \
             redirect_stdout(StringIO()):
            main([])
        self.assertEqual(schedule.call_args.args[0], date(2026, 12, 28))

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
        self.assertIn("$96.38", "\n".join(rehearsal_section([final])))

    def test_move_missed_rehearsal_to_today_without_changing_fomc_schedule(self):
        now = datetime(2026, 12, 29, 12, tzinfo=EASTERN)
        protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
        previous = {"date": "2026-12-28", "status": "armed", "start_at": "2026-12-28T12:50:00-05:00",
                    "entry_at": "2026-12-28T13:01:00-05:00", "exit_at": "2026-12-28T14:30:00-05:00",
                    "shares": 100, "cost_bps": 2}
        broker = Mock()
        broker.session_and_previous.return_value = ({"open": "09:30", "close": "16:00"}, None)
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            active = state_dir / REHEARSAL_FILE
            output = state_dir / "PAPER_KPIS.md"
            active.write_text(json.dumps(previous))
            service = state_dir / SERVICE_STATUS
            service.write_text(json.dumps({"meeting": "2027-01-27", "status": "armed"}))
            with patch("algo_trade.paper_rehearsal.PaperBroker", return_value=broker) as factory:
                plan = schedule_rehearsal(now.date(), state_dir, state_dir / "keys.json", protocol, output,
                                          clock_fn=lambda: now)
                self.assertEqual(plan, schedule_rehearsal(now.date(), state_dir, state_dir / "keys.json",
                                                          protocol, output, clock_fn=lambda: now))
            factory.assert_called_once_with(credentials=None)
            self.assertEqual(json.loads(active.read_text()), plan)
            self.assertEqual(plan["status"], "armed")
            archived = json.loads((state_dir / REHEARSAL_ARCHIVE / "2026-12-28.json").read_text())
            self.assertEqual(archived["status"], "missing_entry_quote")
            self.assertEqual(json.loads(service.read_text()),
                             {"meeting": "2027-01-27", "status": "armed", "publish_pending": True})
            self.assertIn("| 2026-12-29 | armed |", output.read_text())
            self.assertIn("| 2026-12-28 | missing entry quote |", output.read_text())

    def test_unavailable_session_keeps_current_plan(self):
        now = datetime(2026, 12, 24, 11, tzinfo=EASTERN)
        protocol = Protocol(**json.loads(Path("research/fomc-2024-2026-config.json").read_text()))
        broker = Mock()
        broker.session_and_previous.return_value = ({"open": "09:30", "close": "13:00"}, None)
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            active = state_dir / REHEARSAL_FILE
            active.write_text('{"date": "2026-12-28", "status": "armed"}')
            with patch("algo_trade.paper_rehearsal.PaperBroker", return_value=broker):
                with self.assertRaisesRegex(ValueError, "fit inside the confirmed Alpaca session"):
                    schedule_rehearsal(now.date(), state_dir, state_dir / "keys.json", protocol,
                                       state_dir / "PAPER_KPIS.md", clock_fn=lambda: now)
            self.assertEqual(json.loads(active.read_text())["date"], "2026-12-28")
