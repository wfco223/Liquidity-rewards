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
            than the Max Spread: the same shares at the best price, or one
            step in front of it;
    more    other people came in at his price, and the reward for the side
            stays the same: the same shares one more time;
    again   his order is gone: the same shares at the best price;
    exit    his order filled, and no order takes the shares out yet: the
            best way out of the Shares tab.

One is proposed when all his orders in the market then earn more than now
by BETTER_DAY or more, after what the fills of the new order cost
(recorder/value.py). Else the row says why nothing helps, and what to do
with the order: leave it while it earns more than its fills cost; wait
where nobody is paid now, but the market paid half of the last six hours
or more; else cancel it, because an order that earns nothing can still
fill.
"""

from __future__ import annotations

import math

from .shares import BETTER_DAY, resting, sure, without
from .spots import EPS, in_band, levels_of, own_estimates
from .words import cents, count, usd

MIN_DAY = 0.05                # a side that earns this much less has a row, in dollars a day
FULL = 0.8                    # at this part of what it earned before, it earns again
IDLE_S = 60.0                 # an order that earns nothing for this long has stopped
SPARE = 0.1
COMES_BACK = 0.5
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


def earns_with(m: dict, add: list[dict], off: tuple = ()) -> tuple[float, list[dict]]:
    """What all his orders in this market would earn a day with the orders
    `add` in the book and his orders `off` out of it, and what each new
    one would earn."""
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
    return sum(e["est_day"] for e in got), got[len(his):]


def offer(m: dict, add: list[dict], off: tuple = (), less: float = 0.0) -> dict:
    """These orders as a proposal: dollars a day more, what their fills
    cost a day, and the money they take. `less`: what the reward of the
    new order was lower over the last six hours than it is now, so that
    `gain` is the smaller of the two, and `now` is by the book now."""
    total, _new = earns_with(m, add, off)
    more = total - sum(o["est_day"] for o in m["his"])
    return {"add": add, "gain": more - less, "now": more,
            "risk": sum(m["fills_day"](o["side"], o["price"]) * m["fill_cost"](o["side"], o["price"], o["qty"]) for o in add),
            "money": sum(o["qty"] * (o["price"] if o["side"] == "bid" else 1.0 - o["price"]) for o in add)}


def fill_up(m: dict, v: dict, sides) -> dict | None:
    """An order on each of these sides that brings it to the Target Size
    and SPARE of it more, at the best price there. None where the best
    price itself is outside the Max Spread."""
    limit, add = m["term"].get("max_spread") or 0.0, []
    for side in sides:
        price = v["best"][side]
        if limit and abs(price - v["mid"]) > limit + EPS:
            return None
        add.append({"side": side, "price": price,
                    "qty": float(math.ceil((1.0 + SPARE) * m["term"]["target"] - v["have"][side] - EPS))})
    return offer(m, add)


def rest_at(m: dict, side: str, qty: float, old: dict | None = None) -> dict | None:
    """`qty` shares of his at the best price of this side, or one step in
    front of it (shares.resting), in the place of `old`. None where nobody
    else rests on the side, or `old` has the best price already."""
    off = (old,) if old else ()
    his = [o for o in m["his"] if not old or o["id"] != old["id"]]
    bids, asks = (without(m[k], [o for o in off if o["side"] == s], m["tick"]) for k, s in (("bids", "bid"), ("asks", "ask")))
    if not (bids if side == "bid" else asks):
        return None
    way = resting(bids, asks, m["tick"], m["term"], his, side, qty, m["fills_day"], m["average"])
    if way is None or old and (way["price"] - old["price"] if side == "bid" else old["price"] - way["price"]) < m["tick"] / 2:
        return None
    got = offer(m, [{"side": side, "price": way["price"], "qty": qty}], off, way["est_day"] - sure(way))
    if old and now_of(m)["best"][side] is not None and abs(old["price"] - now_of(m)["best"][side]) < m["tick"] / 2:
        got["risk"] -= m["fills_day"](side, old["price"]) * m["fill_cost"](side, old["price"], qty)      # it can fill now too
    return {**got, "front": way["front"], "est": sure(way)}


def helps(got: dict | None, free_usd: float | None = None) -> bool:
    """Is it worth a tap? More a day after its fills, and he has the money."""
    return (got is not None and got["gain"] - got["risk"] >= BETTER_DAY
            and (free_usd is None or got["money"] <= free_usd + 0.005))


def percent(x: float) -> str:
    return f"{x * 100:.0f}%" if x >= 0.1 else f"{x * 100:.1f}%"


def span_words(minutes: float) -> str:
    return f"{round(minutes / 60)} hours" if minutes >= 90 else f"{round(minutes)} minutes"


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
    sub += f"about {usd(got['gain'])} a day more" + (f" · fills cost about {usd(got['risk'])} a day" if got["risk"] >= 0.01 else "")
    # the review has the reward of the new order alone, as an average: this line has what the book now says for all of his
    also = f"By the order book now, your orders here earn about {usd(got['now'])} a day more in total with it."
    return {"do": "place", "side": o["side"], "price": o["price"], "qty": o["qty"], "title": title, "sub": sub, "also": also}


def fill_steps(got: dict) -> list[dict]:
    out = [place_step(o, got, f"Rest {AN[o['side']]}: {count(o['qty'])} at {cents(o['price'])}") for o in got["add"]]
    if len(out) > 1:                                  # the reward comes only when both rest
        out[0]["sub"] = out[0]["sub"].split(" · ")[0] + " · both orders are necessary"
        for step in out:
            step["also"] = step["also"].replace("with it.", "with both orders.")
    return out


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


def stopped(m: dict, o: dict, part: tuple | None, free_usd: float | None) -> dict:
    """An order of his that earns nothing now."""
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
            return {"why": why, "fix": fill_steps(got), "gain": got["gain"], "risk": got["risk"]}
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
    return {"why": why, **moved(m, o, free_usd)}


def moved(m: dict, o: dict, free_usd: float | None) -> dict:
    """The same shares at a better price, or why that does not pay."""
    if o.get("intent") in CLOSING:                    # the Shares tab has the sums for shares that he sells
        return {"say": "It still offers your shares. The Shares tab shows the best price for it now.", "shares": True}
    got = rest_at(m, o["side"], o["qty"], o)
    if helps(got, free_usd):
        return {"fix": [move_step(o, got)], "gain": got["gain"], "risk": got["risk"]}
    if helps(got):                                    # only the money is missing: the new order goes in before the old one comes off
        return {"say": f"At {cents(got['add'][0]['price'])} it would earn about {usd(got['gain'])} a day more. The new order goes first, "
                       f"so a move takes {usd(got['money'])}, and you have {usd(free_usd)} free. Cancel it, then place it there.", "cancel": o["id"]}
    say = ""
    if got is not None:
        p, more = got["add"][0]["price"], got["gain"]
        say = (f"At {cents(p)} it would earn about {usd(more)} a day more, and fills there cost about {usd(got['risk'])} a day. "
               if more >= 0.005 else f"At {cents(p)} it would earn nothing more. ")
    if o["est_day"] > 0:
        return {"say": say + "It still earns. Leave it."}
    more, cancel = end_words(o, None, price=True)
    return {"say": say + more, "cancel": cancel}


def keep_words(m: dict, o: dict) -> dict:
    """An order that still earns, and nothing brings back what it lost:
    does it still earn more than its fills cost?"""
    best = now_of(m)["best"][o["side"]]
    cost = m["fills_day"](o["side"], o["price"]) * m["fill_cost"](o["side"], o["price"], o["qty"])
    if o.get("intent") in CLOSING or abs(o["price"] - best) > m["tick"] / 2 or cost - o["est_day"] < BETTER_DAY:
        return {"say": "The order still earns. Leave it."}      # behind the best price it hardly fills
    return {"say": f"Your order earns {usd(o['est_day'])} a day now, and its fills cost about {usd(cost)} a day. "
                   "Cancel it, if you do not want the shares.", "cancel": o["id"]}


def again_words(got: dict, free_usd: float | None) -> str:
    """Why the same shares one more time do not pay."""
    if free_usd is not None and got["money"] > free_usd + 0.005 and helps(got):
        return f"The same shares again take {usd(got['money'])}, and you have {usd(free_usd)} free. "
    if got["gain"] < 0.005:
        return "The same shares again would earn nothing more. "
    if got["risk"] < 0.01:
        return f"The same shares again would earn only about {usd(got['gain'])} a day more. "
    return f"The same shares again would earn about {usd(got['gain'])} a day more, and their fills cost about {usd(got['risk'])} a day. "


def lower(m: dict, o: dict, was: float, now: float, pool_then: float | None, then: tuple | None, filled: float,
          free_usd: float | None) -> dict:
    """An order of his that still earns, but less than before."""
    term, side = m["term"], o["side"]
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
                       f"and each step makes your part smaller (×{term['df']:g}).", **moved(m, o, free_usd)}
    out = {"why": f"Other people rest more here. Your part of the {side} side was {percent(min(was / (pool_then or pool or 1.0), 1.0))}. "
                  f"It is {percent(now / (pool or 1.0))} now."}
    same = "The reward for the side stays the same, so each person gets less. "
    if o.get("intent") in CLOSING:
        return {**out, "say": same + "You cannot change that. The order still earns. Leave it."}
    more = offer(m, [{"side": side, "price": o["price"], "qty": o["qty"]}]) if k == 0 else None
    ways = [(step, got) for step, got in ((move_step, rest_at(m, side, o["qty"], o)), (more_step, more)) if helps(got, free_usd)]
    if ways:
        step, got = max(ways, key=lambda w: w[1]["gain"] - w[1]["risk"])
        return {**out, "fix": [step(o, got)], "gain": got["gain"], "risk": got["risk"]}
    kept = keep_words(m, o)
    tried = "" if kept.get("cancel") else again_words(more, free_usd) if more else "You cannot change that. "
    return {**out, **kept, "say": same + tried + kept["say"]}


def back(m: dict, o: dict, now: float, hour: tuple | None, free_usd: float | None) -> dict:
    """It stopped or earned less a short time ago, and earns again. Where
    a side is only just large enough, a small order keeps it that way."""
    v, target = now_of(m), m["term"]["target"]
    thin = [k for k, q in v["have"].items() if q < (1.0 + SPARE) * target - EPS]
    if hour is None or hour[0] >= 0.95 or not thin or v["short"]:
        return {"why": ""}                            # the mark on the row says that it earns again
    side = min(thin, key=v["have"].get)
    why = (f"It earns now, but this market paid only {percent(hour[0])} of the last {span_words(hour[1])}: the {side} side has {count(v['have'][side])} shares and must have "
           f"{count(target)}, so a small change stops it.")
    got = fill_up(m, v, thin)
    if got is not None:
        lost = (1.0 - hour[0]) * now                  # while the market does not pay
        got["gain"] += lost
        if helps(got, free_usd):
            steps = fill_steps(got)
            for step in steps:
                step["also"] += f" It also keeps this market paid: the stops cost you about {usd(lost)} a day."
            return {"why": why, "fix": steps, "gain": got["gain"], "risk": got["risk"]}
    return {"why": why, "say": "A larger order there would cost more than it brings."}


def gone(m: dict, side: str, left: dict, own: dict | None, free_usd: float | None) -> dict:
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
    got = None if m["term"] is None else rest_at(m, side, left["qty"])
    if helps(got, free_usd):
        o = got["add"][0]
        return {**out, "fix": [place_step(o, got, f"Rest it again: {side} {count(o['qty'])} at {cents(o['price'])}")],
                "gain": got["gain"], "risk": got["risk"]}
    return {**out, "say": "The same order would not earn more than its fills cost now."}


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
    his = [o for o in m["his"] if o["side"] == side]
    now = sum(o["est_day"] for o in his)
    lately = sum(o["est_day"] if o.get("lately") is None else o["lately"] for o in his)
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
        return {**out, "state": "gone", **gone(m, side, left, own, free_usd)}
    idle = [o for o in his if not o["pays"] and o.get("idle_ms") and now_s - o["idle_ms"] / 1000.0 >= IDLE_S]
    if idle:
        o = max(idle, key=lambda o: o["qty"])
        return {**out, "state": "stopped", "since_ms": o["idle_ms"], "order": o["id"], **stopped(m, o, six(), free_usd)}
    if m["term"] is None or not all(o["pays"] for o in his):
        return None                                   # not known, or only just stopped
    o = max(his, key=lambda o: o["qty"])
    if was - now >= MIN_DAY and now < FULL * was and lately < FULL * was:
        return {**out, "state": "less", "order": o["id"], **lower(m, o, was, now, pool_then, then, filled, free_usd)}
    if was - lately >= MIN_DAY and lately < FULL * was:
        return {**out, "state": "back", "order": o["id"], **back(m, o, now, hour(), free_usd)}
    return None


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
