"""Negative risk: the money that one event holds, not each market alone.

Owner, 2026-12-26: "I can't tell if any negative risk is being taken into
account."

READ-ONLY arithmetic: nothing here places, moves or cancels anything.

In an event where at most one outcome can win, the losses of its markets
cannot all come at once. Short two parties at P and at R, he can lose on
one of them only. The exchange then holds the most that he can lose in
the event, not the sum of the markets (its margin followed this sum to
1.2% on 2026-09-29, against 7.9% for the markets one by one; the rules
are those of v3/risk.py).

    held = the largest loss over all the results: each market of the event
           wins in turn, or none of them. Never less than 0.

What it does and does not do: it saves on SHORTS in two or more markets
of an event, and on a short beside a long in the same market. Several
LONGS in an event save nothing: all of them can lose.

A resting order gets no credit for what it could gain, because it does
not have to fill. Only events known to be exclusive are added up; every
other market stands alone.
"""

from __future__ import annotations

EXCLUSIVE = ("pvwc-usp-", "ewc-usp-", "enwc-uspres-nom-", "paccc-usho-", "usgubewc-usgub-", "ussewc-usse-")
SHOW = 0.5                    # dollars: a smaller difference is not worth a line on the page


def event_of(slug: str) -> str:
    """The event of a market; the market itself when it is not known that
    only one outcome of its event can win."""
    return slug.rsplit("-", 1)[0] if slug.startswith(EXCLUSIVE) else slug


def leg(slug: str, qty: float, price: float, sure: bool = True) -> tuple:
    """`qty` shares bought (more than 0) or sold (less than 0) at `price`.
    `sure`: he has them; False for an order that rests."""
    return slug, qty, price, sure


def loss(one: tuple, winner: str) -> float:
    slug, qty, price, sure = one
    got = qty * price - (qty if slug == winner else 0.0)      # what was paid, less what the result pays; the same for a short
    return got if sure else max(got, 0.0)


def held(legs: list[tuple], alone: bool = False) -> float:
    """The money that these take. `alone`: each market by itself, so
    without negative risk."""
    events: dict[str, list[tuple]] = {}
    for one in legs:
        events.setdefault(one[0] if alone else event_of(one[0]), []).append(one)
    return sum(max(0.0, *(sum(loss(x, w) for x in part) for w in {"", *(x[0] for x in part)}))
               for part in events.values())


def fill(has: list[tuple], slug: str, side: str, price: float, qty: float) -> dict:
    """What the fill of one order takes of his free money: `take` with
    negative risk (less than 0: it brings money back), `alone` without."""
    has = [x for x in has if event_of(x[0]) == event_of(slug)]
    more = [*has, leg(slug, qty if side == "bid" else -qty, price)]
    here = [x for x in has if x[0] == slug]
    take, alone = held(more) - held(has), held([*here, more[-1]]) - held(here)
    net = sum(x[1] for x in here)
    if net * more[-1][1] < 0 and abs(net) >= qty - 0.005:       # it takes shares out here: its money comes back in any case
        alone = take
    return {"take": round(take, 2), "alone": round(alone, 2)}


def matters(got: dict) -> bool:
    return got["alone"] - got["take"] >= SHOW


def book(has: list[tuple], orders: list[dict]) -> dict:
    """All that he has and has on order: the money that is held now, and
    the most when every order fills, each with what negative risk saves."""
    all_of = [*has, *(leg(o["s"], o["qty"] if o["side"] == "bid" else -o["qty"], o["price"], False) for o in orders)]
    now, most = held(has), held(all_of)
    return {"now": round(now, 2), "now_saves": round(held(has, True) - now, 2),
            "most": round(most, 2), "most_saves": round(held(all_of, True) - most, 2)}
