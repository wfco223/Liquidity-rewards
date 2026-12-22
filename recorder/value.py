"""What an order is worth: its reward less what its fills cost.

Owner, 2026-12-21: "Is there any way to make a model of the expected value
of the props to bring the most positive ev to the top?" And for the
earlier program, 2026-09-10: "expected value with fill odds and
considering the cost of capital tie up".

    expected value a day = reward a day - fills a day x the cost of a fill
    the cost of a fill   = shares x loss a share + money x COC_DAY x TIED_DAYS

READ-ONLY arithmetic: nothing here places, moves or cancels anything.

  reward a day   the page's own time-weighted average (recorder/spots.py).
  fills a day    how much of an order at the best price fills in a day.
                 Measured on paper orders in the recorded market data
                 (recorder/fills.py): one rate for each kind of market and
                 recent trading, and each side's own record on top.
  loss a share   what a filled share lost when it was traded out some
                 hours later. The same paper orders, with the owner's own
                 fills of 2026 as the first guess.
  tie-up         the owner's own cost of capital from September, 0.5% a
                 day of the money, for three days.

The numbers come from a small file that recorder/fills.py writes. One is
shipped with the code (fills.json); a newer one on the data branch takes
its place (recorder/main.py). A file that is not in order is not used.
"""

from __future__ import annotations

import json
import os

VERSION = 1               # of the file: raise it when recorder/fills.py counts in another way
OWN_K = 0.25              # the pooled rate counts as a quarter of a fill against a side's own record
COC_DAY = 0.005           # money tied up, a day (the owner's number, v3/focus.py FOCUS_COC_DAY)
TIED_DAYS = 3.0           # how long a fill ties it up: 1.4 to 1.9 days on average in his record of
                          # 2026, where a program worked the exits; longer by hand
CHEAP = 0.1001            # a 1-cent market where one share takes 10 cents or less
SEEN_MIN_H = 2.0          # with fewer hours of trades known, recent trading is "unknown"
WINDOW_H = 6.0            # "recent": this long
EVENT_GAP_S = 2.0         # trades this close together are one taker
STEPS = {"1c": ("cheap", "other"), "0.1c": ("none", "some", "busy", "unknown")}
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fills.json")


def step_of(tick: float) -> str:
    return "1c" if tick >= 0.005 else "0.1c"


def kind_of(step: str, money: float, events: int, seen_h: float) -> str:
    """The kind of order whose fill rate is taken. In the markets with a
    1-cent step what counts is the price: few people sell a contract that
    pays them 3 cents. In those with a 0.1-cent step it is the trading of
    the last hours. (Tested on hours the numbers were not made from.)"""
    if step == "1c":
        return "cheap" if money <= CHEAP else "other"
    if seen_h < SEEN_MIN_H:
        return "unknown"
    return "none" if events <= 0 else "some" if events <= 2 else "busy"


class Value:
    """The numbers of one file, and the sums made with them."""

    def __init__(self, j: dict):
        """Raises ValueError when the file is not in order."""
        try:
            if j["v"] != VERSION:
                raise ValueError(f"the file of fill numbers is version {str(j['v'])[:20]}, not {VERSION}")
            self.rate = {s: {k: self._num(j["rate"][s][k], 1e-6, 100.0) for k in kinds} for s, kinds in STEPS.items()}
            self.loss = {s: self._num(j["loss_c"][s], 0.0, 20.0) / 100.0 for s in STEPS}
            self.own = {str(k): (self._num(v[0], 0.0, 400.0), self._num(v[1], 0.0, 1e5))
                        for k, v in (j.get("own") or {}).items()}
            self.about = {k: self._num(j[k], 0.0, 1e15) for k in ("made_ms", "hours", "filled", "order_days")}
        except (KeyError, TypeError, IndexError, AttributeError) as e:
            raise ValueError(f"the file of fill numbers is not in order: {type(e).__name__} {e}") from None

    @staticmethod
    def _num(v, lo: float, hi: float) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"the file of fill numbers is not in order: {str(v)[:40]}")
        return float(v)

    def fills_day(self, slug: str, side: str, tick: float, money: float, events: int, seen_h: float) -> float:
        """How much of the order fills in a day, in whole orders."""
        step = step_of(tick)
        rate = self.rate[step][kind_of(step, money, events, seen_h)]
        days, filled = self.own.get(f"{slug}|{side}", (0.0, 0.0))
        return (OWN_K + filled) / (OWN_K / rate + days)

    def fill_cost(self, side: str, price: float, qty: float, tick: float) -> float:
        """Dollars, when all of the order fills. A share cannot lose more
        than was paid for it: half of that at the most is counted."""
        money = price if side == "bid" else 1.0 - price
        return qty * min(self.loss[step_of(tick)], money / 2.0) + qty * money * COC_DAY * TIED_DAYS

    def of(self, slug: str, side: str, price: float, qty: float, tick: float, events: int, seen_h: float) -> dict:
        money = price if side == "bid" else 1.0 - price
        fills = self.fills_day(slug, side, tick, money, events, seen_h)
        cost = self.fill_cost(side, price, qty, tick)
        return {"fill_day": round(fills, 4), "fill_cost": round(cost, 2), "risk_day": round(fills * cost, 4)}


def shipped() -> Value:
    """The numbers that came with the code."""
    with open(HERE, encoding="utf-8") as f:
        return Value(json.load(f))
