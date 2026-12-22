"""The averages after a restart: the last six hours read back from the
recorded files (owner, 2026-12-21: "isn't there a way to keep the
averages through restarts" ... "You can build job 1").

A deploy starts a new container with an empty disk, so the six hours of
minute readings behind the "Where to rest" numbers were lost each time.
The recorder's files are on the public data branch and hold every book
change. Once after a start, the files of the last six hours are read
back, the same readings are worked out from them by the same code that
takes the live ones (spots.Past.sample), and they are put in front of
the live readings.

With a private store (recorder/private.py) the files there are read first,
and the public ones only for the time before the first of those.

Read-only and public: one list of each day's folder, then the files.
Market data only, nothing about the account. The reads are made with
no key. Only when GitHub turns the keyless LIST away for too many
requests from this address (403 or 429), and the server has its GitHub
token, the list is asked once more with it - the same token and host
the recorder already uses to save its files. The reward terms of NOW are
used for the whole span. A stretch with no recorded lines (between two
runs, or between the last file and this start) gets no reading and is
never filled in from the book before it.
"""

from __future__ import annotations

import calendar
import json
import re
import time
import types

from .live import Live
from .small import unpack
from .spots import PAST_EVERY_S, PAST_KEEP, Past

GH_API = "https://api.github.com"
NAME = re.compile(r"^(\d{8}T\d{6}Z)-[0-9a-f]+-\d+\.jsonl\.(?:gz|xz)$")
GAP_S = 120.0                 # no line for this long: the feed was not recorded
SETTLE_S = 10.0               # after the first line, or a gap: let the checkpoint land
BEFORE_S = 1800.0             # files that began this long before the span are read too
MAX_FILES = 80
MAX_FILE_BYTES = 8 * 1024 * 1024


def name_time(name: str) -> float | None:
    m = NAME.match(name or "")
    if not m:
        return None
    try:
        return float(calendar.timegm(time.strptime(m.group(1), "%Y%m%dT%H%M%SZ")))
    except ValueError:
        return None


def days_of(start: float, end: float) -> list[str]:
    out, t = [], start
    while True:
        day = time.strftime("%Y-%m-%d", time.gmtime(t))
        if day not in out:
            out.append(day)
        if t >= end:
            return out
        t = min(t + 86400.0, end)


class Source:
    """The public data branch: a day's file names, and a file."""

    def __init__(self, repo: str, branch: str = "recorder-data", session=None,
                 timeout: float = 30.0, token: str = ""):
        self.repo, self.branch, self.timeout = repo, branch, timeout
        self.token = token
        self.s = session

    def _session(self):
        if self.s is None:
            import requests
            self.s = requests.Session()
        return self.s

    def list_day(self, day: str) -> list[tuple[str, str]]:
        url, head = f"{GH_API}/repos/{self.repo}/contents/rec/{day}", \
            {"Accept": "application/vnd.github+json"}
        r = self._session().get(url, params={"ref": self.branch}, timeout=self.timeout,
                                headers=head)
        if r.status_code in (403, 429) and self.token:
            r = self._session().get(url, params={"ref": self.branch}, timeout=self.timeout,
                                    headers={**head, "Authorization": f"Bearer {self.token}"})
        if r.status_code == 404:
            return []                       # no file that day
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} for the list of {day}")
        rows = r.json()
        if not isinstance(rows, list):
            raise RuntimeError(f"the list of {day} is not a list")
        return [(str(x.get("name")), str(x.get("download_url"))) for x in rows
                if isinstance(x, dict) and x.get("download_url")]

    def get(self, url: str) -> bytes:
        r = self._session().get(url, timeout=self.timeout)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} for a recorded file")
        if len(r.content) > MAX_FILE_BYTES:
            raise RuntimeError("a recorded file is larger than expected")
        return r.content


class Both:
    """The files of his private store (recorder/private.py), and the public
    ones for the time before the first of them."""

    def __init__(self, own, public):
        self.own, self.public = own, public

    def names(self, days: list[str], start: float) -> list[tuple[str, str]]:
        try:
            mine, why = [x for day in days for x in self.own.list_day(day)], None
        except Exception as e:  # noqa: BLE001 — the public ones can do
            mine, why = [], e
        first = min((name_time(n) or float("inf") for n, _p in mine), default=float("inf"))
        if first <= start:
            return mine
        try:
            return [x for day in days for x in self.public.list_day(day) if (name_time(x[0]) or 0.0) < first] + mine
        except Exception:  # noqa: BLE001 — a shorter past is better than none
            if mine:
                return mine
            raise why or RuntimeError("no recorded files") from None

    def get(self, where: str) -> bytes:
        return (self.public if where.startswith("https://") else self.own).get(where)


def lines_of(data: bytes):
    for text in unpack(data).decode("utf-8").splitlines():
        text = text.strip()
        if text:
            try:
                yield json.loads(text)
            except ValueError:
                continue                    # a cut line: the rest of the file still counts


def build(source, by_slug: dict, now: float, keep_s: float = PAST_KEEP * PAST_EVERY_S,
          every_s: float = PAST_EVERY_S, stop=None) -> dict:
    """Read the recorded files of the last `keep_s` and take one reading
    each `every_s` of recorded time. Returns the readings (`past`), the
    best-price and trade history (`hist`) and a report. Runs in a thread
    of its own; touches nothing live."""
    t0 = time.time()
    start = now - keep_s
    terms = types.SimpleNamespace(by_slug=dict(by_slug))
    days = days_of(start - BEFORE_S, now)
    names = source.names(days, start) if hasattr(source, "names") else [x for day in days for x in source.list_day(day)]
    picked = sorted((n, u) for n, u in names
                    if (name_time(n) or 0.0) >= start - BEFORE_S and (name_time(n) or 0.0) <= now)
    picked = picked[-MAX_FILES:]
    past, scratch = Past(), Live("refill")
    rep = {"files": 0, "lines": 0, "readings": 0, "gaps": 0, "skipped": 0,
           "first": 0.0, "last": 0.0, "listed": len(picked)}
    next_t, last_t, sampled_to = None, None, 0.0
    for name, url in picked:
        if stop is not None and stop():
            break
        try:
            data = source.get(url)
        except Exception:  # noqa: BLE001 — one lost file is a gap, not the end
            rep["skipped"] += 1         # the next file's first line then shows as a gap
            continue
        rep["files"] += 1
        for line in lines_of(data):
            if line.get("t") not in ("f", "d", "tr"):
                continue
            r = line.get("r")
            if not r:
                continue
            t = r / 1e9
            if t > now + 60.0:
                continue                    # never a line from the future
            if last_t is not None and t - last_t > GAP_S:
                rep["gaps"] += 1            # not recorded: no reading across it
                past.unknown_from(last_t + every_s)
                next_t = None
            if next_t is None:
                next_t = t + SETTLE_S
            while t >= next_t:
                if next_t >= start and next_t > sampled_to:
                    past.sample(scratch, terms, next_t)
                    sampled_to = next_t
                    rep["readings"] += 1
                    rep["first"] = rep["first"] or next_t
                    rep["last"] = next_t
                next_t += every_s
            scratch.apply([line])
            rep["lines"] += 1
            last_t = t if last_t is None else max(last_t, t)
    rep["seconds"] = round(time.time() - t0, 1)
    rep["end"] = last_t or 0.0
    return {"past": past, "hist": scratch.hist, "report": rep}
