"""Year-end audit, 2026-12-24 (cloud). Each class pins one defect found by reading the whole engine, and each was run against the
code BEFORE the fix, where it failed.

  1. VIX over 35 ran `return` before every full-cycle exit and before status.json was written.
  2. The index core's overweight TRIM (a sell, which raises cash) sat behind the low-cash gate.
  3. trade_log.jsonl and holds.json were written only at the END of the cycle, so a crash after an order lost the record.
  4. brief.py computed "ET" as UTC-4, an hour wrong all winter.
  5. The 12 hour news block window read one page of 50 headlines and silently dropped the rest.

The harness is test_arm_a_cold_review's: real functions, a fake broker, no network, a throwaway working folder.

Run:  python -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ALPACA_API_KEY", "test-key-not-real")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret-not-real")

import alpaca_bot as bot  # noqa: E402
from test_arm_a_cold_review import broker, pos, sandbox  # noqa: E402

try:
    import anthropic  # noqa: F401
except ImportError:
    sys.modules["anthropic"] = types.ModuleType("anthropic")
import brief  # noqa: E402

QUIET = {"sym": "?", "rsi": 50.0, "trend": "up", "consensus": 0, "delta": 0.0, "buys": 1, "sells": 0,
         "macd_up": False, "bb": 0.5, "meme": False}
STRONG = dict(QUIET, consensus=1, buys=4, rsi=55.0, macd_up=True)
CORE = ("SPY", "QQQ", "IWM")


def at_target(equity=225.0):
    """The three index ETFs each at their target weight, so the core neither buys nor trims."""
    each = equity * bot.INDEX_CORE_PCT / len(bot.INDEX_ETFS)
    return [pos(s, round(each / 100.0, 6), 90.0, 100.0) for s in CORE]


def held_or_gone(sym):
    return {"symbol": sym, "qty": "10", "qty_available": "10", "avg_entry_price": "10.0"}


@contextlib.contextmanager
def world(positions, *, prices, vix=15.0, account=None, holds=None, signals=None, patches=()):
    """One run_bot() world. `prices` is {symbol: live}; `signals` overrides the QUIET signal for a symbol."""
    base = broker(positions=positions, per_symbol=held_or_gone, account=account)

    def get(path, _tries=3):
        if path.startswith("/v2/assets/"):
            sym = path.rsplit("/", 1)[1]
            return {"symbol": sym, "name": sym + " Incorporated Common Stock", "tradable": True, "fractionable": True}
        return base(path)

    px = dict({s: 100.0 for s in CORE}, **prices)

    def bars(symbols, days=90):
        return {s: ([px.get(s, 10.0) * (0.9 + 0.1 * i / 59.0) for i in range(60)], [1_000_000] * 60) for s in symbols}

    def signal(sym, closes, vols, live, meme):
        return dict((signals or {}).get(sym, QUIET), sym=sym)

    with sandbox(get, holds=holds) as ns, contextlib.ExitStack() as st:
        for name, val in (("alpaca_bars_multi", bars),
                          ("alpaca_latest_multi", lambda syms: {s: px[s] for s in syms if s in px}),
                          ("yf_live", lambda s: px.get(s)), ("yf_vix", lambda: vix), ("yf_ohlcv", lambda s: (None, None)),
                          ("fetch_wsb", lambda: []), ("fetch_smallcaps", lambda: []), ("fetch_market_movers", lambda: []),
                          ("fetch_day_gainers", lambda: []), ("fetch_screener", lambda: []), ("fetch_most_actives", lambda: []),
                          ("earnings_within", lambda *a, **k: False), ("compute_signals", signal)) + tuple(patches):
            st.enter_context(mock.patch.object(bot, name, val))
        yield ns


def sides(ns, side):
    return sorted(o["symbol"] for o in ns.sent if o["side"] == side)


def read(name):
    try:
        with open(name, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


class VixHaltBlocksBuysNeverExits(unittest.TestCase):
    """The loss-cap halt has always been "buys off, exits run". The VIX halt was still the June 2026 version: `return`."""

    def run_at(self, vix):
        stopped = pos("AAA", 1.0, 10.0, 8.9)        # -11%: past the -7% stop
        winner = pos("BBB", 1.0, 10.0, 12.0)        # +20%: past the +15% take profit, no buy signal
        with world([stopped, winner], prices={"AAA": 8.9, "BBB": 12.0}, vix=vix) as ns:
            bot.run_bot()
            status, log = read("status.json"), read("trade_log.jsonl")
        return ns, status and json.loads(status), log or ""

    def test_control_a_calm_day_exits_and_buys_the_index_core(self):
        ns, status, _ = self.run_at(15.0)
        self.assertEqual(sides(ns, "sell"), ["AAA", "BBB"])
        self.assertTrue(sides(ns, "buy"), "the core is empty and cash is there, so a calm day buys it")
        self.assertFalse(status["halted"])

    def test_above_35_the_exits_still_run(self):
        ns, _, log = self.run_at(40.0)
        self.assertEqual(sides(ns, "sell"), ["AAA", "BBB"])
        self.assertIn('"stop_loss": true', log)
        self.assertIn('"take_profit": true', log)

    def test_above_35_nothing_is_bought(self):
        ns, _, _ = self.run_at(40.0)
        self.assertEqual(sides(ns, "buy"), [])
        self.assertIn("VIX>35", ns.out.getvalue())

    def test_above_35_a_strong_signal_is_not_bought_either(self):
        with world(at_target(), prices={"CCC": 10.0}, vix=40.0, signals={"CCC": STRONG},
                   patches=(("fetch_day_gainers", lambda: ["CCC"]),)) as ns:
            bot.run_bot()
        self.assertEqual(sides(ns, "buy"), [])

    def test_above_35_status_is_still_published_so_the_arm_a_watch_sees_a_live_bot(self):
        _, status, _ = self.run_at(40.0)
        self.assertIsNotNone(status, "an unpublished status.json reads as a dead bot after 35 minutes")
        self.assertTrue(status["halted"])
        self.assertEqual(status["vix"], 40.0)

    def test_exactly_35_is_not_a_halt(self):
        ns, status, _ = self.run_at(35.0)
        self.assertFalse(status["halted"])


class IndexTrimIsASaleAndNeedsNoCash(unittest.TestCase):
    OVER = [pos("SPY", 0.90, 90.0, 100.0)]          # $90 against a $37.50 target: far past the 1.25x trim line

    def run_with(self, cash, positions, vix=15.0, **account):
        acct = dict({"cash": str(cash)}, **account)
        with world(positions, prices={}, account=acct, vix=vix) as ns:
            bot.run_bot()
        return ns

    def test_low_cash_does_not_stop_an_overweight_trim(self):
        self.assertIn("SPY", sides(self.run_with(2.0, self.OVER), "sell"))

    def test_control_with_cash_the_same_book_trims(self):
        self.assertIn("SPY", sides(self.run_with(50.0, self.OVER), "sell"))

    def test_low_cash_still_buys_nothing(self):
        for cash in (0.0, 2.0, 4.99):
            with self.subTest(cash=cash):
                self.assertEqual(sides(self.run_with(cash, self.OVER), "buy"), [])
                self.assertEqual(sides(self.run_with(cash, []), "buy"), [])

    def test_a_halt_day_still_leaves_the_core_alone(self):
        self.assertEqual(self.run_with(2.0, self.OVER, vix=40.0).sent, [])
        self.assertEqual(self.run_with(50.0, self.OVER, last_equity="300.00").sent, [])     # down 25%: loss cap


class RecordsSurviveACrashAfterAnOrder(unittest.TestCase):
    """The workflow's persist step runs `if: always()`, so anything on disk is saved even when the job fails. Nothing was on disk."""

    @staticmethod
    def boom(*a, **k):
        raise RuntimeError("unforeseen crash later in the same cycle")

    def test_a_stop_sale_is_in_the_trade_log_even_if_the_cycle_then_crashes(self):
        with world([pos("AAA", 1.0, 10.0, 8.9)], prices={"AAA": 8.9}) as ns:
            def late(sym):                                  # yf_live is first needed for the index core, AFTER the exits
                if sym in CORE:
                    self.boom()
                return 8.9
            with mock.patch.object(bot, "yf_live", late), self.assertRaises(RuntimeError):
                bot.run_bot()
            log = read("trade_log.jsonl")
        self.assertEqual(sides(ns, "sell"), ["AAA"], "control: the order really went out before the crash")
        self.assertIsNotNone(log, "the sale was placed and nothing recorded it")
        self.assertEqual([json.loads(x)["symbol"] for x in log.splitlines()], ["AAA"])

    def test_a_hold_stop_leaves_the_holds_ledger_updated(self):
        holds = {"HHH": {"ts": "2026-10-01T10:00", "basis": 10.0, "notional": 10.0, "peak": 10.0}}
        with world(at_target() + [pos("HHH", 1.0, 10.0, 7.0)], prices={"HHH": 7.0}, holds=holds,
                   patches=(("_pair_corr", lambda a, b: 0.0),)) as ns:
            def late(*a, **k):
                self.boom()
            with mock.patch.object(bot, "crypto_bars_multi", late), mock.patch.object(bot, "compute_signals",
                    lambda *a: dict(QUIET)), mock.patch.object(bot, "send_email", late), self.assertRaises(RuntimeError):
                bot.run_bot()
        self.assertEqual(sides(ns, "sell"), ["HHH"])
        self.assertNotIn("HHH", ns.holds_after or {})

    def test_a_hold_buy_is_in_the_ledger_so_it_cannot_be_treated_as_a_minus_seven_stop_trade(self):
        with world(at_target(), prices={"CCC": 10.0}, signals={"CCC": STRONG},
                   patches=(("fetch_day_gainers", lambda: ["CCC"]),)) as ns:
            with mock.patch.object(bot, "send_email", self.boom), self.assertRaises(RuntimeError):
                bot.run_bot()
            log = read("trade_log.jsonl") or ""
        self.assertEqual(sides(ns, "buy"), ["CCC"], "control: the order really went out before the crash")
        self.assertIn("CCC", ns.holds_after or {})
        self.assertIn('"hold": true', log)

    def test_a_disk_error_on_the_log_never_makes_a_placed_order_look_failed(self):
        real_open, failed = open, []

        def flaky(name, mode="r", *a, **k):
            if str(name) == "trade_log.jsonl" and "a" in mode and not failed:
                failed.append(1)
                raise OSError("disk")
            return real_open(name, mode, *a, **k)

        with world([pos("AAA", 1.0, 10.0, 8.9)], prices={"AAA": 8.9}) as ns:
            with mock.patch("builtins.open", flaky):
                bot.run_bot()
            lines = (read("trade_log.jsonl") or "").splitlines()
        self.assertTrue(failed, "control: the write really did fail once")
        self.assertIn("will retry", ns.out.getvalue())
        self.assertNotIn("-> ERROR", ns.out.getvalue())
        self.assertEqual(sorted(json.loads(x)["symbol"] for x in lines), sorted(o["symbol"] for o in ns.sent))

    def test_a_normal_cycle_writes_each_trade_exactly_once(self):
        with world([pos("AAA", 1.0, 10.0, 8.9)], prices={"AAA": 8.9}) as ns:
            bot.run_bot()
            lines = (read("trade_log.jsonl") or "").splitlines()
            status = json.loads(read("status.json"))
        placed = [o["symbol"] for o in ns.sent]
        self.assertEqual(sorted(json.loads(x)["symbol"] for x in lines), sorted(placed))
        self.assertEqual(status["orders_this_run"], len(placed))


class BriefStampsNewYorkTime(unittest.TestCase):
    def stamp(self, utc):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)

        plan = {"regime": "neutral", "risk_scale": 0.4, "avoid_symbols": [], "favor_symbols": [], "notes": "n", "journal_entry": "j"}
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            os.chdir(d)
            try:
                with mock.patch.object(brief, "datetime", Clock), mock.patch.object(brief, "get_plan", lambda c: (dict(plan), True)), \
                        mock.patch.object(brief, "gather_context", lambda et, mode: "ctx"), \
                        mock.patch.object(bot, "send_email", lambda s, b: True), contextlib.redirect_stdout(io.StringIO()):
                    brief.main()
                return json.loads(read("daily_plan.json"))
            finally:
                os.chdir(cwd)

    def test_in_winter_the_stamp_is_utc_minus_five(self):
        p = self.stamp(datetime(2027, 1, 5, 13, 45, tzinfo=timezone.utc))       # 08:45 in New York
        self.assertEqual(p["updated_at"], "2027-01-05T08:45 ET")
        self.assertEqual(p["mode"], "MORNING", "UTC-4 called this 09:45, an INTRADAY brief")

    def test_control_in_summer_it_is_utc_minus_four(self):
        p = self.stamp(datetime(2027, 7, 6, 12, 45, tzinfo=timezone.utc))
        self.assertEqual(p["updated_at"], "2027-07-06T08:45 ET")

    def test_just_after_new_york_midnight_the_date_is_new_yorks(self):
        p = self.stamp(datetime(2027, 1, 5, 4, 30, tzinfo=timezone.utc))        # 23:30 on Jan 4 in New York
        self.assertEqual(p["date"], "2027-01-04")


class NewsWindowReadsEveryPage(unittest.TestCase):
    @staticmethod
    def article(sym, headline):
        return {"headline": headline, "summary": "", "symbols": [sym], "created_at": "2026-12-24T12:00:00Z"}

    def pages(self, *replies):
        asked = []

        def fake(path, *a, **k):
            asked.append(path)
            r = replies[min(len(asked), len(replies)) - 1]
            if isinstance(r, Exception):
                raise r
            return r

        out = io.StringIO()
        with mock.patch.object(bot, "alpaca_data_get", fake), contextlib.redirect_stdout(out):
            flags = bot.news_flags({"AAA", "BBB"}, 720)
        return flags, asked, out.getvalue()

    def test_a_danger_headline_on_the_second_page_is_found(self):
        flags, asked, _ = self.pages(
            {"news": [self.article("AAA", "AAA ships a product")], "next_page_token": "a+b/c="},
            {"news": [self.article("BBB", "BBB announces SEC investigation")], "next_page_token": None})
        self.assertEqual(list(flags), ["BBB"])
        self.assertIn("page_token=a%2Bb%2Fc%3D", asked[1])

    def test_one_page_is_one_request(self):
        _, asked, out = self.pages({"news": [], "next_page_token": None})
        self.assertEqual((len(asked), out), (1, ""))

    def test_a_failed_second_page_keeps_the_first_and_says_so(self):
        flags, _, out = self.pages(
            {"news": [self.article("AAA", "AAA announces SEC investigation")], "next_page_token": "t"}, OSError("down"))
        self.assertEqual(list(flags), ["AAA"])
        self.assertIn("tripwire is blind", out)

    def test_an_endless_token_stops_at_the_cap_and_says_so(self):
        _, asked, out = self.pages({"news": [self.article("AAA", "x")], "next_page_token": "again"})
        self.assertEqual(len(asked), bot.NEWS_MAX_PAGES)
        self.assertIn("not scanned", out)


class BriefWorkflowSavesItsPlanLoudly(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, ".github", "workflows", "brief.yml"), encoding="utf-8") as f:
            self.commands = "\n".join(line for line in f.read().splitlines() if not line.lstrip().startswith("#"))

    def test_it_checks_out_the_branch_tip_and_runs_one_at_a_time(self):
        self.assertIn("ref: ${{ github.ref_name }}", self.commands)
        self.assertIn("group: research-brief", self.commands)

    def test_the_push_retries_under_its_own_name_and_is_never_swallowed(self):
        persist = self.commands.split("Persist plan")[1]
        self.assertIn('PUSH_RETRY_TITLE="Research brief not saved" bash .github/scripts/push_retry.sh', persist)
        self.assertNotIn("|| true", persist)
        with open(os.path.join(ROOT, ".github", "scripts", "push_retry.sh"), encoding="utf-8") as f:
            self.assertIn("title=${PUSH_RETRY_TITLE:-Arm A heartbeat not saved}::", f.read())


if __name__ == "__main__":
    unittest.main()
