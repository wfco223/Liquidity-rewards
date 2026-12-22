"""What he owns, and the best thing to do with it.

Owner, 2026-12-21: "Okay I now own shares of something I want a quick
option on its own tab for shares I own for doing what is best with it".

READ-ONLY arithmetic: nothing here places, moves or cancels anything.
The buttons of the tab go through recorder/orders.py, one tap at a time.

There are three ways out of shares:

    rest   an exit order in the same market: an ask for shares he holds,
           a bid for shares he is short. It earns the reward while it
           waits, and it gets the better price when it fills.
    pair   for shares he is short in a race of two parties: an ask on the
           other party ("Another way of getting out is earning on the
           other side", 2026-12-21). When it fills he is short both, and
           at most one of them can win: short at P and at R, he keeps
           P + R - $1 whoever wins, the same as buying back at 1 - R. The
           exchange counts the two as one risk, so the money is free.
           Shares that he HOLDS have no such way: the other party bought
           too locks the price in, but both stay paid for to the end.
    now    trade at once with the best order of the other people. It
           gives up the spread and pays the exchange's taker fee, and the
           money is free at once.

Which of the two resting orders? The one with the more dollars a day:

    reward a day + fills a day x (dollars of the order - dollars at the
                                  middle of the book)

And that one, or leaving now? What one more day of it is worth, against
leaving now (tomorrow the same choice is there again):

    reward a day + fills a day x (dollars of the order - dollars now)
                 - dollars now x COC_DAY x the part of his money in use

At zero or more the order is the better one. Money in shares only costs
him something as far as his other money is in use: with most of it free,
leaving at a loss to free a little more buys nothing. "Dollars now" are
those of the whole book, order by order: the best one alone is often for
a few shares only.

When an order of his already takes the shares out, the same sums say if
another one would now be better: the book moves, and a side that earned
can stop.

The price of the exit order: the best price of its side, or one step
better. One step in front costs a step a share, one time; the orders
behind it then count for less, so its part of the reward can be much
larger. The other people can move too, so it is taken only when ONE DAY
of the added reward pays for the step.
"""

from __future__ import annotations

import math

from .spots import EPS, levels_of, own_estimates
from .value import COC_DAY

QTY_EPS = 0.005               # the exchange counts shares in hundredths
BETTER_DAY = 0.05             # an order that rests is not worth moving for less than this, in dollars a day
THIN = 0.1                    # a best order that takes less than this part of the shares is no way out
TAKER_FEE = 0.07              # x shares x price x (1 - price): what his own trades at once paid in October
                              # 2026 (49 of them). A review uses the number in the market's own record
OPENS = {"ask": "BUY_SHORT", "bid": "BUY_LONG"}       # an order there that does not name the shares he holds


def taker_fee(price: float, qty: float, coef: float = TAKER_FEE) -> float:
    return coef * qty * price * (1.0 - price)


def basis(net: float, fills: list[dict]) -> float | None:
    """The average price of the shares he has now, from his trades in this
    market, oldest first: {"side" ("bid": he bought), "qty", "price"}.
    None when these trades do not explain what he has (some are older than
    the record that was read): nothing is guessed."""
    if abs(net) < QTY_EPS:
        return None
    moved = [(f["qty"] if f["side"] == "bid" else -f["qty"], f["price"]) for f in fills]
    pos, first = net, None
    for i in range(len(moved) - 1, -1, -1):         # back to where he had nothing, or the other side
        before = pos - moved[i][0]
        if before * net <= QTY_EPS * abs(net):
            first, pos = i, before
            break
        pos = before
    if first is None:
        return None
    have, avg = (0.0 if abs(pos) < QTY_EPS else pos), 0.0
    for d, price in moved[first:]:
        after = have + d
        if abs(have) < QTY_EPS or have * d > 0:     # opens or adds
            avg = (avg * abs(have) + price * abs(d)) / (abs(have) + abs(d))
        elif after * have < 0:                      # through zero: the rest opened the other side at this price
            avg = price
        have = after
    return avg if abs(have - net) <= 2 * QTY_EPS else None


def exit_prices(own: list, other: list, tick: float, long: bool, paid: float | None) -> list[float]:
    """Where the exit order can rest: the best price of its side, then one
    step in front of it when there is room. With no order on its side: one
    step better than what he paid, or than the best price of the other
    side."""
    if own:
        first = own[0][0]
    else:
        near = [x for x in (paid, other[0][0] if other else None) if x is not None]
        if not near:
            return []
        steps = max(near) / tick if long else min(near) / tick
        first = (math.floor(steps + EPS) + 1 if long else math.ceil(steps - EPS) - 1) * tick
    out = []
    for i in range(2 if own else 1):
        p = round(first - i * tick if long else first + i * tick, 4)
        if not tick - EPS <= p <= 1.0 - tick + EPS:
            break
        if other and (p <= other[0][0] + EPS if long else p >= other[0][0] - EPS):
            break                                   # there it would trade at once
        out.append(p)
    return out


def with_one_more(bids: dict, asks: dict, tick: float, term: dict, his: list[dict], side: str,
                  price: float, qty: float) -> tuple[dict, float]:
    """One more order of his in this book: what it earns, and how much more
    all his orders here then earn a day (a new order in front takes a part
    of the reward of his own order behind it)."""
    base = sum(e["est_day"] for e in own_estimates(bids, asks, tick, term, his)) if his else 0.0
    mine = dict(bids if side == "bid" else asks)
    here = next((p for p in mine if abs(float(p) - price) < tick / 2), None)
    mine[f"{price:.4f}" if here is None else here] = str(qty + (0.0 if here is None else float(mine[here])))
    got = own_estimates(mine if side == "bid" else bids, asks if side == "bid" else mine, tick, term,
                        [*his, {"id": "new", "side": side, "price": price, "qty": qty}])
    return got[-1], sum(e["est_day"] for e in got) - base


def resting(bids: dict, asks: dict, tick: float, term: dict | None, his: list[dict], side: str, n: float,
            fills_day, average, paid: float | None = None) -> dict | None:
    """The order for `n` shares on `side`, at the best price there or one
    step in front of it: its price, its reward and its fill rate."""
    b, a = levels_of(bids, True), levels_of(asks, False)
    ask = side == "ask"
    own, other = (a, b) if ask else (b, a)
    prices = exit_prices(own, other, tick, ask, paid)
    if not prices or n < QTY_EPS:
        return None
    none = ({"est_day": 0.0, "why": "no reward program on this market"}, 0.0)
    tried = [(p, *(none if term is None else with_one_more(bids, asks, tick, term, his, side, p, n))) for p in prices]
    front = len(tried) > 1 and tried[1][2] - tried[0][2] >= tick * n - EPS
    p, e, _adds = tried[1 if front else 0]
    return {"side": side, "price": p, "qty": n, "est_day": e["est_day"], "why": e["why"], "front": front,
            "avg_day": average(side, p, n) if term is not None else None, "fill_day": fills_day(side, prices[0])}


def without(side: dict, orders: list[dict], tick: float) -> dict:
    """The book's side with these orders of his taken off."""
    out = {}
    for p, q in (side or {}).items():
        left = float(q) - sum(o["qty"] for o in orders if abs(o["price"] - float(p)) < tick / 2)
        if left >= QTY_EPS:
            out[p] = f"{left:g}" if left != float(q) else q
    return out


def sure(way: dict) -> float:
    """The reward that is counted: the lower of now and the six hours."""
    return way["est_day"] if way["avg_day"] is None else min(way["est_day"], way["avg_day"])


def at_once(other: list, blocks: list[dict], long: bool, tick: float, n: float, most: float, fee: float,
            paid: float | None) -> tuple[dict | None, float | None]:
    """A trade with the best order that is not his own: no more than it
    takes, and never worse than its price. And what `n` shares bring now
    through the whole book. `blocks`: his own orders on that side."""
    worth = (lambda p: p) if long else (lambda p: 1.0 - p)
    left = []
    for p, size in other:
        size -= sum(o["qty"] for o in blocks if abs(o["price"] - p) < tick / 2)
        if size >= QTY_EPS:
            left.append((p, size))
    if not left:
        return None, None
    all_usd, more = 0.0, n
    for p, size in left:
        take = min(more, size)
        all_usd += worth(p) * take - taker_fee(p, take, fee)
        more -= take
    p, size = left[0]
    can = round(min(max(most, 0.0), size), 2)
    cost = taker_fee(p, can, fee)
    way = [o for o in blocks if (o["price"] > p - EPS if long else o["price"] < p + EPS)]
    return {"side": "ask" if long else "bid", "price": p, "qty": can, "size": round(size, 2), "fee": cost,
            "usd": worth(p) * can - cost, "thin": size < THIN * n,
            "gain": None if paid is None else (worth(p) - worth(paid)) * can - cost,
            "in_way": [{k: o[k] for k in ("id", "side", "price", "qty")} for o in way]}, all_usd


def ways_out(net: float, bids: dict, asks: dict, tick: float, term: dict | None, his: list[dict],
             fills_day, average, paid: float | None = None, used: float = 0.0,
             fee: float = TAKER_FEE, pair: dict | None = None) -> dict:
    """The ways out of `net` shares (less than 0: he is short), and the
    best one.

    `bids`, `asks`   the live book as it is kept, {price text: size text};
    `his`            his orders in this market: id, side, price, qty, intent;
    `fills_day`      (side, price) -> fills a day of an order at the best price;
    `average`        (side, price, qty) -> the reward a day over the last six
                     hours, or None;
    `paid`           the average price of the shares, when it is known;
    `used`           the part of his money that is in shares, 0 to 1;
    `pair`           the market of the other party, the same things of it:
                     net, bids, asks, tick, term, his, fills_day, average.

    Dollars of a way out are what he then has back: for shares he is short,
    a dollar less the price."""
    long, q = net > 0, round(abs(net), 2)
    b, a = levels_of(bids, True), levels_of(asks, False)
    side = "ask" if long else "bid"
    pair = None if long else pair                   # only a short has this way

    def worth(p: float) -> float:
        return p if long else 1.0 - p

    # what is out already: short both parties is locked in, and his orders that rest take shares out when they fill
    locked = min(q, max(-pair["net"], 0.0)) if pair else 0.0
    there = [o for o in his if o["side"] == side]
    over = [o for o in pair["his"] if o["side"] == "ask"] if pair else []
    free = max(round(q - locked - sum(o["qty"] for o in there) - sum(o["qty"] for o in over), 2), 0.0)
    free = 0.0 if free < QTY_EPS else free
    held = sum(o["qty"] for o in there if o.get("intent") != OPENS[side])
    out = {"qty": q, "long": long, "side": side, "bid": b[0][0] if b else None, "ask": a[0][0] if a else None,
           "paid": paid, "free": free, "locked": round(locked, 2), "rest": None, "pair": None, "now": None,
           "best": "", "better": "", "edge_day": None}
    full = not free and bool(there or over)         # all are on order: what would a new order do in its place?
    n = free or max(round(q - locked, 2), QTY_EPS)  # the shares that the ways are compared on
    out["now"], now_usd = at_once(b if long else a, [o for o in his if o["side"] != side], long, tick, n, q - held, fee, paid)

    # the orders that can rest
    if full:
        bids, asks = (bids, without(asks, there, tick)) if long else (without(bids, there, tick), asks)
        his = [o for o in his if o["side"] != side]
    ways = {"rest": resting(bids, asks, tick, term, his, side, n, fills_day, average, paid)}
    if pair:
        orders = [o for o in pair["his"] if o["side"] != "ask"] if full else pair["his"]
        ways["pair"] = resting(pair["bids"], without(pair["asks"], over, pair["tick"]) if full else pair["asks"],
                               pair["tick"], pair["term"], orders, "ask", n, pair["fills_day"], pair["average"])
    ways = {k: w for k, w in ways.items() if w}
    for k, w in ways.items():                       # sold at R on the other party is bought back at 1 - R here
        p = w["price"] if k == "rest" else 1.0 - w["price"]
        w.update(usd=worth(p) * n, gain=None if paid is None else (worth(p) - worth(paid)) * n)
        out[k] = w
    if not ways:
        out["best"] = "now" if out["now"] and not out["now"]["thin"] else ""
        return out

    # the best of them: the reward, and the fills at its price against the middle of the book
    middle = worth((b[0][0] + a[0][0]) / 2) if b and a else next(iter(ways.values()))["usd"] / n
    day = {k: sure(w) + w["fill_day"] * (w["usd"] - middle * n) for k, w in ways.items()}
    best = out["best"] = max(ways, key=day.get)
    if full:
        has = sum(o["est_day"] for o in there + over)
        top = {"rest": out[side], "pair": min(map(float, pair["asks"]), default=None) if pair else None}
        for k, orders in (("rest", there), ("pair", over)):
            for o in orders:                        # an order behind the best price hardly fills: not counted
                if k in ways and top[k] is not None and abs(o["price"] - top[k]) < tick / 2:
                    has += ways[k]["fill_day"] * ((worth(o["price"]) if k == "rest" else o["price"]) - middle) * o["qty"]
        out["better"] = best if day[best] - has >= BETTER_DAY else ""

    # and that one, or a trade now
    if now_usd is not None:
        w = ways[best]
        out["money_day"] = now_usd * COC_DAY * min(max(used, 0.0), 1.0)
        out["edge_day"] = sure(w) + w["fill_day"] * (w["usd"] - now_usd) - out["money_day"]
        if out["edge_day"] < 0 and not out["now"]["thin"]:
            out["best"] = "now"
    return out
