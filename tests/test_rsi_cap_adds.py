"""The blow-off cap covers add-on buys too (Devon 2026-12-29).

Until then it fired only for a name not already held, so Arm A could top up a position at any RSI (LSCC at 91.1 on 2026-12-17).
The hold sleeve's own stricter add limit (HOLD_RSI_MAX) is unchanged. The harness is test_year_end_audit's: the real run_bot,
a fake broker, no network.

Run:  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ALPACA_API_KEY", "test-key-not-real")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret-not-real")

import alpaca_bot as bot  # noqa: E402
from test_arm_a_cold_review import pos  # noqa: E402
from test_year_end_audit import STRONG, at_target, sides, world  # noqa: E402

HELD = pos("AAA", 0.25, 20.0, 22.0)     # $5.50, up 10%: above basis+2% so an add is allowed, under the take profit
NEW = "BBB"                             # a name not held, offered by the gainers screen
# equity 225 = index core 112.50 + AAA 5.50 + cash 107. The bot derives the trade sleeve's value from equity less cash, so a
# smaller cash figure reads as a full sleeve and NOTHING buys, which would make every "skipped" test pass for the wrong reason.
ACCOUNT = {"cash": "107.00"}


class BlowOffCapCoversAdds(unittest.TestCase):
    def run_with(self, *, add_rsi=None, new_rsi=None, holds=None):
        """One cycle. `add_rsi` puts AAA in the account with a buy signal; `new_rsi` offers BBB as a new entry."""
        signals, positions, screen = {}, at_target(), []
        if add_rsi is not None:
            signals["AAA"] = dict(STRONG, rsi=add_rsi)
            positions = positions + [HELD]
        if new_rsi is not None:
            signals[NEW] = dict(STRONG, rsi=new_rsi)
            screen = [NEW]
        with world(positions, prices={"AAA": 22.0, NEW: 22.0}, signals=signals, holds=holds, account=ACCOUNT,
                   patches=(("fetch_day_gainers", lambda: list(screen)),)) as ns:
            bot.run_bot()
        self.assertEqual(sides(ns, "sell"), [], "these worlds hold nothing that should be sold")
        return sides(ns, "buy"), ns.out.getvalue()

    def test_an_add_into_a_blow_off_top_is_skipped(self):
        bought, out = self.run_with(add_rsi=91.1)
        self.assertEqual(bought, [])
        self.assertIn("SKIP AAA (RSI 91 > 78 - blow-off chase guard)", out)

    def test_control_an_add_under_the_cap_still_goes_through(self):
        self.assertEqual(self.run_with(add_rsi=77.7)[0], ["AAA"])

    def test_control_exactly_at_the_cap_still_adds(self):
        self.assertEqual(self.run_with(add_rsi=bot.RSI_ENTRY_MAX)[0], ["AAA"])

    def test_a_new_name_over_the_cap_is_still_skipped(self):
        self.assertEqual(self.run_with(new_rsi=91.1)[0], [])

    def test_control_a_new_name_under_the_cap_is_still_bought(self):
        self.assertEqual(self.run_with(new_rsi=60.0)[0], [NEW])

    def test_the_money_goes_to_the_next_name_that_passes(self):
        self.assertEqual(self.run_with(add_rsi=91.1, new_rsi=60.0)[0], [NEW])

    def test_hold_adds_keep_their_stricter_limit(self):
        ledger = {"AAA": {"ts": "2026-10-20T10:00", "basis": 20.0, "notional": 5.0, "peak": 22.0}}
        bought, out = self.run_with(add_rsi=75.0, holds=ledger)
        self.assertEqual(bought, [])
        self.assertIn("SKIP AAA hold-add (RSI 75 > 70)", out)
        self.assertEqual(self.run_with(add_rsi=65.0, holds=ledger)[0], ["AAA"])


if __name__ == "__main__":
    unittest.main()
