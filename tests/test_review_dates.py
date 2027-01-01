"""review.py: Arm A's week and SPY's week must run between the SAME two dates, and BEAT/TRAILED prints only for a full week.

Every input here is REAL. The three portfolio-history replies are what Alpaca returned to the read-only account test on 2026-12-04
(run 47427252054) for review.py's own query, period=1W&timeframe=1D, and for the weeks ending 11-27 and 11-20 (date_end). The SPY
closes are Yahoo's dated daily closes, identical on this machine and on the Actions runner that day.

What the real replies showed, and what the old code got wrong:
- each daily point is that session's CLOSING equity stamped 20:00 ET (17:00 on the 11-27 half day), i.e. 01:00 UTC the NEXT day;
- base_value is the close of the session before the first point (the 11-27 week's base_value, 198.65, is the 11-20 week's last
  point), so the old eqs[0] -> eqs[-1] never contained Monday's session;
- Friday's point is published hours after the close: the 11-20 review (20:39 ET) had Mon-Thu only, the 11-27 review (21:53 ET)
  Mon-Wed only, and both printed a decisive verdict against a full five-session SPY week.
"""
import contextlib
import io
import os
import sys
import unittest
from datetime import datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ALPACA_API_KEY", "test-key-not-real")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret-not-real")

import alpaca_bot as bot  # noqa: E402
import review             # noqa: E402

ET = bot.ET_TZ

# Alpaca portfolio history, verbatim (base_value_asof omitted; it was not printed).
HIST_1204 = {"base_value": 206.43, "timeframe": "1D",                  # read Fri 12-04 ~16:20 ET: Friday's point not there yet
             "timestamp": [1796086800, 1796173200, 1796259600, 1796346000],
             "equity": [206.8, 209.21, 209.97, 209.83], "profit_loss": [0.37, 2.41, 0.76, -0.14]}
HIST_1127 = {"base_value": 198.65, "timeframe": "1D",                  # date_end=2026-11-27, read 12-04: Friday's point present
             "timestamp": [1795482000, 1795568400, 1795654800, 1795816800],
             "equity": [204.17, 203.67, 203.67, 206.43], "profit_loss": [5.52, -0.5, 0.0, 2.76]}
HIST_1120 = {"base_value": 214.82, "timeframe": "1D",                  # date_end=2026-11-20, read 12-04
             "timestamp": [1794877200, 1794963600, 1795050000, 1795136400, 1795222800],
             "equity": [210.63, 206.99, 206.68, 203.96, 198.65], "profit_loss": [-4.19, -3.64, -0.31, -2.72, -5.31]}


def as_it_ran(hist, n):
    """The reply as the Friday-evening review saw it: the first n points, Friday's not yet published."""
    return dict(hist, timestamp=hist["timestamp"][:n], equity=hist["equity"][:n], profit_loss=hist["profit_loss"][:n])


# Yahoo SPY daily closes by ET session date (2 decimals).
SPY = {"2026-11-06": 735.29, "2026-11-09": 752.69, "2026-11-10": 749.92, "2026-11-11": 759.81, "2026-11-12": 757.12,
       "2026-11-13": 754.37, "2026-11-16": 739.95, "2026-11-17": 732.44, "2026-11-18": 730.20, "2026-11-19": 715.87,
       "2026-11-20": 689.81, "2026-11-23": 722.29, "2026-11-24": 718.78, "2026-11-25": 716.70, "2026-11-27": 728.32,
       "2026-11-30": 732.92, "2026-12-01": 739.05, "2026-12-02": 738.86, "2026-12-03": 739.18, "2026-12-04": 728.08}

SAT_1121 = datetime(2026, 11, 21, 10, 0, tzinfo=ET)
FRI_1120_EVE = datetime(2026, 11, 20, 20, 39, tzinfo=ET)              # when the 11-20 review actually ran
SAT_1128 = datetime(2026, 11, 28, 10, 0, tzinfo=ET)
FRI_1127_EVE = datetime(2026, 11, 27, 21, 53, tzinfo=ET)              # when the 11-27 review actually ran
FRI_1204_EVE = datetime(2026, 12, 4, 20, 0, tzinfo=ET)


def pct(a, b):
    return (b - a) / a * 100


class DatesAreKept(unittest.TestCase):

    def test_a_point_stamped_01_00_utc_belongs_to_the_previous_et_day(self):
        self.assertEqual([d for d, _, _ in review.history_points(HIST_1204)],
                         ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"])

    def test_the_half_day_point_stamped_17_00_et_is_still_its_own_day(self):
        self.assertEqual(review.history_points(HIST_1127)[-1][0], "2026-11-27")

    def test_points_with_no_equity_are_dropped_without_shifting_the_dates(self):
        h = dict(HIST_1127, equity=[204.17, None, 0, 206.43])
        self.assertEqual([(d, v) for d, v, _ in review.history_points(h)], [("2026-11-23", 204.17), ("2026-11-27", 206.43)])

    def test_a_reply_without_timestamps_has_no_usable_points(self):
        for h in ({"equity": [240.0, 236.0, 235.79]}, {}, None, [], {"message": "forbidden"}):
            self.assertEqual(review.history_points(h), [], h)


class TheWeekOpensAtBaseValue(unittest.TestCase):

    def test_base_value_is_the_previous_weeks_last_close_on_live_data(self):
        self.assertEqual(HIST_1127["base_value"], HIST_1120["equity"][-1])
        self.assertEqual(HIST_1204["base_value"], HIST_1127["equity"][-1])

    def test_the_arm_a_leg_starts_at_last_fridays_close(self):
        legs = review.week_legs(HIST_1127, SPY, SAT_1128)
        self.assertEqual((legs["start"], legs["a_start"]), ("2026-11-20", 198.65))

    def test_a_base_value_the_first_point_does_not_bridge_is_not_used(self):
        h = dict(HIST_1127, profit_loss=[9.99, -0.5, 0.0, 2.76])            # 198.65 + 9.99 != 204.17: capital moved, or a bad read
        legs = review.week_legs(h, SPY, SAT_1128)
        self.assertEqual((legs["start"], legs["a_start"]), ("2026-11-23", 204.17))
        self.assertIn("starts at the Mon 11-23 close, after the week's opening close (Fri 11-20)", "; ".join(legs["why"]))


class FullWeeksGetAVerdict(unittest.TestCase):
    """Positive controls: with the full week published, both legs share the dates and a verdict prints."""

    def test_week_of_11_27_read_on_saturday(self):
        legs = review.week_legs(HIST_1127, SPY, SAT_1128)
        self.assertEqual((legs["start"], legs["end"], legs["sessions"], legs["why"]), ("2026-11-20", "2026-11-27", 4, []))
        self.assertAlmostEqual(legs["a_pct"], pct(198.65, 206.43), places=6)
        self.assertAlmostEqual(legs["spy_pct"], pct(689.81, 728.32), places=6)
        text = "\n".join(review._perf_lines(legs)[0])
        self.assertIn("[Arm A: Fri 11-20 close to Fri 11-27 close, 4 sessions]", text)
        self.assertIn("SPY this week: +5.58%   [same dates]", text)
        self.assertIn("-> Bot TRAILED SPY by 1.67 points.", text)

    def test_week_of_11_20_read_on_saturday(self):
        legs = review.week_legs(HIST_1120, SPY, SAT_1121)
        self.assertEqual((legs["start"], legs["end"], legs["sessions"], legs["why"]), ("2026-11-13", "2026-11-20", 5, []))
        self.assertIn("-> Bot BEAT SPY by 1.03 points.", "\n".join(review._perf_lines(legs)[0]))


class TheFridayEveningRunsAsTheyRan(unittest.TestCase):
    """The replays. Each of these printed a decisive verdict on mismatched windows; now both legs share Arm A's dates and there is no verdict."""

    def test_11_27_at_21_53_et_mon_to_wed_only(self):
        legs = review.week_legs(as_it_ran(HIST_1127, 3), SPY, FRI_1127_EVE)
        self.assertEqual((legs["start"], legs["end"], legs["sessions"]), ("2026-11-20", "2026-11-25", 3))
        self.assertAlmostEqual(legs["spy_pct"], pct(689.81, 716.70), places=6)     # SPY on the SAME dates, not its five sessions
        text = "\n".join(review._perf_lines(legs)[0])
        self.assertIn("-> No verdict: the broker had not yet published Arm A's Fri 11-27 close when this ran.", text)
        self.assertNotIn("BEAT", text)
        self.assertNotIn("TRAILED", text)

    def test_11_20_at_20_39_et_mon_to_thu_only(self):
        legs = review.week_legs(as_it_ran(HIST_1120, 4), SPY, FRI_1120_EVE)
        self.assertEqual((legs["start"], legs["end"]), ("2026-11-13", "2026-11-19"))
        self.assertIn("No verdict", "\n".join(review._perf_lines(legs)[0]))

    def test_tonight_12_04_the_same_shape(self):
        legs = review.week_legs(HIST_1204, SPY, FRI_1204_EVE)
        text = "\n".join(review._perf_lines(legs)[0])
        self.assertIn("This week: +3.40  (+1.65%)   [Arm A: Fri 11-27 close to Thu 12-03 close, 4 sessions]", text)
        self.assertIn("SPY this week: +1.49%   [same dates]", text)
        self.assertIn("not yet published Arm A's Fri 12-04 close", text)


class AManualRunDuringTheSession(unittest.TestCase):
    """Yahoo carries today's bar while the market is open. Today is not a completed session before 16:00 ET, so a mid-week manual
    run through yesterday is a full week-to-date, not a stale one."""

    def test_thursday_morning_through_wednesday_gets_a_verdict(self):
        h = as_it_ran(HIST_1204, 3)                                            # Mon-Wed points, as on Thu 12-03
        legs = review.week_legs(h, SPY, datetime(2026, 12, 3, 11, 0, tzinfo=ET))
        self.assertEqual((legs["start"], legs["end"], legs["why"]), ("2026-11-27", "2026-12-02", []))

    def test_the_same_run_after_the_close_is_stale(self):
        legs = review.week_legs(as_it_ran(HIST_1204, 3), SPY, datetime(2026, 12, 3, 16, 30, tzinfo=ET))
        self.assertIn("not yet published Arm A's Thu 12-03 close", "; ".join(legs["why"]))


class SpyProblemsMeanNoVerdict(unittest.TestCase):

    def test_a_stale_spy_bar_is_named_and_blocks_the_verdict(self):
        spy = {d: c for d, c in SPY.items() if d != "2026-11-27"}             # Yahoo a day behind
        legs = review.week_legs(HIST_1127, spy, SAT_1128)
        self.assertIsNone(legs["spy_pct"])
        text = "\n".join(review._perf_lines(legs)[0])
        self.assertIn("Yahoo has no SPY close for Fri 11-27", text)
        self.assertNotIn("SPY this week", text)
        self.assertNotIn("BEAT", text)
        self.assertNotIn("TRAILED", text)

    def test_no_spy_at_all(self):
        legs = review.week_legs(HIST_1127, {}, SAT_1128)
        self.assertEqual(legs["why"], ["SPY closes could not be read"])
        self.assertIsNotNone(legs["a_pct"])                                   # Arm A's own number still prints


class FailsClosed(unittest.TestCase):
    """Carried over from the old PerfComparisonTests (weekly-audit-bot, 8271009d): an empty history never becomes a BEAT."""

    def test_empty_history_suppresses_the_comparison(self):
        self.assertIsNone(review.week_legs({"equity": []}, SPY, SAT_1128))
        lines, wk = review._perf_lines(None, review._spy_week_pct(SPY, SAT_1128))
        text = "\n".join(lines)
        self.assertIsNone(wk)
        self.assertIn("equity history unavailable", text)
        self.assertIn("SPY this week: +5.58%", text)                          # SPY's own week, Fri 11-20 to Fri 11-27
        self.assertNotIn("BEAT", text)
        self.assertNotIn("TRAILED", text)

    def test_a_single_point_is_not_a_week(self):
        h = dict(HIST_1127, base_value=None)
        legs = review.week_legs(as_it_ran(h, 1), SPY, SAT_1128)
        self.assertIsNone(legs["a_pct"])
        self.assertNotIn("BEAT", "\n".join(review._perf_lines(legs)[0]))


class TieBand(unittest.TestCase):

    def test_a_gap_inside_the_band_is_not_decisive(self):
        spy = dict(SPY, **{"2026-11-27": round(689.81 * (1 + (pct(198.65, 206.43) + 0.2) / 100), 4)})   # SPY 0.2 pt ahead
        text = "\n".join(review._perf_lines(review.week_legs(HIST_1127, spy, SAT_1128))[0])
        self.assertIn("roughly matched", text)
        self.assertNotIn("TRAILED SPY by", text)


class ThroughMain(unittest.TestCase):

    def run_main(self, hist, now):
        sent, out = [], io.StringIO()

        def get(path, *a, **k):
            if path.startswith("/v2/account/portfolio/history"):
                return dict(hist)
            if path.startswith("/v2/account"):
                return {"equity": "206.43", "cash": "11.20"}
            return []

        with mock.patch.object(bot, "alpaca_get", get), \
                mock.patch.object(review, "spy_closes_by_date", lambda: dict(SPY)), \
                mock.patch.object(bot, "send_email", lambda s, b: sent.append((s, b)) or True), \
                mock.patch.object(bot, "realized_for_run", lambda: {"state": "ok"}), \
                contextlib.redirect_stdout(out):
            review.main(now_et=now)
        return sent[0][1]

    def test_the_11_27_email_as_it_should_have_read_on_saturday(self):
        body = self.run_main(HIST_1127, SAT_1128)
        self.assertIn("[Arm A: Fri 11-20 close to Fri 11-27 close, 4 sessions]", body)
        self.assertIn("-> Bot TRAILED SPY by 1.67 points.", body)

    def test_the_11_27_email_as_it_would_read_friday_night(self):
        body = self.run_main(as_it_ran(HIST_1127, 3), FRI_1127_EVE)
        self.assertIn("[Arm A: Fri 11-20 close to Wed 11-25 close, 3 sessions]", body)
        self.assertIn("-> No verdict", body)
        self.assertNotIn("TRAILED SPY by 1.98", body)


if __name__ == "__main__":
    unittest.main()
