"""What his orders earn less than before, and what he can do about it.

Owner, 2026-12-22: "Can you have a recommended tab on the website, that
the site opens to, with how to fix drops or if it's something that can't
really be fixed an explanation".

READ-ONLY arithmetic: nothing here places, moves or cancels anything. The
buttons of the tab go through recorder/orders.py, one tap at a time.

BEFORE is the best quarter of an hour of the last six hours, the widest
place of the picture on his Lock Screen (recorder/mine.py, best_quarter).
NOW is the book as it stands. A side of a market has a row when it earned
MIN_DAY more then, or when an order on it earns nothing. The rule of the
reward program says why, and the sums of the other tabs say what helps:

    fill    a side is under the Target Size, so nobody is paid: an order
            that fills it up, and SPARE of the target more, so that the
            next small change does not stop it again. It can be the OTHER
            side: on 2026-12-22 at 9:30 AM his ask in Virginia stopped
            because the bids were 13.5 shares short;
    move    his price is behind the best one, or farther from the midpoint
            than the Max Spread: the same shares at a better price;
    more    other people came in at his price, and the reward for the side
            stays the same: more shares there;
    again   his order is gone: the same shares again;
    exit    his order filled, and no order takes the shares out yet: the
            best way out of the Shares tab.

One is proposed when all his orders in the market then earn more than now,
after what the fills of the new order cost (recorder/value.py): BETTER_DAY
or more for an order that almost never fills, WORTH_DAY or more for one
that can, and then its fills must cost less than HALF of what it brings.
Else the row says why nothing helps, and what to do with the order: leave
it while it earns more than its fills cost; wait where nobody is paid now,
but the market paid half of the last six hours or more; else cancel it,
because an order that earns nothing can still fill.

THE LEAST RISK (owner, the same day: "wouldn't it be smarter to put the
extra shares far away from the midpoint so they are less likely to get
snatched up. In general the fixes should be done in a way that adds the
least amount of risk"). The risk of an order is what its fills cost, and
that depends on its place in the line (value.PLACE):

    fill    the shares only have to COUNT, so they rest near the limit of
            the Max Spread, SAFE inside it, and never at the best price.
            There they earn nothing and almost never fill; at the best
            price they would earn too, and be the first to go. In the
            recorded books an order SAFE inside
            the limit still counted 97.8% of the next 24 hours, one at the
            limit 95.1%, and nearer to the best price was hardly better;
    move, more, again
            of the ways that bring back what it earned before, or else at
            least HALF of the most that can be had, the one whose fills
            cost least. For more shares: the fewest that do it.

NOT NEEDED (owner, the same day, of support orders on sides that have
enough shares without them: "add situations like that in the recommended
tab to cancel"). An order that only holds the Target Size earns nothing
itself. When the other orders held the size for ALONE_S without a gap, and
hold SPARE more than it now, the tab proposes to cancel it. In 42 hours of
recorded books, state sides like that were short for 2.5% of the next six
hours (3,595 cases). One order a side at a time: two can each be spare
alone and not together.
"""

from __future__ import annotations

import math

from .shares import BETTER_DAY, QTY_EPS, without
from .spots import EPS, FAR_W, in_band, levels_of, own_estimates
from .value import place
from .words import cents, count, usd

MIN_DAY = 0.05                # a side that earns this much less has a row, in dollars a day
WORTH_DAY = 0.10              # what a fix that can fill must bring after its fills. On the morning of 2026-12-22 the tab
                              # wanted 9 shares more for 6 cents a day, and 73 for 36 cents with 29 cents of fills
FULL = 0.8                    # at this part of what it earned before, it earns again
IDLE_S = 60.0                 # an order that earns nothing for this long has stopped
SPARE = 0.1
SAFE = 0.005                  # extra shares rest this far inside the limit, in dollars: the midpoint moves
HALF = 0.5
RARE = 0.05                   # an order that fills less often than this part of one at the best price "almost never" fills
STEPS = 12                    # how far behind the best price a place is looked for, in price steps
SIZES = 20                    # more shares are tried in this many parts of the order that he has
ALONE_S = 3 * 3600.0          # a support order is not needed after this long without a need for it
COMES_BACK = 0.5
STARTS = 2                    # a market that began to pay this many times in the last hour "starts and stops"
DAY_S = 86400.0
WORN_DAY = 0.01               # an old order that costs this much more a day than it earns
CLOSING = ("SELL_LONG", "SELL_SHORT")      # an order that takes shares out: its fill is no cost, and it is not cancelled
OTHER = {"bid": "ask", "ask": "bid"}
AN = {"bid": "a bid", "ask": "an ask"}


def now_of(m: dict) -> dict:
    """Both sides of the book as the rule of the program sees them: the
    best prices, the midpoint, the shares that count, and what is missing
    to the Target Size."""
    lv = {"bid": levels_of(m["bids"], True), "ask": levels_of(m["asks"], False)}
    out = {"best": {k: v[0][0] if v else None for k, v in lv.items()}, "mid": None, "have": {}, "short": {}}
    if all(lv.values()):
        mid = out["mid"] = (lv["bid"][0][0] + lv["ask"][0][0]) / 2
        for k, v in lv.items():
            out["have"][k] = sum(q for _p, q in in_band(v, mid, m["term"].get("max_spread") or 0.0))
            if out["have"][k] < m["term"]["target"] - EPS:
                out["short"][k] = m["term"]["target"] - out["have"][k]
    return out


def earns_with(m: dict, add: list[dict], off: tuple = ()) -> tuple[float, list[dict], float]:
    """What all his orders in this market would earn a day with the orders
    `add` in the book and his orders `off` out of it, what each new one
    would earn, and the first number again, made sure (`sure`)."""
    tick, books = m["tick"], {}
    for side, key in (("bid", "bids"), ("ask", "asks")):
        book = books[side] = dict(without(m[key], [o for o in off if o["side"] == side], m["tick"]))
        for o in add:
            if o["side"] == side:
                here = next((p for p in book if abs(float(p) - o["price"]) < tick / 2), f"{o['price']:.4f}")
                book[here] = str(o["qty"] + float(book.get(here, 0.0)))
    his = [o for o in m["his"] if all(o["id"] != x["id"] for x in off)]
    got = own_estimates(books["bid"], books["ask"], tick, m["term"],
                        [*his, *({"id": f"new {i}", **o} for i, o in enumerate(add))])
    kept, new = got[:len(his)], got[len(his):]
    return (sum(e["est_day"] for e in got), new,
            sum(sure(m, o, e["est_day"]) for o, e in zip(his, kept)) + sum(e["est_day"] for e in new))


def sure(m: dict, o: dict, est: float) -> float:
    """An order of his that nobody is paid for now, and `est` when the
    market pays again: no more than it earned in the last hours while the
    market paid. Other people's orders come back then too. On 2026-12-22
    Illinois, Democrat was paid 10% of the time after 9 AM: his bid would
    have 23% of the side on the book of the other minutes, and it had 16%."""
    if o["est_day"] > 0 or est <= 0:
        return est
    was = m["while_paid"](o)
    return est if was is None else min(est, was)


def best_of(m: dict, side: str, off: tuple = ()) -> float | None:
    """The best price of one side, his orders `off` taken away."""
    levels = levels_of(without(m["bids" if side == "bid" else "asks"], [o for o in off if o["side"] == side], m["tick"]), side == "bid")
    return levels[0][0] if levels else None


def fills_cost(m: dict, o: dict, best: float | None) -> float:
    """What the fills of this order cost a day, at its place in the line."""
    behind = 0.0 if best is None else best - o["price"] if o["side"] == "bid" else o["price"] - best
    return (m["fills_day"](o["side"], o["price"]) * place(m["tick"], behind)
            * m["fill_cost"](o["side"], o["price"], o["qty"]))


def offer(m: dict, add: list[dict], off: tuple = ()) -> dict:
    """These orders as a proposal, in the place of his orders `off`:
    dollars a day more (`now`: by the book now, `gain`: made sure), what
    their fills cost a day more, and the money that they take."""
    total, new, safe = earns_with(m, add, off)
    before = sum(o["est_day"] for o in m["his"])
    best = {o["side"]: best_of(m, o["side"], off) for o in add}
    return {"add": add, "off": off, "gain": safe - before, "now": total - before, "est": sum(e["est_day"] for e in new),
            "risk": sum(fills_cost(m, o, best[o["side"]]) for o in add) - sum(fills_cost(m, o, best_of(m, o["side"])) for o in off),
            "rare": all(best[o["side"]] is not None and place(m["tick"], abs(o["price"] - best[o["side"]])) <= RARE for o in add),
            "money": sum(o["qty"] * (o["price"] if o["side"] == "bid" else 1.0 - o["price"]) for o in add)}


def far_price(m: dict, v: dict, side: str) -> float:
    """Where shares count for the Target Size and are the last to be taken:
    SAFE inside the limit of the Max Spread, and never in front of the best
    price."""
    tick, edge = m["tick"], max((m["term"].get("max_spread") or 1.0) - SAFE, SAFE)
    if side == "bid":
        return round(min(max(math.ceil((v["mid"] - edge) / tick - EPS), 1) * tick, v["best"][side]), 4)
    return round(max(min(math.floor((v["mid"] + edge) / tick + EPS), round(1.0 / tick) - 1) * tick, v["best"][side]), 4)


def fill_up(m: dict, v: dict, sides) -> dict | None:
    """An order on each of these sides that brings it to the Target Size
    and SPARE of it more, near the limit. An order of his that was put
    there for this, and that the midpoint has left outside the limit, moves
    instead. None where the best price itself is outside the limit."""
    limit, add, off = m["term"].get("max_spread") or 0.0, [], []
    for side in sides:
        if limit and abs(v["best"][side] - v["mid"]) > limit + EPS:
            return None
        lost = [o for o in m["his"] if o["side"] == side and o.get("holds") and limit and abs(o["price"] - v["mid"]) > limit + EPS
                and o["qty"] >= v["short"].get(side, 0.0) - EPS]
        old = min(lost, key=lambda o: o["qty"], default=None)
        if old:
            off.append(old)
        add.append({"side": side, "price": far_price(m, v, side), "old": old,
                    "qty": old["qty"] if old else float(math.ceil((1.0 + SPARE) * m["term"]["target"] - v["have"][side] - EPS))})
    return offer(m, add, tuple(off))


def places(m: dict, side: str, qty: float, old: dict | None = None) -> list[dict]:
    """`qty` shares of his, in the place of `old`, at each price where they
    earn: one step in front of the best price, the best price, and the
    steps behind it. The reward of each is the lower of the book now and
    the last six hours. None where nobody else rests on the side."""
    off, tick, sign = (old,) if old else (), m["tick"], 1 if side == "bid" else -1
    best, other, out = best_of(m, side, off), best_of(m, OTHER[side], off), []
    for k in range(-1, STEPS):
        if best is None or k > 0 and m["term"]["df"] ** k < FAR_W:
            break
        p = round(best - sign * k * tick, 4)
        if not tick - EPS <= p <= 1.0 - tick + EPS or other is not None and (p - other) * sign >= -EPS or old and abs(p - old["price"]) < tick / 2:
            continue
        got = offer(m, [{"side": side, "price": p, "qty": qty}], off)
        if got["gain"] >= BETTER_DAY:                 # else the six hours cannot make it better
            avg = m["average"](side, p, qty)
            got["gain"] -= 0.0 if avg is None else max(got["est"] - avg, 0.0)
        out.append({**got, "front": k < 0})
    return out


def more_there(m: dict, o: dict, lost: float) -> dict:
    """More shares at the price of his order: the fewest that bring back
    `lost` dollars a day, and the same shares again at the most. Never more
    than that to make the fix worth a tap: that would be risk for its own
    sake."""
    got = {}
    for i in range(1, SIZES + 1):
        qty = min(float(math.ceil(o["qty"] * i / SIZES - EPS)), max(o["qty"], 1.0))
        got = offer(m, [{"side": o["side"], "price": o["price"], "qty": qty}])
        if got["gain"] >= lost:
            break
    return got


def least(ways: list[dict], lost: float, free_usd: float | None) -> dict | None:
    """Of the ways that are worth a tap, the one with the least risk: of
    those that bring back `lost` dollars a day, or at least HALF of the
    most that can be had."""
    ways = [w for w in ways if helps(w, free_usd)]
    if not ways:
        return None
    enough = HALF * max(w["gain"] for w in ways)
    enough = min(enough, lost) if lost >= MIN_DAY else enough
    return min((w for w in ways if w["gain"] >= enough - EPS), key=lambda w: (round(w["risk"], 4), -w["gain"]))


def helps(got: dict | None, free_usd: float | None = None) -> bool:
    """Is it worth a tap, and has he the money? One that can fill must
    bring more: the way with the least risk of all is no new order."""
    if got is None or free_usd is not None and got["money"] > free_usd + 0.005:
        return False
    cost = max(got["risk"], 0.0)
    return got["gain"] - cost >= BETTER_DAY if got["rare"] else got["gain"] - cost >= WORTH_DAY and cost <= HALF * got["gain"]


def percent(x: float) -> str:
    return f"{x * 100:.0f}%" if x >= 0.1 else f"{x * 100:.1f}%"


def span_words(minutes: float) -> str:
    return f"{round(minutes / 60)} hours" if minutes >= 90 else "hour" if minutes >= 55 else f"{round(minutes)} minutes"


def end_words(o: dict, part: tuple | None, price: bool = False) -> tuple[str, str]:
    """What to do with an order that earns nothing where no order helps:
    the words, and the id of the order when a cancel is proposed. `price`:
    the market pays other people, and his price is the reason."""
    if o.get("intent") in CLOSING:
        return "It still offers your shares. Leave it.", ""
    if part is not None and part[0] >= COMES_BACK and not price:
        return f"This market paid {percent(part[0])} of the last {span_words(part[1])}, so it can start again by itself. You can wait.", ""
    say = ("It earns again only when the price comes back to it. " if price else "" if part is None else
           f"This market paid nobody in the last {span_words(part[1])}. " if part[0] <= 0 else
           f"This market paid only {percent(part[0])} of the last {span_words(part[1])}. ")
    return say + "An order that earns nothing can still fill. Cancel it, if you do not want the shares.", o["id"]


def place_step(o: dict, got: dict, title: str) -> dict:
    sub = f"{usd(o['qty'] * (o['price'] if o['side'] == 'bid' else 1.0 - o['price']))} · " if o.get("new", True) else ""
    sub += f"about {usd(got['gain'])} a day more"
    sub += (" · almost never fills" if got["rare"] else
            f" · fills cost about {usd(got['risk'])} a day{'' if o.get('new', True) else ' more'}" if got["risk"] >= 0.01 else "")
    # the review has the reward of the new order alone, as an average: this line has what the book now says for all of his
    also = f"By the order book now, your orders here earn about {usd(got['now'])} a day more in total with it."
    return {"do": "place", "side": o["side"], "price": o["price"], "qty": o["qty"], "title": title, "sub": sub, "also": also}


def fill_steps(got: dict) -> list[dict]:
    out = []
    for o in got["add"]:
        if o["old"]:                                  # his own order that held the side, and the midpoint moved away from it
            out.append({**place_step({**o, "new": False}, got, f"Move your {o['side']} for {count(o['qty'])} to {cents(o['price'])}"),
                        "do": "move", "id": o["old"]["id"]})
        else:
            out.append(place_step(o, got, f"Rest {AN[o['side']]}: {count(o['qty'])} at {cents(o['price'])}"))
    if len(out) > 1:                                  # the reward comes only when both rest
        out[0]["sub"] = out[0]["sub"].split(" · ")[0] + " · both orders are necessary"
        for step in out:
            step["also"] = step["also"].replace("with it.", "with both orders.")
    if got["now"] - got["gain"] >= 0.01:
        for step in out:
            step["also"] += f" It was about {usd(got['gain'])} while this market paid before, because other people's orders come back too."
    return out


def flickers(hour: tuple | None) -> bool:
    """A market that starts and stops: somebody's shares fill a side for
    half a minute, and go."""
    return hour is not None and hour[0] < 0.95 and hour[2] >= STARTS


def starts_words(hour: tuple | None) -> str:
    return f"This market starts and stops: it paid {percent(hour[0])} of the last {span_words(hour[1])}. " if flickers(hour) else ""


def move_step(o: dict, got: dict) -> dict:
    new = {**got["add"][0], "new": False}
    title = f"Move it to {cents(new['price'])}" + (", first in line" if got["front"] else "")
    return {**place_step(new, got, title), "do": "move", "id": o["id"]}


def more_step(o: dict, got: dict) -> dict:
    new = got["add"][0]
    return place_step(new, got, f"Add {count(new['qty'])} more at {cents(new['price'])}")


def short_words(m: dict, v: dict) -> str:
    target, limit = count(m["term"]["target"]), m["term"].get("max_spread") or 0.0
    near = f" within {cents(limit)} of the midpoint" if limit else ""
    if len(v["short"]) > 1:
        return (f"Both sides are too small: {count(v['have']['bid'])} shares in bids and {count(v['have']['ask'])} in asks{near}. "
                f"Each side must have {target}, or nobody is paid here.")
    side = next(iter(v["short"]))
    return f"The {side} side has {count(v['have'][side])} shares{near}. It must have {target}, or nobody is paid here."


def apart_words(v: dict) -> str:
    return f"The best bid and the best ask are {cents(v['best']['ask'] - v['best']['bid'])} apart, which is too far for this program. "


def steps_behind(price: float, best: float, tick: float) -> int:
    return round(abs(best - price) / tick)


def stopped(m: dict, o: dict, lost: float, part: tuple | None, hour: tuple | None, free_usd: float | None) -> dict:
    """An order of his that earns nothing now. `lost`: the dollars a day
    that its side must earn more, so that it is no drop any more."""
    side = o["side"]
    if m["term"] is None:
        say, cancel = end_words(o, None)
        return {"why": "The reward program of this market ended.", "say": "You cannot change that. " + say, "cancel": cancel}
    v, term = now_of(m), m["term"]
    if v["mid"] is None:
        gone = " and no ".join(f"{k}s" for k in ("bid", "ask") if v["best"][k] is None)
        say, cancel = end_words(o, part)
        return {"why": f"There are no {gone} in this market now, so there is no midpoint and nobody is paid.", "say": say, "cancel": cancel}
    limit = term.get("max_spread") or 0.0
    far = limit > 0 and abs(o["price"] - v["mid"]) > limit + EPS
    if v["short"] and not far:
        why, got = short_words(m, v), fill_up(m, v, sorted(v["short"], reverse=True))
        if helps(got, free_usd):
            return {"why": why, "say": starts_words(hour).strip(), "fix": fill_steps(got), "gain": got["gain"], "risk": got["risk"]}
        if got is None:
            say = apart_words(v)
        else:
            say = (f"To fill it takes {' and '.join(count(a['qty']) + ' shares in ' + a['side'] + 's' for a in got['add'])}, "
                   f"for {usd(got['money'])}" + (f", and you have {usd(free_usd)} free. " if free_usd is not None and got["money"] > free_usd + 0.005 else
                                                 f". That earns about {usd(max(got['gain'], 0.0))} a day more, and fills cost about {usd(got['risk'])} a day. "))
        more, cancel = end_words(o, part)
        return {"why": why, "say": say + more, "cancel": cancel}
    if far:
        why = f"Your price is {cents(abs(o['price'] - v['mid']))} from the midpoint. Only orders within {cents(limit)} of it are paid."
        if not steps_behind(o["price"], v["best"][side], m["tick"]):
            say, cancel = end_words(o, part)          # his is the best price: he cannot come nearer by himself
            return {"why": why, "say": apart_words(v) + say, "cancel": cancel}
    else:
        why = (f"The best {side} is {cents(v['best'][side])} now. Yours is {steps_behind(o['price'], v['best'][side], m['tick'])} steps behind it, "
               f"and the orders in front of you take all of the reward.")
    return {"why": why, **moved(m, o, lost, free_usd)}


def moved(m: dict, o: dict, lost: float, free_usd: float | None) -> dict:
    """The same shares at a better price, or why that does not pay."""
    if o.get("intent") in CLOSING:                    # the Shares tab has the sums for shares that he sells
        return {"say": "It still offers your shares. The Shares tab shows the best price for it now.", "shares": True}
    ways = places(m, o["side"], o["qty"], o)
    got = least(ways, lost, free_usd)
    if got:
        return {"fix": [move_step(o, got)], "gain": got["gain"], "risk": got["risk"]}
    got = least(ways, lost, None) or max(ways, key=lambda w: w["gain"], default=None)
    if helps(got):                                    # only the money is missing: the new order goes in before the old one comes off
        return {"say": f"At {cents(got['add'][0]['price'])} it would earn about {usd(got['gain'])} a day more. The new order goes first, "
                       f"so a move takes {usd(got['money'])}, and you have {usd(free_usd)} free. Cancel it, then place it there.", "cancel": o["id"]}
    say = ""
    if got is not None:
        p, more = got["add"][0]["price"], got["gain"]
        say = (f"At {cents(p)} it would earn about {usd(more)} a day more, and its fills would cost about {usd(max(got['risk'], 0.0))} a day more. "
               if more >= 0.005 else f"At {cents(p)} it would earn nothing more. ")
    if o["est_day"] > 0:
        return {"say": say + "It still earns. Leave it."}
    more, cancel = end_words(o, None, price=True)
    return {"say": say + more, "cancel": cancel}


def keep_words(m: dict, o: dict) -> dict:
    """An order that still earns, and nothing brings back what it lost:
    does it still earn more than its fills cost?"""
    cost = fills_cost(m, o, now_of(m)["best"][o["side"]])
    if o.get("intent") in CLOSING or cost - o["est_day"] < BETTER_DAY:
        return {"say": "The order still earns. Leave it."}
    return {"say": f"Your order earns {usd(o['est_day'])} a day now, and its fills cost about {usd(cost)} a day. "
                   "Cancel it, if you do not want the shares.", "cancel": o["id"]}


def again_words(got: dict, free_usd: float | None) -> str:
    """Why more shares at the same price do not pay."""
    n = f"{count(got['add'][0]['qty'])} more shares"
    if free_usd is not None and got["money"] > free_usd + 0.005 and helps(got):
        return f"{n} take {usd(got['money'])}, and you have {usd(free_usd)} free. "
    if got["gain"] < 0.005:
        return f"{n} would earn nothing more. "
    if got["risk"] < 0.01:
        return f"{n} would earn only about {usd(got['gain'])} a day more. "
    return f"{n} would earn about {usd(got['gain'])} a day more, and their fills cost about {usd(got['risk'])} a day. "


def lower(m: dict, o: dict, was: float, now: float, pool_then: float | None, then: tuple | None, filled: float,
          free_usd: float | None) -> dict:
    """An order of his that still earns, but less than before."""
    term, side, lost = m["term"], o["side"], FULL * was - now
    v, pool = now_of(m), term.get("side_pool") or 0.0
    if pool_then and pool < 0.97 * pool_then:
        kept = keep_words(m, o)
        return {"why": f"The reward for this side was {usd(pool_then)} a day. It is {usd(pool)} now.",
                **kept, "say": "The exchange sets it, and you cannot change that. " + kept["say"]}
    if filled >= 0.1 * (o["qty"] + filled):
        return {"why": f"{count(filled)} of its {count(o['qty'] + filled)} shares filled, so a smaller order rests.",
                "say": "The shares are on the Shares tab. The rest of the order still earns. Leave it."}
    k = steps_behind(o["price"], v["best"][side], m["tick"])
    levels = then[2 if side == "bid" else 3] if then else ()
    k_then = steps_behind(o["price"], levels[0][0], m["tick"]) if levels else None
    if k > (k_then or 0):
        return {"why": f"The best {side} is {cents(v['best'][side])} now. Yours is {k} {'step' if k == 1 else 'steps'} behind it, "
                       f"and each step makes your part smaller (×{term['df']:g}).", **moved(m, o, lost, free_usd)}
    out = {"why": f"Other people rest more here. Your part of the {side} side was {percent(min(was / (pool_then or pool or 1.0), 1.0))}. "
                  f"It is {percent(now / (pool or 1.0))} now."}
    same = "The reward for the side stays the same, so each person gets less. "
    if o.get("intent") in CLOSING:
        return {**out, "say": same + "You cannot change that. The order still earns. Leave it."}
    more = more_there(m, o, lost) if k == 0 else None
    got = least([*places(m, side, o["qty"], o), *([more] if more else [])], lost, free_usd)
    if got:
        return {**out, "fix": [(more_step if got is more else move_step)(o, got)], "gain": got["gain"], "risk": got["risk"]}
    kept = keep_words(m, o)
    tried = "" if kept.get("cancel") else again_words(more, free_usd) if more else "You cannot change that. "
    return {**out, **kept, "say": same + tried + kept["say"]}


def back(m: dict, o: dict, now: float, hour: tuple | None, free_usd: float | None) -> dict:
    """It stopped or earned less a short time ago, and earns again. Where
    a side is only just large enough, a small order keeps it that way."""
    v, target = now_of(m), m["term"]["target"]
    if hour is None or hour[0] >= 0.95 or v["short"]:
        return {"why": ""}                            # the mark on the row says that it earns again
    # other people's shares can fill a side for half a minute: what it held when it was short last
    low = {k: q for k, q in m["last_short"]().items() if q < target - EPS} if flickers(hour) else {}
    v["have"] = {k: min(q, low.get(k, q)) for k, q in v["have"].items()}
    thin = [k for k, q in v["have"].items() if q < (1.0 + SPARE) * target - EPS]
    if not thin:
        return {"why": ""}
    side = min(thin, key=v["have"].get)
    why = (f"{starts_words(hour)}When it stops, the {side} side has {count(v['have'][side])} shares, and it must have {count(target)}." if side in low else
           f"It earns now, but this market paid only {percent(hour[0])} of the last {span_words(hour[1])}: the {side} side has {count(v['have'][side])} shares and must have "
           f"{count(target)}, so a small change stops it.")
    lost = (1.0 - hour[0]) * now                      # while the market does not pay
    got = fill_up(m, v, thin)
    if got is not None:
        got["gain"] += lost
        if helps(got, free_usd):
            steps = fill_steps(got)
            for step in steps:
                step["also"] += f" It also keeps this market paid: the stops cost you about {usd(lost)} a day."
            return {"why": why, "fix": steps, "gain": got["gain"], "risk": got["risk"]}
    say = "" if got is None else (f"{' and '.join(count(a['qty']) + ' more shares in ' + a['side'] + 's' for a in got['add'])} would keep it paid, for "
                                  f"{usd(got['money'])}. That brings only about {usd(max(got['gain'], 0.0))} a day.")
    return {"why": why, "say": say}


def gone(m: dict, side: str, was: float, left: dict, own: dict | None, free_usd: float | None) -> dict:
    """No order of his rests on this side any more."""
    out = {"why": "It filled." if left["how"] == "filled" else
           "It left the exchange's list, and the trade record shows no fill of all of it. The exchange removed it, or you cancelled it in the app of the exchange."}
    if own and own.get("free") and own.get("best"):
        return {**out, "say": "Your shares have no exit order yet. An exit order earns while it waits.", "own": own}
    if left["how"] == "filled" and own:
        o = max(own.get("orders") or (), key=lambda o: o["qty"], default=None)      # what takes the shares out rests already
        if o is None:
            return {**out, "say": "The Shares tab shows what is best to do with the shares."}
        there = "" if o["s"] == left["s"] else " on the other party"
        return {**out, "say": f"Your exit order rests: {o['side']} {count(o['qty'])} at {cents(o['price'])}{there}. There is nothing more to do now."}
    if left["how"] == "filled" and left.get("intent") in CLOSING:
        return {**out, "say": "It took your shares out, so there is nothing to fix."}
    ways = [] if m["term"] is None else places(m, side, left["qty"])
    got = least(ways, FULL * was, free_usd)
    if got:
        o = got["add"][0]
        return {**out, "fix": [place_step(o, got, f"Rest it again: {side} {count(o['qty'])} at {cents(o['price'])}")],
                "gain": got["gain"], "risk": got["risk"]}
    got = max(ways, key=lambda w: w["gain"], default=None)
    if got is None or got["gain"] < 0.005:
        return {**out, "say": "The same order would earn nothing now."}
    return {**out, "say": f"At {cents(got['add'][0]['price'])} the same order would earn about {usd(got['gain'])} a day now, "
                          f"and its fills would cost about {usd(max(got['risk'], 0.0))} a day."}


def row(m: dict, side: str, was: float, now_s: float, pool_then: float | None = None, then: tuple | None = None,
        left: dict | None = None, filled: float = 0.0, own: dict | None = None, free_usd: float | None = None,
        six=lambda: None, hour=lambda: None) -> dict | None:
    """One side of one market, or None when there is nothing to say.

    `m`          the market as shares.ways_out takes it, and "fill_cost";
    `was`        what his orders there earned a day in the best quarter;
    `pool_then`  that side's pool then, and `then` the book (spots.Past.then);
    `left`       his last order that left this side since (mine.left_after);
    `filled`     how many shares of his resting order filled since;
    `own`        the market's row of the Shares tab;
    `six`,`hour` in which part of the last six hours, and of the last hour,
                 the market paid, with the minutes known."""
    there = [o for o in m["his"] if o["side"] == side]
    his = [o for o in there if not o.get("holds")]    # one that only holds the Target Size is not there to earn
    now = sum(o["est_day"] for o in there)
    lately = sum(o["est_day"] if o.get("lately") is None else o["lately"] for o in there)
    out = {"side": side, "was": was, "now": now, "gain": 0.0, "risk": 0.0, "fix": [], "say": "", "cancel": "", "since_ms": 0,
           "orders": [{k: o[k] for k in ("id", "side", "price", "qty")} for o in his]}
    if m["term"] is not None:
        out.update(pool=m["term"].get("side_pool") or 0.0, target=m["term"]["target"], have=now_of(m)["have"])
    if not his:
        if was < MIN_DAY or left is None or not left["how"]:
            return None
        out.update(orders=[{k: left[k] for k in ("id", "side", "price", "qty")}], since_ms=left["left_ms"])
        if left["how"] == "cancelled":
            return {**out, "state": "yours"}
        return {**out, "state": "gone", **gone(m, side, was, left, own, free_usd)}
    idle = [o for o in his if not o["pays"] and o.get("idle_ms")]
    part = hour() if idle else None
    if not flickers(part):                            # one that starts and stops is no short gap
        idle = [o for o in idle if now_s - o["idle_ms"] / 1000.0 >= IDLE_S]
    if idle:
        o = max(idle, key=lambda o: o["qty"])
        return {**out, "state": "stopped", "starts": flickers(part), "since_ms": o["idle_ms"], "order": o["id"],
                **stopped(m, o, FULL * was - now, six(), part, free_usd)}
    if m["term"] is None or not all(o["pays"] for o in his):
        return None                                   # not known, or only just stopped
    o = max(his, key=lambda o: o["qty"])
    if was - lately < MIN_DAY or lately >= FULL * was:
        return None
    part = hour()
    if was - now >= MIN_DAY and now < FULL * was and not flickers(part):
        return {**out, "state": "less", "order": o["id"], **lower(m, o, was, now, pool_then, then, filled, free_usd)}
    got = back(m, o, now, part, free_usd)
    if not got["why"] and lately >= HALF * was:
        return None                                   # it only earned less for a short time: nothing to tell
    return {**out, "state": "back", "starts": flickers(part), "order": o["id"], **got}


def takes_out(m: dict, o: dict) -> bool:
    net = m.get("net") or 0.0
    return o.get("intent") in CLOSING or (net >= QTY_EPS if o["side"] == "ask" else net <= -QTY_EPS)


def not_needed(m: dict, side: str, held_for) -> dict | None:
    """The support order of his on this side with the most money that the
    side does not need, as a row; else None. `held_for(order)`: for how
    many seconds up to now the side held the Target Size without it."""
    if m["term"] is None or now_of(m)["mid"] is None:
        return None
    target = m["term"]["target"]
    for o in sorted((o for o in m["his"] if o["side"] == side and o.get("holds") and o.get("far")), key=held_money, reverse=True):
        if takes_out(m, o):
            continue
        key = "bids" if side == "bid" else "asks"
        rest = now_of({**m, key: without(m[key], [o], m["tick"])})
        have = rest["have"].get(side, 0.0)
        if have < (1.0 + SPARE) * target - EPS or held_for(o) < 0.99 * ALONE_S:
            continue
        net, others = m.get("net") or 0.0, sum(x["est_day"] for x in m["his"] if x["id"] != o["id"])
        say = f"It earns nothing itself. A cancel takes {usd(held_money(o))} off the orders that can fill."
        if net >= QTY_EPS if side == "bid" else net <= -QTY_EPS:
            say += f" A fill would add to the {count(abs(net))} shares that you {'have' if net > 0 else 'are short'} here."
        say += (f" Your other orders here earn {usd(others)} a day. That stops if other people leave, and this tab then tells you."
                if others >= 0.005 else " You have no other order that earns here.")
        return {"side": side, "state": "spare", "was": 0.0, "now": 0.0, "gain": 0.0, "risk": 0.0, "fix": [], "since_ms": 0, "order": o["id"],
                "orders": [{k: o[k] for k in ("id", "side", "price", "qty")}], "cancel": o["id"], "money": held_money(o),
                "pool": m["term"].get("side_pool") or 0.0, "target": target, "have": now_of(m)["have"],
                "why": f"This order holds the {side} side at its minimum of {count(target)} shares, and the side does not need it: it has {count(have)} "
                       f"without this order, and it had enough for the last {span_words(ALONE_S / 60.0)}.", "say": say}
    return None


def worn_out(m: dict, o: dict) -> dict | None:
    """An order that rested for a day or more and now earns less than its
    fills cost, as a row; else None: an order that is worth something
    stays (spots.long_run has the week that this comes from). An order
    that takes shares out is not judged by its reward."""
    life = o.get("life_s") or 0.0
    if life < DAY_S or o.get("holds") or o.get("intent") in CLOSING or m["term"] is None:
        return None
    first, plan = o.get("first_day"), (o.get("pred") or {}).get("day")
    was = first[1] if first else plan
    best = now_of(m)["best"][o["side"]]
    now, cost = max(o["est_day"], o.get("lately") or 0.0), fills_cost(m, o, best)
    if was is None or cost - now < WORN_DAY:
        return None
    behind = best is not None and abs(best - o["price"]) >= m["tick"] / 2
    n = max(round(life / DAY_S), 1)
    why = (f"{'It earned' if first else 'It was expected to earn'} {usd(was)} a day at the start, {n} day{'s' if n != 1 else ''} ago. "
           + (f"Other people now have a better price: {cents(best)}." if behind else
              f"Now you have {100 * (o.get('share') or 0.0):.0f}% of the side."))
    return {"side": o["side"], "state": "worn", "was": was, "now": o["est_day"], "gain": 0.0, "risk": 0.0, "fix": [], "since_ms": 0,
            "order": o["id"], "orders": [{k: o[k] for k in ("id", "side", "price", "qty")}], "cancel": o["id"],
            "money": held_money(o), "pool": m["term"].get("side_pool") or 0.0, "target": m["term"]["target"], "have": now_of(m)["have"],
            "why": why, "say": f"It earns {usd(now)} a day now, and its fills cost about {usd(cost)} a day. You can cancel it."}


def held_money(o: dict) -> float:
    return o["qty"] * (o["price"] if o["side"] == "bid" else 1.0 - o["price"])


def together(rows: list[dict]) -> list[dict]:
    """The rows as the page shows them. A market that pays nobody stops
    his bid and his ask there at once, and one order fixes both: they are
    one row. First what he can fix, the most dollars first, then the rest,
    the largest drop first."""
    out: list[dict] = []
    for r in sorted(rows, key=lambda r: r["now"] - r["was"]):
        same = next((x for x in out if x["s"] == r["s"] and x["state"] == r["state"] and x["why"] == r["why"]), None)
        if same is None or r["state"] not in ("stopped", "back"):
            out.append(dict(r))
        else:
            same.update(was=same["was"] + r["was"], now=same["now"] + r["now"], orders=same["orders"] + r["orders"],
                        since_ms=min(same["since_ms"], r["since_ms"]))
    return sorted(out, key=lambda r: (not r["fix"] and not r.get("own"), r["risk"] - r["gain"], r["now"] - r["was"]))
