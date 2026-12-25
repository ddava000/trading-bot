"""Year-end audit, 2026-12-24, the laptop daemon (cloud's cross-audit, edited at Devon's request).

  1. notify() assumed Slack had posted whenever email failed. On 2026-12-21, laptop offline, five alerts were recorded as reaching Slack
     and the channel shows none of them, so every "did he hear this?" throttle believed he had.
  2. The overdue-deposit ask stamped "asked" BEFORE sending, buying a week of silence for a message that reached nobody.
  3. By LAPTOP BOT's daemon log the daemon sat alive and idle for about 11 hours on 2026-12-21. Nothing watched the loop.

Run:  python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ALPACA_API_KEY", "test-key-not-real")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret-not-real")

import alpaca_bot as bot  # noqa: E402
import rh_daemon as D     # noqa: E402


class NotifySaysWhetherAnyoneWasTold(unittest.TestCase):
    def setUp(self):
        self.logs = []
        for p in (mock.patch.object(D, "log", self.logs.append), mock.patch.object(D, "_last_notify_reach", "both"),
                  mock.patch.object(bot, "GMAIL_APP_PW", "pw"), mock.patch.object(bot, "GMAIL_USER", "bot@example.test"),
                  mock.patch.object(bot, "ALERT_TO", "owner@example.test")):
            p.start()
            self.addCleanup(p.stop)

    def real_send(self, slack_posted, smtp_ok):
        """notify() through the REAL send_alert, with only the two wires faked."""
        with mock.patch.object(bot, "_slack", return_value=slack_posted), mock.patch("smtplib.SMTP") as smtp:
            if not smtp_ok:
                smtp.side_effect = OSError("getaddrinfo failed")
            return D.notify("S", "B"), D.reached_nobody()

    def test_both_wires_dead_is_nobody(self):
        """12-21 exactly: no DNS, so neither SMTP nor the Slack webhook."""
        self.assertEqual(self.real_send(slack_posted=False, smtp_ok=False), (False, True))
        self.assertIn("nobody was told", self.logs[-1])

    def test_slack_alone_still_counts_as_told(self):
        self.assertEqual(self.real_send(slack_posted=True, smtp_ok=False), (False, False))

    def test_email_alone_counts_as_told_and_is_the_verdict(self):
        self.assertEqual(self.real_send(slack_posted=False, smtp_ok=True), (True, False))

    def test_no_password_follows_what_slack_actually_did(self):
        with mock.patch.object(bot, "GMAIL_APP_PW", ""):
            self.assertEqual(self.real_send(slack_posted=False, smtp_ok=True), (False, True))
            self.assertEqual(self.real_send(slack_posted=True, smtp_ok=True), (False, False))

    def test_a_raise_is_nobody_and_never_escapes(self):
        with mock.patch.object(bot, "send_alert", side_effect=RuntimeError("boom")):
            self.assertFalse(D.notify("S", "B"))
        self.assertTrue(D.reached_nobody())


class DepositAskIsStampedOnlyWhenItGotThrough(unittest.TestCase):
    DOC = {"events": [{"date": "2026-12-01", "amount": 10.0}]}

    def ask(self, led, nobody):
        sent = []
        with mock.patch.object(D, "_load", lambda p, default=None: self.DOC), mock.patch.object(D, "save_ledger", lambda x: None), \
                mock.patch.object(D, "notify", lambda s, b, untrusted=False: sent.append(s) or False), \
                mock.patch.object(D, "reached_nobody", lambda: nobody), mock.patch.object(D, "log", lambda m: None), \
                mock.patch.object(D, "now_et", lambda: datetime(2026, 12, 24, 10, 0)):
            D.check_deposit_overdue(led)
        return sent

    def setUp(self):
        p = mock.patch.object(D, "_deposit_alert_on", None)
        p.start()
        self.addCleanup(p.stop)

    def test_a_send_that_reached_nobody_is_asked_again_on_the_next_pass(self):
        led = {}
        self.assertEqual(len(self.ask(led, nobody=True)), 1)
        self.assertIsNone(D._deposit_alert_on)
        self.assertFalse((led.get("alerts") or {}).get("deposit_alert_on"))
        self.assertEqual(len(self.ask(led, nobody=True)), 1)

    def test_control_a_delivered_ask_is_stamped_and_not_repeated(self):
        led = {}
        self.assertEqual(len(self.ask(led, nobody=False)), 1)
        self.assertEqual(D._deposit_alert_on, date(2026, 12, 24).isoformat())
        self.assertEqual(led["alerts"]["deposit_alert_on"], "2026-12-24")
        self.assertEqual(self.ask(led, nobody=False), [])


class StallWatch(unittest.TestCase):
    class Stop(Exception):
        pass

    def run_watch(self, loop_alive_for, ticks_to_run):
        """`loop_alive_for` ticks with a moving beat, then a frozen one. Returns (ticks slept, fired)."""
        slept, fired = [0], []

        def sleep(_):
            slept[0] += 1
            if slept[0] > ticks_to_run:
                raise self.Stop
            if slept[0] <= loop_alive_for:
                D._beats += 1

        with mock.patch.object(D, "_beats", 0):
            try:
                D.watch_for_stall(sleep=sleep, stalled=lambda: fired.append(slept[0]))
            except self.Stop:
                pass
        return slept[0], fired

    def test_a_loop_that_keeps_coming_round_is_never_ended(self):
        self.assertEqual(self.run_watch(loop_alive_for=500, ticks_to_run=500)[1], [])

    def test_a_loop_that_stops_is_ended_after_the_limit_and_not_before(self):
        limit = 100 + D.STALL_TICKS_MAX
        self.assertEqual(self.run_watch(loop_alive_for=100, ticks_to_run=limit - 1)[1], [])
        self.assertEqual(self.run_watch(loop_alive_for=100, ticks_to_run=limit + 5)[1], [limit])

    def test_the_limit_is_well_past_the_longest_honest_pass(self):
        self.assertGreaterEqual(D.STALL_TICKS_MAX * D.STALL_TICK_SEC, 5 * D.AGENT_TIMEOUT)

    def test_the_exit_happens_even_if_the_log_is_what_is_stuck(self):
        release, codes = threading.Event(), []
        self.addCleanup(release.set)
        with mock.patch.object(D, "log", lambda m: release.wait(30)), mock.patch.object(D, "STALL_LOG_SEC", 0.05), \
                mock.patch.object(D.os, "_exit", codes.append):
            D._exit_stalled()
        self.assertEqual(codes, [42])


class TheRealStartupPathStartsTheWatch(unittest.TestCase):
    """The daemon's code-sync gate only IMPORTS new code, so a NameError inside main() would reach the laptop. Run main() itself."""

    def test_main_once_on_a_closed_market(self):
        started = []

        class Thread:
            def __init__(self, target=None, args=(), name=None, daemon=None):
                self.target, self.daemon = target, daemon

            def start(self):
                started.append(self)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(D._ARM_A_FIRED, {}):
            stubs = {"acquire_singleton": lambda: True, "keep_awake": lambda: True, "_detach_from_console": lambda: False,
                     "ACCOUNT": "00000000", "log": lambda m: None, "_load": lambda p, default=None: default,
                     "last_unclean_shutdown": lambda: None, "machine_guards": lambda: "ok", "alert_keep_awake": lambda *a: None,
                     "report_downtime": lambda led: None, "retry_pending_downtime": lambda led: None,
                     "HALT_F": os.path.join(tmp, "no_halt"), "_run_head": None, "_MACHINE": None, "_beats": 0,
                     "_broker_alert_at": 0.0, "_selftest_alert_at": 0.0, "_deposit_alert_on": None}
            patches = [mock.patch.object(D, k, v) for k, v in stubs.items()]
            patches += [mock.patch.object(D.threading, "Thread", Thread),
                        mock.patch.object(D.subprocess, "run", lambda *a, **k: mock.Mock(stdout="abc1234\n")),
                        mock.patch.object(bot, "check_market", lambda: (False, datetime(2026, 12, 25, 12, 0))),
                        mock.patch.object(sys, "argv", ["rh_daemon.py", "--once"])]
            for p in patches:
                p.start()
            try:
                rc, beats = D.main(), D._beats
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertEqual((rc, beats), (0, 1))
        self.assertEqual([(t.target, t.daemon) for t in started], [(D.watch_for_stall, True)])


if __name__ == "__main__":
    unittest.main()
