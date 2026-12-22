"""What every politics market pays, written down over time.

Owner, 2026-12-22, about the plan for later: "most of the data that will be
relevant to future plans will be generated in the future. We're just
starting. We want to be ready."

The exchange's public reward list shows the terms of NOW and nothing of
before, and the exchange changes them every few weeks (in 2026 on 09-10,
09-11, 09-17, 09-24, 12-07 and 12-10). The recorded books say how many shares
rested; without the pool of that day they do not say what a share earned.
So a recorder run keeps the list: once when it starts, and again each time
something in it changed.

    terms/<date>/<time>.json.gz          on the data branch

    {"v": 1, "at": "2026-12-22T18:30:00Z", "markets": 822,
     "terms": [{"pid": "politics_20_20261207", "pool": 20.0, "target": 1000.0,
                "df": 0.5, "max_spread": 0.045, "period": "daily_event",
                "start": "2026-12-10T00:00:00Z",
                "slugs": {"USPRES": ["pvwc-usp-mi-2028-11-07-dem", ...]}}, ...]}

The pool is the EVENT's: it splits over the event's markets and the two
sides (recorder/terms.py). `slugs` is by the exchange's own subcategory.

READ-ONLY: the public list, no key, nothing of the account. Economic-data
markets are left out (the owner's standing rule).
"""

from __future__ import annotations

import gzip
import json

from .sink import iso, stamp
from .terms import is_econ, pick_period, term_of

VERSION = 1


def listing(rows) -> list[dict]:
    """The reward list as it is kept: the markets under the terms that they
    share. The same list gives the same answer, in whatever order it came."""
    by: dict[tuple, dict[str, set]] = {}
    for row in rows:
        slug = str(row.get("marketSlug") or "")
        t = term_of(row) if slug and not is_econ(slug) else None
        if t is None:
            continue
        start = str((pick_period(row.get("timePeriods")) or {}).get("start") or "")
        key = (t["pid"], t["pool"], t["target"], t["df"], t["max_spread"], t["period"], start)
        by.setdefault(key, {}).setdefault(str(row.get("subcategory") or ""), set()).add(slug)
    names = ("pid", "pool", "target", "df", "max_spread", "period", "start")
    return [{**dict(zip(names, key)), "slugs": {sub: sorted(slugs) for sub, slugs in sorted(subs.items())}}
            for key, subs in sorted(by.items())]


def count(terms: list[dict]) -> int:
    return len({s for t in terms for slugs in t["slugs"].values() for s in slugs})


def file_of(terms: list[dict], now: float) -> tuple[str, bytes]:
    """(path on the data branch, the bytes)."""
    at = iso(now)
    body = {"v": VERSION, "at": at, "markets": count(terms), "terms": terms}
    return (f"terms/{at[:10]}/{stamp(now)}.json.gz",
            gzip.compress(json.dumps(body, separators=(",", ":")).encode(), compresslevel=6, mtime=0))


def read_file(data: bytes) -> dict[str, dict]:
    """{market: its terms} out of one kept file."""
    out = {}
    for t in json.loads(gzip.decompress(data))["terms"]:
        for sub, slugs in t["slugs"].items():
            for s in slugs:
                out[s] = {**{k: v for k, v in t.items() if k != "slugs"}, "sub": sub}
    return out
