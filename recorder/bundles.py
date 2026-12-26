"""Negative risk bundles: asks in one event that share the same money.

Owner, 2026-12-26: "can you make negative risk bundles that earn the
maximum amount and use that when doing the ev calculation since those
orders share collateral".

READ-ONLY arithmetic: nothing here places, moves or cancels anything.

At most one outcome of an event can win, so of asks on many of them only
one can lose. Whichever of them fill, and in whatever order, the money
that is held is never more than that of the ONE ask that needs the most:

    the first fill takes its shares x ($1 - its price)
    each other fill gives its shares x its price back, and can only bring
    the total to what that other ask would take alone

So with $50 there can be a $50 ask on each outcome. Bids have no bundle:
all of them can lose.

    EV of a bundle = the reward of all its asks
                     - fills a day x what the shares of a fill lose
                     - the cost of the money, counted ONE time for all

The money of an ask alone costs money x COC_DAY for TIED_DAYS after each
fill (recorder/value.py). For a bundle it is COC_DAY x the average money
held: each ask is filled and still held with the chance
1 - exp(-fills a day x TIED_DAYS), and those that are held share.

The maximum: for each outcome the order size and the price (the best one,
or some steps behind it) with the best result, or no ask at all; an ask that adds nothing is left out. More asks never need
more money than the largest one, so each is judged on what it adds.
"""

from __future__ import annotations

import math

from . import negrisk
from .value import COC_DAY, TIED_DAYS, place

LEAST_DAY = 0.005             # an ask that adds less than half a cent a day is left out
STEPS = 3                     # so many steps behind the best price are tried


def options_of(row: dict, size: float, estimate, fill_cost) -> list[dict]:
    """The asks of `size` dollars in one market, from its row of
    recorder/spots.py: at the best price, and up to STEPS steps behind it.
    Behind it an order earns less (the discount), and it fills less often
    (value.place). What each brings a day, before the cost of the money.

    `estimate` (slug, side, price, qty) -> dollars a day in the book now;
    `fill_cost` (side, price, qty, tick) -> dollars when all of it fills.
    The reward is the lower of now and the six hours; behind the best
    price, the same part of it as in the book now."""
    if row["side"] != "ask" or row["kind"] != "pays" or row.get("risk_day") is None:
        return []
    sure = row["est_day"] if row.get("avg_6h") is None else min(row["est_day"], row["avg_6h"])
    out, tick = [], row["tick"]
    for i in range(STEPS + 1):
        price = round(row["price"] + i * tick, 4)
        if price > 1.0 - tick + 1e-9:
            break
        qty = math.floor(size / (1.0 - price) * 100.0) / 100.0
        now = row["est_day"] if not i else estimate(row["s"], "ask", price, qty)
        if now <= 0 or row["est_day"] <= 0:
            continue
        reward, money = sure * now / row["est_day"], qty * (1.0 - price)
        fills = row["fill_day"] * place(tick, i * tick)
        lost = max(fill_cost("ask", price, qty, tick) - money * COC_DAY * TIED_DAYS, 0.0)       # the shares only
        out.append({"s": row["s"], "name": row["name"], "price": price, "qty": qty, "money": money, "behind": i,
                    "reward": reward, "fill_day": fills, "gain": reward - fills * lost, "on": 1.0 - math.exp(-fills * TIED_DAYS)})
    return out


def average_held(legs: list[dict]) -> float:
    """The money that is held on average: the most shares of those that
    are filled, less what all of them were sold for."""
    out, none = 0.0, 1.0
    for x in sorted(legs, key=lambda x: -x["qty"]):
        out += none * x["on"] * x["qty"]
        none *= 1.0 - x["on"]
    return max(out - sum(x["on"] * x["qty"] * x["price"] for x in legs), 0.0)


def ev(legs: list[dict]) -> float:
    return sum(x["gain"] for x in legs) - COC_DAY * average_held(legs)


def best(options: dict[str, list[dict]]) -> list[dict]:
    """The asks with the highest EV together: one market at a time, until
    no change is better. From all of them, and from none: an ask that is
    not worth its money alone can be worth it beside the others."""
    every = {s: max(o, key=lambda x: x["gain"]) for s, o in options.items() if o}
    got = max((better(dict(start), options) for start in (every, {})), key=ev)
    return got if ev(got) > 0 else []


def better(pick: dict[str, dict], options: dict[str, list[dict]]) -> list[dict]:
    for _ in range(10):
        moved = False
        for s, all_of in options.items():
            others = [x for k, x in pick.items() if k != s]
            base = ev(others)
            top = max(all_of, key=lambda x: ev([*others, x]), default=None)
            if top is not None and ev([*others, top]) - base < LEAST_DAY:
                top = None
            if pick.get(s) is not top:
                moved = True
                pick.pop(s, None)
                if top is not None:
                    pick[s] = top
        if not moved:
            break
    return sorted(pick.values(), key=lambda x: -x["gain"])


def most(legs: list[dict], has: list[tuple], event: str) -> float:
    """The most of his free money that any of the fills can take, beside
    the shares that he has in the event."""
    here = [x for x in has if negrisk.event_of(x[0]) == event]
    base = {w: sum(negrisk.loss(x, w) for x in here) for w in {"", *(x[0] for x in here), *(x["s"] for x in legs)}}
    now = max(0.0, *base.values())
    return max([0.0, *(base[x["s"]] + x["money"] - now for x in legs)])


def build(by_size: dict[float, list[dict]], has: list[tuple], in_already: set[str], estimate, fill_cost) -> tuple[list[dict], list[dict]]:
    """The bundles, the best first, and the events of three outcomes or
    more where no bundle earns more than it costs, with what an ask on
    each outcome at its best price would do. `by_size`: the rows of spots.rows for
    each order size; `in_already`: markets where he has an ask or shares."""
    events: dict[str, dict[str, list[dict]]] = {}
    groups, skip = {}, {}
    for size, rows in by_size.items():
        for r in rows:
            event = negrisk.event_of(r["s"])
            if event == r["s"]:
                continue                            # it is not known that only one can win
            groups[event] = (r["group"], r["name"].split(",")[0] if r["group"] == "States" else r["group"])
            if r["s"] in in_already:
                skip.setdefault(event, {})[r["s"]] = r["name"]
                continue
            more = options_of(r, size, estimate, fill_cost)
            if more:
                events.setdefault(event, {}).setdefault(r["s"], []).extend(more)
    out, no = [], []
    for event, options in events.items():
        legs = best(options)
        if len(legs) < 2:
            every = [max((x for x in o if not x["behind"]), key=lambda x: x["money"], default=None) for o in options.values()]
            every = [x for x in every if x is not None]
            if len(every) > 2:
                no.append({"name": groups[event][1], "n": len(every), "reward": round(sum(x["reward"] for x in every), 4),
                           "ev": round(ev(every), 4)})
            continue
        held, total = average_held(legs), ev(legs)
        part = sum(x["on"] * x["money"] for x in legs)
        for x in legs:                              # its part of the shared cost of the money
            x["share"] = COC_DAY * held * (x["on"] * x["money"] / part if part else 0.0)
            x["ev"] = x["gain"] - x["share"]
        out.append({"event": event, "group": groups[event][0], "name": groups[event][1], "ev": round(total, 4),
                    "reward": round(sum(x["reward"] for x in legs), 4), "money": round(most(legs, has, event), 2),
                    "alone": round(sum(x["money"] for x in legs), 2),
                    "all": round(negrisk.held([negrisk.leg(x["s"], -x["qty"], x["price"]) for x in legs]), 2),
                    "yours": sorted(skip.get(event, {}).values()),
                    "legs": [{k: (round(x[k], 4) if isinstance(x[k], float) else x[k])
                              for k in ("s", "name", "price", "qty", "money", "reward", "ev", "fill_day", "behind", "share")} for x in legs]})
    return sorted(out, key=lambda b: -b["ev"]), sorted(no, key=lambda b: -b["ev"])
