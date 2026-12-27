"""Where an order would earn: the reward arithmetic on the live books.

Pure functions and one small history keeper. READ-ONLY: nothing here
places, moves or cancels anything; it only does sums on books the
recorder already holds.

The exchange's rules, as its program document states them (read
2026-12-19; the same arithmetic as v3/scoring.py, which was checked
against a month of payouts):

  * an order's score is its size x discountFactor ^ (ticks from the
    best price on its side);
  * walk out from the best price adding size until the Target Size is
    reached: that is the window. Orders past it score nothing. The
    level where the walk ends counts whole (the "level reading" v3
    acts on);
  * you are paid your score over the sum of the scores in the window,
    times the side's pool;
  * where the program has a Max Spread, a second pays only if BOTH
    sides hold the Target Size within Max Spread of the midpoint. An
    order farther than that from the midpoint neither scores nor
    counts.

The estimate is that arithmetic on the book as it stands now, for one
new order that JOINS the best price (it never improves on it), and
nothing else: no correction factor. It is what the order would earn in
a day if the book stood still all day, which it does not.
"""

from __future__ import annotations

import bisect
import collections
from array import array

from .value import EVENT_GAP_S, WINDOW_H

EPS = 1e-9
FAR_W = 0.03                  # an order whose shares count for less than this part of those at the best price is "far"
HIST_KEEP_MS = 6 * 3600 * 1000
HIST_MAX = 4000
STABLE_RANGE_C = 1.0          # the midpoint moved 1c or less in the window
STABLE_MOVES = 4              # and a best price changed 4 times or fewer
GRID = (50.0, 100.0, 250.0, 500.0, 1000.0)    # the page's order sizes
PAST_EVERY_S = 60.0           # one reading a minute
PAST_KEEP = 360               # six hours of them
WINDOWS = (("1h", 3600.0), ("6h", 6 * 3600.0))
CROWD = 0.4                   # an order that would hold the whole side is counted at this much less (expected)
PARTS = (0.1, 0.4)            # a small part of a side, a middle one, a large one ...
MIDDLES = (0.05, 0.25, 0.6)   # ... and the middle of each
LEARN_USD = 6.0               # so much is counted as "just as predicted" with his own orders (learn)
LEARN_LOW, LEARN_HIGH = 0.5, 1.5
LATER_S = 2 * 86400.0         # after two days an order is in its long run (long_run)
SEEN = (8.89, 5.72)           # his orders up to SEEN_MS: dollars a day on the first day, and the same orders after two days
SEEN_MS = 1798347600000       # 2026-12-27 00:00 Eastern Time: newer orders are counted as they come
FLAT_USD = 6.0                # dollars that count as "does not fade", from the recorded books (long_run)
UNKNOWN = -1.0                # in a kept book reading, in place of the midpoint: not recorded from here


def levels_of(side: dict, best_high: bool) -> list[tuple[float, float]]:
    """{price text: size text} -> [(price, size)] best first."""
    out = []
    for p, q in (side or {}).items():
        try:
            out.append((float(p), float(q)))
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda x: -x[0] if best_high else x[0])
    return [x for x in out if x[1] > 0]


def in_band(levels, mid: float, max_spread: float):
    if not max_spread:
        return list(levels)
    return [(p, q) for p, q in levels if abs(p - mid) <= max_spread + EPS]


def join_share(levels, buy: bool, price: float, qty: float, tick: float, df: float,
               target: float) -> float:
    """Our share of the side's pool for `qty` more at `price`, merged
    into `levels` (that side's levels; `buy` says a higher price is the
    better one). 0 when the side stays under the Target Size or our
    level is past the window."""
    if qty <= 0:
        return 0.0
    merged = [(p, q) for p, q in levels if abs(p - price) >= tick / 2]
    here = sum(q for p, q in levels if abs(p - price) < tick / 2)
    merged.append((price, here + qty))
    merged.sort(key=lambda x: -x[0] if buy else x[0])
    if target and sum(q for _p, q in merged) < target - EPS:
        return 0.0
    best = merged[0][0]
    cum, denom, mine = 0.0, 0.0, 0.0
    for p, q in merged:
        ticks = round(abs(best - p) / tick)
        w = df ** ticks
        denom += q * w
        if abs(p - price) < tick / 2:
            mine = qty * w
        cum += q
        if target and cum >= target - EPS:
            break
    return mine / denom if denom else 0.0


def market_spots(bids: dict, asks: dict, tick: float, term: dict, stake_usd: float) -> dict:
    """Both sides of one market for one order of `stake_usd` collateral.

    Each side: the price it would join, the shares and dollars, whether
    the market pays now, what the side is short of, our share and the
    estimate a day. `kind`:
      "pays"   both sides hold the Target Size inside the band now;
      "wall"   this side is short and the other is not: an order of at
               least `gap` shares here would make the market pay;
      "other"  the OTHER side is short: an order here earns nothing
               until someone fills that side;
      "both"   both sides are short;
      "empty"  a side has no order at all (no midpoint, nothing pays).
    """
    b, a = levels_of(bids, True), levels_of(asks, False)
    target, df, ms = term["target"], term["df"], term.get("max_spread") or 0.0
    side_pool = term.get("side_pool") or 0.0
    out = {"mid": None, "spread_c": None, "sides": {}}
    if not b or not a:
        for name in ("bid", "ask"):
            out["sides"][name] = {"kind": "empty", "est_day": 0.0, "share": 0.0}
        return out
    mid = (b[0][0] + a[0][0]) / 2
    out["mid"], out["spread_c"] = mid, round((a[0][0] - b[0][0]) * 100, 4)
    band = {"bid": in_band(b, mid, ms), "ask": in_band(a, mid, ms)}
    have = {k: sum(q for _p, q in v) for k, v in band.items()}
    for name, other in (("bid", "ask"), ("ask", "bid")):
        lv = band[name]
        price = (b if name == "bid" else a)[0][0]
        col = price if name == "bid" else 1.0 - price
        col = max(col, tick)
        qty = stake_usd / col
        gap = max(target - have[name], 0.0)
        other_gap = max(target - have[other], 0.0)
        row = {"price": price, "collateral_per_share": col, "have": have[name], "gap": gap,
               "other_have": have[other],
               "ahead": lv[0][1] if lv and abs(lv[0][0] - price) < tick / 2 else 0.0,
               "levels": len(lv)}
        if not lv:
            # the best price itself is outside the band: the spread is
            # wider than twice the Max Spread
            row.update(kind="both" if other_gap else "wall", qty=max(qty, gap), share=0.0,
                       est_day=0.0, wide=True)
            row["cost"] = row["qty"] * col
            out["sides"][name] = row
            continue
        if gap <= EPS and other_gap <= EPS:
            kind, use = "pays", qty
        elif gap > EPS and other_gap <= EPS:
            kind, use = "wall", max(qty, gap)
        elif gap <= EPS:
            kind, use = "other", qty
        else:
            kind, use = "both", max(qty, gap)
        share = join_share(lv, name == "bid", price, use, tick, df, target)
        earns = kind in ("pays", "wall")
        row.update(kind=kind, qty=use, cost=use * col, share=share if earns else 0.0,
                   share_if_other_fills=share,
                   est_day=share * side_pool if earns else 0.0,
                   need_usd=gap * col if gap > EPS else 0.0)
        row["pct_day"] = (row["est_day"] / row["cost"] * 100) if row["cost"] else 0.0
        out["sides"][name] = row
    return out


def own_estimates(bids: dict, asks: dict, tick: float, term: dict, mine: list[dict]) -> list[dict]:
    """What orders that ALREADY rest in this book earn now. `mine` is the
    account's orders in this market: {"id", "side" ("bid"/"ask"), "price",
    "qty"}. The book holds them already, so nothing is added; a level the
    book shows smaller than our own size there (the list ran ahead of the
    book) is taken at our size. Returns one dict an order: share, est_day,
    pays, and `why` in words when it earns nothing. `far`: it is so far
    behind the best price that it earns nothing worth a word, and its
    shares count for the Target Size of the side; `held`: the market pays;
    `spare`: its side has the Target Size without it."""
    b, a = levels_of(bids, True), levels_of(asks, False)
    target, df, ms = term["target"], term["df"], term.get("max_spread") or 0.0
    side_pool = term.get("side_pool") or 0.0
    out = []
    if not b or not a:
        return [{"id": o["id"], "share": 0.0, "est_day": 0.0, "pays": False,
                 "why": "one side of the book is empty", "far": False, "held": False, "spare": False} for o in mine]
    mid = (b[0][0] + a[0][0]) / 2
    sides = {}
    for name, lv, buy in (("bid", b, True), ("ask", a, False)):
        own = {}
        for o in mine:
            if o["side"] == name:
                key = round(o["price"] / tick)
                own[key] = own.get(key, 0.0) + o["qty"]
        merged = {round(p / tick): q for p, q in lv}
        for key, q in own.items():
            merged[key] = max(merged.get(key, 0.0), q)
        full = sorted(((k * tick, q) for k, q in merged.items()), key=lambda x: -x[0] if buy else x[0])
        band = in_band(full, mid, ms)
        have = sum(q for _p, q in band)
        weights, cum, denom = {}, 0.0, 0.0
        if band:
            best = band[0][0]
            for p, q in band:
                w = df ** round(abs(best - p) / tick)
                weights[round(p / tick)] = w
                denom += q * w
                cum += q
                if cum >= target - EPS:
                    break
        sides[name] = {"have": have, "weights": weights, "denom": denom, "best": round(band[0][0] / tick) if band else 0,
                       "band": {round(p / tick) for p, _q in band}}
    pays = sides["bid"]["have"] >= target - EPS and sides["ask"]["have"] >= target - EPS
    for o in mine:
        sd = sides[o["side"]]
        key = round(o["price"] / tick)
        other = "ask" if o["side"] == "bid" else "bid"
        if key not in sd["band"]:
            why, share = "the order is too far from the midpoint", 0.0
        elif sd["have"] < target - EPS:
            why, share = f"the {o['side']} side is under the Target Size", 0.0
        elif sides[other]["have"] < target - EPS:
            why, share = f"the {other} side is under the Target Size", 0.0
        elif key not in sd["weights"]:
            why, share = "orders at better prices fill the Target Size", 0.0
        else:
            why, share = "", (o["qty"] * sd["weights"][key] / sd["denom"]) if sd["denom"] else 0.0
        out.append({"id": o["id"], "share": share, "est_day": share * side_pool if pays else 0.0,
                    "pays": pays and share > 0, "why": why, "held": pays, "spare": sd["have"] - o["qty"] >= target - EPS,
                    "far": key in sd["band"] and df ** abs(sd["best"] - key) < FAR_W})
    return out


def new_order(bids: dict, asks: dict, tick: float, term: dict, side: str, price: float,
              qty: float) -> dict:
    """What ONE more order would earn on this book, and why when it earns
    nothing: the book with the order in it, read by own_estimates. So the
    number before an order is placed is the number "My orders" shows
    after it (recorder/orders.py, the review)."""
    own = dict(bids if side == "bid" else asks)
    here = next((p for p in own if abs(float(p) - price) < tick / 2), None)
    if here is None:
        own[f"{price:.4f}"] = str(qty)
    else:
        own[here] = str(float(own[here]) + qty)
    return own_estimates(own if side == "bid" else bids, asks if side == "bid" else own, tick, term,
                         [{"id": "new", "side": side, "price": price, "qty": qty}])[0]


def walk(levels, qty: float):
    """The average price for `qty` traded against `levels` (best first),
    or None when they do not hold that much."""
    left, paid = qty, 0.0
    for p, q in levels:
        take = min(left, q)
        paid += take * p
        left -= take
        if left <= EPS:
            return paid / qty
    return None


def pair_of(slug: str) -> str | None:
    """The other outcome of a two-outcome event (a state, the party, the
    House): "...-dem" <-> "...-rep". None for anything else."""
    if slug.endswith("-dem"):
        return slug[:-3] + "rep"
    if slug.endswith("-rep"):
        return slug[:-3] + "dem"
    return None


def if_filled(side: str, price: float, qty: float, bids: dict, asks: dict, tick: float,
              term: dict, pair_bids: dict | None, pair_asks: dict | None) -> dict:
    """The ways out once an order of `qty` at `price` has filled, on the
    books as they stand (a fill usually comes with a move against the
    order, so these are the kind end of the range). Dollars, before fees;
    None where the books cannot say.

      rest   an exit order resting on the other side of the same market:
             the price it would join, what it would earn a day while it
             waits, and the gain or loss if it fills there;
      back   trading out at once against the orders that remain;
      hedge  trading the other outcome of a two-outcome event and holding
             both to the end: one of the two pays $1.
    """
    b, a = levels_of(bids, True), levels_of(asks, False)
    long = side == "bid"
    out = {"rest_price": None, "rest_est_day": 0.0, "rest_gain": None, "rest_kind": "empty",
           "back": None, "hedge": None, "flat": None}
    exit_levels = a if long else b
    if exit_levels:
        exit_price = exit_levels[0][0]
        col = max((1.0 - exit_price) if long else exit_price, tick)
        m = market_spots(bids, asks, tick, term, qty * col)
        r = m["sides"]["ask" if long else "bid"]
        out.update(rest_price=exit_price, rest_kind=r["kind"],
                   rest_est_day=r["est_day"] if r["kind"] == "pays" else 0.0,
                   rest_gain=((exit_price - price) if long else (price - exit_price)) * qty)
    left = ([x for x in b if x[0] < price - EPS] if long else [x for x in a if x[0] > price + EPS])
    px = walk(left, qty)
    if px is not None:
        out["back"] = ((px - price) if long else (price - px)) * qty
    if pair_bids is not None or pair_asks is not None:
        if long:
            other = walk(levels_of(pair_asks or {}, False), qty)
            if other is not None:
                out["hedge"] = (1.0 - price - other) * qty
        else:
            other = walk(levels_of(pair_bids or {}, True), qty)
            if other is not None:
                out["hedge"] = (price + other - 1.0) * qty
    known = [x for x in (out["back"], out["hedge"]) if x is not None]
    out["flat"] = max(known) if known else None
    return out


def to_target(levels, target: float) -> tuple:
    """The levels from the best price until the Target Size is reached:
    all an estimate for a new order on that side can depend on (more
    size only ever shortens the walk)."""
    out, cum = [], 0.0
    for p, q in levels:
        out.append((p, q))
        cum += q
        if cum >= target - EPS:
            break
    return tuple(out)


def learn(got: list[tuple[float, float, float]]) -> tuple[float, ...]:
    """What his own orders say of the prediction: for orders with a small,
    a middle and a large part of a side, dollars measured over dollars
    predicted. `got`: (part of the side, predicted, measured), of the first
    24 hours of each order. LEARN_USD of orders that did just what was
    predicted are counted with them, so that a few orders change little."""
    out = []
    for i in range(3):
        some = [x for x in got if bisect.bisect_right(PARTS, x[0]) == i]
        pred, meas = sum(x[1] for x in some), sum(x[2] for x in some)
        out.append(round(min(max((meas + LEARN_USD) / (pred + LEARN_USD), LEARN_LOW), LEARN_HIGH), 4))
    return tuple(out)


def learned_at(part: float, learned: tuple[float, ...]) -> float:
    """The correction for this part of a side, in a line between the middles of the three."""
    if part <= MIDDLES[0]:
        return learned[0]
    for (a, b), (x, y) in zip(zip(MIDDLES, MIDDLES[1:]), zip(learned, learned[1:])):
        if part <= b:
            return x + (y - x) * (part - a) / (b - a)
    return learned[-1]


def expected(now: float, before: float | None, side_pool: float, learned: tuple[float, ...] = (1.0, 1.0, 1.0)) -> float:
    """What an order will earn a day over its first 24 hours: the number
    that is predicted.

    Owner, 2026-12-26, with the hours before at 70% and 68%: "This is
    clearly not well correlated. See what you can do to fix it." Tested on
    the first 24 hours of 167 of his orders, and on 14,800
    paper orders in the states:

      the lower of the book now and the six hours before. The hours before
      say nothing of a book that has just changed: an order at a price that
      is now behind others was promised what the best price had earned;
      less CROWD of it for a whole side. An order that would hold most of
      a side does not stay alone: those of his above 60% of a side earned
      half of what the book said, those under 30% all of it.

    Measured over predicted went from 75% to 109%, the correlation from
    0.55 to 0.78, and the miss of one order from 68% to 40%.

    "Sorry I meant calibrated. The ev should take this into account" (the
    same day): so what his own orders then did corrects it (learn). Tested
    in the order of time, each order with only what was known a day before
    it: measured over predicted 101%, and 94% to 115% for the small, the
    middle and the large predictions (without it 86% to 124%)."""
    x = now if before is None else min(now, before)
    if side_pool <= 0:
        return max(x, 0.0)
    part = min(x / side_pool, 1.0)
    return max(x * (1.0 - CROWD * part) * learned_at(part, learned), 0.0)


def long_run(got: list[tuple[float, float]] = ()) -> float:
    """What an order that is left where it is earns in the long run, as a
    part of its first 24 hours.

    Owner, 2026-12-26: "Are you addressing the decay of earnings over time
    as well?", then "Either the expected value should be indefinite or I
    should be choosing which orders I should keep each day. I don't think
    the second makes much sense where I'm in a stable market and making
    money ... But look into it". Looked into on the week of 12-21:

      25 paper orders with the best EV, left alone, were worth $14.53,
      $15.49 and $14.75 on their first three days: they did not fade.
      Chosen again each day they were worth no more ($14.62 a day against
      $14.93), for 15 changes a day. Taken off only when the EV went under
      0: $16.29, for 3 changes a day (recorder/drops.py, worn_out).

      His own orders did fade: after two days they earned 64% of their
      first day (16 orders). Other people join a side that pays him, which
      a paper order does not show.

    So the expected value is that of an order that stays, at the level
    between these two. `got`: for each newer order of his that was there
    for more than two days, (what its first day would have paid for the
    later time, what the later time paid)."""
    was, then = SEEN[0] + sum(x[0] for x in got), SEEN[1] + sum(x[1] for x in got)
    return round(min((then + FLAT_USD) / (was + FLAT_USD), 1.2), 4)


def est_in(snap, side: str, price: float, qty: float, tick: float, term: dict) -> float:
    """What an order of `qty` at `price` would have earned a day on one
    kept reading of the book (`snap` = time, midpoint, bids, asks)."""
    _ts, mid, bb, aa = snap
    if mid is None:
        return 0.0
    ms = term.get("max_spread") or 0.0
    if ms and abs(price - mid) > ms + EPS:
        return 0.0
    own, other = (bb, aa) if side == "bid" else (aa, bb)
    if sum(q for _p, q in other) < term["target"] - EPS:
        return 0.0
    return join_share(list(own), side == "bid", price, qty, tick, term["df"],
                      term["target"]) * (term.get("side_pool") or 0.0)


class Past:
    """What each market side WOULD have earned, minute by minute (owner,
    2026-12-21: the number to show is "time weighted, this is what things
    are looking like over some relevant period ... the ups and downs of
    what you could be earning, and then the average ... daily rate"; and
    the prediction for an order "should be a weighted average of what the
    market looks like over some window prior to the order", not only the
    book at the second it is placed).

    Two things are kept, one reading a minute, six hours:
      grid   for every side and each of the page's order sizes, the
             estimate a day for one new order joining the best price;
      snaps  each market's book as far as the Target Size on both sides
             (kept only when it changed), so that an order at ANY price
             and size can be priced on the hours before it was placed.
    """

    def __init__(self):
        self.t: dict[str, array] = {}
        self.grid: dict[tuple, array] = {}
        self.snaps: dict[str, collections.deque] = {}
        self.at = 0.0

    def sample(self, live, terms, now: float) -> int:
        n = 0
        for slug, term in terms.by_slug.items():
            if slug not in live.books.bids:
                continue
            bids, asks = live.books.bids[slug], live.books.asks.get(slug) or {}
            tick = live.tick.get(slug, 0.01)
            b, a = levels_of(bids, True), levels_of(asks, False)
            if b and a:
                mid = (b[0][0] + a[0][0]) / 2
                ms = term.get("max_spread") or 0.0
                snap = (mid, to_target(in_band(b, mid, ms), term["target"]),
                        to_target(in_band(a, mid, ms), term["target"]))
            else:
                snap = (None, (), ())
            d = self.snaps.setdefault(slug, collections.deque())
            if not d or d[-1][1:] != snap:
                d.append((now,) + snap)
            while len(d) > 1 and d[1][0] <= now - PAST_KEEP * PAST_EVERY_S:
                d.popleft()
            times = self.t.setdefault(slug, array("d"))
            times.append(now)
            trim = len(times) > PAST_KEEP
            if trim:
                del times[0]
            for stake in GRID:
                m = market_spots(bids, asks, tick, term, stake)
                for side in ("bid", "ask"):
                    arr = self.grid.setdefault((slug, side, stake), array("f"))
                    arr.append(m["sides"][side].get("est_day") or 0.0)
                    if trim:
                        del arr[0]
            n += 1
        for slug in [s for s in self.t if s not in terms.by_slug]:
            del self.t[slug]
            self.snaps.pop(slug, None)
            for key in [k for k in self.grid if k[0] == slug]:
                del self.grid[key]
        self.at = now
        return n

    def view(self, slug: str, side: str, stake: float, window_s: float, now: float) -> dict | None:
        """Over the readings of the last `window_s`: the average estimate
        a day, the lowest and highest reading, the part of the time it
        earned at all, and the minutes the readings cover."""
        times, arr = self.t.get(slug), self.grid.get((slug, side, stake))
        if not times or arr is None:
            return None
        i = 0
        while i < len(times) and times[i] < now - window_s:
            i += 1
        vals = arr[i:]
        if not len(vals):
            return None
        # the minutes are the readings there are: a stretch with none
        # (a restart, a hole in the recorded files) is not counted
        return {"avg": sum(vals) / len(vals), "lo": min(vals), "hi": max(vals),
                "on": sum(1 for v in vals if v > 0) / len(vals),
                "min": round(len(vals) * PAST_EVERY_S / 60.0, 1)}

    def unknown_from(self, when: float) -> None:
        """From `when` the books were not recorded: an order priced over
        the past (`order`) leaves the time out until the next reading."""
        for d in self.snaps.values():
            if d and d[-1][1] != UNKNOWN and d[-1][0] < when:
                d.append((when, UNKNOWN, (), ()))

    def prepend(self, old: "Past") -> int:
        """Put the readings of an earlier time (recorder/refill.py) in
        front of this one's. Only readings older than this one's first
        are taken, market by market. Returns the readings added, counted
        on the market with the most."""
        most = 0
        for slug, ot in old.t.items():
            mine = self.t.get(slug)
            cut = mine[0] if mine else (self.at or float("inf"))
            k = 0
            while k < len(ot) and ot[k] < cut - PAST_EVERY_S / 2:
                k += 1
            if not k:
                continue
            room = max(PAST_KEEP - (len(mine) if mine else 0), 0)
            lo = max(k - room, 0)
            self.t[slug] = array("d", ot[lo:k]) + (mine if mine else array("d"))
            n_mine = len(mine) if mine else 0
            for side in ("bid", "ask"):
                for stake in GRID:
                    key = (slug, side, stake)
                    og, mg = old.grid.get(key), self.grid.get(key)
                    front = array("f", og[lo:k]) if og is not None and len(og) == len(ot) \
                        else array("f", [0.0] * (k - lo))
                    back = mg if mg is not None and len(mg) == n_mine else array("f", [0.0] * n_mine)
                    self.grid[key] = front + back
            keep = [x for x in old.snaps.get(slug, ()) if x[0] < cut]
            if keep:
                if keep[-1][1] != UNKNOWN and cut - ot[k - 1] > 2 * PAST_EVERY_S and cut != float("inf"):
                    keep.append((ot[k - 1] + PAST_EVERY_S, UNKNOWN, (), ()))
                self.snaps[slug] = collections.deque(keep + list(self.snaps.get(slug, ())))
            most = max(most, k - lo)
        return most

    def order(self, slug: str, side: str, price: float, qty: float, tick: float, term: dict,
              before: float, window_s: float) -> dict | None:
        """The time-weighted average of what an order of `qty` at `price`
        would have earned a day over the `window_s` before `before`."""
        d = self.snaps.get(slug)
        if not d:
            return None
        start, end = before - window_s, min(before, self.at)
        total, covered = 0.0, 0.0
        snaps = list(d)
        for i, snap in enumerate(snaps):
            lo = max(snap[0], start)
            hi = min(snaps[i + 1][0] if i + 1 < len(snaps) else end, end)
            if hi <= lo or snap[1] == UNKNOWN:
                continue
            total += est_in(snap, side, price, qty, tick, term) * (hi - lo)
            covered += hi - lo
        if covered < PAST_EVERY_S:
            return None
        return {"avg": total / covered, "min": round(covered / 60.0, 1)}


    def then(self, slug: str, when: float) -> tuple | None:
        """The kept reading of the book at `when`: (time, midpoint, bids,
        asks), each side as far as the Target Size. None when it is not
        known, or a side was empty."""
        got = None
        for snap in self.snaps.get(slug, ()):
            if snap[0] > when:
                break
            got = snap
        return got if got is not None and got[1] not in (None, UNKNOWN) else None

    def _readings(self, slug: str, term: dict, end: float, window_s: float, his=()):
        """The readings of the `window_s` before `end`: each one, the
        seconds it stood for, what each side held of the shares that count,
        and if both held the Target Size, so that the market paid. `his`:
        his orders of now, each counted in the readings from before it too."""
        snaps, ms, target = list(self.snaps.get(slug, ())), term.get("max_spread") or 0.0, term["target"]
        for i, snap in enumerate(snaps):
            lo, hi = max(snap[0], end - window_s), min(snaps[i + 1][0] if i + 1 < len(snaps) else max(self.at, snap[0]), end)
            if hi <= lo or snap[1] == UNKNOWN:
                continue
            held = {k: sum(q for _p, q in side) for k, side in zip(("bid", "ask"), snap[2:4])}
            for o in his if snap[1] is not None else ():
                if (o.get("first_ms") or 0) / 1000.0 > snap[0] and (not ms or abs(o["price"] - snap[1]) <= ms + EPS):
                    held[o["side"]] += o["qty"]
            yield snap, hi - lo, held, snap[1] is not None and all(q >= target - EPS for q in held.values())

    def paid_part(self, slug: str, term: dict, end: float, window_s: float, his=()) -> tuple[float, float, int] | None:
        """In which part of the `window_s` before `end` the market paid,
        the minutes known of it, and how many times it began to pay. With
        `his` orders of now: as if they had rested there all the time. The
        shares that he rests to hold a side end its starts and stops, and
        the hour before them says nothing about the next one."""
        paid = known = 0.0
        starts, was = 0, True
        for _snap, s, _held, pays in self._readings(slug, term, end, window_s, his):
            known, paid = known + s, paid + s * pays
            starts, was = starts + (pays and not was), pays
        return (paid / known, known / 60.0, starts) if known >= PAST_EVERY_S else None

    def while_paid(self, slug: str, o: dict, tick: float, term: dict, end: float, window_s: float) -> float | None:
        """What this order of his earned a day in the readings of the
        `window_s` before `end` in which the market paid; None with less
        than three minutes of them. It rested there itself, so nothing is
        added to the book."""
        usd = paid = 0.0
        since, df = (o.get("first_ms") or 0) / 1000.0, term["df"]
        for snap, s, _held, pays in self._readings(slug, term, end, window_s):
            if not pays or snap[0] < since:
                continue
            levels = snap[2 if o["side"] == "bid" else 3]
            score = [q * df ** round(abs(levels[0][0] - p) / tick) for p, q in levels]
            mine = sum(w * min(o["qty"] / q, 1.0) for w, (p, q) in zip(score, levels) if abs(p - o["price"]) < tick / 2)
            paid += s
            usd += s * mine / sum(score) * (term.get("side_pool") or 0.0)
        return usd / paid if paid >= 3 * PAST_EVERY_S - EPS else None

    def held_for(self, slug: str, off: dict, tick: float, term: dict, end: float, window_s: float) -> float:
        """For how many seconds up to `end`, at most `window_s`, the side of
        his order `off` held the Target Size in every reading without it.
        Time that was not recorded does not count."""
        side, since, held_s = off["side"], (off.get("first_ms") or 0) / 1000.0, 0.0
        for snap, s, held, _pays in self._readings(slug, term, end, window_s):
            q = held[side]
            if snap[0] >= since - PAST_EVERY_S:       # it can be in this reading, where the side reached as far as its price
                q -= sum(min(x, off["qty"]) for p, x in snap[2 if side == "bid" else 3] if abs(p - off["price"]) < tick / 2)
            held_s = held_s + s if snap[1] is not None and q >= term["target"] - EPS else 0.0
        return held_s

    def last_short(self, slug: str, term: dict, end: float, window_s: float, his=()) -> dict:
        """What each side held at the last reading of the window in which
        the market did not pay, with `his` orders of now in it:
        {"bid": shares, "ask": shares}."""
        out = {}
        for snap, _s, held, pays in self._readings(slug, term, end, window_s, his):
            if not pays and snap[1] is not None:
                out = held
        return out


class History:
    """Best prices and trades of the last hours, for 'how stable'."""

    def __init__(self):
        self.touch: dict[str, collections.deque] = {}
        self.trades: dict[str, collections.deque] = {}
        self.first_ms: dict[str, int] = {}

    def see_touch(self, slug: str, ms: int, bid, ask) -> None:
        d = self.touch.get(slug)
        if d is None:
            d = self.touch[slug] = collections.deque(maxlen=HIST_MAX)
            self.first_ms.setdefault(slug, ms)
        try:
            pair = (None if bid is None else float(bid), None if ask is None else float(ask))
        except (TypeError, ValueError):
            return
        if d and (d[-1][1], d[-1][2]) == pair:
            return
        d.append((ms, pair[0], pair[1]))
        while len(d) > 1 and d[1][0] < ms - HIST_KEEP_MS:
            d.popleft()            # keep one before the horizon: the state it opened with

    def see_trade(self, slug: str, ms: int, side: str, qty) -> None:
        d = self.trades.get(slug)
        if d is None:
            d = self.trades[slug] = collections.deque(maxlen=HIST_MAX)
            self.first_ms.setdefault(slug, ms)
        try:
            d.append((ms, side, float(qty)))
        except (TypeError, ValueError):
            return
        while d and d[0][0] < ms - HIST_KEEP_MS:
            d.popleft()

    def prepend(self, old: "History") -> None:
        """Put an earlier time's best prices and trades (recorder/
        refill.py) in front of what was seen since the start."""
        for mine_all, old_all in ((self.touch, old.touch), (self.trades, old.trades)):
            for slug, od in old_all.items():
                mine = mine_all.get(slug)
                first = mine[0][0] if mine else None
                keep = [e for e in od if first is None or e[0] < first]
                if keep:
                    mine_all[slug] = collections.deque(keep + list(mine or ()), maxlen=HIST_MAX)
        for slug, ms in old.first_ms.items():
            self.first_ms[slug] = min(ms, self.first_ms.get(slug, ms))

    def forget(self, keep: set[str]) -> None:
        for store in (self.touch, self.trades, self.first_ms):
            for slug in [s for s in store if s not in keep]:
                del store[slug]

    def events(self, slug: str, now_ms: int) -> tuple[int, float]:
        """(how many times takers traded in the last hours, how many hours
        are known). One taker's sweep of many orders counts one time.
        For the fill rate of recorder/value.py."""
        start, last, n = now_ms - WINDOW_H * 3600000, None, 0
        for ms, _side, _q in self.trades.get(slug, ()):
            if start < ms <= now_ms:
                n += last is None or ms - last > EVENT_GAP_S * 1000
                last = ms
        known = now_ms - self.first_ms.get(slug, now_ms)
        return n, max(min(known / 3600000.0, WINDOW_H), 0.0)

    def metrics(self, slug: str, now_ms: int, window_ms: int) -> dict:
        """Over the last `window_ms` (or since the first sight, when
        shorter): how far the midpoint ranged (cents), how many times a
        best price changed, and the shares takers sold and bought."""
        start = now_ms - window_ms
        first = self.first_ms.get(slug, now_ms)
        mids, moves_bid, moves_ask = [], 0, 0
        prev = None
        for ms, bid, ask in self.touch.get(slug, ()):
            if ms > now_ms:
                break
            if ms >= start and prev is not None:
                if bid != prev[0]:
                    moves_bid += 1
                if ask != prev[1]:
                    moves_ask += 1
            if bid is not None and ask is not None:
                if ms >= start:
                    mids.append((bid + ask) / 2)
                else:
                    mids = [(bid + ask) / 2]          # the state the window opened with
            prev = (bid, ask)
        recent = [(side, q) for ms, side, q in self.trades.get(slug, ()) if start <= ms <= now_ms]
        sold = sum(q for side, q in recent if side == "sell")
        bought = sum(q for side, q in recent if side == "buy")
        n = len(recent)
        rng = (max(mids) - min(mids)) * 100 if mids else 0.0
        seen_min = max(min(now_ms - first, window_ms), 0) / 60000.0
        return {"range_c": round(rng, 4), "moves_bid": moves_bid, "moves_ask": moves_ask,
                "sold": sold, "bought": bought, "trades": n, "seen_min": round(seen_min, 1),
                "stable": rng <= STABLE_RANGE_C + EPS and max(moves_bid, moves_ask) <= STABLE_MOVES}


def rows(live, terms, stake_usd: float, window_min: float, now_ms: int,
         past: Past | None = None, value=None, learned: tuple[float, ...] = (1.0, 1.0, 1.0),
         fade: float = 1.0) -> list[dict]:
    """One row for each side of each watched market that has terms. With
    `value` (recorder/value.py) each has what its fills would cost.
    "expect" is the reward a day in the first 24 hours; "hold", which the
    expected value takes, is that of the long run: `fade` of it (long_run)."""
    from .live import label
    out = []
    window_ms = int(window_min * 60000)
    for slug, term in terms.by_slug.items():
        if slug not in live.books.bids:
            continue
        tick = live.tick.get(slug, 0.01)
        m = market_spots(live.books.bids[slug], live.books.asks.get(slug) or {}, tick, term,
                         stake_usd)
        h = live.hist.metrics(slug, now_ms, window_ms)
        group, name = label(slug)
        other = pair_of(slug)
        have_pair = other is not None and other in live.books.bids
        recent = live.hist.events(slug, now_ms) if value is not None else None
        for side, r in m["sides"].items():
            if r["kind"] == "empty":
                continue
            f = if_filled(side, r["price"], r["qty"], live.books.bids[slug],
                          live.books.asks.get(slug) or {}, tick, term,
                          live.books.bids.get(other) if have_pair else None,
                          live.books.asks.get(other) if have_pair else None)
            seen = {}
            if past is not None and stake_usd in GRID:
                for win, window_s in WINDOWS:
                    v = past.view(slug, side, stake_usd, window_s, now_ms / 1000.0)
                    if v is not None:
                        seen.update({f"avg_{win}": round(v["avg"], 4), f"lo_{win}": round(v["lo"], 4),
                                     f"hi_{win}": round(v["hi"], 4), f"on_{win}": round(v["on"], 3),
                                     f"min_{win}": v["min"]})
            risk = {} if value is None else value.of(slug, side, r["price"], r["qty"], tick, *recent)
            first = expected(r["est_day"], seen.get("avg_6h"), term.get("side_pool", 0.0), learned)
            out.append({
                **seen, **risk, "expect": round(first, 4), "hold": round(first * fade, 4),
                "exit_price": f["rest_price"], "exit_est_day": round(f["rest_est_day"], 4),
                "exit_gain": None if f["rest_gain"] is None else round(f["rest_gain"], 2),
                "exit_pays": f["rest_kind"] == "pays",
                "back": None if f["back"] is None else round(f["back"], 2),
                "hedge": None if f["hedge"] is None else round(f["hedge"], 2),
                "flat": None if f["flat"] is None else round(f["flat"], 2),
                "s": slug, "group": group, "name": name, "side": side, "kind": r["kind"],
                "price": r["price"], "qty": round(r["qty"], 2), "cost": round(r["cost"], 2),
                "share": round(r["share"], 5),
                "share_if_other_fills": round(r.get("share_if_other_fills", 0.0), 5),
                "est_day": round(r["est_day"], 4), "pct_day": round(r.get("pct_day", 0.0), 4),
                "gap": round(r["gap"], 2), "need_usd": round(r.get("need_usd", 0.0), 2),
                "have": round(r["have"], 2), "other_have": round(r["other_have"], 2),
                "ahead": round(r["ahead"], 2),
                "wide": bool(r.get("wide")),
                "mid": m["mid"], "spread_c": m["spread_c"], "tick": tick,
                "pid": term["pid"], "pool": term["pool"], "event_n": term.get("event_n", 1),
                "side_pool": round(term.get("side_pool", 0.0), 4), "target": term["target"],
                "df": term["df"], "max_spread": term.get("max_spread") or 0.0,
                "range_c": h["range_c"], "moves": h["moves_bid"] if side == "bid" else h["moves_ask"],
                # what takers did AGAINST this side: sells hit bids, buys lift asks
                "flow": round(h["sold"] if side == "bid" else h["bought"], 2),
                "trades": h["trades"], "seen_min": h["seen_min"], "stable": h["stable"],
            })
    return out
