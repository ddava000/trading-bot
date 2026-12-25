"""ARM A WATCH after a FAILED `git fetch` (replay of 2026-12-21 13:11:59 ET, LAPTOP BOT's finding).

What happened: the laptop lost DNS. Its watcher ran `git fetch`, which EXITED 128 and raised nothing, and run_once only looked
for an exception, so the failure vanished. The local origin/main was whatever the last good fetch had left, its status.json commit
read 76 minutes old (past the 75 urgent level), the Actions runs list was unreadable too, and the laptop built "ARM A WATCH ALERT:
Arm A is not running" about an Arm A that was healthy (origin/main:status.json read 2026-12-21T15:45 ET, run 50895052163 had run).
The log line it printed: "status commit age 76m, last run created unknown ago, longest wait for a machine unknown".

The rule these tests pin (EVIDENCE RULES 2 and 3): an unreadable source is "cannot tell", never "down" and never "fine", and a
change that quiets an alert carries the controls that prove a true event still gets through.

Recorded inputs: only the 76 minute age and the two unknowns are in the laptop's log. The commit time, status.json ts and the
fetch's stderr text below are DERIVED from them (the exit code 128 and "Could not resolve host" are what real git does with an
unreachable host, reproduced on this machine 2026-12-22).
"""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ALPACA_API_KEY", "test-key-not-real")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret-not-real")

import arm_a_watch as A  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 21, 18, 11, 59, tzinfo=UTC)          # 13:11:59 ET, inside the 09:45-15:55 session
COMMIT = NOW - timedelta(minutes=76)                          # "status commit age 76m"
STATUS = {"ts": "2026-12-21T11:45 ET"}
FAILED = SimpleNamespace(returncode=128, stdout="", stderr="fatal: unable to access 'https://github.com/x/y.git/': "
                                                        "Could not resolve host: github.com")
GOOD = SimpleNamespace(returncode=0, stdout="", stderr="")


def check(git_result, runs=None, fired=None, commit=COMMIT):
    sent = []
    get_commit, get_status = mock.Mock(return_value=commit), mock.Mock(return_value=STATUS)
    git = mock.Mock(side_effect=git_result) if isinstance(git_result, BaseException) else mock.Mock(return_value=git_result)
    fired = {} if fired is None else fired
    with mock.patch.object(A, "_git", git), contextlib.redirect_stdout(io.StringIO()):
        rc, line, _ = A.run_once(now=NOW, fetch=True, ref="origin/main", fired=fired, sender="LAPTOP BOT",
                                 deliver=lambda s, b, u: sent.append((s, b, u)) or True,
                                 get_commit_time=get_commit, get_status=get_status,
                                 get_runs=lambda: runs, get_job_state=lambda rid: None, get_marker=None)
    return {"rc": rc, "line": line, "sent": sent, "fired": fired, "get_commit": get_commit, "get_status": get_status, "git": git}


def queued_run(minutes):
    return {"id": 50895052163, "status": "queued", "conclusion": None, "created_at": NOW - timedelta(minutes=minutes)}


class TheEpisode(unittest.TestCase):
    def test_a_failed_fetch_with_an_unreadable_runs_list_accuses_nobody(self):
        r = check(FAILED)
        self.assertEqual(r["sent"], [], "the 12-21 false alert: a blind check must not say Arm A is not running")
        self.assertEqual(r["rc"], 1, "nothing could be measured, which the caller logs")
        self.assertIn("git fetch exited 128", r["line"])
        self.assertIn("Could not resolve host", r["line"])
        self.assertIn("blind", r["line"])

    def test_the_stale_local_ref_is_not_even_consulted(self):
        r = check(FAILED)
        r["get_commit"].assert_not_called()
        r["get_status"].assert_not_called()

    def test_a_fetch_that_raises_is_the_same_as_one_that_exits_nonzero(self):
        r = check(subprocess.TimeoutExpired("git", 60))
        self.assertEqual(r["sent"], [])
        self.assertIn("git fetch raised", r["line"])
        r["get_commit"].assert_not_called()

    def test_the_failure_is_named_in_the_summary_line_not_only_printed(self):
        """pythonw.exe has no console, so a print is not an observation; the line is what the daemon logs."""
        self.assertIn("git fetch exited 128", check(FAILED)["line"])
        self.assertIn("git fetch exited 128", check(FAILED, runs=[queued_run(2)])["line"])


class ControlsATrueEventStillGetsThrough(unittest.TestCase):
    def test_the_same_inputs_with_a_GOOD_fetch_still_raise_the_urgent_stale_alert(self):
        r = check(GOOD)
        self.assertEqual(len(r["sent"]), 1)
        subject, body, urgent = r["sent"][0]
        self.assertTrue(urgent)
        self.assertTrue(subject.startswith("ARM A WATCH ALERT: Arm A is not running"), subject)
        self.assertIn("status.json has not been committed for 76 minutes", body)
        r["get_commit"].assert_called_once()

    def test_a_failed_fetch_does_not_hide_a_run_that_really_waited(self):
        """The Actions API signals do not depend on git: 25 minutes waiting for a machine alerts, and says what it could not read."""
        r = check(FAILED, runs=[queued_run(25)])
        self.assertEqual(len(r["sent"]), 1)
        subject, body, urgent = r["sent"][0]
        self.assertTrue(urgent)
        self.assertIn("give it a machine", body)
        self.assertIn("could not refresh git", body)
        self.assertIn("Could not resolve host", body)
        self.assertNotIn("status.json has not been committed", body)
        self.assertIn("status commit age unknown", r["line"])

    def test_a_fetch_that_works_adds_no_git_note_to_an_alert(self):
        r = check(GOOD, runs=[queued_run(25)])
        self.assertNotIn("could not refresh git", r["sent"][0][1])
        self.assertNotIn("git view NOT used", r["line"])


class AnEpisodeIsNeitherOpenedNorClosedByBlindness(unittest.TestCase):
    OPEN = {"stale": {35, 75}}

    def test_a_failed_fetch_does_not_announce_that_arm_a_is_running_again(self):
        r = check(FAILED, fired={"stale": set(self.OPEN["stale"])})
        self.assertEqual(r["sent"], [], "unreadable is not recovered")
        self.assertEqual(r["fired"].get("stale"), {35, 75}, "the open episode must still be open")

    def test_control_a_good_fetch_with_a_fresh_commit_does_announce_recovery(self):
        r = check(GOOD, fired={"stale": set(self.OPEN["stale"])}, commit=NOW - timedelta(minutes=2))
        self.assertEqual([s for s, _, _ in r["sent"]], ["ARM A WATCH: Arm A is running again (checked by LAPTOP BOT)"])


if __name__ == "__main__":
    unittest.main()
