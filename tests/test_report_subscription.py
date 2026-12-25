import unittest

from algo_trade.report_subscription import apply_messages, milliseconds


class ReportSubscriptionTest(unittest.TestCase):
    config = {"recipient": "reader@gmail.com", "subject": "Trading Algorithm Update",
              "commands_since": "2026-12-24T00:00:00-08:00"}
    start = milliseconds(config["commands_since"])

    def message(self, body, *, when=1000, sender="Reader <reader@gmail.com>", to="reports@gmail.com", **extra):
        return {"id": str(when) + body, "sender": sender, "to": [to], "received_ms": self.start + when,
                "labels": ["INBOX"], "subject": "Re: Trading Algorithm Update", "text": body,
                "report_thread": True, **extra}

    def test_stop_and_resume_preserve_message_order_across_runs(self):
        stop = self.message("UnSuBsCrIbE.\n\n> send START to resume")
        start = self.message("StArT", when=2000, report_thread=False, subject="Resume reports")
        state = apply_messages(self.config, None, "reports@gmail.com", [stop])
        self.assertFalse(state["subscribed"])
        resumed = apply_messages(self.config, state, "reports@gmail.com", [start, stop])
        self.assertTrue(resumed["subscribed"])
        self.assertEqual(resumed, apply_messages(self.config, resumed, "reports@gmail.com", [stop]))

    def test_ignores_other_senders_other_recipients_and_quoted_commands(self):
        messages = [self.message("stop", sender="unknown@example.com"),
                    self.message("stop", to="other@gmail.com"),
                    self.message("On Fri a sender wrote:\nstop"),
                    self.message("> stop"), self.message("stop", report_thread=False),
                    self.message("stop", when=-1)]
        state = apply_messages(self.config, None, "reports@gmail.com", messages)
        self.assertTrue(state["subscribed"])
        self.assertIsNone(state["last_command"])

    def test_same_mailbox_uses_sent_provenance_and_stop_wins_ties(self):
        stop = self.message("STOP", to="reader@gmail.com")
        self.assertTrue(apply_messages(self.config, None, "reader@gmail.com", [stop])["subscribed"])
        stop["labels"] = ["SENT", "INBOX"]
        start = self.message("", to="reader@gmail.com", labels=["SENT"], subject="START", report_thread=False)
        self.assertFalse(apply_messages(self.config, None, "reader@gmail.com", [stop, start])["subscribed"])
        start["received_ms"] += 1
        self.assertTrue(apply_messages(self.config, None, "reader@gmail.com", [start, stop])["subscribed"])
