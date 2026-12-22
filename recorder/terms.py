"""The reward terms of the watched markets, read from the exchange's
public incentives list. READ-ONLY: two GETs, no key, no account.

    GET {host}/v1/incentives?symbols=a&symbols=b&page_size=100
    GET {host}/v1/incentives?category=POL&page_size=500[&page_token=...]

A row (shape read from the exchange on 2026-12-21):

    {"marketSlug": "pvwc-usp-mi-2028-11-07-dem",
     "timePeriods": [{"programId": "politics_20_20261207",
                      "programType": "liquidityProgram", "status": "active",
                      "rewardPool": 20, "discountFactor": 0.5,
                      "targetSize": 1000, "maxSpread": 0.045,
                      "period": "daily_event", "start": "..."}],
     "instrumentState": "INSTRUMENT_STATE_OPEN", "category": "POL", ...}

Two rules kept as they stand in v3/programs.py, where they were paid for:

  * the pool belongs to the EVENT and splits across the event's open
    markets, then across the two sides (settled by the 2026-08-15
    payout): per side per day = pool / markets in the event / 2;
  * global programs spilled onto every market (period "live", the
    $99,999 sentinel) are never a market's own program.

The row names no event, so the event is the market name without its last
part ("pvwc-usp-mi-2028-11-07-dem" -> "pvwc-usp-mi-2028-11-07"). That
holds for the families on the watch list (a candidate or a party is the
last part); it is NOT right for names whose last part is a bracket like
"d0-10", and `event_key` must not be trusted for those.
"""

from __future__ import annotations

import time

HOST = "https://api.prod.polymarketexchange.com"
PATH = "/v1/incentives"
BATCH = 40
LIST_PAGE = 500
LIST_PAGES_MAX = 60
SPILL_POOL = 99998.0
ECON = ("fomc", "fedfund", "payroll", "nfp", "unemploy", "inflat", "recess", "jobless")


def num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def event_key(slug: str) -> str:
    return slug.rsplit("-", 1)[0] if "-" in slug else slug


def is_econ(slug: str) -> bool:
    """Economic-data markets: never traded, by the owner's standing rule."""
    return any("cpi" in t or "gdp" in t or t.startswith(ECON) for t in slug.lower().split("-"))


def pick_period(periods) -> dict | None:
    """The market's own paying liquidity program: active, not a spill;
    with several, the newest start (a boost supersedes an older tier)."""
    good = []
    for tp in periods or ():
        if not isinstance(tp, dict):
            continue
        if str(tp.get("status") or "").lower() not in ("active", "live", "status_live"):
            continue
        if str(tp.get("programType") or "liquidityProgram") != "liquidityProgram":
            continue
        if str(tp.get("period") or "").lower() == "live" or num(tp.get("rewardPool")) >= SPILL_POOL:
            continue
        pid = set(str(tp.get("programId") or "").lower().replace("-", "_").split("_"))
        if not pid & {"politics", "elections"}:
            continue
        good.append(tp)
    if not good:
        return None
    return sorted(good, key=lambda tp: str(tp.get("start") or ""))[-1]


def term_of(row: dict) -> dict | None:
    """One market's terms from its row, or None when no program pays."""
    if "OPEN" not in str(row.get("instrumentState") or "OPEN").upper():
        return None
    tp = pick_period(row.get("timePeriods"))
    if tp is None:
        return None
    pool, target = num(tp.get("rewardPool")), num(tp.get("targetSize"))
    if pool <= 0 or target <= 0:
        return None
    return {"pid": str(tp.get("programId") or ""), "pool": pool, "target": target,
            "df": num(tp.get("discountFactor")), "max_spread": num(tp.get("maxSpread")),
            "period": str(tp.get("period") or "")}


class Terms:
    """What was last read, and when. `by_slug[slug]` is a market's terms
    with `event_n` (markets sharing the event's pool) and `side_pool`
    (dollars a day one side of that market competes for)."""

    def __init__(self, get=None, host: str = HOST):
        self.host = host
        self._get = get or self._http_get
        self.by_slug: dict[str, dict] = {}
        self.event_n: dict[str, int] = {}
        self.event_n_from = ""            # "the reward list" | "the watch list"
        self.read_at = 0.0
        self.listed_at = 0.0
        self.no_program: list[str] = []
        self.not_watched: dict[str, int] = {}
        self.rewarded_total = 0
        self.error = ""

    def _http_get(self, params: list[tuple[str, str]]) -> dict:
        import requests
        r = requests.get(self.host + PATH, params=params, timeout=25)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        j = r.json()
        if not isinstance(j, dict):
            raise RuntimeError("not an object")
        return j

    def read(self, slugs: list[str]) -> int:
        """The watched markets' terms. A batch that fails keeps what was
        read before for its markets; the error is kept in words."""
        got: dict[str, dict] = {}
        asked: set[str] = set()
        self.error = ""
        for i in range(0, len(slugs), BATCH):
            batch = slugs[i:i + BATCH]
            try:
                j = self._get([("symbols", s) for s in batch] + [("page_size", "100")])
            except Exception as e:  # noqa: BLE001 — the last read stands for this batch
                self.error = f"reward terms: {type(e).__name__}: {e}"[:200]
                continue
            asked.update(batch)
            merged: dict[str, dict] = {}
            for row in j.get("programs") or []:
                slug = str(row.get("marketSlug") or "")
                if slug in merged:      # a market in two programs is two rows
                    merged[slug].setdefault("timePeriods", []).extend(row.get("timePeriods") or [])
                elif slug:
                    merged[slug] = dict(row)
            for slug, row in merged.items():
                t = term_of(row)
                if t is not None and slug in batch:
                    got[slug] = t
            time.sleep(0.05)
        for slug in list(self.by_slug):
            if slug not in slugs or (slug in asked and slug not in got):
                del self.by_slug[slug]
        self.by_slug.update(got)
        self.no_program = [s for s in slugs if s in asked and s not in got]
        if asked:
            self.read_at = time.time()
        self._apply_event_n(slugs)
        return len(got)

    def list_rows(self) -> list[dict]:
        """The whole politics reward list, each market once. A list that
        does not end, or a page that fails, is an error: never a part."""
        rows: list[dict] = []
        seen: set[str] = set()
        token = ""
        for _page in range(LIST_PAGES_MAX):
            params = [("category", "POL"), ("page_size", str(LIST_PAGE))]
            if token:
                params.append(("page_token", token))
            j = self._get(params)
            for row in j.get("programs") or []:
                slug = str(row.get("marketSlug") or "")
                if slug and slug not in seen:
                    seen.add(slug)
                    rows.append(row)
            token = str(j.get("nextPageToken") or "")
            if not token:
                return rows
            time.sleep(0.2)
        raise RuntimeError(f"the reward list did not end in {LIST_PAGES_MAX} pages")

    def read_list(self, watched: list[str]) -> int:
        """Every politics market with a paying program, to count the
        markets in each event and the rewarded markets not watched."""
        counts: dict[str, int] = {}
        missing: dict[str, int] = {}
        watch = set(watched)
        rows = self.list_rows()
        for row in rows:
            slug = str(row["marketSlug"])
            t = term_of(row)
            if t is None:
                continue
            counts[event_key(slug)] = counts.get(event_key(slug), 0) + 1
            if slug not in watch and not is_econ(slug):
                missing[t["pid"]] = missing.get(t["pid"], 0) + 1
        self.event_n, self.event_n_from = counts, "the reward list"
        self.not_watched = dict(sorted(missing.items(), key=lambda kv: -kv[1]))
        self.rewarded_total = sum(counts.values())
        self.listed_at = time.time()
        self._apply_event_n(watched)
        return len(rows)

    def _apply_event_n(self, slugs: list[str]) -> None:
        own: dict[str, int] = {}
        for s in slugs:
            if s in self.by_slug:
                own[event_key(s)] = own.get(event_key(s), 0) + 1
        if not self.event_n:
            self.event_n_from = "the watch list"
        for slug, t in self.by_slug.items():
            key = event_key(slug)
            n = max(self.event_n.get(key, 0), own.get(key, 1), 1)
            t["event_n"] = n
            t["side_pool"] = t["pool"] / n / 2.0

    def report(self) -> dict:
        return {"markets": len(self.by_slug), "no_program": len(self.no_program),
                "read_at_ms": int(self.read_at * 1000), "listed_at_ms": int(self.listed_at * 1000),
                "event_n_from": self.event_n_from, "rewarded_total": self.rewarded_total,
                "not_watched": self.not_watched, "error": self.error}
