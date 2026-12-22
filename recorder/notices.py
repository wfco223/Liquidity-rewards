"""What he must see until he clears it: an order that filled, an order
that stopped earning, an order that is gone.

Owner, 2026-12-21: "on the widget if one of my orders fills that should
be what is on the widget until I clear it out. Same thing if one of my
orders is no longer earning after previously having earned." Asked what
the widget should do when such an order earns again by itself: "Remove
it by itself".

    filled    the exchange's trade record names an order of his: all of
              it or a part. One notice an order, brought up to date with
              each new trade.
    stopped   an order that earned before (EARNED_S or longer) has earned
              nothing for STOPPED_S. Nothing is said while it is not
              known (the feed is down, the terms are not read). It goes
              away by itself when the order earns again, or is no longer
              there.
    gone      an order that earned before left the open list, he did not
              cancel it on the page, and the trade record, read for
              GONE_S more, names no fill of it. The exchange took it off
              (it has removed every resting order at once: 2026-09-11,
              2026-09-18), or he cancelled it in the exchange's own app.

This file keeps them; recorder/mine.py finds them. It reads nothing and
places nothing. Clearing is the widget's own: it remembers what he
cleared, and `at` says how new a notice is, so a notice he cleared comes
back only when there is news in it (more of the order filled, or the
order stopped a second time).
"""

from __future__ import annotations

import hashlib

STOPPED_S = 300.0         # no reward for this long, after it earned: a short gap is no news
EARNED_S = 60.0           # "previously having earned": for this long or longer
GONE_S = 180.0            # the trade record can be late: it is read for this long first
KEEP_S = 30 * 86400.0
KEEP_N = 60
KINDS = ("filled", "stopped", "gone")

# why an order earns nothing, short enough for a widget
WHY = {
    "the order is too far from the midpoint": "Too far from the midpoint",
    "the bid side is under the Target Size": "Bids are under the target",
    "the ask side is under the Target Size": "Asks are under the target",
    "orders at better prices fill the Target Size": "Better prices fill the target",
    "one side of the book is empty": "One side of the book is empty",
    "no reward program on this market": "The reward program ended",
}


class Notices:
    def __init__(self):
        self.rows: dict[str, dict] = {}          # "<kind>|<order id>" -> the notice

    def get(self, order_id: str, kind: str) -> dict | None:
        return self.rows.get(f"{kind}|{order_id}")

    def put(self, order_id: str, kind: str, at_ms: int, rec: dict, **more) -> None:
        """A new notice, or news in an old one. `at` only goes up."""
        was = self.get(order_id, kind)
        at = int(at_ms) if was is None else max(int(at_ms), was["at"] + 1)
        self.rows[f"{kind}|{order_id}"] = {"at": at, "kind": kind, "s": rec["s"], "side": rec["side"],
                                           "price": rec["price"], "qty": rec["qty"],
                                           "earned": round(rec.get("earned") or 0.0, 6), **more}

    def drop(self, order_id: str, *kinds: str) -> None:
        for kind in kinds:
            self.rows.pop(f"{kind}|{order_id}", None)

    def trim(self, now: float) -> None:
        old = (now - KEEP_S) * 1000
        rows = sorted(((k, n) for k, n in self.rows.items() if n["at"] >= old), key=lambda x: -x[1]["at"])
        self.rows = dict(rows[:KEEP_N])

    def view(self) -> list[dict]:
        """Newest first. `key` names a notice to the widget and is no
        order id: the widget's summary is served without the page key."""
        return [{"key": hashlib.sha256(k.encode()).hexdigest()[:12], **n}
                for k, n in sorted(self.rows.items(), key=lambda x: -x[1]["at"])]

    def take(self, rows) -> None:
        """A kept state. What is not a notice is left out."""
        self.rows = {}
        for k, n in (rows.items() if isinstance(rows, dict) else ()):
            try:
                kind, _, oid = str(k).partition("|")
                if kind in KINDS and oid and n["side"] in ("bid", "ask") and n["s"]:
                    self.rows[str(k)] = {**n, "at": int(n["at"]), "price": float(n["price"]), "qty": float(n["qty"])}
            except (KeyError, TypeError, ValueError):
                continue
