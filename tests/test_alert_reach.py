"""send_alert: did the message REACH anyone? (2026-12-21, LAPTOP BOT's finding)

On 12-21 the laptop lost DNS. rh_daemon logged "email NOT delivered; Slack mirror still posted" and stamped its alert throttles as if
Devon had been told, because the one frame that knew whether Slack posted (alpaca_bot._slack) swallowed the exception, print()ed it
to a console pythonw.exe does not have, and returned nothing. A Slack post that went nowhere was recorded as "slack". Slack's own
history showed no post for any of the five alerts that were stamped.

Now _slack returns True only when slack_notify.post says it posted, and send_alert returns Reach(email, slack), each True only on
positive evidence. send_email keeps returning the email verdict alone, exactly as before (rh_daemon's contract of 2026-09-01).
"""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ALPACA_API_KEY", "test-key-not-real")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret-not-real")

import alpaca_bot as bot  # noqa: E402


@contextlib.contextmanager
def configured(password="pw", user="bot@example.test", to="alerts@example.test"):
    with mock.patch.object(bot, "GMAIL_APP_PW", password), mock.patch.object(bot, "GMAIL_USER", user), \
            mock.patch.object(bot, "ALERT_TO", to), contextlib.redirect_stdout(io.StringIO()):
        yield


class SlackVerdict(unittest.TestCase):
    def test_true_only_when_the_post_says_it_posted(self):
        with mock.patch("slack_notify.post", return_value=True):
            self.assertIs(bot._slack("x"), True)

    def test_every_other_answer_is_false(self):
        for answer in (False, None, 0, ""):
            with self.subTest(answer=answer), mock.patch("slack_notify.post", return_value=answer):
                self.assertIs(bot._slack("x"), False)

    def test_an_exception_is_false_and_does_not_escape(self):
        with mock.patch("slack_notify.post", side_effect=RuntimeError("no route")), contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(bot._slack("x"), False)

    def test_an_unimportable_slack_module_is_false(self):
        with mock.patch.dict(sys.modules, {"slack_notify": None}), contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(bot._slack("x"), False)

    def test_a_console_that_raises_on_print_does_not_change_the_verdict_or_escape(self):
        with mock.patch("slack_notify.post", side_effect=RuntimeError("no route")), \
                mock.patch("builtins.print", side_effect=UnicodeEncodeError("charmap", "x", 0, 1, "boom")):
            self.assertIs(bot._slack("x"), False)


class Reach(unittest.TestCase):
    def alert(self, slack, smtp_fails=False, **cfg):
        with configured(**cfg), mock.patch.object(bot, "_slack", return_value=slack), mock.patch("smtplib.SMTP") as smtp:
            if smtp_fails:
                smtp.side_effect = OSError("[Errno 11001] getaddrinfo failed")
            return bot.send_alert("subject", "body")

    def test_the_12_21_shape_nothing_reached_anyone(self):
        r = self.alert(slack=False, smtp_fails=True)
        self.assertEqual((r.email, r.slack), (False, False))

    def test_email_down_but_slack_posted(self):
        r = self.alert(slack=True, smtp_fails=True)
        self.assertEqual((r.email, r.slack), (False, True))

    def test_email_delivered_and_slack_down(self):
        r = self.alert(slack=False)
        self.assertEqual((r.email, r.slack), (True, False))

    def test_both_delivered(self):
        r = self.alert(slack=True)
        self.assertEqual((r.email, r.slack), (True, True))

    def test_a_missing_password_still_reports_what_slack_did(self):
        for slack in (True, False):
            with self.subTest(slack=slack):
                r = self.alert(slack=slack, password="")
                self.assertEqual((r.email, r.slack), (False, slack))

    def test_a_missing_sender_still_reports_what_slack_did(self):
        for slack in (True, False):
            with self.subTest(slack=slack):
                r = self.alert(slack=slack, user="")
                self.assertEqual((r.email, r.slack), (False, slack))

    def test_a_patched_slack_that_returns_nothing_counts_as_not_posted(self):
        """tests/test_arm_a_cold_review.py patches _slack with a lambda that returns None."""
        r = self.alert(slack=None)
        self.assertEqual((r.email, r.slack), (True, False))

    def test_it_unpacks_as_a_pair(self):
        email, slack = self.alert(slack=True)
        self.assertEqual((email, slack), (True, True))


class SendEmailIsUnchanged(unittest.TestCase):
    """The contract rh_daemon relies on: a plain bool, the EMAIL verdict, Slack deliberately not part of it."""

    def email(self, slack, smtp_fails=False, **cfg):
        with configured(**cfg), mock.patch.object(bot, "_slack", return_value=slack), mock.patch("smtplib.SMTP") as smtp:
            if smtp_fails:
                smtp.side_effect = OSError("down")
            return bot.send_email("subject", "body")

    def test_true_when_smtp_accepted_whatever_slack_did(self):
        for slack in (True, False):
            self.assertIs(self.email(slack), True)

    def test_false_when_smtp_failed_whatever_slack_did(self):
        for slack in (True, False):
            self.assertIs(self.email(slack, smtp_fails=True), False)

    def test_false_without_a_password_or_sender(self):
        self.assertIs(self.email(True, password=""), False)
        self.assertIs(self.email(True, user=""), False)

    def test_the_slack_mirror_still_fires_first_and_even_without_a_password(self):
        with configured(password=""), mock.patch.object(bot, "_slack", return_value=True) as sl:
            bot.send_email("S", "B")
        sl.assert_called_once_with("*S*\nB")


if __name__ == "__main__":
    unittest.main()
