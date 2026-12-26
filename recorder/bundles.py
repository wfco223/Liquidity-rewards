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


def his_legs(orders: list[dict], net: float, paid: float | None, row: dict | None, slug: str, name: str, fill_cost) -> list[dict]:
    """What he has already in one market of the bundle: his asks that
    rest, and the shares that he is short. `orders`: his asks there. An
    ask that sells shares he holds takes no money, and its fill is no loss."""
    out = []
    if net < 0 and paid is not None:
        out.append({"s": slug, "name": name, "price": paid, "qty": -net, "money": -net * (1.0 - paid), "behind": 0, "reward": 0.0,
                    "fill_day": 0.0, "gain": 0.0, "on": 1.0, "his": "short"})
    for o in orders:
        tick = row["tick"] if row else 0.01
        off = o["price"] - row["price"] if row else 0.0
        fills = (row.get("fill_day") or 0.0) * place(tick, max(off, 0.0)) if row else 0.0
        out_of = o.get("intent") == "SELL_LONG"
        money = o["qty"] * (1.0 - o["price"])
        lost = 0.0 if out_of else max(fill_cost("ask", o["price"], o["qty"], tick) - money * COC_DAY * TIED_DAYS, 0.0)
        out.append({"s": slug, "name": name, "price": o["price"], "qty": o["qty"], "money": 0.0 if out_of else money,
                    "behind": 0, "reward": o["est_day"], "fill_day": fills, "gain": o["est_day"] - fills * lost,
                    "on": 0.0 if out_of else 1.0 - math.exp(-fills * TIED_DAYS), "his": "exit" if out_of else "ask"})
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
    """The money of the shares that he is short already is no cost of the
    bundle: it is held with it and without it."""
    return sum(x["gain"] for x in legs) - COC_DAY * (average_held(legs) - average_held([x for x in legs if x.get("his") == "short"]))


def best(options: dict[str, list[dict]], his: list[dict] = ()) -> list[dict]:
    """The asks to add to `his` for the highest EV together: one market at a time, until
    no change is better. From all of them, and from none: an ask that is
    not worth its money alone can be worth it beside the others."""
    every = {s: max(o, key=lambda x: x["gain"]) for s, o in options.items() if o}
    got = max((better(dict(start), options, his) for start in (every, {})), key=lambda x: ev([*his, *x]))
    return got if ev([*his, *got]) > ev(list(his)) else []


def better(pick: dict[str, dict], options: dict[str, list[dict]], his: list[dict]) -> list[dict]:
    for _ in range(10):
        moved = False
        for s, all_of in options.items():
            others = [*his, *(x for k, x in pick.items() if k != s)]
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
    legs = [x for x in legs if x.get("his") != "short"]                  # those are in `has`
    each: dict[str, float] = {}
    for x in legs:
        each[x["s"]] = each.get(x["s"], 0.0) + x["qty"] * (1.0 - x["price"])
    here = [x for x in has if negrisk.event_of(x[0]) == event]
    base = {w: sum(negrisk.loss(x, w) for x in here) for w in {"", *(x[0] for x in here), *(x["s"] for x in legs)}}
    now = max(0.0, *base.values())
    return max([0.0, *(base[s] + usd - now for s, usd in each.items())])


def build(by_size: dict[float, list[dict]], has: list[tuple], his: dict[str, list[dict]], owns: set[str],
          estimate, fill_cost) -> tuple[list[dict], list[dict]]:
    """The bundles, the ones with the most to add first, and the events of
    three outcomes or more where no bundle earns more than it costs, with
    what an ask on each outcome at its best price would do. `by_size`: the
    rows of spots.rows for each order size; `his`: his asks by market;
    `owns`: the markets where he holds shares.

    Owner, 2026-12-26: "if I already have an ask, that should be included
    since I'm already in the bundle". So his asks and the shares that he
    is short are in it as they are, and the page offers what to add."""
    events: dict[str, dict[str, list[dict]]] = {}
    groups, there, held = {}, {}, {}
    prices = {x[0]: (x[1], x[2]) for x in has}
    for size, rows in by_size.items():
        for r in rows:
            event = negrisk.event_of(r["s"])
            if event == r["s"] or r["side"] != "ask":
                continue                            # it is not known that only one can win
            groups[event] = (r["group"], r["name"].split(",")[0] if r["group"] == "States" else r["group"])
            net, paid = prices.get(r["s"], (0.0, None))
            if his.get(r["s"]) or net <= -1.0:
                there.setdefault(event, {}).setdefault(
                    r["s"], his_legs(his.get(r["s"], []), net if net <= -1.0 else 0.0, paid, r, r["s"], r["name"], fill_cost))
            elif r["s"] in owns:
                held.setdefault(event, {})[r["s"]] = r["name"]           # to sell them is on the Shares tab
            else:
                more = options_of(r, size, estimate, fill_cost)
                if more:
                    events.setdefault(event, {}).setdefault(r["s"], []).extend(more)
    out, no = [], []
    for event in {**events, **there}:
        options, mine = events.get(event, {}), [x for part in there.get(event, {}).values() for x in part]
        add = best(options, mine)
        if not add and len({x["s"] for x in mine}) < 2:
            every = [max((x for x in o if not x["behind"]), key=lambda x: x["money"], default=None) for o in options.values()]
            every = [x for x in every if x is not None]
            if len(every) > 2:
                no.append({"name": groups[event][1], "n": len(every), "reward": round(sum(x["reward"] for x in every), 4),
                           "ev": round(ev(every), 4)})
            continue
        legs = [*mine, *add]
        if len({x["s"] for x in legs}) < 2:
            continue
        shorts = [x for x in mine if x["his"] == "short"]
        money, part = average_held(legs) - average_held(shorts), sum(x["on"] * x["money"] for x in legs if x.get("his") != "short")
        for x in legs:                              # its part of the shared cost of the money
            x["share"] = COC_DAY * money * x["on"] * x["money"] / part if part and x.get("his") != "short" else 0.0
            x["ev"] = x["gain"] - x["share"]
        total = ev(legs)
        opens = [x for x in legs if x.get("his") not in ("short", "exit")]
        shares = [x for x in has if negrisk.event_of(x[0]) == event]
        fills = [negrisk.leg(x["s"], -x["qty"], x["price"]) for x in legs if x.get("his") != "short"]
        out.append({"event": event, "group": groups[event][0], "name": groups[event][1], "ev": round(total, 4),
                    "adds": round(total - ev(mine), 4), "n": len({x["s"] for x in legs}),
                    "reward": round(sum(x["reward"] for x in legs), 4), "money": round(most(legs, has, event), 2),
                    "alone": round(sum(x["money"] for x in opens), 2), "all": round(negrisk.held([*shares, *fills]), 2),
                    "yours": sorted(held.get(event, {}).values()),
                    "legs": [{"his": x.get("his", ""), **{k: (round(x[k], 4) if isinstance(x[k], float) else x[k])
                              for k in ("s", "name", "price", "qty", "money", "reward", "ev", "fill_day", "behind", "share")}} for x in legs]})
    return sorted(out, key=lambda b: (-b["adds"], -b["ev"])), sorted(no, key=lambda b: -b["ev"])
