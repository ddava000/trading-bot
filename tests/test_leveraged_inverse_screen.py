"""Arm A never BUYS a leveraged or inverse fund (Devon, 2026-11-25).

The rails say cash only, no leverage, no shorting, yet the screeners kept handing the trade sleeve 2x and 3x funds because they top the
volume and %-move lists: HOOG (2x long HOOD) 09-03, BRZU (Brazil bull 2x) 10-05, AAOZ (2x short AAOI) and GDXD (-3x inverse leveraged
ETN) on 11-18, all with real money. The filter reads the broker's asset NAME (Alpaca has no leveraged flag).

Every name below is REAL, not a stand-in: the first version of an earlier check (the 11-20 account-test print) passed its short test
rows and failed on the real field set. ARM_A_FUNDS and BROKER_NAMES are the BROKER's own strings, read live by the account test
(run 47202585929, 2026-12-03); they differ from the listing names (GDXD is "-3x ... ETN" at Alpaca, "-3X ... ETNs" at Nasdaq). The
other tables are from the Nasdaq symbol directory the same day. Each alternative in LEV_INV_RX has a name here that ONLY it catches,
so deleting any one alternative fails a test. Exits are never filtered: a held fund still sells.
"""
import contextlib
import json
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("ALPACA_API_KEY", "test-key-not-real")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret-not-real")

import alpaca_bot as bot  # noqa: E402
from test_arm_a_cold_review import ET_NOW, broker, pos, sandbox  # noqa: E402

# Every leveraged/inverse fund Arm A has ever bought (trade_log.jsonl), with the broker's name. Live: HOOG, BRZU, AAOZ, GDXD. Paper: the rest.
ARM_A_FUNDS = {
    "GDXD": "MicroSectors Gold Miners -3x Inverse Leveraged ETN",
    "AAOZ": "Tradr 2X Short AAOI Daily ETF",
    "HOOG": "Themes ETF Trust Leverage Shares 2X Long HOOD Daily ETF",
    "BRZU": "Direxion Daily MSCI Brazil Bull 2X ETF",
    "BEZ":  "Tradr 2X Short BE Daily ETF",
    "MULL": "GraniteShares ETF Trust GraniteShares 2x Long MU Daily ETF",
    "SNXX": "Tradr 2X Long SNDK Daily ETF",
    "RKLZ": "Tidal Trust II Defiance Daily Target 2x Short RKLB ETF",
}

# The broker's names for the account test's probe set and for every non-fund Arm A has held (same run). (name, refused?)
BROKER_NAMES = {
    "SQQQ": ("ProShares UltraPro Short QQQ", True),
    "TQQQ": ("ProShares UltraPro QQQ", True),
    "SOXS": ("Direxion Daily Semiconductor Bear 3X ETF", True),
    "TSLL": ("Direxion Shares ETF Trust Direxion Daily TSLA Bull 2X ETF", True),
    "NVDL": ("GraniteShares ETF Trust GraniteShares 2x Long NVDA Daily ETF", True),
    "UVXY": ("ProShares Ultra VIX Short-Term Futures ETF", True),
    "SVXY": ("ProShares Short VIX Short-Term Futures ETF", True),
    "FNGD": ("MicroSectors FANG+ Index -3X Inverse Leveraged ETNs due January 8, 2038", True),
    "DWSH": ("AdvisorShares Trust AdvisorShares Dorsey Wright Short ETF", True),
    "HDGE": ("AdvisorShares Active Bear ETF", True),
    "BBW":  ("Build-A-Bear Workshop, Inc.", False),
    "TXG":  ("10x Genomics, Inc. Class A Common Stock", False),
    "UCTT": ("Ultra Clean Holdings, Inc. Common Stock", False),
    "TFPM": ("Triple Flag Precious Metals Corp.", False),
    "SHV":  ("iShares Trust iShares 0-1 Year Treasury Bond ETF", False),
    "FTLS": ("First Trust Long/Short Equity ETF", False),
    "VIXY": ("ProShares VIX Short-Term Futures ETF", False),
    "IWM":  ("iShares Russell 2000 ETF", False),
    "QQQ":  ("Invesco QQQ Trust, Series 1", False),
    "HZN":  ("Bright Horizon Energy Corporation", False),
    "BE":   ("Bloom Energy Corporation", False),
    "HOOD": ("Robinhood Markets, Inc. Class A Common Stock", False),
    "MSTR": ("Strategy Inc Common Stock Class A", False),
}

# Other real leveraged or inverse funds, chosen to cover every alternative and the families the screeners surface most.
OTHER_FUNDS = {
    "SQQQ": "ProShares UltraPro Short QQQ",
    "SOXL": "Direxion Daily Semiconductor Bull 3X ETF",
    "NVDL": "GraniteShares 2x Long NVDA Daily ETF",
    "SPDN": "Direxion Daily S&P 500 Bear 1X ETF",
    "SVIX": "-1x Short VIX Futures ETF",
    "FNGD": "MicroSectors FANG  Index -3X Inverse Leveraged ETNs due January 8, 2038",
    "PFFL": "ETRACS 2xMonthly Pay Leveraged Preferred Stock Index ETN due September 25, 2048",
    "HDLB": "ETRACS Monthly Pay 2xLeveraged US High Dividend Low Volatility ETN Series B due September 30, 2044",  # missed by the first draft
    "NVDS": "Tradr 1.5X Short NVDA Daily ETF",                     # a fractional multiple
    "TSL":  "GraniteShares 1.25x Long TSLA Daily ETF",
    "SH":   "ProShares Short S&P500",
    "SVXY": "ProShares Short VIX Short Term Futures ETF",
    "DGP":  "DB Gold Double Long ETN due February 15, 2038",
    "DZZ":  "DB Gold Double Short ETN due February 15, 2038",
    "DGZ":  "DB Gold Short ETN due February 15, 2038",
    "DWSH": "AdvisorShares Dorsey Wright Short ETF",
    "CRSH": "YieldMax Short TSLA Option Income Strategy ETF",
    "WNTR": "YieldMax MSTR Short Option Income Strategy ETF",
    "HDGE": "Ranger Equity Bear Bear ETF",
}

# Real names that must NOT be refused: operating companies that look like funds, and funds that are neither leveraged nor inverse.
NOT_FUNDS = {
    "BBW":  "Build-A-Bear Workshop, Inc. Common Stock",
    "TXG":  "10x Genomics, Inc. - Common Stock",
    "VVX":  "V2X, Inc. Common Stock",
    "UCTT": "Ultra Clean Holdings, Inc. - Common Stock",
    "IVAI": "Ives Ultra AI Opportunities Inc. Common Stock",
    "TFPM": "Triple Flag Precious Metals Corp. Common Shares",
    "DJCO": "Daily Journal Corp. (S.C.) - Common Stock",
    "AAPL": "Apple Inc. - Common Stock",
    "SPY":  "State Street SPDR S&P 500 ETF Trust",
    "IWM":  "iShares Russell 2000 Index Fund",
    "VCSH": "Vanguard Short-Term Corporate Bond ETF",
    "JPST": "JPMorgan Ultra-Short Income ETF",
    "BGH":  "Barings Global Short Duration High Yield Fund Common Shares of Beneficial Interests",
    "LVLN": "State Street SPDR S&P Leveraged Loan ETF",
    "DDDD": "YieldMax U.S. Stocks Target Double Distribution ETF",
    "FTLS": "First Trust Long/Short Equity",
    "DRFT": "The Sector Rotation Long/Short ETF",
    "EHLS": "Even Herd Long Short ETF",
    "LSEQ": "Harbor Long-Short Equity ETF",
    "VIXY": "VIX Short-Term Futures ETF",
    "ULTY": "YieldMax Ultra Option Income Strategy ETF",
    "RFIX": "Simplify Bond Bull ETF",
    "QBER": "TrueShares Quarterly Bear Hedge ETF",
    "UAPR": "Innovator U.S. Equity Ultra Buffer ETF - April",
}


def verdict(name):
    return bot.leveraged_or_inverse({"symbol": "X", "name": name, "tradable": True, "fractionable": True})


class RealNames(unittest.TestCase):

    def test_every_fund_arm_a_has_bought_is_refused(self):
        for sym, name in ARM_A_FUNDS.items():
            self.assertTrue(verdict(name).startswith("leveraged/inverse fund"), sym)

    def test_the_brokers_own_names_get_the_right_verdict(self):
        for sym, (name, refused) in BROKER_NAMES.items():
            self.assertEqual(bool(verdict(name)), refused, sym)

    def test_other_leveraged_and_inverse_funds_are_refused(self):
        for sym, name in OTHER_FUNDS.items():
            self.assertTrue(verdict(name).startswith("leveraged/inverse fund"), sym)

    def test_look_alike_companies_and_plain_funds_pass(self):
        for sym, name in NOT_FUNDS.items():
            self.assertEqual(verdict(name), "", sym)

    def test_the_reason_names_the_fund(self):
        self.assertEqual(verdict(ARM_A_FUNDS["GDXD"]), "leveraged/inverse fund: MicroSectors Gold Miners -3x Inverse Leveraged ETN")

    def test_case_and_a_unicode_multiplication_sign_do_not_matter(self):
        # AIQD: the Nasdaq file prints its sign as "?", so the multiplication sign here is an inference about the source, not a copy.
        self.assertTrue(verdict("microsectors gold miners -3x inverse leveraged etns"))
        self.assertTrue(verdict("MicroSectors -3\u00d7 Short Artificial Intelligence (AI) ETNs"))


class EachAlternativeEarnsItsPlace(unittest.TestCase):
    """One real name per alternative that ONLY that alternative matches. If an alternative is deleted, its name gets through."""
    ONLY = {
        0: "Direxion Daily Brazil Bull 2X ETF",                        # the multiple
        1: "Inverse VIX Short-Term Futures ETNs due March 22, 2045",   # VYLD: 'Inverse' alone
        2: "AdvisorShares MSOS Daily Leveraged ETF",                   # MSOX: 'Leveraged' alone
        3: "ProShares UltraPro QQQ",                                   # UltraPro
        4: "ProShares Short S&P500",                                   # ProShares Short
        5: "DB Gold Double Long ETN due February 15, 2038",            # Double Long
        6: "AdvisorShares Dorsey Wright Short ETF",                    # Short ETF
        7: "YieldMax Short TSLA Option Income Strategy ETF",           # Short ... Option Income
        8: "AdvisorShares Active Bear ETF",                            # HDGE at the broker: Bear ETF
    }

    def _split(self):
        # Alternative 3 has an inner "|", so the joined pattern cannot be split back apart; the list below is pinned to it instead.
        return [re.compile(p, re.I) for p in ALTERNATIVES]

    def test_there_are_exactly_nine_alternatives(self):
        self.assertEqual(bot.LEV_INV_RX.pattern, "|".join(ALTERNATIVES))

    def test_each_name_is_caught_by_its_own_alternative_and_no_other(self):
        alts = self._split()
        for i, name in self.ONLY.items():
            hits = [j for j, a in enumerate(alts) if a.search(name)]
            self.assertEqual(hits, [i], f"{name!r} matched alternatives {hits}")
            self.assertTrue(verdict(name), name)


# The nine alternatives, as written in alpaca_bot.LEV_INV_RX (the test above pins the joined pattern to this list).
ALTERNATIVES = [
    r"(?<![\w.])[1-5](?:\.\d+)?[x\u00d7]",
    r"\binverse\b",
    r"\bleveraged?\b(?!\s+loans?\b)",
    r"\bultra(?:pro|short)\b|\bproshares\s+ultra\b",
    r"\bproshares\s+short\b",
    r"\b(?:double|triple)\s+(?:long|short)\b",
    r"(?<!long[/ -])\bshort\s+(?:etfs?|etns?|strategies)\b",
    r"\bshort(?:\s+\S+)?\s+option\s+income\b",
    r"\bbear\s+etf\b",
]


class AnUnreadableAssetIsRefused(unittest.TestCase):
    """A lookup that fails (429, unknown symbol, network) leaves no name. The rail refuses rather than guesses."""

    def test_no_name_means_no_buy(self):
        for asset in ({}, None, [], "oops", {"name": ""}, {"name": "   "},
                      {"code": 40410000, "message": "asset not found for GDXD"}, {"code": 42910000, "message": "rate limit exceeded"}):
            self.assertEqual(bot.leveraged_or_inverse(asset), "asset name unreadable, cannot rule out a leveraged/inverse fund", asset)


# ---- The real run_bot() buy loop, replaying the 11-18 GDXD buy -------------------------------------------------------------------
# trade_log.jsonl line 423: 2026-11-18T10:30 LIVE GDXD buy $5.88, live 30.18, rsi 54.8, trend up, consensus 1, buys 3, macd_up, delta 0.1619.
GDXD_SIG = {"consensus": 1, "buys": 3, "sells": 0, "rsi": 54.8, "trend": "up", "delta": 0.1619, "macd_up": True, "meme": False}


def buy_cycle(sym, name, price=30.18, positions=()):
    """One full run_bot() in which `sym` is the only candidate and carries GDXD's 11-18 signal. The broker describes it as `name`."""
    base = broker(positions=list(positions), account={"cash": "225.00"})   # all cash: the trade sleeve has room

    def get(path, _tries=3):
        if path == f"/v2/assets/{sym}":
            return {"symbol": sym, "name": name, "class": "us_equity", "status": "active", "tradable": True, "fractionable": True}
        return base(path, _tries)

    bot._ASSET_CACHE.clear()
    with sandbox(get, prices={sym: price}) as ns:
        with contextlib.ExitStack() as st:
            # GDXD came in through the volume/%-move screeners, not the small-cap one (a small-cap is half size, under the $5 order floor).
            for fetch in ("fetch_market_movers", "fetch_day_gainers", "fetch_screener", "fetch_most_actives"):
                st.enter_context(mock.patch.object(bot, fetch, (lambda s: (lambda: [s]))(sym)))
            for fetch in ("fetch_wsb", "fetch_smallcaps"):
                st.enter_context(mock.patch.object(bot, fetch, lambda: []))
            st.enter_context(mock.patch.object(bot, "alpaca_bars_multi", lambda syms: {s: ([price] * 60, [1_000_000] * 60) for s in syms}))
            st.enter_context(mock.patch.object(bot, "yf_vix", lambda: 24.6))
            st.enter_context(mock.patch.object(bot, "yf_live", lambda s: None))
            st.enter_context(mock.patch.object(bot, "earnings_within", lambda s, days=None: False))
            st.enter_context(mock.patch.object(bot, "compute_signals",
                                               lambda s, c, v, live, meme: dict(GDXD_SIG) if s == sym else None))
            bot.run_bot()
    bot._ASSET_CACHE.clear()
    return ns


def buys(ns, sym):
    return [o for o in ns.sent if o.get("symbol") == sym and o.get("side") == "buy"]


class TheElevenEighteenGdxdBuyReplayed(unittest.TestCase):

    def test_gdxd_with_its_real_name_is_skipped_and_no_order_is_sent(self):
        ns = buy_cycle("GDXD", ARM_A_FUNDS["GDXD"])
        out = ns.out.getvalue()
        self.assertIn("SKIP GDXD (leveraged/inverse fund: MicroSectors Gold Miners -3x Inverse Leveraged ETN)", out)
        self.assertEqual(buys(ns, "GDXD"), [])
        self.assertNotIn("BUY GDXD", out)

    def test_control_the_same_signal_on_an_ordinary_stock_does_buy(self):
        # Proves the harness can say "bought": without this, the test above would pass on a loop that never buys anything.
        ns = buy_cycle("BBW", NOT_FUNDS["BBW"])
        self.assertEqual(len(buys(ns, "BBW")), 1, ns.out.getvalue()[-1500:])
        self.assertNotIn("SKIP BBW", ns.out.getvalue())

    def test_an_add_to_a_held_fund_is_skipped_too(self):
        ns = buy_cycle("GDXD", ARM_A_FUNDS["GDXD"], price=33.0, positions=[pos("GDXD", 0.19, 30.18, 33.0)])
        self.assertIn("SKIP GDXD (leveraged/inverse fund", ns.out.getvalue())
        self.assertEqual(buys(ns, "GDXD"), [])

    def test_an_unreadable_asset_record_is_skipped(self):
        ns = buy_cycle("GDXD", "")
        self.assertIn("SKIP GDXD (asset name unreadable", ns.out.getvalue())
        self.assertEqual(buys(ns, "GDXD"), [])


class ExitsAreNeverFiltered(unittest.TestCase):
    """A fund already held must still be able to leave. The filter sits in the BUY loop only."""

    def test_a_held_fund_under_its_stop_still_sells_in_the_fast_pass(self):
        held = [pos("GDXD", 0.191942972, 30.18, 27.0)]                     # -10.5%, under the -7% stop
        bot._ASSET_CACHE.clear()
        base = broker(positions=held)

        def get(path, _tries=3):
            if path == "/v2/assets/GDXD":
                return {"symbol": "GDXD", "name": ARM_A_FUNDS["GDXD"], "tradable": True, "fractionable": True}
            return base(path, _tries)

        with sandbox(get, prices={"GDXD": 27.0}) as ns:
            bot.exit_pass(ET_NOW, set())
        bot._ASSET_CACHE.clear()
        self.assertEqual([(o.get("symbol"), o.get("side")) for o in ns.sent], [("GDXD", "sell")], ns.out.getvalue()[-1500:])


if __name__ == "__main__":
    unittest.main()
