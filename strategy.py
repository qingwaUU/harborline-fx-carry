"""Harborline FX Carry -- sizing plan for the predicted.gg forex week.

Strategy in one line: stay mostly in cash, hold a tiny diversified basket
of major FX pairs for the whole week, and let the gamma=10 MPPM scoring
punish everyone who sized up.

Why tiny?  The race is scored by annualized MPPM with gamma = 10 over five
trading-day splits.  At that risk aversion the variance term dominates:
expected score falls roughly with the square of position size, while any
carry or drift edge over five days grows only linearly and is close to
zero for major pairs.  A 100%-notional book has a daily equity sigma of
roughly 0.3-0.5%; a ~3.6%-notional basket has a daily sigma near 0.02%.
The big book needs luck to finish above the cash-par floor (MPPM > 0);
the small basket only needs its small carry/drift tilt to beat roughly a
dollar of spread cost.  Liquidation (score floor -100) is unreachable at
this size with 5% major-pair margin.

Why not even smaller?  Paid places require MPPM > 0, so a book so small
that spread cost guarantees a negative score is also wrong.  Each clip is
sized to roughly USD 350-500 of notional: large enough that a modest
favourable move or overnight financing credit clears the spread, small
enough that a bad week costs tens of dollars, not thousands.

Direction: the USD legs roughly cancel.  Long EUR, GBP and AUD against
the dollar is balanced by long USD against JPY, CAD and CHF, so a broad
dollar move mostly washes out.  The two crosses trim concentration rather
than add to it: long EUR-GBP and short EUR-JPY keep net EUR exposure
near one clip instead of three.  The residual tilt is mildly long EUR
and AUD, the two legs most likely to earn rather than pay overnight
financing in this basket.

This module is pure data plus arithmetic.  It performs no network or
file I/O, so the caps can be unit-tested offline.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN


@dataclass(frozen=True)
class Leg:
    """One planned clip.

    ``target_notional_usd`` is the intended USD notional.  ``fallback_qty``
    is the base-currency quantity used when the venue response carries no
    usable price (predicted.gg serves no quote endpoint, so this is the
    normal path).  ``approx_usd_per_unit`` is a deliberately rough
    conversion used only to estimate notional for the safety caps; it is
    never used to price an order.
    """

    symbol: str
    side: str  # "buy" (long base) or "sell" (short base)
    target_notional_usd: Decimal
    fallback_qty: Decimal
    approx_usd_per_unit: Decimal

    @property
    def estimated_notional_usd(self) -> Decimal:
        return self.fallback_qty * self.approx_usd_per_unit


# Initial basket: eight clips, about USD 3,650 gross on USD 100,000 equity
# (about 3.6%).  Every clip is far below the venue's 25%-of-equity
# single-order cap and below this repo's own 1% single-clip cap.
INITIAL_LEGS = (
    Leg("EUR-USD.MASSIVE_FX", "buy", Decimal("450"), Decimal("375"), Decimal("1.16")),
    Leg("GBP-USD.MASSIVE_FX", "buy", Decimal("500"), Decimal("375"), Decimal("1.34")),
    Leg("AUD-USD.MASSIVE_FX", "buy", Decimal("500"), Decimal("750"), Decimal("0.66")),
    Leg("USD-JPY.MASSIVE_FX", "buy", Decimal("500"), Decimal("500"), Decimal("1.00")),
    Leg("USD-CAD.MASSIVE_FX", "buy", Decimal("500"), Decimal("500"), Decimal("1.00")),
    Leg("USD-CHF.MASSIVE_FX", "buy", Decimal("500"), Decimal("500"), Decimal("1.00")),
    Leg("EUR-GBP.MASSIVE_FX", "buy", Decimal("350"), Decimal("300"), Decimal("1.16")),
    Leg("EUR-JPY.MASSIVE_FX", "sell", Decimal("350"), Decimal("300"), Decimal("1.16")),
)

# One small clip per later trading day.  Adds and trims alternate so gross
# exposure stays in the same few-percent band while the fill count climbs
# from 8 to 12, clearing the >=10 window-fill gate with margin.  Trims
# also bank part of a leg that has had several days to move, which suits
# a variance-punishing score better than pyramiding.
#
# Day mapping for this race (initial basket on Mon 28 Dec 2026):
#   day 1 = Tue 29 Dec, day 2 = Wed 30 Dec, day 3 = Thu 31 Dec
#   (before the 17:00 New York close into the New Year shutdown),
#   day 4 = Mon 4 Jan 2027, well before the 16:55 order cutoff.
# The day-4 clip is a trim, so the book ends the week smaller than it
# started rather than carrying a fresh clip into the final mark.
DAILY_LEGS = {
    1: Leg("AUD-USD.MASSIVE_FX", "buy", Decimal("300"), Decimal("450"), Decimal("0.66")),
    2: Leg("USD-JPY.MASSIVE_FX", "sell", Decimal("250"), Decimal("250"), Decimal("1.00")),
    3: Leg("EUR-USD.MASSIVE_FX", "buy", Decimal("250"), Decimal("200"), Decimal("1.16")),
    4: Leg("GBP-USD.MASSIVE_FX", "sell", Decimal("250"), Decimal("200"), Decimal("1.34")),
}

# Hard caps enforced by trade.py before any order is sent.
MAX_SINGLE_FRACTION = Decimal("0.01")  # one clip <= 1% of equity
MAX_PLAN_FRACTION = Decimal("0.06")    # one plan run <= 6% of equity
REFERENCE_EQUITY_USD = Decimal("100000")


def plan_legs(plan: str, day: int = 1) -> tuple:
    """Return the legs for ``initial`` or for one ``daily`` clip."""
    if plan == "initial":
        return INITIAL_LEGS
    if plan == "daily":
        if day not in DAILY_LEGS:
            raise ValueError(f"daily day must be one of {sorted(DAILY_LEGS)}, got {day}")
        return (DAILY_LEGS[day],)
    raise ValueError(f"unknown plan {plan!r}; expected 'initial' or 'daily'")


def total_notional_usd(legs) -> Decimal:
    return sum((leg.estimated_notional_usd for leg in legs), Decimal("0"))


def check_caps(legs, equity_usd: Decimal) -> None:
    """Raise ValueError if a plan breaches the single-clip or plan cap."""
    if equity_usd <= 0:
        raise ValueError(f"equity must be positive, got {equity_usd}")
    for leg in legs:
        if leg.estimated_notional_usd > equity_usd * MAX_SINGLE_FRACTION:
            raise ValueError(
                f"{leg.symbol} clip {leg.estimated_notional_usd} USD exceeds "
                f"1% of equity {equity_usd}"
            )
    total = total_notional_usd(legs)
    if total > equity_usd * MAX_PLAN_FRACTION:
        raise ValueError(
            f"plan total {total} USD exceeds 6% of equity {equity_usd}"
        )


def round_qty(qty: Decimal, min_qty: Decimal, qty_increment: Decimal) -> Decimal:
    """Round ``qty`` down to the venue increment and enforce the minimum.

    Rounding down (never up) keeps a price-derived quantity inside the
    notional caps.  A result below ``min_qty`` is an error, not a silent
    bump up, because bumping could breach a cap the caller just checked.
    """
    if qty_increment > 0:
        steps = (qty / qty_increment).to_integral_value(rounding=ROUND_DOWN)
        qty = steps * qty_increment
    if qty < min_qty:
        raise ValueError(f"quantity {qty} below venue minimum {min_qty}")
    return qty


def qty_for_target(leg: Leg, usd_per_unit, min_qty: Decimal,
                   qty_increment: Decimal) -> Decimal:
    """Quantity for a leg, from a live price if one is available.

    ``usd_per_unit`` is the USD value of one unit of base currency, or
    None when the venue response has no price fields (the normal case:
    predicted.gg serves no quote endpoint).  Without a price the
    conservative fallback quantity from the table is used.
    """
    if usd_per_unit is None or usd_per_unit <= 0:
        qty = leg.fallback_qty
    else:
        qty = leg.target_notional_usd / usd_per_unit
    return round_qty(qty, min_qty, qty_increment)


def net_usd_leg_usd(legs=INITIAL_LEGS) -> Decimal:
    """Signed USD exposure of the USD-quoted / USD-base legs, in USD.

    Long EUR-USD is short USD; long USD-JPY is long USD.  The crosses
    carry no direct USD leg.  A value near zero means a broad dollar
    move roughly cancels across the basket.
    """
    net = Decimal("0")
    for leg in legs:
        base, _, rest = leg.symbol.partition("-")
        quote = rest.split(".")[0]
        sign = Decimal("1") if leg.side == "buy" else Decimal("-1")
        if base == "USD":
            net += sign * leg.estimated_notional_usd
        elif quote == "USD":
            net -= sign * leg.estimated_notional_usd
    return net
