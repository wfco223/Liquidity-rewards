"""Read the recorder's files back: rebuild every book, list every trade.

    python -m recorder.replay FILE.jsonl.gz [FILE ...]      a summary
    python -m recorder.replay --books FILE ...              final books too

Files are read in the order given; name order is time order. Each file
opens with a checkpoint of every book, so any one file replays alone.
"""

from __future__ import annotations

import gzip
import json
import sys
from decimal import Decimal


def read_lines(paths):
    for path in paths:
        opener = gzip.open if str(path).endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as f:
            for text in f:
                text = text.strip()
                if text:
                    yield json.loads(text)


class Books:
    """Apply lines in order; `bids[slug]` / `asks[slug]` are {price: size}."""

    def __init__(self):
        self.bids: dict[str, dict[str, str]] = {}
        self.asks: dict[str, dict[str, str]] = {}
        self.stats: dict[str, dict[str, str]] = {}

    def apply(self, line: dict) -> str | None:
        t, slug = line.get("t"), line.get("s")
        if t == "f":
            self.bids[slug] = {p: q for p, q in line.get("b", [])}
            self.asks[slug] = {p: q for p, q in line.get("a", [])}
            self.stats[slug] = dict(line.get("st", {}))
            return slug
        if t == "d":
            if slug not in self.bids:
                return None            # a change with no book under it
            for side, key in ((self.bids, "b"), (self.asks, "a")):
                for p, q in line.get(key, []):
                    if q == "0":
                        side[slug].pop(p, None)
                    else:
                        side[slug][p] = q
            self.stats.setdefault(slug, {}).update(line.get("st", {}))
            return slug
        return None

    def best(self, slug: str):
        b, a = self.bids.get(slug) or {}, self.asks.get(slug) or {}
        bb = max(b, key=Decimal) if b else None
        ba = min(a, key=Decimal) if a else None
        return (bb, b.get(bb)), (ba, a.get(ba))


def summary(paths) -> dict:
    books = Books()
    per: dict[str, dict] = {}
    holes, first_r, last_r, files = 0, None, None, 0
    for line in read_lines(paths):
        t = line.get("t")
        if t == "h":
            files += 1
            continue
        r = line.get("r")
        if r:
            first_r = r if first_r is None else min(first_r, r)
            last_r = r if last_r is None else max(last_r, r)
        if t == "c" and line.get("ev") == "close":
            holes += 1
        slug = line.get("s")
        if not slug:
            continue
        row = per.setdefault(slug, {"changes": 0, "trades": 0, "shares": Decimal(0),
                                    "touch_moves": 0})
        if t in ("f", "d"):
            before = books.best(slug) if slug in books.bids else None
            books.apply(line)
            if t == "d":
                row["changes"] += 1
            after = books.best(slug)
            if before is not None and (before[0][0], before[1][0]) != (after[0][0], after[1][0]):
                row["touch_moves"] += 1
        elif t == "tr":
            row["trades"] += 1
            row["shares"] += Decimal(line.get("q") or "0")
    span = (last_r - first_r) / 1e9 if first_r and last_r else 0.0
    return {"files": files, "seconds": round(span, 1), "holes": holes,
            "markets": len(per), "books": books, "per": per}


def main(argv) -> int:
    show_books = "--books" in argv
    paths = [a for a in argv if not a.startswith("--")]
    if not paths:
        print(__doc__)
        return 2
    s = summary(paths)
    print(f"{s['files']} files, {s['seconds']:.0f} s, {s['markets']} markets, "
          f"{s['holes']} connection holes")
    print(f"{'market':46s} {'changes':>8s} {'touch':>6s} {'trades':>7s} {'shares':>12s}  best bid / ask")
    for slug in sorted(s["per"], key=lambda k: -s["per"][k]["changes"]):
        row = s["per"][slug]
        (bb, bq), (ba, aq) = s["books"].best(slug)
        print(f"{slug[:46]:46s} {row['changes']:8d} {row['touch_moves']:6d} {row['trades']:7d} "
              f"{format(row['shares'], 'f'):>12s}  {bb} x {bq} / {ba} x {aq}")
        if show_books:
            b, a = s["books"].bids.get(slug, {}), s["books"].asks.get(slug, {})
            print("    bids", sorted(b.items(), key=lambda kv: -Decimal(kv[0]))[:10])
            print("    asks", sorted(a.items(), key=lambda kv: Decimal(kv[0]))[:10])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
