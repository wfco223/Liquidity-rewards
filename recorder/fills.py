"""How often does an order at the best price fill, and what does it cost?

Paper orders on the recorder's own files. READ-ONLY and offline: it reads
rec/<date>/*.jsonl.gz and writes one small file of numbers that the page's
expected value is made with (recorder/value.py). It calls no exchange.

    python -m recorder.fills FOLDER [--days 7] [--out FILE]

What it does, over all the recorded time:
  * every WINDOW_S it puts a paper order of STAKE dollars at the best
    price of each side of each market, behind the shares that rest there,
    and leaves it for that time. After a full fill the next one goes out
    REPLACE_S later;
  * a trade at the order's price fills it once the shares ahead are gone.
    A trade beyond the price fills as much as was traded, and an order of
    the other side that comes to rest at the price or beyond it fills as
    much as it holds. (Not the whole of ours: most of those that only
    touch a price are a few shares, many less than one.)
  * a fill is priced at what getting out at once would bring LATER_S
    after it: the best bid for shares bought, the best ask for shares sold.

What it writes: a fill rate (whole orders a day) for each kind of order of
recorder/value.py, the loss a share for each price step, and each side's
own days and fills. The first guesses below count as ONE fill for a rate
and FIVE for a loss, so a few hours of data cannot run away with it.

The server with a private store (recorder/private.py) needs no such run: it
feeds a Tape as the lines come, keeps the plain sums of each day (`Tape.sums`,
`Tape.new_day`) and adds up those of the last days (`add_up`, `numbers_of`).

With --behind CENTS the paper orders rest that far behind the best price
(less than 0: one step in front of it). It writes no file: it is how the
table PLACE of recorder/value.py was measured, and how to do it again.
"""

from __future__ import annotations

import argparse
import collections
import glob
import heapq
import json
import lzma
import os
import sys
import time

from .refill import name_time
from .small import ENDS, open_text
from .value import EVENT_GAP_S, STEPS, VERSION, WINDOW_H, kind_of, step_of

STAKE = 100.0
WINDOW_S = 3 * 3600.0
REPLACE_S = 900.0
LATER_S, LATER_MIN_S = 3 * 3600.0, 3600.0
GAP_S = 120.0                 # no line for this long: the feed was not recorded
SETTLE_S = 120.0              # after a start, or a gap: let the books land
EPS = 1e-9
RATE_GUESS = {"1c": {"cheap": 0.04, "other": 0.08},
              "0.1c": {"none": 0.03, "some": 0.2, "busy": 1.0, "unknown": 0.1}}
RATE_WEIGHT = 1.0
# cents a share, from the owner's own fills of 2026 (data/ledger/2026-11-26T2025Z, lots opened by a
# resting order and closed later): 2028 candidates -2.1 on 9,533 shares, midterm races -1.2 on 80,590
LOSS_GUESS_C = {"1c": 2.1, "0.1c": 1.2}
LOSS_WEIGHT = 5.0
LOSS_LO_C, LOSS_HI_C = -2.0, 10.0


class Paper:
    __slots__ = ("price", "qty", "left", "ahead", "at", "step", "kind", "met")

    def __init__(self, price, qty, ahead, at, step, kind):
        self.price, self.qty, self.left, self.ahead, self.at = price, qty, qty, ahead, at
        self.step, self.kind = step, kind     # as they were then: a market can get a finer step later
        self.met = 0.0            # shares of the other side at the price or beyond it, counted already


class Tape:
    """The books, best prices and trades as they were recorded, and the
    paper orders on them. Feed it lines in time order, then `close`."""

    def __init__(self, behind: float = 0.0):
        self.behind = behind                        # cents behind the best price
        self.rate = {s: {k: [0.0, 0.0] for k in kinds} for s, kinds in STEPS.items()}     # filled, days
        self.loss = {s: [0.0, 0.0] for s in STEPS}                                        # cents x part, part
        self.own: dict[str, list] = {}
        self.orders = self.fills = 0
        self.seconds = 0.0
        self.first = self.last = 0.0
        self.fine: set[str] = set()                 # markets with a price that is no whole cent
        self._reset()

    def _reset(self) -> None:
        self.books: dict[str, tuple] = {}
        self.top: dict[str, tuple] = {}
        self.events: dict[str, collections.deque] = {}
        self.last_trade: dict[str, float] = {}
        self.rest: dict[tuple, Paper] = {}
        self.due: list = []                         # (time, number, what, ...)
        self.n = 0
        self.begin = self.window = None             # the first and the next start of paper orders
        self.since = 0.0                            # time before this is counted already (new_day)
        self.now = None

    # -- the recorded lines -----------------------------------------------------
    def line(self, j: dict) -> None:
        t, r = j.get("t"), j.get("r")
        if t not in ("f", "d", "tr") or not r or not j.get("s"):
            return
        ts = r / 1e9
        if self.now is not None and ts - self.now > GAP_S:
            self.close()
        if self.begin is None:
            self.begin = self.window = ts + SETTLE_S
            self.first = self.first or ts
        self._until(ts)
        slug = j["s"]
        if t == "tr":
            self._trade(slug, ts, j)
        elif t == "f":
            self.books[slug] = tuple({float(p): float(q) for p, q in j.get(k) or ()} for k in ("b", "a"))
            self._look(slug, ts, [p for k in ("b", "a") for p, _q in j.get(k) or ()])
        elif slug in self.books:
            seen = []
            for k, side in (("b", self.books[slug][0]), ("a", self.books[slug][1])):
                for p, q in j.get(k) or ():
                    seen.append(p)
                    if float(q) <= 0:
                        side.pop(float(p), None)
                    else:
                        side[float(p)] = float(q)
            self._look(slug, ts, seen)
        self.now = ts

    def close(self) -> None:
        """The recording ends here, or has a hole: what rests is counted
        up to now, and a fill an hour old or older is priced now."""
        if self.now is not None and self.begin is not None:
            for key in list(self.rest):
                self._off(key, self.now)
            for item in sorted(self.due):
                if item[2] == "price" and self.now - item[3] >= LATER_MIN_S:
                    self._price(*item[4:])
            self.seconds += max(self.now - max(self.begin, self.since), 0.0)
            self.last = self.now
        self._reset()

    def forget(self, keep: set[str]) -> None:
        """Markets that are not watched any more: what rests there is
        counted up to now, and no order goes there again."""
        for key in [k for k in self.rest if k[0] not in keep]:
            self._off(key, self.now)
        for slug in [s for s in self.books if s not in keep]:
            for d in (self.books, self.top, self.events, self.last_trade):
                d.pop(slug, None)

    def _until(self, ts: float) -> None:
        """Everything that falls due before this line, in time order."""
        while True:
            soon = self.due[0][0] if self.due else float("inf")
            if self.window is not None and self.window <= min(soon, ts):
                at, self.window = self.window, self.window + WINDOW_S
                for key in list(self.rest):
                    self._off(key, at)
                self.due = [x for x in self.due if x[2] == "price"]
                heapq.heapify(self.due)
                for slug in self.top:
                    for side in ("bid", "ask"):
                        self._on(slug, side, at)
            elif soon <= ts:
                item = heapq.heappop(self.due)
                if item[2] == "price":
                    self._price(*item[4:])
                else:
                    self._on(item[3], item[4], item[0])
            else:
                return

    def _later(self, at: float, *what) -> None:
        self.n += 1
        heapq.heappush(self.due, (at, self.n, *what))

    # -- the paper orders -------------------------------------------------------
    def _on(self, slug: str, side: str, at: float) -> None:
        bid, bid_q, ask, ask_q = self.top.get(slug) or (None,) * 4
        if bid is None or ask is None or (slug, side) in self.rest:
            return
        price, ahead = (bid, bid_q) if side == "bid" else (ask, ask_q)
        money = price if side == "bid" else 1.0 - price
        if money <= EPS:
            return
        if self.behind:
            price = self._elsewhere(slug, side, bid, ask)
            if price is None:
                return
            ahead = self._there(slug, side, price)
        ev = self.events.get(slug, ())
        step = self._step(slug)
        kind = kind_of(step, money, sum(1 for t in ev if t > at - WINDOW_H * 3600), (at - self.begin) / 3600.0)
        self.rest[slug, side] = Paper(price, STAKE / money, ahead, at, step, kind)
        self.orders += 1

    def _elsewhere(self, slug: str, side: str, bid: float, ask: float) -> float | None:
        """The price `behind` cents from the best one; None where the market
        has no such price, or an order there would trade at once."""
        tick = 0.001 if slug in self.fine else 0.01
        off = -tick if self.behind < 0 else self.behind / 100.0
        price = round(bid - off if side == "bid" else ask + off, 4)
        if abs(off / tick - round(off / tick)) > 1e-6 or not tick - EPS <= price <= 1.0 - tick + EPS:
            return None
        return None if (price >= ask - EPS if side == "bid" else price <= bid + EPS) else price

    def _there(self, slug: str, side: str, price: float) -> float:
        levels = self.books[slug][0 if side == "bid" else 1]
        return next((q for p, q in levels.items() if abs(p - price) <= EPS), 0.0)

    def _off(self, key: tuple, at: float) -> None:
        o = self.rest.pop(key)
        days = max(at - o.at, 0.0) / 86400.0
        self.rate[o.step][o.kind][1] += days
        self.own.setdefault("|".join(key), [0.0, 0.0])[0] += days

    def _fill(self, key: tuple, qty: float, at: float) -> None:
        o = self.rest[key]
        part = qty / o.qty
        o.left -= qty
        self.rate[o.step][o.kind][0] += part
        self.own.setdefault("|".join(key), [0.0, 0.0])[1] += part
        self.fills += 1
        self._later(at + LATER_S, "price", at, key[0], key[1], o.price, part)
        if o.left <= EPS * o.qty:
            self._off(key, at)
            if self.window is None or at + REPLACE_S < self.window:
                self._later(at + REPLACE_S, "again", *key)

    def _price(self, slug: str, side: str, price: float, part: float) -> None:
        if slug not in self.top:                    # not watched any more
            return
        bid, _bq, ask, _aq = self.top[slug]
        lost = price - (bid or 0.0) if side == "bid" else (1.0 if ask is None else ask) - price
        row = self.loss[self._step(slug)]
        row[0] += part * min(max(lost * 100.0, LOSS_LO_C), LOSS_HI_C)
        row[1] += part

    def _step(self, slug: str) -> str:
        return step_of(0.001 if slug in self.fine else 0.01)

    def _look(self, slug: str, ts: float, prices) -> None:
        """The best prices after a change, and what they did to an order."""
        if slug not in self.fine and any(abs(float(p) * 100 - round(float(p) * 100)) > 1e-6 for p in prices):
            self.fine.add(slug)
        b, a = self.books[slug]
        bid, ask = max(b, default=None), min(a, default=None)
        self.top[slug] = (bid, b.get(bid, 0.0), ask, a.get(ask, 0.0))
        for side, best, levels in (("bid", ask, a), ("ask", bid, b)):
            o = self.rest.get((slug, side))
            if o is None:
                continue
            if best is None or (best > o.price + EPS if side == "bid" else best < o.price - EPS):
                o.met = 0.0
                continue
            there = sum(q for p, q in levels.items() if (p <= o.price + EPS if side == "bid" else p >= o.price - EPS))
            new, o.met = there - o.met, max(there, o.met)
            if new > EPS:
                self._fill((slug, side), min(o.left, new), ts)

    def _trade(self, slug: str, ts: float, j: dict) -> None:
        try:
            price, qty = float(j["p"]), float(j["q"])
        except (KeyError, TypeError, ValueError):
            return
        if ts - self.last_trade.get(slug, -1e18) > EVENT_GAP_S:
            ev = self.events.setdefault(slug, collections.deque())
            ev.append(ts)
            while ev[0] < ts - WINDOW_H * 3600:
                ev.popleft()
        self.last_trade[slug] = ts
        side = {"SELL": "bid", "BUY": "ask"}.get(str((j.get("tk") or [""])[0]).upper())
        o = self.rest.get((slug, side))
        if o is None:
            return
        best = self.top.get(slug) or (None,) * 4
        best_p, best_q = (best[0], best[1]) if side == "bid" else (best[2], best[3])
        if self.behind and slug in self.books:      # who left the line there is not ahead any more
            o.ahead = min(o.ahead, self._there(slug, side, o.price))
        if price < o.price - EPS if side == "bid" else price > o.price + EPS:
            self._fill((slug, side), min(o.left, qty), ts)
        elif abs(price - o.price) <= EPS:
            if best_p is not None and abs(best_p - o.price) <= EPS:
                o.ahead = min(o.ahead, best_q)
            got, o.ahead = min(o.left, max(qty - o.ahead, 0.0)), max(o.ahead - qty, 0.0)
            if got > 0:
                self._fill((slug, side), got, ts)

    # -- the numbers ------------------------------------------------------------
    def sums(self, running: bool = False) -> dict:
        """What was counted, as plain sums. With `running`, the orders that
        still rest count up to now, and go on resting."""
        rate = {s: {k: list(v) for k, v in kinds.items()} for s, kinds in self.rate.items()}
        own = {k: list(v) for k, v in self.own.items()}
        seconds, last = self.seconds, self.last
        if running and self.now is not None and self.begin is not None:
            for (slug, side), o in self.rest.items():
                days = max(self.now - o.at, 0.0) / 86400.0
                rate[o.step][o.kind][1] += days
                own.setdefault(f"{slug}|{side}", [0.0, 0.0])[0] += days
            seconds += max(self.now - max(self.begin, self.since), 0.0)
            last = self.now
        return {"v": VERSION, "first": self.first, "last": last, "seconds": seconds, "orders": self.orders, "fills": self.fills,
                "rate": rate, "loss": {s: list(v) for s, v in self.loss.items()}, "own": own}

    def new_day(self) -> dict:
        """The sums up to now, and the count starts again from nothing. The
        books, the last trades and the orders that rest go on as they are."""
        out = self.sums(running=True)
        for s, kinds in self.rate.items():
            self.rate[s] = {k: [0.0, 0.0] for k in kinds}
            self.loss[s] = [0.0, 0.0]
        self.own, self.orders, self.fills, self.seconds = {}, 0, 0, 0.0
        if self.now is not None:
            self.first = self.last = self.since = self.now
            for o in self.rest.values():
                o.at = max(o.at, self.now)
        return out

    def numbers(self, made: float) -> dict:
        return numbers_of(self.sums(), made)


def add_up(parts: list[dict]) -> dict | None:
    """The sums of several tapes as one. A part that is not in order, or
    was counted in another way, is left out; None when none is left."""
    out = None
    for p in parts:
        try:
            if p["v"] != VERSION:
                continue
            got = {"v": VERSION, "first": float(p["first"]), "last": float(p["last"]), "seconds": float(p["seconds"]),
                   "orders": int(p["orders"]), "fills": int(p["fills"]),
                   "rate": {s: {k: [float(x) for x in p["rate"][s][k]] for k in kinds} for s, kinds in STEPS.items()},
                   "loss": {s: [float(x) for x in p["loss"][s]] for s in STEPS},
                   "own": {str(k): [float(v[0]), float(v[1])] for k, v in p["own"].items()}}
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
        if out is None:
            out = got
            continue
        out["first"] = min(x for x in (out["first"], got["first"], float("inf")) if x) if out["first"] or got["first"] else 0.0
        out["last"] = max(out["last"], got["last"])
        for k in ("seconds", "orders", "fills"):
            out[k] += got[k]
        for s, kinds in STEPS.items():
            for a, b in [(out["rate"][s][k], got["rate"][s][k]) for k in kinds] + [(out["loss"][s], got["loss"][s])]:
                a[0], a[1] = a[0] + b[0], a[1] + b[1]
        for k, (d, n) in got["own"].items():
            row = out["own"].setdefault(k, [0.0, 0.0])
            row[0], row[1] = row[0] + d, row[1] + n
    return out


def numbers_of(sums: dict, made: float) -> dict:
    """The file that recorder/value.py reads, from the sums."""
    rate = {s: {k: round((n + RATE_WEIGHT) / (d + RATE_WEIGHT / RATE_GUESS[s][k]), 5)
                for k, (n, d) in kinds.items()} for s, kinds in sums["rate"].items()}
    loss = {s: round(min(max((v[0] + LOSS_WEIGHT * LOSS_GUESS_C[s]) / (v[1] + LOSS_WEIGHT), 0.0), LOSS_HI_C), 3)
            for s, v in sums["loss"].items()}
    return {"v": VERSION, "made_ms": int(made * 1000), "from_ms": int(sums["first"] * 1000), "to_ms": int(sums["last"] * 1000),
            "hours": round(sums["seconds"] / 3600.0, 2), "orders": sums["orders"], "fills": sums["fills"],
            "order_days": round(sum(d for kinds in sums["rate"].values() for _n, d in kinds.values()), 2),
            "filled": round(sum(n for kinds in sums["rate"].values() for n, _d in kinds.values()), 2),
            "rate": rate, "loss_c": loss,
            "seen": {s: {k: [round(n, 3), round(d, 3)] for k, (n, d) in kinds.items()} for s, kinds in sums["rate"].items()},
            "own": {k: [round(d, 4), round(n, 4)] for k, (d, n) in sorted(sums["own"].items()) if d > 0 or n > 0}}


def read(files, behind: float = 0.0) -> Tape:
    """The tape of recorded files, given in time order."""
    tape = Tape(behind)
    for path in files:
        try:
            with open_text(path) as f:
                for text in f:
                    try:
                        tape.line(json.loads(text))
                    except ValueError:
                        continue                    # a cut line: the rest of the file still counts
        except (OSError, EOFError, lzma.LZMAError) as e:
            print(f"left out {os.path.basename(path)}: {type(e).__name__}", file=sys.stderr)
    tape.close()
    return tape


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fill numbers from the recorder's files")
    ap.add_argument("folder", help="where the recorded files are (rec/<date>/*.jsonl.gz or .xz)")
    ap.add_argument("--days", type=float, default=7.0, help="only the files of the last days, counted from the newest")
    ap.add_argument("--out", default="", help="write the numbers to this file")
    ap.add_argument("--behind", type=float, default=0.0, help="paper orders this many cents behind the best price; -1: in front of it")
    a = ap.parse_args(argv)
    files = [(name_time(os.path.basename(p)), p) for end in ENDS
             for p in glob.glob(os.path.join(a.folder, "**", "*" + end), recursive=True)]
    files = sorted((t, p) for t, p in files if t is not None)
    if not files:
        print("no recorded files there", file=sys.stderr)
        return 1
    files = [p for t, p in files if t >= files[-1][0] - a.days * 86400]
    if a.behind:
        tape = read(files, a.behind)
        for step, kinds in tape.rate.items():
            n, d = (sum(v[i] for v in kinds.values()) for i in (0, 1))
            print(f"{step} markets, {a.behind:g} cents behind: {n:.2f} fills in {d:.1f} days of orders" + (f" = {n / d:.4f} a day" if d else ""))
        return 0
    got = read(files).numbers(time.time())
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(got, f, separators=(",", ":"))
            f.write("\n")
    print(json.dumps({k: v for k, v in got.items() if k != "own"}, indent=1))
    print(f"{len(files)} files, {len(got['own'])} sides")
    return 0


if __name__ == "__main__":
    sys.exit(main())
