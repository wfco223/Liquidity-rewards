"""The live page: what the recorder is hearing, as it hears it.

`Live` keeps, in memory, the books and the last trades built from the
very lines the recorder writes to its files (so the page and the record
cannot disagree), and `Server` answers these GETs, which only read, on a
port of its own:

    /                    the page (recorder/live.html)
    /live/data.json      what changed since the version the page holds
    /live/book.json?s=   one market's book, best levels first
    /live/spots.json     where an order would earn (recorder/spots.py)
    /live/mine.json      the account's own orders (recorder/mine.py); only
                         with a key set — never in the open
    /live/shares.json    the shares he owns, and the best way out of them
                         (recorder/shares.py); the same rule
    /live/drops.json     what his orders earn less than before, and how to
                         fix it (recorder/drops.py); the same rule
    /widget.json         the phone widget's summary, WITHOUT the key by the
                         owner's choice (recorder/summary.py)
    /health              "ok" (the platform's health check)

and the owner's order taps (recorder/orders.py), the one thing here that
is not a read:

    POST /live/order/review | place | cancel

The page asks once a second. Each answer carries a version number; the
next question sends it back and gets only the markets and trades that
changed since. A restart (a new boot id) sends everything again.

It is on only when RECORDER_HTTP_PORT is set, or when APP=recorder (the
recorder is then the one program in the container and takes $PORT).
With DASH_PASSWORD set the data needs the key (X-Dash-Key header or
?key=, the app's own convention); with none set the page is open — it
shows public market data and the recorder's health, nothing of the
account, and takes no order. An order tap needs the key in its header
(never in the address), X-Reprice: 1 (no other site's page can send
these) and a small JSON body. The key is the one word that guards the
orders (owner, 2026-12-21: "orders don't need a second code"), so it
cannot be guessed at speed: see KeyGuard.
"""

from __future__ import annotations

import asyncio
import collections
import gzip
import hmac
import ipaddress
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from . import handover as handover_rules
from .replay import Books
from .spots import History

HERE = os.path.dirname(os.path.abspath(__file__))
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{2,150}$")
TRADES_KEEP = 300
TRADES_FIRST = 60
RATE_WINDOW_S = 60
REQUEST_MAX = 8192
REQUEST_WAIT_S = 5.0
ORDER_PATH = "/live/order/"
ORDER_OPS = ("review", "place", "cancel")
ORDER_BODY_MAX = 2048
ORDER_WAIT_S = 20.0           # an order call is answered by then, done or not
WRONG_KEYS = 10               # this many wrong page keys from one address ...
WRONG_IN_S = 600.0            # ... in this time, and it waits until the first is this old
WRONG_KEEP = 2000             # addresses remembered
# the page draws no other site's content, sends nothing to another site,
# and cannot be shown inside another site's page (where a tap on "Place
# order" could be stolen)
SAFE = ("X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n"
        "Referrer-Policy: no-referrer\r\n")
PAGE_POLICY = ("Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; "
               "style-src 'unsafe-inline'; img-src data:; connect-src 'self'; base-uri 'none'; "
               "form-action 'none'; frame-ancestors 'none'\r\n")

NAMES = {
    "abdels": "Abdul El-Sayed", "brikem": "Brian Kemp", "johmce": "John McEntee",
    "rapwar": "Raphael Warnock", "robsan": "Rob Sand",
    "aleocc": "Alexandria Ocasio-Cortez", "andbes": "Andy Beshear", "dontru": "Donald Trump",
    "dontrujr": "Donald Trump Jr.", "dwajoh": "Dwayne Johnson", "elomus": "Elon Musk",
    "gavnew": "Gavin Newsom", "gleyou": "Glenn Youngkin", "jamtal": "James Talarico",
    "jbpri": "JB Pritzker", "jdvan": "JD Vance", "jonoss": "Jon Ossoff", "jonste": "Jon Stewart",
    "jossha": "Josh Shapiro", "kamhar": "Kamala Harris", "margre": "Marjorie Taylor Greene",
    "markel": "Mark Kelly", "marrub": "Marco Rubio", "micoba": "Michelle Obama",
    "petbut": "Pete Buttigieg", "rahema": "Rahm Emanuel", "ranpau": "Rand Paul",
    "rokha": "Ro Khanna", "rondes": "Ron DeSantis", "stasmi": "Stephen A. Smith",
    "tedcru": "Ted Cruz", "thomas": "Thomas Massie", "tuccar": "Tucker Carlson",
    "tulgab": "Tulsi Gabbard", "vivram": "Vivek Ramaswamy", "wesmoo": "Wes Moore"}
STATES = {
    "al": "Alabama", "ak": "Alaska", "az": "Arizona", "ar": "Arkansas", "ca": "California",
    "co": "Colorado", "ct": "Connecticut", "de": "Delaware", "fl": "Florida", "ga": "Georgia",
    "hi": "Hawaii", "id": "Idaho", "il": "Illinois", "in": "Indiana", "ia": "Iowa",
    "ks": "Kansas", "ky": "Kentucky", "la": "Louisiana", "me": "Maine", "md": "Maryland",
    "ma": "Massachusetts", "mi": "Michigan", "mn": "Minnesota", "ms": "Mississippi",
    "mo": "Missouri", "mt": "Montana", "ne": "Nebraska", "nv": "Nevada", "nh": "New Hampshire",
    "nj": "New Jersey", "nm": "New Mexico", "ny": "New York", "nc": "North Carolina",
    "nd": "North Dakota", "oh": "Ohio", "ok": "Oklahoma", "or": "Oregon", "pa": "Pennsylvania",
    "ri": "Rhode Island", "sc": "South Carolina", "sd": "South Dakota", "tn": "Tennessee",
    "tx": "Texas", "ut": "Utah", "vt": "Vermont", "va": "Virginia", "wa": "Washington",
    "wv": "West Virginia", "wi": "Wisconsin", "wy": "Wyoming", "dc": "District of Columbia"}
PARTY = {"dem": "Democrat", "rep": "Republican"}


def label(slug: str) -> tuple[str, str]:
    """(group, readable name) for a market name. A name the table does
    not know is shown as it is — never guessed."""
    p = slug.split("-")
    if slug.startswith("ewc-usp-party-"):
        return "Winning party", PARTY.get(p[-1], p[-1])
    if slug.startswith("ewc-usp-2028-"):
        return "Winner", NAMES.get(p[-1], p[-1])
    if slug.startswith("enwc-uspres-nom-dem-"):
        return "Democratic nominee", NAMES.get(p[-1], p[-1])
    if slug.startswith("enwc-uspres-nom-rep-"):
        return "Republican nominee", NAMES.get(p[-1], p[-1])
    if slug.startswith("paccc-usho-"):
        return "House control", PARTY.get(p[-1], p[-1])
    if slug.startswith("pvwc-usp-") and len(p) > 2:
        return "States", f"{STATES.get(p[2], p[2].upper())}, {PARTY.get(p[-1], p[-1])}"
    return "Other", slug


class Live:
    """The books and the last trades, with a version number that goes up
    by one for every line that changed something."""

    def __init__(self, boot: str = ""):
        self.boot = boot
        self.books = Books()
        self.v = 0
        self.mk: dict[str, dict] = {}
        self.trades: collections.deque = collections.deque(maxlen=TRADES_KEEP)
        self.changes = 0
        self.trade_n = 0
        # for "where to rest" (recorder/spots.py): the best prices and
        # trades of the last hours, and each market's price step
        self.hist = History()
        self.on_book = None       # called (slug, seconds) after a book changed (recorder/mine.py)
        self.tick: dict[str, float] = {}
        self._rate: collections.deque = collections.deque()     # [second, changes]

    def _row(self, slug: str) -> dict:
        row = self.mk.get(slug)
        if row is None:
            row = self.mk[slug] = {"v": 0, "changes": 0, "moves": 0, "trades": 0,
                                   "last_ms": 0, "last_trade": None}
        return row

    def apply(self, lines: list[dict]) -> None:
        for line in lines or ():
            t, slug = line.get("t"), line.get("s")
            if not slug or t not in ("f", "d", "tr"):
                continue
            ms = int((line.get("r") or time.time_ns()) // 1_000_000)
            if t == "tr":
                row = self._row(slug)
                self.v += 1
                self.trade_n += 1
                row["trades"] += 1
                row["v"] = self.v
                row["last_ms"] = ms
                row["last_trade"] = [line.get("p"), line.get("q")]
                taker = line.get("tk") or ["", ""]
                side = str(taker[0] if taker else "").lower()
                self.trades.append({"v": self.v, "ms": ms, "s": slug, "p": line.get("p"),
                                    "q": line.get("q"), "side": side})
                self.hist.see_trade(slug, ms, side, line.get("q"))
                continue
            before = self.books.best(slug) if slug in self.books.bids else None
            if self.books.apply(line) is None:
                continue
            row = self._row(slug)
            self.v += 1
            row["v"] = self.v
            row["last_ms"] = ms
            # a price with a third decimal means the market's step is 0.1c
            if self.tick.get(slug) != 0.001:
                fine = any("." in str(p) and len(str(p).split(".", 1)[1]) >= 3
                           for key in ("b", "a") for p, _q in line.get(key, []))
                self.tick[slug] = 0.001 if fine else self.tick.get(slug, 0.01)
            now_best = self.books.best(slug)
            self.hist.see_touch(slug, ms, now_best[0][0], now_best[1][0])
            if self.on_book is not None:
                self.on_book(slug, ms / 1000.0)
            if t == "d":
                row["changes"] += 1
                self.changes += 1
                after = self.books.best(slug)
                if before is not None and (before[0][0], before[1][0]) != (after[0][0], after[1][0]):
                    row["moves"] += 1
                sec = ms // 1000
                if self._rate and self._rate[-1][0] == sec:
                    self._rate[-1][1] += 1
                else:
                    self._rate.append([sec, 1])
                while self._rate and self._rate[0][0] < sec - RATE_WINDOW_S:
                    self._rate.popleft()

    def forget(self, keep: set[str]) -> None:
        """Markets taken off the watch list leave the page."""
        for slug in [s for s in self.mk if s not in keep]:
            del self.mk[slug]
            self.books.bids.pop(slug, None)
            self.books.asks.pop(slug, None)
            self.books.stats.pop(slug, None)
            self.tick.pop(slug, None)
        self.hist.forget(keep)

    def changes_per_min(self, now: float | None = None) -> int:
        sec = int(now if now is not None else time.time())
        return sum(n for s, n in self._rate if s > sec - RATE_WINDOW_S)

    def market(self, slug: str) -> list:
        (bid, bid_q), (ask, ask_q) = self.books.best(slug)
        row = self.mk[slug]
        return [bid, bid_q, ask, ask_q, row["changes"], row["moves"], row["trades"],
                row["last_ms"], row["last_trade"]]

    def data(self, since: int | None, boot: str | None, status: dict | None = None) -> dict:
        """Everything (`full`) for a page that holds nothing or holds
        another boot's version; else only what changed after `since`."""
        full = since is None or boot != self.boot or since > self.v or since < 0
        if full:
            slugs = list(self.mk)
            trades = list(self.trades)[-TRADES_FIRST:]
        else:
            slugs = [s for s, row in self.mk.items() if row["v"] > since]
            trades = [t for t in self.trades if t["v"] > since]
        out = {"boot": self.boot, "v": self.v, "now_ms": int(time.time() * 1000), "full": full,
               "markets": {s: self.market(s) for s in slugs},
               "trades": trades,
               "totals": {"changes": self.changes, "trades": self.trade_n,
                          "per_min": self.changes_per_min()},
               "status": status or {}}
        if full:
            out["labels"] = {s: list(label(s)) for s in slugs}
        return out

    def book(self, slug: str, depth: int = 12) -> dict | None:
        if slug not in self.books.bids:
            return None
        bids = sorted(self.books.bids[slug].items(), key=lambda kv: Decimal(kv[0]), reverse=True)
        asks = sorted(self.books.asks[slug].items(), key=lambda kv: Decimal(kv[0]))
        group, name = label(slug)
        return {"s": slug, "group": group, "name": name, "v": self.mk[slug]["v"],
                "last_ms": self.mk[slug]["last_ms"],
                "bids": [list(x) for x in bids[:depth]], "asks": [list(x) for x in asks[:depth]],
                "bid_levels": len(bids), "ask_levels": len(asks),
                "stats": dict(self.books.stats.get(slug) or {})}


def sender(headers: dict) -> str:
    """The address a request came from, as the platform gives it (its
    do-connecting-ip header). An IPv6 address counts as its /64 network:
    one line has all of that. "" when it is not given."""
    try:
        ip = ipaddress.ip_address(headers.get("do-connecting-ip", ""))
        return str(ipaddress.ip_network((ip, 64), strict=False).network_address if ip.version == 6 else ip)
    except ValueError:
        return ""


class KeyGuard:
    """The page key, and no endless guessing of it. After WRONG_KEYS wrong
    keys in WRONG_IN_S one address is told to wait, right key or not. It
    is only ever that address, so a stranger cannot lock the owner out;
    and with no address given nothing is counted, for the same reason
    (behind a proxy every request would look like one sender's)."""

    def __init__(self, password: str, clock=None):
        self.password, self.clock = password, clock or time.time
        self.wrong: dict[str, collections.deque] = {}

    def check(self, headers: dict, *given: str) -> int:
        """200: go on. 401: no key, or a wrong one. 429: wait."""
        if not self.password:
            return 200
        who, now = sender(headers), self.clock()
        times = self.wrong.get(who, ())
        if len(times) == WRONG_KEYS and now - times[0] < WRONG_IN_S:
            return 429
        given = [g for g in given if g]
        if any(hmac.compare_digest(g.encode(), self.password.encode()) for g in given):
            return 200
        if given and who:
            times = self.wrong.pop(who, None) or collections.deque(maxlen=WRONG_KEYS)
            times.append(now)
            self.wrong[who] = times                   # the newest last
            if len(self.wrong) > WRONG_KEEP:
                del self.wrong[next(iter(self.wrong))]
        return 401


def page_text() -> str:
    with open(os.path.join(HERE, "live.html"), encoding="utf-8") as f:
        return f.read()


def headers_of(rows: str) -> dict:
    out = {}
    for row in rows.split("\r\n"):
        k, sep, v = row.partition(":")
        if sep:
            out[k.strip().lower()] = v.strip()
    return out


async def body_of(reader, headers: dict) -> bytes | None:
    """A request's body, sent whole or in chunks (a proxy may do either);
    None when it is larger than an order call can be, or not readable."""
    if "chunked" in headers.get("transfer-encoding", "").lower():
        out = b""
        while True:
            size = (await reader.readuntil(b"\r\n")).split(b";")[0].strip()
            try:
                n = int(size, 16)
            except ValueError:
                return None
            if n < 0 or len(out) + n > ORDER_BODY_MAX:
                return None
            if n == 0:
                return out
            out += await reader.readexactly(n)
            await reader.readexactly(2)
    raw = headers.get("content-length", "")
    if not raw.isdigit() or int(raw) > ORDER_BODY_MAX:
        return None
    return await reader.readexactly(int(raw))


class Server:
    """A small HTTP server on the recorder's own event loop: one answer a
    connection. GETs read; the POSTs are the owner's order taps, and are
    there only while `orders` (the handler of recorder/orders.py) and a
    page key are given."""

    def __init__(self, live: Live, status=None, password: str = "", note: str = "",
                 spots=None, mine=None, widget=None, handover=None, orders=None, shares=None, drops=None):
        self.his = {"/live/mine.json": mine, "/live/shares.json": shares, "/live/drops.json": drops}
        self.handover = handover
        self.orders = orders
        # order taps wait on the exchange on threads of their own, so a slow
        # exchange never holds up the recorder's own work
        self.pool = ThreadPoolExecutor(4, thread_name_prefix="order") if orders is not None else None
        self.widget = widget
        self.live = live
        self.status = status or (lambda: {})
        self.spots = spots
        self.password = password
        self.guard = KeyGuard(password)
        self.note = note
        self.page = page_text().encode()
        self.srv = None
        self.port = 0

    async def start(self, port: int, bind: str = "0.0.0.0") -> "Server":
        self.srv = await asyncio.start_server(self._client, bind, port, limit=REQUEST_MAX)
        self.port = self.srv.sockets[0].getsockname()[1]
        return self

    async def close(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=False)        # a tap on its way still finishes
        if self.srv is not None:
            self.srv.close()
            try:
                await asyncio.wait_for(self.srv.wait_closed(), timeout=2)
            except asyncio.TimeoutError:
                pass

    async def _client(self, reader, writer) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=REQUEST_WAIT_S)
            if head.startswith(b"POST " + ORDER_PATH.encode()):
                code, got = await self._order(head, reader)
                body, ctype, gz_ok = json.dumps(got).encode(), "application/json", False
            else:
                code, body, ctype, gz_ok = self._answer(head)
            if gz_ok and len(body) > 1024:
                body = gzip.compress(body, 5)
                enc = b"Content-Encoding: gzip\r\n"
            else:
                enc = b""
            reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
                      405: "Method Not Allowed", 429: "Too Many Requests"}.get(code, "OK")
            safe = SAFE + (PAGE_POLICY if ctype.startswith("text/html") else "")
            writer.write(f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\n".encode() + enc
                         + f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                           f"{safe}Connection: close\r\n\r\n".encode()
                         + body)
            await asyncio.wait_for(writer.drain(), timeout=REQUEST_WAIT_S)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ConnectionError, OSError):
            pass
        finally:
            try:
                writer.close()
            except OSError:
                pass

    async def _order(self, head: bytes, reader) -> tuple[int, dict]:
        """One order tap: who asks, then what, then recorder/orders.py on
        a thread of its own. The key is checked here and nowhere else."""
        def no(code: int, note: str, **more) -> tuple[int, dict]:
            return code, {"ok": False, "state": "refused", "note": note, **more}

        first, _, rest = head.decode("latin-1").partition("\r\n")
        headers = headers_of(rest)
        # the body first, whoever asks: an answer sent before the body has
        # arrived can be lost on the way back
        try:
            raw = await asyncio.wait_for(body_of(reader, headers), timeout=REQUEST_WAIT_S)
            body = json.loads(raw) if raw is not None else None
        except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            body = None
        if self.orders is None or not self.password:
            return no(404, "Orders from this page are off.")
        code = self.guard.check(headers, headers.get("x-dash-key", ""))
        if code != 200:
            return no(code, "Too many wrong keys. Wait ten minutes, or use the app of the exchange." if code == 429
                      else "The page key is not correct. Nothing was sent.")
        if headers.get("x-reprice") != "1":
            return no(400, "This is not a tap from the page.")
        op = first.split(" ")[1].partition("?")[0][len(ORDER_PATH):]
        if op not in ORDER_OPS:
            return no(404, "There is no such action.")
        if not isinstance(body, dict):
            return no(400, "The request could not be read. Nothing was sent.")
        work = asyncio.get_running_loop().run_in_executor(self.pool, self.orders, op, body)
        done, _ = await asyncio.wait({work}, timeout=ORDER_WAIT_S)
        if done and work.exception() is None:
            return 200, work.result()
        if done:
            return no(200, "The server could not finish this. Look at My orders before you try again.", state="unknown")
        # not finished: it goes on, and its answer is not lost ("place" is
        # asked again with the same ticket, recorder/orders.py)
        work.add_done_callback(lambda w: w.exception())
        if op == "place":
            return 200, {"ok": False, "state": "sending", "note": "The exchange has not answered yet."}
        if op == "cancel":
            return 200, {"ok": False, "state": "unknown", "note": "The exchange has not answered the cancel yet. "
                                                                  "Look again in one minute."}
        return no(200, "The exchange is slow. Nothing was sent. Try again.")

    def _answer(self, head: bytes) -> tuple[int, bytes, str, bool]:
        text = head.decode("latin-1")
        first, _, rest = text.partition("\r\n")
        parts = first.split(" ")
        if len(parts) != 3:
            return 400, b"bad request", "text/plain", False
        headers = headers_of(rest)
        gz_ok = "gzip" in headers.get("accept-encoding", "")
        if parts[0] not in ("GET", "HEAD"):
            return 405, b"GET only", "text/plain", False
        u = urlparse(parts[1])
        path = u.path.rstrip("/") or "/"
        query = parse_qs(u.query)
        if path == "/health":
            return 200, b"ok", "text/plain", False
        if path in ("/", "/live", "/index.html"):
            return 200, self.page, "text/html; charset=utf-8", gz_ok
        if path == "/widget.json":
            # the phone widget's summary: served without the key, by the
            # owner's choice (recorder/summary.py says what it may hold)
            if self.widget is None:
                return 404, b'{"ok":false,"note":"not on"}', "application/json", False
            return (200, json.dumps(self.widget(), separators=(",", ":")).encode(),
                    "application/json", gz_ok)
        if path == handover_rules.PATH:
            # the kept state, for the next copy of this server at a deploy
            # (recorder/handover.py): only to a request signed with the
            # page key, never to the key itself and never without one set
            if not self.password or self.handover is None:
                return 404, b'{"ok":false,"note":"not on"}', "application/json", False
            if not handover_rules.check(self.password, headers.get(handover_rules.HEADER, ""),
                                        time.time()):
                return 401, b'{"ok":false,"note":"key"}', "application/json", False
            return (200, json.dumps(self.handover(), separators=(",", ":")).encode(),
                    "application/json", gz_ok)
        if path in self.his:
            # the account's own orders and shares: never without a key, whatever else is open
            view = self.his[path]
            if not self.password or view is None:
                return 404, b'{"ok":false,"note":"not on"}', "application/json", False
            code = self.guard.check(headers, headers.get("x-dash-key", ""), (query.get("key") or [""])[0])
            if code != 200:
                return code, b'{"ok":false,"note":"key"}', "application/json", False
            return (200, json.dumps(view(), separators=(",", ":")).encode(),
                    "application/json", gz_ok)
        if path in ("/live/data.json", "/live/book.json", "/live/spots.json"):
            code = self.guard.check(headers, headers.get("x-dash-key", ""), (query.get("key") or [""])[0])
            if code != 200:
                return code, b'{"ok":false,"note":"key"}', "application/json", False
            if path == "/live/book.json":
                slug = (query.get("s") or [""])[0]
                got = self.live.book(slug) if SLUG.match(slug) else None
                if got is None:
                    return 404, b'{"ok":false,"note":"no such market"}', "application/json", False
                return 200, json.dumps(got, separators=(",", ":")).encode(), "application/json", gz_ok
            if path == "/live/spots.json":
                def number(name: str, default: float, low: float, high: float) -> float:
                    try:
                        return min(max(float((query.get(name) or [""])[0]), low), high)
                    except ValueError:
                        return default
                if self.spots is None:
                    return 404, b'{"ok":false,"note":"not on"}', "application/json", False
                got = self.spots(number("stake", 100.0, 1.0, 100000.0),
                                 number("window", 60.0, 5.0, 360.0))
                return 200, json.dumps(got, separators=(",", ":")).encode(), "application/json", gz_ok
            raw = (query.get("since") or [""])[0]
            since = int(raw) if raw.isdigit() else None
            try:
                status = self.status()
            except Exception as e:  # noqa: BLE001 — the books still go out
                status = {"note": f"{type(e).__name__}: {e}"[:160]}
            if self.note:
                status = {**status, "note": self.note}
            got = self.live.data(since, (query.get("boot") or [None])[0], status)
            got["open"] = not self.password
            return 200, json.dumps(got, separators=(",", ":")).encode(), "application/json", gz_ok
        return 404, b"not found", "text/plain", False


def port_from(env) -> int:
    """RECORDER_HTTP_PORT, or $PORT (8080) when the recorder is the one
    program in the container (APP=recorder). 0 = no page."""
    raw = str(env.get("RECORDER_HTTP_PORT") or "").strip()
    if not raw and str(env.get("APP") or "").strip().lower() == "recorder":
        raw = str(env.get("PORT") or "8080").strip()
    return int(raw) if raw.isdigit() else 0
