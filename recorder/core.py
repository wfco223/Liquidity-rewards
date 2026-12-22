"""The recorder's logic: exchange frames in, record lines out. No network,
no clock of its own, no files — so every rule here is testable.

What it keeps, and why it is built this way:

* The exchange sends a WHOLE book in every market-data frame. Writing
  each one would be hundreds of megabytes a day of repeats, so a frame
  is compared with the last book for that market and only the price
  levels whose size CHANGED are written (a level that left the book is
  written with size "0"). The first frame for a market after a connect
  is written whole. Replaying the lines in order rebuilds every book the
  exchange sent — recorder/replay.py does it, and the tests check it.
* Numbers stay the exchange's own decimal strings, trimmed of trailing
  zeros ("0.0900" -> "0.09"). Nothing passes through a float.
* Every line carries two times: "r", when the frame reached this
  machine (nanoseconds since 1970, this machine's clock), and "x", the
  exchange's own time for the book or the trade.
* A trade is written from the trade feed as the exchange sent it. The
  book frames also carry the running count of shares traded; both are
  kept, so a trade the feed never sent shows up as a difference
  (Tally, below) instead of going unnoticed.
* A frame this code does not recognise is never dropped silently: the
  first few of each chunk are written raw, the rest are counted.

Line types ("t"):
  f   a whole book: b (bids, best first) and a (asks, best first) as
      [price, size] pairs; st (the stats that are tracked); ms (the
      market's state). "k":1 marks a checkpoint written from memory at
      the start of a file rather than from a fresh frame; "g":1 marks
      the first book after a gap in the connection.
  d   a change: only the levels that differ from the last book, and
      only the stats that moved.
  tr  one trade: p price, q size, mk/tk the maker's and taker's
      [side, intent], o anything else the exchange sent.
  rf  a whole book read over REST (the independent check on the feed).
  c   the connection opened or closed. Between a close and the next
      open the record has a hole; nothing may be assumed about it.
  e   the exchange refused a subscription.
  u   an unrecognised frame, raw.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

FORMAT_VERSION = 1
UNKNOWN_KEEP = 20            # raw unrecognised frames kept per file
UNKNOWN_CHARS = 2000
# the stats in a market-data frame that are worth a line when they move:
# exchange name -> short name in the record
STATS = {"sharesTraded": "v", "notionalTraded": "nv", "openInterest": "oi",
         "lastTradePx": "lp", "lastTradeQty": "lq"}


def raw_num(v):
    """The exchange writes a number bare ("150000") or wrapped
    ({"value": "0.55", "currency": "USD"})."""
    if isinstance(v, dict):
        v = v.get("value")
    return v


def canon(v) -> str | None:
    """The exchange's decimal as a plain string without trailing zeros.
    None when it is not a number — the caller skips it, never guesses."""
    v = raw_num(v)
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite():
        return None
    if d == 0:
        return "0"
    return format(d.normalize(), "f")


def side_levels(rows) -> dict[str, str]:
    """{price: size} for one side of a book. A zero size is not a level;
    a price sent twice has its sizes added (the feed is one row a price,
    this only keeps a malformed frame from losing size)."""
    out: dict[str, str] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        p = canon(row["px"] if "px" in row else row.get("price"))
        q = canon(row["qty"] if "qty" in row else row.get("size"))
        if p is None or q is None or Decimal(q) == 0:
            continue
        if p in out:
            q = canon(Decimal(out[p]) + Decimal(q))
        out[p] = q
    return out


def ordered(levels: dict[str, str], best_high: bool) -> list[list[str]]:
    return [[p, levels[p]] for p in sorted(levels, key=Decimal, reverse=best_high)]


def diff_levels(old: dict[str, str], new: dict[str, str], best_high: bool) -> list[list[str]]:
    """The levels that differ, as [price, new size]; "0" for one that left."""
    changed = {p: q for p, q in new.items() if old.get(p) != q}
    changed.update({p: "0" for p in old if p not in new})
    return ordered(changed, best_high)


def short(name, prefix: str):
    s = str(name or "")
    return s[len(prefix):] if s.startswith(prefix) else s


class Tally:
    """Shares traded per market, counted two ways since the connection
    opened: added up from the trade feed, and read off the book frames'
    own running total. They should agree; where they do not, the trade
    feed missed something (or the two count differently) and the status
    file says by how much."""

    def __init__(self):
        self.feed: dict[str, Decimal] = {}
        self.base: dict[str, Decimal] = {}
        self.last: dict[str, Decimal] = {}

    def reset(self, slugs) -> None:
        for slug in slugs:
            self.feed.pop(slug, None)
            self.base.pop(slug, None)
            self.last.pop(slug, None)

    def trade(self, slug: str, qty: str | None) -> None:
        if qty is not None:
            self.feed[slug] = self.feed.get(slug, Decimal(0)) + Decimal(qty)

    def total(self, slug: str, shares_traded: str | None) -> None:
        if shares_traded is None:
            return
        d = Decimal(shares_traded)
        self.base.setdefault(slug, d)
        self.last[slug] = d

    def report(self, limit: int = 12) -> dict:
        moved = {s: self.last[s] - self.base[s] for s in self.base
                 if self.last[s] != self.base[s] or self.feed.get(s)}
        for s in self.feed:
            moved.setdefault(s, Decimal(0))
        off = {s: [format(self.feed.get(s, Decimal(0)), "f"), format(m, "f")]
               for s, m in moved.items() if self.feed.get(s, Decimal(0)) != m}
        return {"markets_with_trades": len(moved),
                "agree": len(moved) - len(off),
                "differ": len(off),
                # market -> [shares on the trade feed, shares by the book's count]
                "differ_sample": dict(sorted(off.items())[:limit])}


class Recorder:
    """One per process. Feed it frames; it returns the lines to write."""

    def __init__(self):
        self.bids: dict[str, dict[str, str]] = {}
        self.asks: dict[str, dict[str, str]] = {}
        self.stats: dict[str, dict[str, str]] = {}
        self.mstate: dict[str, str] = {}
        self.xtime: dict[str, str] = {}
        self.heard: dict[str, int] = {}          # slug -> last frame, ns
        self._after_gap: set[str] = set()
        self._known: set[str] = set()
        self.tally = Tally()
        self.n = 0                               # lines made, ever
        self.counts = {"frames": 0, "books_same": 0, "books_full": 0,
                       "books_changed": 0, "trades": 0, "unknown": 0,
                       "refused": 0, "bad": 0}
        self._unknown_kept = 0

    # -- the connection ----------------------------------------------------

    def connection_opened(self, now_ns: int, conn: int, slugs) -> list[dict]:
        """What was known about this connection's markets is now of
        unknown age: the next frame for each is written whole and marked
        as following a gap."""
        slugs = set(slugs)
        self._after_gap |= (self._known & slugs)
        self.tally.reset(slugs)
        return [self._line({"t": "c", "r": now_ns, "ev": "open", "conn": conn,
                            "markets": len(slugs)})]

    def connection_closed(self, now_ns: int, conn: int, why: str) -> list[dict]:
        return [self._line({"t": "c", "r": now_ns, "ev": "close", "conn": conn,
                            "why": str(why)[:200]})]

    def sure(self, slug: str) -> bool:
        """This market's book was sent since its connection last opened:
        what is known of it is the feed's word, not a leftover."""
        return slug in self._known and slug not in self._after_gap

    def forget(self, keep: set[str]) -> None:
        """Markets taken off the list: drop their books."""
        for slug in list(self._known - keep):
            for d in (self.bids, self.asks, self.stats, self.mstate, self.xtime,
                      self.heard):
                d.pop(slug, None)
            self._known.discard(slug)
            self._after_gap.discard(slug)

    # -- frames --------------------------------------------------------------

    def frame(self, raw, now_ns: int) -> list[dict]:
        """One frame from the socket -> the lines it is worth."""
        self.counts["frames"] += 1
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            self.counts["bad"] += 1
            return self._unknown(raw, now_ns)
        if not isinstance(msg, dict):
            return self._unknown(raw, now_ns)
        if msg.get("error"):
            self.counts["refused"] += 1
            return [self._line({"t": "e", "r": now_ns,
                                "id": str(msg.get("requestId") or "")[:40],
                                "error": str(msg.get("error"))[:300]})]
        md = msg.get("marketData")
        if isinstance(md, dict) and md.get("marketSlug"):
            return self._book(md, now_ns)
        tr = msg.get("trade")
        if isinstance(tr, dict) and tr.get("marketSlug"):
            return self._trade(tr, now_ns)
        if isinstance(msg.get("heartbeat"), (dict, str)) or msg == {}:
            return []
        return self._unknown(raw, now_ns)

    def rest_book(self, slug: str, md: dict, now_ns: int) -> list[dict]:
        """A book read over REST: written whole as its own line type and
        compared with the feed's book. Returns the line; `same_version`
        is True/False when the REST book carries the very time stamp the
        feed last sent for this market (so the two MUST be equal), else
        None."""
        bids, asks = side_levels(md.get("bids")), side_levels(md.get("offers") or md.get("asks"))
        x = str(md.get("transactTime") or "")
        line = {"t": "rf", "r": now_ns, "x": x, "s": slug,
                "b": ordered(bids, True), "a": ordered(asks, False)}
        if slug in self._known and x and x == self.xtime.get(slug):
            line["same"] = int(bids == self.bids.get(slug) and asks == self.asks.get(slug))
        return [self._line(line)]

    def checkpoint(self, now_ns: int) -> list[dict]:
        """Every known book, whole, from memory — the first lines of a
        file, so each file can be replayed without the one before it."""
        out = []
        for slug in sorted(self._known):
            line = {"t": "f", "k": 1, "r": now_ns, "x": self.xtime.get(slug, ""),
                    "s": slug, "b": ordered(self.bids[slug], True),
                    "a": ordered(self.asks[slug], False)}
            if self.stats.get(slug):
                line["st"] = dict(self.stats[slug])
            if self.mstate.get(slug):
                line["ms"] = self.mstate[slug]
            if slug in self._after_gap:
                line["stale"] = 1          # not heard since the last connect
            out.append(self._line(line))
        return out

    def new_file(self) -> None:
        self._unknown_kept = 0

    # -- internals -----------------------------------------------------------

    def _line(self, line: dict) -> dict:
        self.n += 1
        line["n"] = self.n
        return line

    def _stats_of(self, md: dict) -> dict[str, str]:
        st = md.get("stats") if isinstance(md.get("stats"), dict) else {}
        out = {}
        for theirs, ours in STATS.items():
            v = canon(st.get(theirs))
            if v is not None:
                out[ours] = v
        return out

    def _book(self, md: dict, now_ns: int) -> list[dict]:
        slug = str(md["marketSlug"])
        bids = side_levels(md.get("bids"))
        asks = side_levels(md.get("offers") if "offers" in md else md.get("asks"))
        stats = self._stats_of(md)
        mstate = short(md.get("state"), "MARKET_STATE_")
        x = str(md.get("transactTime") or "")
        self.heard[slug] = now_ns
        self.tally.total(slug, stats.get("v"))
        first = slug not in self._known
        gap = slug in self._after_gap
        if first or gap:
            line = {"t": "f", "r": now_ns, "x": x, "s": slug,
                    "b": ordered(bids, True), "a": ordered(asks, False)}
            if stats:
                line["st"] = stats
            if mstate:
                line["ms"] = mstate
            if gap:
                line["g"] = 1
            self.counts["books_full"] += 1
        else:
            db = diff_levels(self.bids[slug], bids, True)
            da = diff_levels(self.asks[slug], asks, False)
            old = self.stats.get(slug, {})
            ds = {k: v for k, v in stats.items() if old.get(k) != v}
            line = {"t": "d", "r": now_ns, "x": x, "s": slug}
            if db:
                line["b"] = db
            if da:
                line["a"] = da
            if ds:
                line["st"] = ds
            if mstate != self.mstate.get(slug, ""):
                line["ms"] = mstate
            if len(line) == 4:                       # nothing moved
                self.xtime[slug] = x or self.xtime.get(slug, "")
                self.counts["books_same"] += 1
                return []
            self.counts["books_changed"] += 1
        self.bids[slug], self.asks[slug] = bids, asks
        self.stats[slug] = {**self.stats.get(slug, {}), **stats}
        self.mstate[slug] = mstate
        self.xtime[slug] = x or self.xtime.get(slug, "")
        self._known.add(slug)
        self._after_gap.discard(slug)
        return [self._line(line)]

    def _trade(self, tr: dict, now_ns: int) -> list[dict]:
        slug = str(tr["marketSlug"])
        p, q = canon(tr.get("price")), canon(tr.get("quantity"))
        line = {"t": "tr", "r": now_ns, "x": str(tr.get("tradeTime") or ""),
                "s": slug, "p": p, "q": q}
        for theirs, ours in (("maker", "mk"), ("taker", "tk")):
            who = tr.get(theirs)
            if isinstance(who, dict):
                line[ours] = [short(who.get("side"), "ORDER_SIDE_"),
                              short(who.get("intent"), "ORDER_INTENT_")]
        other = {k: v for k, v in tr.items()
                 if k not in ("marketSlug", "price", "quantity", "tradeTime",
                              "maker", "taker")}
        if other:
            line["o"] = other
        self.tally.trade(slug, q)
        self.counts["trades"] += 1
        return [self._line(line)]

    def _unknown(self, raw, now_ns: int) -> list[dict]:
        self.counts["unknown"] += 1
        if self._unknown_kept >= UNKNOWN_KEEP:
            return []
        self._unknown_kept += 1
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        return [self._line({"t": "u", "r": now_ns, "raw": text[:UNKNOWN_CHARS]})]


def encode(line: dict) -> bytes:
    return json.dumps(line, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
