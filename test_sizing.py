"""Offline tests for the sizing caps, tag format, and tag counter.

Run with:  python3 -m unittest test_sizing -v
No network, no API key, no venue access: everything here exercises the
pure arithmetic in strategy.py and the counter in trade.py.
"""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import strategy
import trade


class TestBasketShape(unittest.TestCase):
    def test_eight_initial_legs_all_massive_fx(self):
        self.assertEqual(len(strategy.INITIAL_LEGS), 8)
        for leg in strategy.INITIAL_LEGS:
            self.assertTrue(leg.symbol.endswith(".MASSIVE_FX"), leg.symbol)
            self.assertIn(leg.side, ("buy", "sell"))

    def test_each_clip_is_a_few_hundred_dollars(self):
        for leg in strategy.INITIAL_LEGS:
            self.assertGreaterEqual(leg.estimated_notional_usd, Decimal("300"))
            self.assertLessEqual(leg.estimated_notional_usd, Decimal("600"))

    def test_initial_total_is_mostly_cash(self):
        total = strategy.total_notional_usd(strategy.INITIAL_LEGS)
        # About 3.6% of the USD 100,000 starting equity, inside the
        # 4-5% design band's neighbourhood and far under the 6% cap.
        self.assertLess(total, strategy.REFERENCE_EQUITY_USD * Decimal("0.05"))
        self.assertGreater(total, strategy.REFERENCE_EQUITY_USD * Decimal("0.03"))

    def test_usd_legs_roughly_cancel(self):
        # A broad dollar move should mostly wash out: net USD exposure
        # is a small fraction of gross notional.
        net = abs(strategy.net_usd_leg_usd())
        gross = strategy.total_notional_usd(strategy.INITIAL_LEGS)
        self.assertLess(net, gross * Decimal("0.10"))

    def test_daily_clips_exist_for_four_days(self):
        self.assertEqual(sorted(strategy.DAILY_LEGS), [1, 2, 3, 4])
        for day in (1, 2, 3, 4):
            legs = strategy.plan_legs("daily", day)
            self.assertEqual(len(legs), 1)
            self.assertLessEqual(
                legs[0].estimated_notional_usd, Decimal("350")
            )

    def test_unknown_plan_and_day_rejected(self):
        with self.assertRaises(ValueError):
            strategy.plan_legs("weekly")
        with self.assertRaises(ValueError):
            strategy.plan_legs("daily", 9)


class TestCaps(unittest.TestCase):
    def test_plans_pass_caps_at_reference_equity(self):
        strategy.check_caps(strategy.INITIAL_LEGS, strategy.REFERENCE_EQUITY_USD)
        for day in (1, 2, 3, 4):
            strategy.check_caps(
                strategy.plan_legs("daily", day), strategy.REFERENCE_EQUITY_USD
            )

    def test_single_clip_cap_bites(self):
        big = strategy.Leg(
            "EUR-USD.MASSIVE_FX", "buy",
            Decimal("5000"), Decimal("4000"), Decimal("1.16"),
        )
        with self.assertRaises(ValueError):
            strategy.check_caps((big,), strategy.REFERENCE_EQUITY_USD)

    def test_plan_total_cap_bites(self):
        legs = tuple(
            strategy.Leg(
                f"EUR-USD.MASSIVE_FX", "buy",
                Decimal("900"), Decimal("750"), Decimal("1.16"),
            )
            for _ in range(8)
        )
        # Each clip is under 1% but the plan total is over 6%.
        with self.assertRaises(ValueError):
            strategy.check_caps(legs, strategy.REFERENCE_EQUITY_USD)

    def test_caps_scale_with_equity(self):
        # If equity somehow halved, the initial basket must be refused
        # rather than placed at the old size.
        with self.assertRaises(ValueError):
            strategy.check_caps(strategy.INITIAL_LEGS, Decimal("40000"))


class TestQuantityRounding(unittest.TestCase):
    def test_fallback_qty_used_without_price(self):
        leg = strategy.INITIAL_LEGS[0]
        qty = strategy.qty_for_target(leg, None, Decimal("1"), Decimal("1"))
        self.assertEqual(qty, leg.fallback_qty)

    def test_price_derived_qty_rounds_down_to_increment(self):
        leg = strategy.INITIAL_LEGS[0]  # target USD 450
        qty = strategy.qty_for_target(
            leg, Decimal("1.16"), Decimal("1"), Decimal("1")
        )
        self.assertEqual(qty, Decimal("387"))  # 450 / 1.16 = 387.9 -> 387
        self.assertLessEqual(qty * Decimal("1.16"), leg.target_notional_usd)

    def test_below_minimum_is_an_error_not_a_bump(self):
        with self.assertRaises(ValueError):
            strategy.round_qty(Decimal("0.4"), Decimal("1"), Decimal("1"))


class TestTagsAndCounter(unittest.TestCase):
    def test_tag_format(self):
        self.assertEqual(trade.make_tag("0123abcd", 7), "mf1.0123abcd.7")
        self.assertTrue(trade.TAG_RE.match("mf1.0123abcd.12"))
        with self.assertRaises(ValueError):
            trade.make_tag("XYZ", 1)
        with self.assertRaises(ValueError):
            trade.make_tag("0123abcd", 0)

    def test_counter_is_monotonic_and_persistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            counter = trade.Counter(path)
            tags = [
                counter.allocate("0123abcd", "EUR-USD.MASSIVE_FX", "buy"),
                counter.allocate("0123abcd", "GBP-USD.MASSIVE_FX", "buy"),
            ]
            self.assertEqual(tags, ["mf1.0123abcd.1", "mf1.0123abcd.2"])
            # A fresh process (new Counter over the same file) continues
            # the sequence instead of reusing a tag.
            reopened = trade.Counter(path)
            self.assertEqual(reopened.peek(), 3)
            self.assertEqual(
                reopened.allocate("0123abcd", "AUD-USD.MASSIVE_FX", "buy"),
                "mf1.0123abcd.3",
            )

    def test_counter_peek_does_not_consume(self):
        with tempfile.TemporaryDirectory() as tmp:
            counter = trade.Counter(Path(tmp) / "state.json")
            self.assertEqual(counter.peek(0), 1)
            self.assertEqual(counter.peek(1), 2)
            self.assertEqual(counter.peek(0), 1)


def _instrument(symbol, **overrides):
    record = {
        "symbol": symbol,
        "asset_class": "fx",
        "tradable": True,
        "close_only": False,
        "min_qty": "1",
        "qty_increment": "1",
    }
    record.update(overrides)
    return record


class TestBuildOrdersSkips(unittest.TestCase):
    """Legs that cannot or should not trade are skipped, never swapped."""

    def setUp(self):
        self.legs = strategy.INITIAL_LEGS
        self.instruments = {leg.symbol: _instrument(leg.symbol) for leg in self.legs}

    def test_all_tradable_legs_build_with_fallback_qty(self):
        orders = trade.build_orders(self.legs, self.instruments, Decimal("25"))
        self.assertEqual(len(orders), 8)
        for order in orders:
            self.assertEqual(order["qty"], order["leg"].fallback_qty)

    def test_missing_untradable_and_close_only_legs_skip(self):
        del self.instruments["EUR-USD.MASSIVE_FX"]
        self.instruments["GBP-USD.MASSIVE_FX"]["tradable"] = False
        self.instruments["AUD-USD.MASSIVE_FX"]["close_only"] = True
        orders = trade.build_orders(self.legs, self.instruments, Decimal("25"))
        symbols = {o["leg"].symbol for o in orders}
        self.assertEqual(len(orders), 5)
        self.assertNotIn("EUR-USD.MASSIVE_FX", symbols)
        self.assertNotIn("GBP-USD.MASSIVE_FX", symbols)
        self.assertNotIn("AUD-USD.MASSIVE_FX", symbols)

    def test_wide_spread_leg_skips_but_tight_spread_trades(self):
        # 1.1600 / 1.1700 is about 86 bps: over the 25 bps gate.
        self.instruments["EUR-USD.MASSIVE_FX"].update(bid="1.1600", ask="1.1700")
        # 1.3400 / 1.3402 is about 1.5 bps: inside the gate, and the
        # quoted price then drives the quantity (500 / 1.34 -> 373).
        self.instruments["GBP-USD.MASSIVE_FX"].update(bid="1.3400", ask="1.3402")
        orders = trade.build_orders(self.legs, self.instruments, Decimal("25"))
        by_symbol = {o["leg"].symbol: o for o in orders}
        self.assertNotIn("EUR-USD.MASSIVE_FX", by_symbol)
        self.assertEqual(by_symbol["GBP-USD.MASSIVE_FX"]["qty"], Decimal("373"))


if __name__ == "__main__":
    unittest.main()
