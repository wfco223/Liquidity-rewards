"""The owner's private store: the whole record and his own orders, in one
private GitHub repository of his.

Owner, 2026-12-22: "most of the data that will be relevant to future plans
will be generated in the future. We're just starting. We want to be ready."
And to a private place for it: "Go ahead".

ON only when both settings are there; without them nothing here runs:

    DATA_REPO     the repository, such as wfco223/liquidity-data
    DATA_TOKEN    a key that can write to that one repository

What goes there:

    rec/<date>/<time>-<boot>-<n>.jsonl.xz   books and trades (recorder/small.py)
    terms/<date>/<time>.json.gz             the reward list, each time it changed (recorder/pools.py)
    status.json                             the recorder's last report
    model/parts/<date>-<boot>.json          the paper orders of one day, as plain sums (recorder/fills.py)
    mine/<date>/<time>.json.gz              his orders, each hour: what rests and what it earns, what
                                            left, what filled, the measured dollars, the payouts
    mine/state.json                         all that the page knows of his orders: a new copy of the
                                            server starts again from it when there is no old copy to ask

Nothing goes there while the repository is public. GitHub is asked right
before each write, because the owner can change that at any time. The files
then wait, and the page says why.

The key goes to api.github.com and to no other address. It is in no file,
no line of the log and no answer of the page. Nothing here reads or changes
anything at the exchange.
"""

from __future__ import annotations

import base64
import calendar
import gzip
import json
import re
import time

from . import fills
from .mine import DAYS_KEEP, midnight, reward_day
from .refill import MAX_FILE_BYTES
from .sink import GitHubStore, iso, stamp

OWN = "mine/"
STATE = OWN + "state.json"
PARTS = "model/parts"
VERSION = 1
STATE_MAX_S = 21 * 86400.0            # as long as the tracker itself keeps a day
STATE_MAX_BYTES = 8 * 1024 * 1024
PART_DAYS = 7                         # the fill numbers are made from this many days, as the 6-hour runs do it
PART_MIN_H = 24.0                     # and not from less than a day of them
OTHERS_OLD_S = 2 * 86400.0            # the numbers of the 6-hour runs, when these stopped
KEY_SOON_S = 14 * 86400.0
FULL_KB = 4_000_000                   # GitHub asks for less than 5 GB a repository
READ_S, READ_AGAIN_S = 10.0, 3.0
AGAIN_S = (0.0, 1.0, 3.0)             # two writes at the same moment: the second one is tried again
CODE = "wfco223/Liquidity-rewards"    # never the store
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
README = ("# Liquidity data\n\nWritten by the recorder (recorder/private.py in the main repository). "
          "Keep this repository private: the folder mine/ has the owner's own orders.\n")
WHO = {"name": "Recorder", "email": "recorder@liquidity-data.invalid"}     # so the commits are not in his own activity


def settings(env) -> tuple[str, str, str]:
    """(repository, key, what is wrong in words). Nothing set: three times
    "". The values themselves are never put into the words: one of them is
    a key, and it can stand in the wrong place."""
    repo = str(env.get("DATA_REPO") or "").strip().strip("\"'")
    repo = re.sub(r"^(https?://)?(www\.)?github\.com/", "", repo).rstrip("/")
    repo = repo[:-4] if repo.endswith(".git") else repo
    key = "".join(str(env.get("DATA_TOKEN") or "").split()).strip("\"'")
    if not repo and not key:
        return "", "", ""
    if not key or not repo:
        return "", "", f"Your private store is off: {'DATA_REPO' if key else 'DATA_TOKEN'} is not set."
    if not REPO.match(repo):
        return "", "", "Your private store is off: DATA_REPO must be a name such as wfco223/liquidity-data."
    if repo.lower() == str(env.get("GITHUB_REPOSITORY") or CODE).lower():
        return "", "", "Your private store is off: DATA_REPO is the repository of the code. Use a second one."
    return repo, key, ""


class PrivateStore(GitHubStore):
    """The files on the main branch of one repository. Each call can
    raise; what is wrong is then in `problem`, in words for the page."""

    def __init__(self, repo: str, token: str, session=None):
        super().__init__(repo, token, "", session)
        self.note = f"private store {repo}"
        self.private: bool | None = None      # None: not asked yet
        self.size_kb = 0
        self.key_ends = ""                    # "2027-01-21", when the key has an end
        self.problem = ""
        self.denied = False                   # the key or the name is wrong: to ask again is no use
        self.shas: dict[str, str] = {}        # of the files that are written again and again

    def twin(self) -> "PrivateStore":
        """The same store for another thread, with a connection of its own."""
        return PrivateStore(self.repo, self.token)

    # -- the calls ---------------------------------------------------------------
    def _url(self, tail: str) -> str:
        return super()._url(tail).rstrip("/")

    def _ask(self, method: str, tail: str, body: dict | None = None, timeout: float = 60.0, raw: bool = False):
        head, self.denied = self._hdr(), False
        if raw:
            head["Accept"] = "application/vnd.github.raw+json"
        try:
            r = self.s.request(method, self._url(tail), headers=head, json=body, timeout=timeout)
        except Exception as e:  # noqa: BLE001 — no answer: said, and tried again later by who asked
            self.problem = f"Your private store does not answer ({type(e).__name__}). The files wait, and are sent again."
            raise RuntimeError(self.problem) from None
        ends = str((getattr(r, "headers", None) or {}).get("github-authentication-token-expiration") or "")
        self.key_ends = ends[:10] if re.match(r"^\d{4}-\d\d-\d\d", ends) else ""
        return r

    def _fail(self, r) -> RuntimeError:
        text = str(getattr(r, "text", "") or "")
        code = r.status_code
        self.denied = code in (401, 403, 404) and "rate limit" not in text.lower()
        if code == 401:
            self.problem = "GitHub does not accept the key of your private store. Make a new key and put it in DATA_TOKEN."
        elif code == 404:
            self.problem = f"The key of your private store does not see {self.repo}. Look at the name in DATA_REPO, and at the repository that the key is for."
        elif code in (403, 429) and "rate limit" in text.lower():
            self.problem = "GitHub asks your private store to wait. The files wait, and are sent again."
        elif code == 403:
            self.problem = f"The key of your private store cannot write to {self.repo}. Give the key Contents: Read and write."
        else:
            self.problem = f"Your private store did not take a file (HTTP {code}). It is sent again."
        return RuntimeError(self.problem)

    def check(self, timeout: float = 30.0) -> None:
        """Is it there, is it private, and which branch is its main one."""
        r = self._ask("GET", "", timeout=timeout)
        if r.status_code != 200:
            raise self._fail(r)
        j = r.json()
        self.private = j.get("private") is True
        self.branch = str(j.get("default_branch") or "main")
        self.size_kb = int(j.get("size") or 0)

    def ensure_branch(self) -> None:
        if self._branch_ok:
            return
        r = self._ask("GET", f"git/ref/heads/{self.branch}")
        if r.status_code in (404, 409):           # nothing in it yet: the first file makes the branch
            r = self._ask("PUT", "contents/README.md", {"message": "The first file", "committer": WHO, "author": WHO,
                                                        "content": base64.b64encode(README.encode()).decode()})
        if r.status_code not in (200, 201):
            raise self._fail(r)
        self._branch_ok = True

    def _ready(self) -> None:
        """Asked before each write: is the repository private now?"""
        self.check()
        if not self.private:
            raise RuntimeError(f"{self.repo} is public")
        self.ensure_branch()

    def _body(self, path: str, data: bytes) -> dict:
        return {"message": f"{path.split('/', 1)[0] if '/' in path else 'status'} {path.rsplit('/', 1)[-1]} [skip ci]",
                "content": base64.b64encode(data).decode(), "branch": self.branch, "committer": WHO, "author": WHO}

    # -- what the queue asks (recorder/sink.py) ------------------------------------
    def put(self, path: str, data: bytes) -> None:
        """A new file."""
        self._ready()
        r = None
        for wait in AGAIN_S:
            time.sleep(wait)
            r = self._ask("PUT", f"contents/{path}", self._body(path, data), timeout=120.0)
            if r.status_code < 300 or r.status_code == 422 and "sha" in str(r.text or ""):     # 422: it is there already
                self.problem = ""
                return
            if r.status_code != 409:
                break
        raise self._fail(r)

    def overwrite(self, path: str, data: bytes) -> None:
        """A file that is written again and again."""
        self._ready()
        r = None
        for wait in AGAIN_S:
            time.sleep(wait)
            body = self._body(path, data)
            if path not in self.shas:
                self.shas.update({p: sha for p, sha in self._names(path.rpartition("/")[0]) if p == path})
            if path in self.shas:
                body["sha"] = self.shas[path]
            r = self._ask("PUT", f"contents/{path}", body, timeout=120.0)
            if r.status_code < 300:
                sha = str((r.json().get("content") or {}).get("sha") or "")
                self.shas.pop(path, None)
                if sha:
                    self.shas[path] = sha
                self.problem = ""
                return
            self.shas.pop(path, None)             # another copy of the server wrote it: look again
            if r.status_code not in (409, 422):
                break
        raise self._fail(r)

    def put_status(self, status: dict) -> None:
        self.overwrite("status.json", json.dumps(status, indent=1).encode())

    # -- reading back ----------------------------------------------------------------
    def _names(self, folder: str) -> list[tuple[str, str]]:
        """(path, sha) of what is in one folder; [] when it is not there."""
        r = self._ask("GET", f"contents/{folder}".rstrip("/") + f"?ref={self.branch}", timeout=30.0)
        if r.status_code == 404:
            return []
        if r.status_code != 200:
            raise self._fail(r)
        rows = r.json()
        return [(str(x["path"]), str(x.get("sha") or "")) for x in rows
                if isinstance(x, dict) and x.get("path")] if isinstance(rows, list) else []

    def names(self, folder: str) -> list[str]:
        if self.private is None:
            self.check()
        return [path for path, _sha in self._names(folder)]

    def read(self, path: str, most: int = STATE_MAX_BYTES, timeout: float = 30.0) -> bytes | None:
        """One file; None when it is not there."""
        if self.private is None:
            self.check(timeout)
        r = self._ask("GET", f"contents/{path}?ref={self.branch}", timeout=timeout, raw=True)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise self._fail(r)
        if len(r.content) > most:
            raise RuntimeError("a file of the private store is larger than expected")
        return r.content

    # -- for the page ------------------------------------------------------------------
    def trouble(self, now: float) -> str:
        """What the owner must know, in words; "" when all is well."""
        if self.private is False:
            return f"{self.repo} is public. Nothing is saved there until you make it private."
        if self.problem:
            return self.problem
        if self.key_ends:
            try:
                left = calendar.timegm(time.strptime(self.key_ends, "%Y-%m-%d")) - now
            except ValueError:
                left = KEY_SOON_S
            if left < KEY_SOON_S:
                day = time.strftime("%B %-d", time.strptime(self.key_ends, "%Y-%m-%d"))
                return f"The key of your private store ends on {day}. Make a new key and put it in DATA_TOKEN."
        if self.size_kb > FULL_KB:
            return "Your private store is almost full. Make a second private repository and put its name in DATA_REPO."
        return ""


class Files:
    """The recorded files, as recorder/refill.py asks for them."""

    def __init__(self, store: PrivateStore):
        self.store = store

    def list_day(self, day: str) -> list[tuple[str, str]]:
        return [(p.rsplit("/", 1)[-1], p) for p in self.store.names(f"rec/{day}")]

    def get(self, path: str) -> bytes:
        got = self.store.read(path, MAX_FILE_BYTES)
        if got is None:
            raise RuntimeError("a recorded file is not there")
        return got


# -- his own part -----------------------------------------------------------------------
def short(x, digits: int = 6):
    """The same with its numbers cut to a millionth: a measured dollar has
    eighteen digits, and they are most of the file."""
    if isinstance(x, float):
        return round(x, digits)
    if isinstance(x, dict):
        return {k: short(v, digits) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [short(v, digits) for v in x]
    return x


def small_json(x) -> bytes:
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False).encode()


def by_day(hours: dict[str, float], before: float) -> dict[str, float]:
    """The hours before `before` added up to one number a reward day, at the
    first hour of it: the page shows them by the day, and this file is
    written again each hour. (Each hour alone is in the files of `Hours`.)"""
    out: dict[str, float] = {}
    first: dict[int, int] = {}
    for key, v in hours.items():
        head, sep, hour = key.rpartition("|")
        at = int(float(hour))
        if at < before:
            at = first[at] if at in first else first.setdefault(at, midnight(at))
        out[f"{head}{sep}{at}"] = out.get(f"{head}{sep}{at}", 0.0) + v
    return out


def state_file(mine, now: float, boot: str) -> bytes:
    """The payouts older than the page's own days stay out: the exchange
    gives all of them (13,000 rows) again at the first read after a start."""
    state, yesterday, oldest = mine.state(), midnight(midnight(now) - 1), reward_day(now - DAYS_KEEP * 86400)
    state = {**state, "hours": by_day(state["hours"], yesterday), "covered": by_day(state["covered"], yesterday),
             "paid": {k: v for k, v in state["paid"].items() if k[:10] >= oldest}}
    return small_json({"v": VERSION, "at_ms": int(now * 1000), "boot": boot, "state": short(state)})


def restore(store: PrivateStore, now: float) -> tuple[dict | None, str]:
    """The last state of his orders that was saved: (what is in the file,
    ""), or (None, why not)."""
    for last in (False, True):
        try:
            data = store.read(STATE, timeout=READ_S)
            break
        except Exception as e:  # noqa: BLE001 — once more, then the page starts with nothing, as without a store
            if last or store.denied:
                return None, str(e)[:200]
            time.sleep(READ_AGAIN_S)
    if data is None:
        return None, "nothing was saved there before"
    try:
        j = json.loads(data)
        at = float(j["at_ms"]) / 1000.0
        if j["v"] != VERSION or not isinstance(j["state"], dict):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return None, "the saved state is not in order"
    if not now - STATE_MAX_S <= at <= now + 3600.0:
        return None, "the saved state is too old"
    return j, ""


class Hours:
    """His orders, one file an hour. The first file after a start has all
    that the tracker knows. Each later one goes an hour back over the one
    before it, so that a late trade is in one of them: of the same order,
    trade or hour in two files, the later file is right."""

    BACK_MS = 3_600_000

    def __init__(self):
        self.to_ms = 0                        # up to where they are saved
        self.paid: dict[str, dict] = {}       # the payout rows that are saved already

    def file(self, mine, now: float, boot: str) -> tuple[str, bytes]:
        ms = int(now * 1000)
        since = self.to_ms - self.BACK_MS if self.to_ms else 0
        hour = since // 3_600_000 * 3600
        paid = {k: dict(v) for k, v in mine.paid.items() if self.paid.get(k) != v}
        body = {
            "v": VERSION, "at": iso(now), "since_ms": since, "to_ms": ms, "boot": boot,
            "read_ms": int(mine.read_at * 1000), "ok": mine.ok, "free_usd": mine.free_usd,
            "own": {s: [n, mine.paid_for(s)] for s, n in sorted(mine.net.items())},       # shares, the average price paid
            "orders": [dict(o) for o in mine.orders.values()],
            "left": [{**d, "filled": (mine.fills.get(d["id"]) or {}).get("cum") or 0.0}
                     for d in mine.done if d["left_ms"] >= since],
            # market, trade, time, side, shares, price
            "trades": [[s, tid, *f] for s, t in sorted(mine.tape.items()) for tid, f in t.items() if f[0] >= since],
            "events": [e for e in mine.events if e["ms"] >= since],
            "hours": {k: v for k, v in mine.hours.items() if float(k.rsplit("|", 1)[1]) >= hour},
            "covered": {k: v for k, v in mine.covered.items() if float(k) >= hour},
            "quarters": {k: v for k, v in mine.quarters.items() if float(k) >= hour},
            "paid": paid}
        self.to_ms = ms
        self.paid.update(paid)
        at = iso(now)
        return f"{OWN}{at[:10]}/{stamp(now)}.json.gz", gzip.compress(small_json(short(body)), compresslevel=9, mtime=0)


# -- the fill numbers ---------------------------------------------------------------------
class Counts:
    """The paper orders of recorder/fills.py, counted while the lines come,
    so that no other machine has to read the files again. One part a day
    and a start of the server; the numbers are made of the last PART_DAYS."""

    def __init__(self, boot: str, now: float):
        self.boot, self.day = boot, iso(now)[:10]
        self.tape: fills.Tape | None = fills.Tape()
        self.parts: dict[str, dict] = {}      # file -> the sums in it
        self.error = ""

    def name(self, day: str) -> str:
        return f"{PARTS}/{day}-{self.boot}.json"

    def lines(self, lines: list[dict]) -> None:
        """A check of nothing: a fault here ends the count, not the record."""
        if self.tape is None:
            return
        try:
            for line in lines:
                self.tape.line(line)
        except Exception as e:  # noqa: BLE001
            self.tape, self.error = None, f"{type(e).__name__}: {e}"[:200]

    def forget(self, keep: set[str]) -> None:
        if self.tape is not None:
            self.tape.forget(keep)

    def files(self, now: float) -> dict[str, bytes]:
        """What is to be written now: the day so far, and at the turn of
        the day the last of the day before."""
        if self.tape is None:
            return {}
        out, today = {}, iso(now)[:10]
        if today != self.day:
            self.parts[self.name(self.day)] = self.tape.new_day()
            out[self.name(self.day)] = small_json(short(self.parts[self.name(self.day)], 8))
            self.day = today
        out[self.name(today)] = small_json(short(self.tape.sums(running=True), 8))
        return out

    def take(self, parts: dict[str, dict]) -> None:
        """The parts of the starts before this one, as `read_parts` found them."""
        self.parts.update({name: sums for name, sums in parts.items() if not name.endswith(f"-{self.boot}.json")})

    def numbers(self, now: float) -> dict | None:
        """The same file as recorder/fills.py writes; None: not a day of it yet."""
        first = iso(now - PART_DAYS * 86400.0)[:10]
        self.parts = {n: p for n, p in self.parts.items() if n.rsplit("/", 1)[-1][:10] >= first}
        got = fills.add_up([*self.parts.values(), *([self.tape.sums(running=True)] if self.tape else [])])
        if got is None or got["seconds"] < PART_MIN_H * 3600.0:
            return None
        return fills.numbers_of(got, now)


def read_parts(store: PrivateStore, now: float) -> dict[str, dict]:
    first, out = iso(now - PART_DAYS * 86400.0)[:10], {}
    for path in store.names(PARTS):
        if path.endswith(".json") and path.rsplit("/", 1)[-1][:10] >= first:
            try:
                j = json.loads(store.read(path) or b"null")
            except ValueError:
                continue
            if isinstance(j, dict):
                out[path] = j
    return out


def own_is_better(own: dict | None, other: dict | None, now: float) -> bool:
    """The numbers with more recorded hours behind them win; the others not
    any more once nobody makes them new."""
    if own is None:
        return False
    return (other is None or own["hours"] >= other["hours"]
            or now - other["made_ms"] / 1000.0 > OTHERS_OLD_S)
