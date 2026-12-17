"""The deposit-overdue ASK can be switched off on purpose, and switches itself back on.

check_deposit_overdue exists because a deposit that posts AND settles while the daemon
is asleep is invisible: the rising-edge detector never sees pending_deposits, and there
is no funding endpoint to level-check against. It earned its place on 2026-11-27, when
an expired login blinded the detector through 2026-11-23 and this guard was the only
thing that noticed the cadence had lapsed. That $10 was real, and Devon confirmed it
from his bank five days later.

But it re-asks every DEPOSIT_REALERT_DAYS for as long as the gap stands, and its own
email ends "If none landed, ignore this". On 2026-12-17 Devon stopped the weekly
transfer, which turns that into a weekly alert about money that is not coming - and the
backstop he is being trained to ignore is the one that caught the real miss. Alert
fatigue on the only backstop is the worse failure, so a pause date silences the ASK.

THREE PROPERTIES ARE LOAD-BEARING, and each is pinned below:
  1. It silences only the ASK. No deposit is ever suppressed, invented or unrecorded.
  2. It SELF-CLEARS. The first event dated on or after the pause date makes the guard
     live again, so a resumed cadence cannot stay muted by someone forgetting a field.
  3. A malformed value NEVER silences it. Plain string ordering puts "yes" above any
     ISO date, so an unparseable value must be treated as no pause at all. A nag beats
     silence about real money.

Run:  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from unittest import mock
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import rh_daemon as D


def _doc(events, paused=None):
    doc = {"events": [{"date": d, "amount": 10.0} for d in events]}
    if paused is not None:
        doc["deposits_paused"] = {"since": paused}
    return doc


class _Base(unittest.TestCase):
    """Every write path is stubbed: _save, save_ledger and the notifier."""

    def run_guard(self, doc, today, alert_on=None):
        sent = []
        logged = []
        saved = []
        with mock.patch.object(D, "_load", lambda p, default=None: doc), \
             mock.patch.object(D, "_save", lambda p, o: saved.append((p, o))), \
             mock.patch.object(D, "save_ledger", lambda led: saved.append(("ledger", led))), \
             mock.patch.object(D, "notify", lambda s, b, untrusted=False: sent.append(s) or True), \
             mock.patch.object(D, "log", lambda m: logged.append(m)), \
             mock.patch.object(D, "now_et", lambda: mock.Mock(date=lambda: today)), \
             mock.patch.object(D, "_deposit_alert_on", alert_on):
            D.check_deposit_overdue({})
        return sent, logged, saved


class PauseSilencesTheAsk(_Base):

    def test_without_a_pause_it_still_asks(self):
        """The control. 10 days since 2026-12-07 is exactly the real 2026-12-17 alert."""
        sent, logged, _ = self.run_guard(_doc(["2026-12-07"]), date(2026, 12, 17))
        self.assertEqual(len(sent), 1, "the guard must still fire when nothing is paused")
        self.assertTrue(any("10 days since 2026-12-07" in m for m in logged), logged)

    def test_a_pause_after_the_last_deposit_silences_it(self):
        sent, logged, saved = self.run_guard(
            _doc(["2026-12-07"], paused="2026-12-17"), date(2026, 12, 17))
        self.assertEqual(sent, [], "paused means no email")
        self.assertEqual(saved, [], "and nothing is written while it is quiet")

    def test_it_stays_quiet_months_later(self):
        """The whole point: not quiet for a week, quiet until money moves again."""
        sent, _, _ = self.run_guard(
            _doc(["2026-12-07"], paused="2026-12-17"), date(2027, 4, 5))
        self.assertEqual(sent, [], "a pause does not expire on its own")

    def test_the_pause_never_removes_a_recorded_deposit(self):
        doc = _doc(["2026-12-07"], paused="2026-12-17")
        before = [dict(e) for e in doc["events"]]
        self.run_guard(doc, date(2027, 1, 20))
        self.assertEqual(doc["events"], before, "the ASK is silenced, never the record")


class PauseSelfClears(_Base):

    def test_a_deposit_after_the_pause_date_rearms_the_guard(self):
        """Devon resumes on 2026-12-28; by 2027-01-07 the gap is 10 days again."""
        sent, logged, _ = self.run_guard(
            _doc(["2026-12-07", "2026-12-28"], paused="2026-12-17"), date(2027, 1, 7))
        self.assertEqual(len(sent), 1, "a resumed cadence must re-arm with no field reset")
        self.assertTrue(any("10 days since 2026-12-28" in m for m in logged), logged)

    def test_a_deposit_on_the_pause_date_itself_counts_as_resumed(self):
        """The boundary. last < paused, not <=, or pausing and depositing the same
        day would mute the guard permanently."""
        sent, _, _ = self.run_guard(
            _doc(["2026-12-17"], paused="2026-12-17"), date(2026, 12, 27))
        self.assertEqual(len(sent), 1, "same-day deposit means the pause is already over")

    def test_a_pause_older_than_the_last_deposit_does_nothing(self):
        sent, _, _ = self.run_guard(
            _doc(["2026-12-07", "2026-12-28"], paused="2026-11-01"), date(2027, 1, 7))
        self.assertEqual(len(sent), 1, "a stale pause date must not mute anything")


class MalformedPauseNeverSilences(_Base):
    """String ordering is the trap: "yes" > "2026-12-07" in plain comparison."""

    def test_a_non_date_does_not_mute_the_guard(self):
        for bad in ("yes", "true", "paused", "2026-13-99", "12/17/2026", "2026-12"):
            with self.subTest(bad=bad):
                sent, _, _ = self.run_guard(
                    _doc(["2026-12-07"], paused=bad), date(2026, 12, 17))
                self.assertEqual(len(sent), 1, "%r must not silence the guard" % bad)

    def test_an_empty_or_missing_value_does_not_mute_the_guard(self):
        for doc in (_doc(["2026-12-07"], paused=""),
                    {"events": [{"date": "2026-12-07", "amount": 10.0}],
                     "deposits_paused": {}},
                    {"events": [{"date": "2026-12-07", "amount": 10.0}],
                     "deposits_paused": None}):
            with self.subTest(doc=doc):
                sent, _, _ = self.run_guard(doc, date(2026, 12, 17))
                self.assertEqual(len(sent), 1, "an absent pause is not a pause")


class TheLiveFileIsConsistent(unittest.TestCase):
    """What rh_deposits.json actually says right now, read from disk."""

    def setUp(self):
        import json, io
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with io.open(os.path.join(root, "rh_deposits.json"), encoding="utf-8") as f:
            self.doc = json.load(f)

    def test_if_paused_the_date_parses_and_is_after_the_last_deposit(self):
        from datetime import datetime
        block = self.doc.get("deposits_paused")
        if not block:
            self.skipTest("deposits are not paused")
        since = block.get("since")
        datetime.strptime(since, "%Y-%m-%d")          # raises if it would be ignored
        last = max(e.get("date", "") for e in self.doc["events"])
        self.assertLess(last, since,
                        "a pause at or before the last deposit silences nothing")

    def test_a_pause_block_says_who_and_why(self):
        block = self.doc.get("deposits_paused")
        if not block:
            self.skipTest("deposits are not paused")
        self.assertTrue(str(block.get("by") or "").strip(), "record who switched it off")
        self.assertTrue(str(block.get("note") or "").strip(), "and why, for a cold reader")


if __name__ == "__main__":
    unittest.main()
