"""The recorder: watch a list of markets and write down every book
change and every trade. Everything it does by itself ONLY READS: the
exchange's market feed, public books, the reward terms and, for the live
page, the owner's own orders and payouts. The one part that can place or
cancel an order is recorder/orders.py, for a tap of the owner on the
page; it is not even loaded where there is no page with a key.

Runs as its own process beside the app (launcher.py starts it when
recorder/ACTIVE ships in the image), so a fault here cannot touch the
app and a fault in the app cannot stop the record.

What it does, start to finish:
  1. reads the market list (recorder/markets.txt on main, re-read every
     ten minutes — editing that file on a phone changes what is watched
     with no deploy; the copy in the image is the fallback);
  2. opens the exchange's markets socket with the account's API key (the
     feed requires one) and subscribes to the full book and to trades;
  3. turns frames into lines (recorder/core.py);
  4. every RECORDER_CHUNK_S seconds closes the file, starts the next one
     with a checkpoint of every book, and uploads the closed file to the
     data branch (recorder/sink.py), then writes status.json there;
  5. every RECORDER_REST_S seconds reads one market's book over REST and
     writes it too — an independent check that the feed's book is right.

Settings (environment; every one has a default):
  RECORDER_BRANCH       data branch                     recorder-data
  RECORDER_CHUNK_S      seconds a file                  900
  RECORDER_REST_S       seconds between REST checks     15   (0 = off)
  RECORDER_DIR          write files to this folder instead of GitHub
  RECORDER_WS_URL       the socket (tests point it at a stand-in)
  RECORDER_HTTP_PORT    serve the live page here (recorder/live.py);
                        APP=recorder serves it on $PORT. Unset = no page
  RECORDER_WIDGET       0 = do not serve /widget.json (the phone widget's
                        summary, which needs no key — recorder/summary.py)
  RECORDER_MINE         0 = do not read the account's own orders (they are
                        read only with the live page on and DASH_PASSWORD set)
  RECORDER_TERMS        0 = do not read the reward terms (the page's
                        "where to rest" tab then has nothing to show)
  RECORDER_REFILL       0 = do not read the last six hours back from the
                        recorded files after a start (recorder/refill.py)
  RECORDER_POOLS        0 = do not keep the reward list over time
                        (recorder/pools.py). It is kept where the files go to
                        GitHub; 1 = keep it in RECORDER_DIR too
  RECORDER_VALUE        0 = no expected value, only the reward (the numbers of
                        recorder/value.py; newer ones are looked for on the
                        data branch once an hour)
  RECORDER_SELF_URL     the page's own address: a new copy asks the old one
                        for the measured totals at a deploy. Unset = it does
                        not (recorder/handover.py)
  RECORDER_ORDERS       0 = the page cannot place or cancel orders. Else it
                        can, by the owner's taps, where the page also reads
                        his orders (recorder/orders.py)
  DATA_REPO, DATA_TOKEN the owner's private repository, and a key that can
                        write to it: the files go there, with his own orders
                        (recorder/private.py). Both or neither
"""

from __future__ import annotations

import asyncio
import base64
import calendar
import json
import os
import re
import signal
import sys
import time

from .core import Recorder
from .live import Live, Server, label, port_from
from .mine import EARNINGS_EVERY_S, MINE_EVERY_S, Account, Mine, leaving, reward_day
from .sink import Chunk, GitHubStore, LocalStore, Spool, iso
from .small import SmallChunk
from .spots import GRID, PAST_EVERY_S, WINDOWS, Past, expected, levels_of, long_run, new_order, pair_of, rows as spot_rows
from . import bundles, drops, handover, negrisk, pools, private, refill, shares, summary, value
from .terms import HOST as TERMS_HOST, Terms

HERE = os.path.dirname(os.path.abspath(__file__))
WS_URL = "wss://api.polymarket.us/v1/ws/markets"
WS_PATH = "/v1/ws/markets"
GATEWAY = "https://gateway.polymarket.us"
GH_API = "https://api.github.com"
RAW_HOST = "https://raw.githubusercontent.com"
# the exchange's own limits: 100 markets a subscription (its docs), ten
# subscriptions a connection (found 2026-09-25, v3/ws.py). Books and
# trades are one subscription each, so a connection carries 500 markets.
PER_SUB = 100
SUBS_PER_CONN = 10
MAX_CONNS = 2
HIS_EVERY_S = 15.0            # his new orders and shares are looked at this often for a market that is not watched
MARKETS_REFRESH_S = 600.0
RECONNECT_MIN_S, RECONNECT_MAX_S = 5.0, 60.0
TERMS_EVERY_S = 1800.0
TERMS_LIST_EVERY_S = 6 * 3600.0
POOLS_EVERY_S, POOLS_AGAIN_S = 1800.0, 300.0      # the reward list, kept over time; and after a read that failed
VALUE_PATH = "model/fills.json"      # on the data branch (recorder/fills.py writes it)
VALUE_EVERY_S = 3600.0
LOCAL_KEEP_S = 2 * 86400.0           # files on the server's own disk, when they go nowhere else
EARLY_CUT_BYTES = 8 * 1024 * 1024
FIRST_STATUS_S = 60.0
SILENT_AFTER_S = 300.0
FEED_FRESH_S = 20.0           # an order tap trusts the live book while the feed was heard this lately
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{2,150}$")


def say(text: str) -> None:
    print(f"recorder: {text}", flush=True)


def auth_headers(key_id: str, secret_key: str, method: str, path: str,
                 now_ms: int | None = None) -> dict:
    """The exchange's request signature (same as v3/api.py): Ed25519 over
    timestamp + method + path."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    timestamp = str(now_ms if now_ms is not None else int(time.time() * 1000))
    seed = base64.b64decode(secret_key)
    if len(seed) == 64:
        seed = seed[:32]
    signature = Ed25519PrivateKey.from_private_bytes(seed).sign(
        f"{timestamp}{method}{path}".encode())
    return {"X-PM-Access-Key": key_id, "X-PM-Timestamp": timestamp,
            "X-PM-Signature": base64.b64encode(signature).decode()}


def parse_markets(text: str) -> list[str]:
    """One market a line; '#' starts a comment. Order kept, repeats and
    anything that is not a market name dropped."""
    out, seen = [], set()
    for raw in (text or "").splitlines():
        slug = raw.split("#", 1)[0].strip().lower()
        if slug and SLUG.match(slug) and slug not in seen:
            seen.add(slug)
            out.append(slug)
    return out


def plan(slugs: list[str]) -> tuple[list[list[str]], list[str]]:
    """Which connection carries which markets, and the markets there is
    no room for."""
    per_conn = PER_SUB * (SUBS_PER_CONN // 2)
    conns = [slugs[i:i + per_conn] for i in range(0, len(slugs), per_conn)]
    over = [s for part in conns[MAX_CONNS:] for s in part]
    return conns[:MAX_CONNS], over


def subscribe_messages(slugs: list[str], conn: int) -> list[dict]:
    out = []
    parts = [slugs[i:i + PER_SUB] for i in range(0, len(slugs), PER_SUB)]
    for kind, typ in (("b", "SUBSCRIPTION_TYPE_MARKET_DATA"),
                      ("t", "SUBSCRIPTION_TYPE_TRADE")):
        for i, part in enumerate(parts):
            out.append({"subscribe": {"requestId": f"{kind}{conn}-{i}",
                                      "subscriptionType": typ, "marketSlugs": part}})
    return out


def x_ns(x: str) -> int | None:
    """The exchange's time stamp ("2026-12-19T23:50:45.498063648Z") in
    nanoseconds, or None."""
    try:
        whole, _, frac = str(x).rstrip("Z").partition(".")
        secs = calendar.timegm(time.strptime(whole, "%Y-%m-%dT%H:%M:%S"))
        return secs * 1_000_000_000 + (int((frac + "000000000")[:9]) if frac else 0)
    except (ValueError, TypeError):
        return None


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(int(q * len(ordered)), len(ordered) - 1)]


class Runner:
    def __init__(self, env: dict | None = None, store=None):
        env = dict(os.environ if env is None else env)
        self.env = env
        self.key_id = env.get("POLYMARKET_KEY_ID", "")
        self.secret = env.get("POLYMARKET_SECRET_KEY", "")
        self.repo = env.get("GITHUB_REPOSITORY", "wfco223/Liquidity-rewards")
        self.token = env.get("GITHUB_TOKEN", "")
        self.chunk_s = max(float(env.get("RECORDER_CHUNK_S", "900")), 1.0)
        self.rest_s = float(env.get("RECORDER_REST_S", "15"))
        self.ws_url = env.get("RECORDER_WS_URL", WS_URL)
        self.gateway = env.get("RECORDER_GATEWAY", GATEWAY)
        self.markets_file = env.get("RECORDER_MARKETS_FILE",
                                    os.path.join(HERE, "markets.txt"))
        # his private store (recorder/private.py), when the settings name one
        repo, key, self.store_say = private.settings(env)
        if store is None:
            if repo:
                store = private.PrivateStore(repo, key)
            elif env.get("RECORDER_DIR"):
                store = LocalStore(env["RECORDER_DIR"])
            elif not self.token:
                store = LocalStore("/tmp/recorder", LOCAL_KEEP_S)
            else:
                store = GitHubStore(self.repo, self.token,
                                    env.get("RECORDER_BRANCH", "recorder-data"))
        self.private = store if isinstance(store, private.PrivateStore) else None
        self.spool = Spool(store)
        self.over: dict[str, bytes] = {}      # files there that are written again and again, to be sent
        self.kept_at = 0.0                    # when his own part was last made ready for it
        self.own_hours = private.Hours()
        # the reward list over time (recorder/pools.py), where the files are kept
        self.pools_on = env.get("RECORDER_POOLS", "1" if isinstance(store, GitHubStore) else "0") == "1"
        self.pools_say = {"read": "", "markets": 0, "files": 0, "last_file": "", "error": ""}
        self.rec = Recorder()
        self.boot = format(int(time.time()), "x")
        self.started = time.time()
        self.seq = 0
        self.markets: list[str] = []
        self.markets_from = ""
        self.generation = 0
        self.no_room: list[str] = []
        self.conn_state: dict[int, dict] = {}
        self.lags_ms: list[float] = []
        self.rest = {"reads": 0, "same_version_equal": 0, "same_version_differ": 0,
                     "errors": 0, "http_429": 0, "last_error": ""}
        self.errors: list[str] = []
        self.cuts = 0
        # markets the exchange does not know (a refused subscription
        # sets verify_needed; each listed market is then looked up once)
        self.verified: set[str] = set()
        self.bad: set[str] = set()
        self.verify_needed = False
        self.chunk = self._new_chunk(self.started, 0)
        self.counts = private.Counts(self.boot, self.started) if self.private and env.get("RECORDER_VALUE", "1") != "0" else None
        # the live page's view, built from the same lines the files get
        self.live = Live(self.boot)
        self.http = None
        # the reward terms, read only while the live page is on
        self.terms = Terms(host=env.get("RECORDER_TERMS_HOST") or TERMS_HOST)
        # the account's own orders (recorder/mine.py): only with the live
        # page on AND a page key set, so they are never shown openly
        self.mine = None
        self.past = Past()
        # the six hours before this start, read back once from the
        # recorded files on the public data branch (recorder/refill.py)
        self.refill = {"state": "off", "error": ""}
        # how often orders fill and what a fill costs, for the expected
        # value (recorder/value.py): the numbers shipped with the code,
        # until the data branch has newer ones (value_loop)
        self.value, self.value_say = None, {"from": "", "error": ""}
        if env.get("RECORDER_VALUE", "1") != "0":
            try:
                self.value, self.value_say["from"] = value.shipped(), "the code"
            except (OSError, ValueError) as e:
                self.value_say["error"] = f"{type(e).__name__}: {e}"[:200]
        # the measured totals, asked of the old copy of this server at a
        # deploy (recorder/handover.py)
        self.handover = {"state": "off", "note": ""}
        # orders from the page (recorder/orders.py): that file is loaded only
        # beside the tracker of his orders (start_orders)
        self.orders = None
        self.orders_say = {"on": False, "note": ""}
        self.look_again = False       # an order tap wants the open list read at once
        self._spots_cache: dict = {}
        self._bundles_cache: dict[float, tuple] = {}
        self.his: dict[str, None] = {}              # markets that are watched because he is in them
        self._avg_cache: dict[tuple, tuple] = {}
        self._drops_cache = None
        self._widget_cache = None
        self.stop = asyncio.Event()
        self._upload_lock = asyncio.Lock()

    def _new_chunk(self, start: float, markets: int) -> Chunk:
        return (Chunk if self.private is None else SmallChunk)(self.boot, self.seq, start, markets)

    # -- the market list -----------------------------------------------------

    def _read_markets(self) -> tuple[list[str], str]:
        if self.private is not None and not self.token and not self.env.get("RECORDER_MARKETS_FILE"):
            # the server records alone: the list on main counts with no new deployment
            try:
                import requests
                r = requests.get(f"{RAW_HOST}/{self.repo}/main/recorder/markets.txt", timeout=30)
                got = parse_markets(r.text) if r.status_code == 200 else []
                if got:
                    return got, "main"
                why = f"HTTP {r.status_code}"
            except Exception as e:  # noqa: BLE001 — the shipped copy carries on
                why = type(e).__name__
            if self.markets_from == "main":
                return self.markets, "main"       # the list in hand is newer than the one in the image
            if not self.markets_from:
                self._err(f"market list on main: {why}")
        if self.token and not self.env.get("RECORDER_MARKETS_LOCAL"):
            try:
                import requests
                r = requests.get(
                    f"{GH_API}/repos/{self.repo}/contents/recorder/markets.txt?ref=main",
                    headers={"Authorization": f"Bearer {self.token}",
                             "Accept": "application/vnd.github.raw+json"}, timeout=30)
                if r.status_code == 200:
                    got = parse_markets(r.text)
                    if got:
                        return got, "main"
                self._err(f"market list on main: HTTP {r.status_code}")
            except Exception as e:  # noqa: BLE001 — the shipped copy carries on
                self._err(f"market list on main: {type(e).__name__}: {e}")
        try:
            with open(self.markets_file, encoding="utf-8") as f:
                return parse_markets(f.read()), "image"
        except OSError as e:
            self._err(f"market list in the image: {e}")
            return [], "none"

    def _forget_all_but(self, markets: list[str]) -> None:
        self.rec.forget(set(markets))
        self.live.forget(set(markets))
        if self.counts is not None:
            self.counts.forget(set(markets))

    def _his_markets(self) -> list[str]:
        """The markets with an order of his, or a share or more, that the
        list does not name. Owner, 2026-12-27, with his short on Abdul
        El-Sayed in front of him: "The recorder does not watch this
        market". Only markets with a reward program and of a kind that the
        page knows; one that was added stays until a restart, so that a
        fill does not open the connection again."""
        m = self.mine
        if m is not None:
            for s in [*(o["s"] for o in m.orders.values()), *(s for s, n in m.net.items() if abs(n) >= 1.0)]:
                if s in self.terms.by_slug and label(s)[0] != "Other":
                    self.his.setdefault(s)
        return list(self.his)

    async def markets_loop(self) -> None:
        listed, where, read_at = [], "", None
        while not self.stop.is_set():
            if read_at is None or time.monotonic() - read_at >= MARKETS_REFRESH_S:
                listed, where = await asyncio.to_thread(self._read_markets)
                read_at = time.monotonic()
            got = [s for s in dict.fromkeys([*listed, *(self._his_markets() if listed else [])]) if s not in self.bad]
            if got and got != self.markets:
                was = len(self.markets)
                self.markets, self.markets_from = got, where
                self._forget_all_but(got)
                self.generation += 1
                say(f"market list from {where}: {len(got)} markets (was {was})")
            await self._sleep(min(MARKETS_REFRESH_S, HIS_EVERY_S))

    # -- the socket ----------------------------------------------------------

    async def socket_loop(self, conn: int) -> None:
        import websockets
        try:
            major = int(websockets.__version__.split(".")[0])
        except (ValueError, AttributeError):
            major = 14
        wait = RECONNECT_MIN_S
        state = self.conn_state.setdefault(conn, {"state": "off", "markets": 0,
                                                  "connects": 0, "last_close": ""})
        while not self.stop.is_set():
            conns, self.no_room = plan(self.markets)
            slugs = conns[conn] if conn < len(conns) else []
            if not slugs:
                state.update(state="idle", markets=0)
                await self._sleep(1.0)
                continue
            generation = self.generation
            why = ""
            try:
                kw = {"open_timeout": 15, "close_timeout": 3, "ping_interval": 20,
                      "ping_timeout": 20, "max_size": 16 * 1024 * 1024}
                kw["additional_headers" if major >= 14 else "extra_headers"] = (
                    auth_headers(self.key_id, self.secret, "GET", WS_PATH))
                async with websockets.connect(self.ws_url, **kw) as ws:
                    for msg in subscribe_messages(slugs, conn):
                        await ws.send(json.dumps(msg))
                    opened = time.time()
                    self.chunk.add(self.rec.connection_opened(time.time_ns(), conn, slugs))
                    state.update(state="live", markets=len(slugs),
                                 connects=state["connects"] + 1, since=iso(opened))
                    say(f"connection {conn}: live, {len(slugs)} markets")
                    while not self.stop.is_set():
                        if self.generation != generation:
                            why = "market list changed"
                            break
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        self._take(self.rec.frame(raw, time.time_ns()))
                        if time.time() - opened > 600:
                            wait = RECONNECT_MIN_S
                    else:
                        why = "stopping"
            except Exception as e:  # noqa: BLE001 — written down, then reconnect
                why = f"{type(e).__name__}: {e}"[:200]
            if state["state"] == "live":
                self.chunk.add(self.rec.connection_closed(time.time_ns(), conn, why))
            state.update(state="reconnecting", last_close=why)
            if self.stop.is_set():
                break
            if why != "market list changed":
                say(f"connection {conn}: closed ({why}); again in {wait:.0f}s")
                await self._sleep(wait)
                wait = min(wait * 2, RECONNECT_MAX_S)

    def _take(self, lines: list[dict]) -> None:
        if not lines:
            return
        self.chunk.add(lines)
        self.live.apply(lines)
        if self.counts is not None:
            self.counts.lines(lines)
        for line in lines:
            if line["t"] == "e":
                self.verify_needed = True
                self._err(f"subscription refused: {line.get('id')} {line.get('error')}")
            if line["t"] in ("d", "tr") and len(self.lags_ms) < 5000:
                x = x_ns(line.get("x", ""))
                if x is not None:
                    self.lags_ms.append((line["r"] - x) / 1e6)

    # -- markets the exchange does not know --------------------------------

    def _market_exists(self, slug: str):
        """True / False, or None when the answer could not be had."""
        import requests
        r = requests.get(f"{self.gateway}/v1/market/slug/{slug}", timeout=10)
        try:
            j = r.json()
        except ValueError:
            j = {}
        if r.status_code == 200 and isinstance(j, dict) and j.get("market"):
            return True
        if r.status_code in (400, 404) or (isinstance(j, dict) and j.get("code") == 5):
            return False
        return None

    async def verify_loop(self) -> None:
        """A refused subscription takes up to 100 markets down with it.
        When one is refused, look each listed market up once; the ones
        the exchange does not know come off the list (and into the
        status file), and the connection subscribes again without them."""
        while not self.stop.is_set():
            await self._sleep(5.0)
            if not self.verify_needed:
                continue
            self.verify_needed = False
            found = set()
            for slug in list(self.markets):
                if self.stop.is_set():
                    return
                if slug in self.verified:
                    continue
                try:
                    ok = await asyncio.to_thread(self._market_exists, slug)
                except Exception:  # noqa: BLE001 — asked again after the next refusal
                    ok = None
                if ok:
                    self.verified.add(slug)
                elif ok is False:
                    found.add(slug)
                await self._sleep(0.5)
            if found:
                self.bad |= found
                self.markets = [s for s in self.markets if s not in self.bad]
                self._forget_all_but(self.markets)
                self.generation += 1
                self._err(f"{len(found)} listed markets are unknown to the exchange "
                          f"and were dropped: {', '.join(sorted(found)[:8])}")

    # -- the REST check ------------------------------------------------------

    def _rest_read(self, slug: str):
        import requests
        r = requests.get(f"{self.gateway}/v1/markets/{slug}/book",
                         params={"depth": 50}, timeout=10)
        if r.status_code == 429:
            raw = str(r.headers.get("Retry-After") or "")
            return None, max(float(raw) if raw.replace(".", "", 1).isdigit() else 0.0, 60.0)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}")
        j = r.json()
        return (j.get("marketData") or j.get("book") or j), 0.0

    async def rest_loop(self) -> None:
        if self.rest_s <= 0:
            return
        i = 0
        await self._sleep(30.0)
        while not self.stop.is_set():
            hold = self.rest_s
            if self.markets:
                slug = self.markets[i % len(self.markets)]
                i += 1
                try:
                    md, wait = await asyncio.to_thread(self._rest_read, slug)
                    if md is None:
                        self.rest["http_429"] += 1
                        hold = max(hold, wait)
                    elif isinstance(md, dict):
                        lines = self.rec.rest_book(slug, md, time.time_ns())
                        self.chunk.add(lines)
                        self.rest["reads"] += 1
                        same = lines[0].get("same")
                        if same is not None:
                            self.rest["same_version_equal" if same
                                      else "same_version_differ"] += 1
                except Exception as e:  # noqa: BLE001 — a check, never a dependency
                    self.rest["errors"] += 1
                    self.rest["last_error"] = f"{slug}: {type(e).__name__}: {e}"[:160]
            await self._sleep(hold)

    # -- files ---------------------------------------------------------------

    def cut(self, last: bool = False) -> None:
        """Close the file being written and start the next, which opens
        with every book as it stands. No await in here: nothing can
        arrive between the trailer and the checkpoint."""
        now = time.time()
        if last or int(now // 3600) != int(self.kept_at // 3600):
            self.keep(now)
        path, data = self.chunk.cut(now, dict(self.rec.counts))
        self.spool.add(path, data)
        self.cuts += 1
        self.seq += 1
        self.rec.new_file()
        self.chunk = self._new_chunk(now, len(self.markets))
        self.chunk.add(self.rec.checkpoint(time.time_ns()))

    def keep(self, now: float) -> None:
        """His own orders and the fill numbers, made ready for his private
        store: at the start, each hour and at the stop. Without that store
        nothing. No await in here, so that all of it is of one moment."""
        if self.private is None:
            return
        try:
            if self.mine is not None and self.mine.read_at:
                self.over[private.STATE] = private.state_file(self.mine, now, self.boot)     # first: a stop has little time
                self.spool.add(*self.own_hours.file(self.mine, now, self.boot))
            if self.counts is not None:
                self.over.update(self.counts.files(now))
        except Exception as e:  # noqa: BLE001 — the record of the markets goes on
            self._err(f"private store: {type(e).__name__}: {e}")
        self.kept_at = now

    def _write_over(self) -> None:
        """Send what is written again and again; what fails is sent with
        the next files, or its next version in its place."""
        for path, data in list(self.over.items()):
            try:
                self.private.overwrite(path, data)
            except Exception as e:  # noqa: BLE001 — the page says it too (PrivateStore.trouble)
                self._err(f"private store: {e}")
                return
            if self.over.get(path) is data:
                del self.over[path]

    def store_view(self) -> dict:
        """What the Live tab says about his private store."""
        if self.private is None:
            return {"on": False, "note": self.store_say, "saved_ms": 0}
        return {"on": True, "note": self.private.trouble(time.time()), "saved_ms": int(self.spool.last_ok_at * 1000)}

    async def upload(self) -> None:
        async with self._upload_lock:
            if self.over:
                await asyncio.to_thread(self._write_over)
            sent = await asyncio.to_thread(self.spool.drain)
            if self.spool.waiting:
                self._err(f"upload: {self.spool.last_error}")
            status = self.status()
            self.lags_ms = []
            try:
                await asyncio.to_thread(self.spool.store.put_status, status)
            except Exception as e:  # noqa: BLE001
                self._err(f"status: {type(e).__name__}: {e}")
            say(f"files up {sent}, waiting {len(self.spool.waiting)}; "
                f"lines {self.rec.n}, trades {self.rec.counts['trades']}")

    async def file_loop(self) -> None:
        first_status = self.started + FIRST_STATUS_S
        while not self.stop.is_set():
            now = time.time()
            boundary = (int(now // self.chunk_s) + 1) * self.chunk_s
            while not self.stop.is_set() and time.time() < boundary:
                if self.chunk.raw_bytes > EARLY_CUT_BYTES:
                    break
                if first_status and time.time() >= first_status:
                    first_status = 0.0
                    self.keep(time.time())
                    await self.upload()
                await self._sleep(min(1.0, max(boundary - time.time(), 0.05)))
            if self.stop.is_set():
                break
            self.cut()
            await self.upload()

    # -- the report ----------------------------------------------------------

    def status(self) -> dict:
        now = time.time()
        now_ns = time.time_ns()
        heard = self.rec.heard
        silent = [s for s in self.markets
                  if s not in heard and now - self.started > SILENT_AFTER_S]
        p50, p95 = percentile(self.lags_ms, 0.5), percentile(self.lags_ms, 0.95)
        return {
            "written": iso(now), "boot": self.boot, "started": iso(self.started),
            "uptime_hours": round((now - self.started) / 3600, 2),
            "read_only": self.orders is None,
            "markets": {"listed": len(self.markets), "from": self.markets_from,
                        "heard": sum(1 for s in self.markets if s in heard),
                        "silent": len(silent), "silent_sample": silent[:20],
                        "no_room": len(self.no_room),
                        "unknown_to_exchange": sorted(self.bad)[:50]},
            "connections": {str(k): v for k, v in sorted(self.conn_state.items())},
            "counts": dict(self.rec.counts), "lines": self.rec.n,
            "files_cut": self.cuts,
            "last_frame_age_s": (round((now_ns - max(heard.values())) / 1e9, 1)
                                 if heard else None),
            # this machine's clock minus the exchange's stamp, on changes and trades
            "lag_ms": {"samples": len(self.lags_ms),
                       "p50": None if p50 is None else round(p50, 1),
                       "p95": None if p95 is None else round(p95, 1)},
            "trade_check": self.rec.tally.report(),
            "rest_check": dict(self.rest),
            "files": self.spool.report(),
            "reward_list": dict(self.pools_say) if self.pools_on else "off",
            "store": self.store_view(),
            "errors": self.errors[-10:],
        }

    def live_status(self) -> dict:
        """The part of the report the live page shows."""
        full = self.status()
        out = {k: full[k] for k in ("written", "started", "uptime_hours", "markets",
                                    "connections", "last_frame_age_s", "lag_ms",
                                    "trade_check", "rest_check", "files", "store")}
        out["refill"] = dict(self.refill)
        out["handover"] = dict(self.handover)
        out["orders"] = dict(self.orders_say)
        if self.mine is not None:           # only a page with a key has it (run)
            out["paid"] = self.mine.paid_short(time.time())
        return out

    async def terms_loop(self) -> None:
        """The watched markets' reward terms every TERMS_EVERY_S, and the
        whole politics reward list (for the markets in each event) every
        TERMS_LIST_EVERY_S. Public reads, no key."""
        listed_for = -1
        while not self.stop.is_set():
            if not self.markets:
                await self._sleep(2.0)
                continue
            try:
                await asyncio.to_thread(self.terms.read, list(self.markets))
                if self.terms.error:
                    self._err(self.terms.error)
            except Exception as e:  # noqa: BLE001 — the page says the terms are old
                self._err(f"reward terms: {type(e).__name__}: {e}")
            if (time.time() - self.terms.listed_at > TERMS_LIST_EVERY_S
                    or listed_for != self.generation):
                try:
                    await asyncio.to_thread(self.terms.read_list, list(self.markets))
                    listed_for = self.generation
                except Exception as e:  # noqa: BLE001 — the watch list's own count stands in
                    self._err(f"reward list: {type(e).__name__}: {e}")
            generation = self.generation
            waited = 0.0
            while (not self.stop.is_set() and waited < TERMS_EVERY_S
                   and generation == self.generation):
                await self._sleep(5.0)
                waited += 5.0

    async def pools_loop(self) -> None:
        """The whole politics reward list every POOLS_EVERY_S, written down
        when a run starts and each time it changed (recorder/pools.py).
        Public reads, no key; the file goes out with the next upload."""
        listed, kept, say_ = Terms(host=self.terms.host), None, self.pools_say
        while not self.stop.is_set():
            wait = POOLS_EVERY_S
            try:
                got = pools.listing(await asyncio.to_thread(listed.list_rows))
                if not got:
                    raise RuntimeError("the list came back empty")
                now = time.time()
                say_.update(read=iso(now), markets=pools.count(got), error="")
                if got != kept:
                    path, data = pools.file_of(got, now)
                    self.spool.add(path, data)
                    say_.update(files=say_["files"] + 1, last_file=path)
                    kept = got
            except Exception as e:  # noqa: BLE001 — tried again; the record goes on
                say_["error"] = f"{type(e).__name__}: {e}"[:200]
                self._err(f"reward list, to keep: {say_['error']}")
                wait = POOLS_AGAIN_S
            await self._sleep(wait)

    async def mine_loop(self) -> None:
        """The account's open orders every MINE_EVERY_S, the trade record
        (what filled) and what he owns, the estimate on the live books,
        and the exchange's payout rows every EARNINGS_EVERY_S. Signed GETs
        only (recorder/mine.py)."""
        acct = Account(lambda method, path: auth_headers(self.key_id, self.secret, method, path),
                       **({"trade_api": self.env["RECORDER_TRADE_API"],
                           "earnings_hosts": (self.env["RECORDER_TRADE_API"],)}
                          if self.env.get("RECORDER_TRADE_API") else {}))
        failed: dict[str, str] = {}

        async def extra(what: str, read, take) -> None:
            """A read that may fail with no harm: said once, tried again."""
            try:
                take(await asyncio.to_thread(read), time.time())
                failed.pop(what, None)
            except Exception as e:  # noqa: BLE001 — what was read before stands
                text = f"my orders, {what}: {type(e).__name__}: {e}"[:200]
                if failed.get(what) != text:
                    failed[what] = text
                    self._err(text)

        while not self.stop.is_set():
            self.look_again = False
            try:
                rows = await asyncio.to_thread(acct.open_orders)
                if self.mine.trades_due(rows, time.time()):
                    # before the list is taken: a fill explains what left it
                    since = self.mine.trades_since(time.time())
                    await extra("trades", lambda: acct.trades(since), self.mine.take_trades)
                self.mine.take_orders(rows, time.time())
                self.mine.error = ""
            except Exception as e:  # noqa: BLE001 — the page says the read failed
                self.mine.error = f"my orders: {type(e).__name__}: {e}"[:200]
            if self.mine.net_due(time.time()):
                await extra("positions", acct.positions, self.mine.take_positions)
                await extra("free money", acct.power, self.mine.take_power)
            now = time.time()
            age = self.status().get("last_frame_age_s")
            # the meter runs only on a fresh feed (and, inside, a fresh open list)
            self.mine.sample(now, fresh=age is not None and age < 60.0)
            if now - self.mine.paid_at > EARNINGS_EVERY_S:
                try:
                    paid = await asyncio.to_thread(acct.earnings, reward_day(now - 14 * 86400))
                    self.mine.take_earnings(paid, time.time())
                except Exception as e:  # noqa: BLE001 — tried again next pass, but not at once
                    self.mine.paid_at = now - EARNINGS_EVERY_S + 300
                    self._err(f"my orders, payouts: {type(e).__name__}: {e}")
            if now - self.mine.saved_at > 300:
                await asyncio.to_thread(self.mine.save, now)
            until = time.time() + MINE_EVERY_S
            while not self.stop.is_set() and not self.look_again and time.time() < until:
                await self._sleep(min(0.5, max(until - time.time(), 0.0)))
        self.mine.save(time.time())

    async def past_loop(self) -> None:
        """One reading a minute of what every side would earn, for the
        time-weighted numbers (recorder/spots.py, Past)."""
        while not self.stop.is_set():
            if self.terms.by_slug:
                self.past.sample(self.live, self.terms, time.time())
            await self._sleep(PAST_EVERY_S)

    # -- orders from the page (recorder/orders.py) -----------------------------
    def start_orders(self) -> None:
        """Let the page's three order calls answer his taps. They go with
        the tracker of his orders: the live page is on, a page key is set
        and the exchange keys are set. The page key is enough (owner,
        2026-12-21: "orders don't need a second code"). Nothing is placed
        here or by any loop."""
        if self.mine is None or not self.env.get("DASH_PASSWORD") or self.env.get("RECORDER_ORDERS", "1") == "0":
            return
        try:
            from .orders import QTY_MAX, Orders, TapClient
            client = TapClient(self.key_id, self.secret, self.env.get("RECORDER_TRADE_API", ""),
                               self.env.get("RECORDER_GATEWAY", ""))
            self.orders = Orders(client, TapSide(self, asyncio.get_running_loop()), say=say)
            self.orders_say = {"on": True, "note": "", "most": QTY_MAX}
            say("orders from the page: ON — each one by a tap of the owner, and none in any other way")
        except Exception as e:  # noqa: BLE001 — the page goes on without them, and says so
            self.orders = None
            self.orders_say = {"on": False, "note": f"Orders from this page did not start: {type(e).__name__}."}
            say(f"orders from the page: they did not start — {type(e).__name__}: {e}")

    def book_now(self, slug: str) -> tuple[list, list] | None:
        """One market's book as the feed has it, best price first; None
        when the feed that carries it is down, was not heard lately, or
        has not sent this market's book since it last connected."""
        if slug not in self.live.books.bids or not self.rec.sure(slug):
            return None
        for conn, slugs in enumerate(plan(self.markets)[0]):
            if slug in slugs:
                heard = [self.rec.heard[s] for s in slugs if s in self.rec.heard]
                if ((self.conn_state.get(conn) or {}).get("state") != "live" or not heard
                        or time.time_ns() - max(heard) > FEED_FRESH_S * 1e9):
                    return None
                return (levels_of(self.live.books.bids[slug], True),
                        levels_of(self.live.books.asks.get(slug) or {}, False))
        return None

    def learned(self) -> tuple[float, ...]:
        """The correction of the predicted reward from his own orders (recorder/spots.py, learn)."""
        return self.mine.learned(time.time()) if self.mine is not None else (1.0, 1.0, 1.0)

    def fade(self) -> float:
        """What is left of the reward in the long run (recorder/spots.py, long_run)."""
        return self.mine.fade() if self.mine is not None else long_run()

    def estimate_now(self, slug: str, side: str, price: float, qty: float, old_price: float = 0.0,
                     old_qty: float = 0.0) -> dict | None:
        """What one new order would earn a day: the average over the last
        six hours of readings, and the book now with the reason when it
        earns nothing. With an `old_...` order of his on that side it is
        the move of that order: the book now is taken without it."""
        term = self.terms.by_slug.get(slug)
        if term is None:
            return {"program": False} if self.terms.by_slug else None
        if slug not in self.live.books.bids:
            return None
        tick = self.live.tick.get(slug, 0.01)
        book = {"bid": self.live.books.bids[slug], "ask": self.live.books.asks.get(slug) or {}}
        if old_qty > 0:
            book[side] = shares.without(book[side], [{"price": old_price, "qty": old_qty}], tick)
        one = new_order(book["bid"], book["ask"], tick, term, side, price, qty)
        past = self.past.order(slug, side, price, qty, tick, term, time.time(), WINDOWS[-1][1])
        best = next(iter(levels_of(book[side], side == "bid")), (price, 0.0))[0]
        return {"program": True, "now": one["est_day"], "why": one["why"], "holds": one["far"], "target": term["target"],
                "rare": value.place(tick, abs(best - price)) <= drops.RARE,
                "expect": expected(one["est_day"], past["avg"] if past else None, term.get("side_pool") or 0.0, self.learned()),
                "avg": past["avg"] if past else None, "min": past["min"] if past else 0.0}

    def give_handover(self) -> dict:
        """What the next copy of this server is handed at a deploy."""
        return {"at_ms": int(time.time() * 1000), "boot": self.boot,
                "state": self.mine.state()}

    async def take_handover(self) -> None:
        """Before this copy opens its port: when its own disk had nothing,
        ask the page's address for the kept state. At a deploy the old
        copy still answers there. One try, eight seconds. With no old copy
        to ask, the last state in his private store, when there is one."""
        await self._ask_old_copy()
        if self.private is None or self.handover["state"] in ("taken", "not needed") or not self.mine.empty():
            return
        got, note = await asyncio.to_thread(private.restore, self.private.twin(), time.time())
        if got is not None and self.mine.take_state(got["state"]):
            self.mine.save(time.time())
            self.handover = {"state": "taken", "note": "from the private store", "from_boot": str(got.get("boot", ""))[:16],
                             "at_ms": int(got["at_ms"]), "orders": len(self.mine.orders), "hours": len(self.mine.covered)}
        else:
            self.handover = {"state": "none", "note": f"{self.handover['note']}; private store: {note or 'the state was not usable'}"}
        say(f"private store: {self.handover['state']} — {self.handover['note']}")

    async def _ask_old_copy(self) -> None:
        url = self.env.get("RECORDER_SELF_URL", "")
        if not url:
            self.handover = {"state": "off", "note": "no page address in the settings"}
            return
        if not self.mine.empty():
            self.handover = {"state": "not needed", "note": "this copy's own disk had the totals"}
            return
        got, note = await asyncio.to_thread(handover.fetch, url, self.env.get("DASH_PASSWORD", ""))
        if got is None:
            self.handover = {"state": "none", "note": note}
        elif got.get("boot") == self.boot:
            self.handover = {"state": "none", "note": "the answer came from this copy itself"}
        elif not self.mine.take_state(got["state"]):
            self.handover = {"state": "none", "note": "the old copy's state was not usable"}
        else:
            self.mine.save(time.time())
            self.handover = {"state": "taken", "note": "", "from_boot": str(got.get("boot", ""))[:16],
                             "at_ms": int(got.get("at_ms") or 0), "orders": len(self.mine.orders),
                             "hours": len(self.mine.covered)}
        say(f"handover: {self.handover['state']}"
            + (f" — {self.handover['note']}" if self.handover.get("note") else ""))

    async def refill_loop(self) -> None:
        """Once after a start: the readings of the last six hours from
        the recorded files, put in front of the live ones. Read-only,
        public, no key. Three tries, then the averages just grow."""
        self.refill = {"state": "waiting", "error": ""}
        while not self.stop.is_set() and not (self.terms.by_slug and self.past.at):
            await self._sleep(2.0)
        source = refill.Source(self.repo, self.env.get("RECORDER_BRANCH", "recorder-data"),
                               token=self.token)
        if self.private is not None:
            source = refill.Both(private.Files(self.private.twin()), source)
        for attempt in range(3):
            if self.stop.is_set():
                return
            self.refill = {"state": "reading", "error": self.refill.get("error", "")}
            try:
                got = await asyncio.to_thread(refill.build, source, dict(self.terms.by_slug),
                                              time.time(), stop=self.stop.is_set)
            except Exception as e:  # noqa: BLE001 — the live readings go on without it
                self.refill = {"state": "failed", "error": f"{type(e).__name__}: {e}"}
                self._err(f"refill: {type(e).__name__}: {e}")
                await self._sleep(120.0)
                continue
            # joined here, on the loop's own thread, between two readings
            rep = got["report"]
            added = self.past.prepend(got["past"])
            self.live.hist.prepend(got["hist"])
            self._spots_cache.clear()
            self._widget_cache = None
            self.refill = {"state": "done", "error": "", "files": rep["files"],
                           "skipped": rep["skipped"], "gaps": rep["gaps"],
                           "minutes": added, "took_s": rep["seconds"],
                           "from": iso(rep["first"]) if rep["first"] else "",
                           "to": iso(rep["last"]) if rep["last"] else ""}
            say(f"refill: {added} minutes of readings from {rep['files']} recorded files "
                f"({rep['gaps']} gaps, {rep['skipped']} files not read) in {rep['seconds']}s")
            return

    async def value_loop(self) -> None:
        """Newer numbers for the expected value, looked for on the public
        data branch once an hour. Read-only, no key. A file that is not
        there, is older or is not in order changes nothing. With a private
        store the server counts its own (recorder/private.py, Counts), and
        takes those once there are as many hours of them."""
        source = refill.Source(self.repo)
        url = f"{RAW_HOST}/{self.repo}/{self.env.get('RECORDER_BRANCH', 'recorder-data')}/{VALUE_PATH}"
        shared, looks = self.value, 0

        def use(new, where: str) -> None:
            self.value, self.value_say = new, {"from": where, "error": ""}
            self._spots_cache.clear()
            self._widget_cache = None

        while not self.stop.is_set():
            try:
                new = value.Value(json.loads(await asyncio.to_thread(source.get, url)))
                if shared is None or new.about["made_ms"] > shared.about["made_ms"]:
                    shared = new
                    if self.value_say["from"] != "the private store":
                        use(new, "the data branch")
            except Exception as e:  # noqa: BLE001 — the numbers in hand stand
                self.value_say = {**self.value_say, "error": f"{type(e).__name__}: {e}"[:200]}
            if self.counts is not None:
                try:
                    if looks < 2:             # what was counted before this start; the old copy can still add to it
                        self.counts.take(await asyncio.to_thread(private.read_parts, self.private.twin(), time.time()))
                        looks += 1
                    got = self.counts.numbers(time.time())
                    if private.own_is_better(got, shared.about if shared else None, time.time()):
                        use(value.Value(got), "the private store")
                    elif self.value_say["from"] == "the private store" and shared is not None:
                        use(shared, "the data branch")
                except Exception as e:  # noqa: BLE001 — the numbers in hand stand
                    self.value_say = {**self.value_say, "error": f"{type(e).__name__}: {e}"[:200]}
            await self._sleep(VALUE_EVERY_S)

    def value_view(self) -> dict | None:
        """What the fill numbers in use were made from."""
        return None if self.value is None else {**self.value.about, **self.value_say}

    def widget_view(self) -> dict:
        """What /widget.json answers, worked out at most once in ten
        seconds, and at once when there is a new notice (recorder/summary.py)."""
        now = time.time()
        news = [n["at"] for n in self.mine.notices.rows.values()] if self.mine is not None else []
        if self._widget_cache and now - self._widget_cache[0] < 10.0 and self._widget_cache[2] == news:
            return self._widget_cache[1]
        rows = spot_rows(self.live, self.terms, summary.STAKE, 60.0, int(now * 1000), self.past, self.value, self.learned(), self.fade())
        got = summary.build(self.status(), rows,
                            self.mine.view(now) if self.mine is not None else None,
                            {*self.mine.by_market, *self.mine.net} if self.mine is not None else set(),
                            int(now * 1000), bool(self.terms.by_slug), self.value_view(),
                            self.mine.river(now) if self.mine is not None else None)
        self._widget_cache = (now, got, news)
        return got

    def bundles_view(self, stake: float, rows: list[dict], has: list[tuple], now: float) -> dict:
        """The negative risk bundles for one order size (recorder/bundles.py),
        worked out at most once in twenty seconds."""
        hit = self._bundles_cache.get(stake)
        if hit and 0 <= now - hit[0] < 20.0:
            return hit[1]
        m, by_size = self.mine, {stake: rows}
        for size in GRID:
            if size < stake:
                by_size[size] = spot_rows(self.live, self.terms, size, 60.0, int(now * 1000), self.past, self.value, self.learned(), self.fade())
        his: dict[str, list[dict]] = {}
        for o in m.orders.values():
            if o["side"] == "ask" and o["price"] > 0 and not leaving(o, now):
                his.setdefault(o["s"], []).append(o)

        def estimate(slug: str, side: str, price: float, qty: float) -> float:
            return new_order(self.live.books.bids[slug], self.live.books.asks.get(slug) or {}, self.live.tick.get(slug, 0.01),
                             self.terms.by_slug[slug], side, price, qty)["est_day"]
        good, no = bundles.build(by_size, has, his, {s for s, n in m.net.items() if n >= 1.0}, estimate, self.value.fill_cost)
        got = {"rows": good, "no": no}
        if len(self._bundles_cache) > 20:
            self._bundles_cache.clear()
        self._bundles_cache[stake] = (now, got)
        return got

    def spots_view(self, stake: float, window_min: float) -> dict:
        """What /live/spots.json answers; worked out at most once in two
        seconds for the same question."""
        now = time.time()
        key = (round(stake, 2), round(window_min, 1))
        hit = self._spots_cache.get(key)
        if hit and now - hit[0] < 2.0:
            return hit[1]
        got = {"now_ms": int(now * 1000), "stake": stake, "window_min": window_min,
               "started_ms": int(self.started * 1000),
               "rows": spot_rows(self.live, self.terms, stake, window_min, int(now * 1000),
                                 self.past, self.value, self.learned(), self.fade()),
               "terms": self.terms.report(), "learned": self.learned(), "fade": self.fade(),
               "value": self.value_view()}
        if self.mine is not None:           # only a page with a key has it (run): what he owns and has on order there
            got["own_read"] = self.mine.net_at > 0
            got["loose"] = self.mine.loose(now)
            has, inside = self.mine.has(), {}
            if self.value is not None:
                got["bundles"] = self.bundles_view(key[0], [dict(r) for r in got["rows"]], has, now)
                inside = {x["s"]: (x, b["n"]) for b in got["bundles"]["rows"] for x in b["legs"] if not x["his"]}
            for r in got["rows"]:
                x, n = inside.get(r["s"], (None, 0)) if r["side"] == "ask" else (None, 0)
                if x is not None and r.get("risk_day") is not None:     # beside the other asks of its bundle: the cost of the money is shared
                    alone = r["fill_day"] * r["qty"] * (1.0 - r["price"]) * value.COC_DAY * value.TIED_DAYS
                    less = max(alone - x["share"] * r["qty"] * (1.0 - r["price"]) / x["money"], 0.0)
                    r["risk_day"], r["bundle"] = round(max(r["risk_day"] - less, 0.0), 4), n
                neg = negrisk.fill(has, r["s"], r["side"], r["price"], r["qty"])
                r["neg"] = neg if negrisk.matters(neg) else None
                if r["neg"] and r.get("fill_cost") is not None:     # less money tied up by a fill costs less
                    less = min((neg["alone"] - max(neg["take"], 0.0)) * value.COC_DAY * value.TIED_DAYS, r["fill_cost"])
                    r["fill_cost"] = round(r["fill_cost"] - less, 2)
                    r["risk_day"] = round(max(r["risk_day"] - r["fill_day"] * less, 0.0), 4)
                his = [o for o in self.mine.by_market.get(r["s"], ()) if not leaving(o, now)]
                r["own"] = self.mine.net.get(r["s"], 0.0)
                r["my"] = [{k: o[k] for k in ("side", "price", "qty")} for o in his]
                # a new order shares the side with his own there: what that one then earns less
                r["less_day"] = round(sum(o["est_day"] for o in his if o["side"] == r["side"]) * r["share"], 4)
        if len(self._spots_cache) > 50:
            self._spots_cache.clear()
        self._spots_cache[key] = (now, got)
        return got

    def _market_now(self, slug: str, now: float) -> dict:
        """One market as shares.ways_out asks for it: the live book, the
        terms, his orders there, and how often an order there fills."""
        m, term, tick = self.mine, self.terms.by_slug.get(slug), self.live.tick.get(slug, 0.01)
        recent = self.live.hist.events(slug, int(now * 1000))

        def fills_day(side: str, price: float) -> float:
            money = price if side == "bid" else 1.0 - price
            return 0.0 if self.value is None else self.value.fills_day(slug, side, tick, money, *recent)

        def average(side: str, price: float, qty: float) -> float | None:
            # one new reading a minute: the sum over six hours of them is kept that long
            key = (slug, side, price, qty)
            was = self._avg_cache.get(key)
            if was is None or now - was[0] > 60.0:
                got = self.past.order(slug, side, price, qty, tick, term, now, WINDOWS[-1][1])
                if len(self._avg_cache) > 1000:
                    self._avg_cache.clear()
                was = self._avg_cache[key] = (now, got["avg"] if got else None)
            return was[1]

        return {"net": m.net.get(slug, 0.0), "bids": self.live.books.bids[slug],
                "asks": self.live.books.asks.get(slug) or {}, "tick": tick, "term": term,
                "his": [o for o in m.by_market.get(slug, ()) if not leaving(o, now)],
                "fills_day": fills_day, "average": average}

    def _drops_market(self, slug: str, now: float) -> dict:
        """One market as recorder/drops.py asks for it: what a fill costs,
        what an order of his earned while the market paid (in the last
        hour, or in the six hours when it paid too little in that), and
        what the sides held when it did not pay."""
        mk = self._market_now(slug, now)
        term, tick = mk["term"], mk["tick"]

        def while_paid(o: dict) -> float | None:
            for _name, window_s in WINDOWS:
                got = self.past.while_paid(slug, o, tick, term, now, window_s)
                if got is not None:
                    return got
            return None
        return {**mk, "while_paid": while_paid,
                "last_short": lambda: self.past.last_short(slug, term, now, WINDOWS[0][1], mk["his"]),
                "fill_cost": lambda side, price, qty: 0.0 if self.value is None else self.value.fill_cost(side, price, qty, tick)}

    def drops_view(self) -> dict:
        """What /live/drops.json answers, worked out at most once in three
        seconds: what his orders earn less than in the best quarter of an
        hour of the last six hours, and what he can do about it
        (recorder/drops.py). Only a page with a key has it."""
        from .live import label
        now, m = time.time(), self.mine
        if self._drops_cache and now - self._drops_cache[0] < 3.0:
            return self._drops_cache[1]
        resting = [o for o in m.orders.values() if not leaving(o, now)]
        best = m.best_quarter(now)
        ready = bool(m.read_at and self.terms.by_slug)
        out = {"now_ms": int(now * 1000), "read_at_ms": int(m.read_at * 1000), "error": m.error, "ready": ready, "ok": m.ok,
               "orders": len(resting), "earning": sum(1 for o in resting if o["pays"]), "loose": m.loose(now),
               "est_day": sum(o["est_day"] for o in resting), "best_day": best[0] if best else None,
               "best_ms": best[1] * 1000 if best else 0, "rows": [], "old": [], "yours": 0, "yours_day": 0.0, "other_day": 0.0}
        if ready and m.ok:
            start = best[1] if best else int(now)
            was, own = m.earned_at(start) if best else {}, {}
            for key in sorted({*was, *(f"{o['s']}|{o['side']}" for o in resting)}):
                slug, side = key.rsplit("|", 1)
                if slug not in self.live.books.bids:
                    continue
                mk, (rate, pool) = self._drops_market(slug, now), was.get(key, (0.0, None))
                left = None if any(o["side"] == side and not o.get("holds") for o in mk["his"]) else m.left_after(slug, side, start * 1000)
                if left is not None and rate >= drops.MIN_DAY and not own:
                    own = {r["s"]: r for r in self.shares_view()["rows"]} or {"": None}
                r = drops.row(mk, side, rate, now, pool, self.past.then(slug, start + 450.0), left,
                              sum(f[2] for f in m.tape.get(slug, {}).values() if f[1] == side and f[0] >= start * 1000),
                              own.get(slug), m.free_usd,
                              lambda: self.past.paid_part(slug, mk["term"], now, WINDOWS[1][1], mk["his"]) if mk["term"] else None,
                              lambda: self.past.paid_part(slug, mk["term"], now, WINDOWS[0][1], mk["his"]) if mk["term"] else None)
                if r is None:
                    continue
                if r["state"] == "yours":
                    out["yours"] += 1
                    out["yours_day"] += rate
                    continue
                group, name = label(slug)
                out["rows"].append({"s": slug, "group": group, "name": name, **r})
            # a market with something to fix, or that stopped, keeps its shares
            busy = {r["s"] for r in out["rows"] if r["fix"] or r["state"] in ("stopped", "back")}
            for slug in sorted({o["s"] for o in resting if o.get("holds")} - busy):
                if slug not in self.live.books.bids:
                    continue
                mk, (group, name) = self._market_now(slug, now), label(slug)
                for side in ("bid", "ask"):
                    r = drops.not_needed(mk, side, lambda o: self.past.held_for(slug, o, mk["tick"], mk["term"], now, drops.ALONE_S))
                    if r is not None:
                        out["rows"].append({"s": slug, "group": group, "name": name, **r})
            shown = {o["id"] for r in out["rows"] for o in r["orders"]}
            for o in resting:                       # a day or more old, and not worth its fills any more
                if o["id"] in shown or o["s"] not in self.live.books.bids:
                    continue
                r = drops.worn_out(self._drops_market(o["s"], now), o)
                if r is not None:
                    group, name = label(o["s"])
                    out["old"].append({"s": o["s"], "group": group, "name": name, **r})
            out["old"].sort(key=lambda r: r["now"] - r["was"])
            out["rows"] = drops.together(out["rows"])
            if best:                                # what the rows do not show, so that all of it adds up
                out["other_day"] = best[0] - out["est_day"] - out["yours_day"] - sum(r["was"] - r["now"] for r in out["rows"])
        self._drops_cache = (now, out)
        return out

    def shares_view(self) -> dict:
        """What /live/shares.json answers: each market where he has shares,
        with the ways out of them (recorder/shares.py). Only a page with a
        key has it."""
        from .live import label
        now, m = time.time(), self.mine
        held = {s: n for s, n in m.net.items() if abs(n) >= shares.QTY_EPS}

        def worth(slug: str, net: float) -> float:
            """What the shares are worth at the middle of the book, else at what he paid."""
            b = levels_of(self.live.books.bids.get(slug) or {}, True)
            a = levels_of(self.live.books.asks.get(slug) or {}, False)
            at = (b[0][0] + a[0][0]) / 2 if b and a else m.paid_for(slug)
            return abs(net) * (0.0 if at is None else at if net > 0 else 1.0 - at)

        usd = {s: worth(s, n) for s, n in held.items()}
        total = sum(usd.values())
        # the part of his money that is in shares: how much a dollar more of free money would do for him
        used = total / (total + m.free_usd) if m.free_usd is not None and total + m.free_usd > 0 else 0.0
        rows = []
        for slug, net in held.items():
            group, name = label(slug)
            row = {"s": slug, "group": group, "name": name, "qty": round(abs(net), 2), "long": net > 0,
                   "worth": usd[slug], "paid": m.paid_for(slug), "known": slug in self.live.books.bids, "orders": []}
            if row["known"]:
                other, one = pair_of(slug), self._market_now(slug, now)
                pair = self._market_now(other, now) if net < 0 and other in self.live.books.bids else None
                row.update(shares.ways_out(paid=row["paid"], used=used, pair=pair, **one))
                for s, d, side in ((slug, one, row["side"]), (other, pair, "ask")):
                    row["orders"] += [{"s": s, **{k: o[k] for k in ("id", "side", "price", "qty", "est_day", "pays", "why")}}
                                      for o in (d["his"] if d else ()) if o["side"] == side]
                # an order on the side of his shares: a fill makes the holding larger. The Orders page leaves these markets out
                row["adds"] = [{"s": slug, **{k: o[k] for k in ("id", "side", "price", "qty", "est_day", "pays", "why")}}
                               for o in one["his"] if o["side"] != row["side"]]
                if pair:
                    row["other"] = {"s": other, "name": label(other)[1], "ask": min(map(float, pair["asks"]), default=None)}
            rows.append(row)
        rows.sort(key=lambda r: -r["worth"])
        return {"now_ms": int(now * 1000), "read_at_ms": int(m.net_at * 1000), "error": m.error,
                "free_usd": m.free_usd, "in_shares": total, "used": used, "rows": rows,
                "money": negrisk.book(m.has(), [])}

    def _err(self, text: str) -> None:
        self.errors.append(f"{iso(time.time())} {text}"[:240])
        del self.errors[:-50]
        say(text)

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=max(seconds, 0.0))
        except asyncio.TimeoutError:
            pass

    # -- run -----------------------------------------------------------------

    async def run(self) -> None:
        say(f"starting — files to {self.spool.store.note}; "
            f"a file every {self.chunk_s:.0f}s")
        tasks = [asyncio.create_task(self.markets_loop()),
                 asyncio.create_task(self.file_loop()),
                 asyncio.create_task(self.rest_loop()),
                 asyncio.create_task(self.verify_loop())]
        tasks += [asyncio.create_task(self.socket_loop(i)) for i in range(MAX_CONNS)]
        if self.pools_on:
            tasks.append(asyncio.create_task(self.pools_loop()))
        port = port_from(self.env)
        if port:
            try:
                if (self.env.get("DASH_PASSWORD") and self.key_id and self.secret
                        and self.env.get("RECORDER_MINE", "1") != "0"):
                    self.mine = Mine(self.live, self.terms,
                                     os.path.join(self.env.get("RECORDER_STATE_DIR")
                                                  or "/tmp/recorder-state", "mine.json"),
                                     past=self.past)
                    self.live.on_book = self.mine.on_book
                    await self.take_handover()
                self.start_orders()
                self.http = await Server(self.live, self.live_status,
                                         self.env.get("DASH_PASSWORD", ""),
                                         spots=self.spots_view,
                                         mine=(lambda: self.mine.view(time.time()))
                                         if self.mine is not None else None,
                                         shares=self.shares_view if self.mine is not None else None,
                                         drops=self.drops_view if self.mine is not None else None,
                                         widget=self.widget_view
                                         if self.env.get("RECORDER_WIDGET", "1") != "0"
                                         else None,
                                         handover=self.give_handover
                                         if self.mine is not None else None,
                                         orders=self.orders.handle if self.orders is not None else None
                                         ).start(port)
                if self.mine is not None:
                    tasks.append(asyncio.create_task(self.mine_loop()))
                if self.env.get("RECORDER_TERMS", "1") != "0":
                    tasks.append(asyncio.create_task(self.terms_loop()))
                    tasks.append(asyncio.create_task(self.past_loop()))
                    if self.env.get("RECORDER_VALUE", "1") != "0":
                        tasks.append(asyncio.create_task(self.value_loop()))
                    if self.env.get("RECORDER_REFILL", "1") != "0":
                        tasks.append(asyncio.create_task(self.refill_loop()))
                say(f"live page on port {self.http.port}"
                    + ("" if self.env.get("DASH_PASSWORD") else " — no key set, open"))
            except OSError as e:
                self._err(f"live page: {e}")
        await self.stop.wait()
        if self.http is not None:
            await self.http.close()
        await asyncio.wait(tasks, timeout=8)
        for t in tasks:
            t.cancel()
        self.cut(last=True)
        try:
            await asyncio.wait_for(self.upload(), timeout=30)
        except asyncio.TimeoutError:
            say("stop: the last upload did not finish in 30s")
        say("stopped")


class TapSide:
    """The running recorder, as an order tap may ask it (recorder/orders.py).
    A tap waits on the exchange on a thread of its own; the books, the
    readings and the tracker belong to the recorder's loop, so each
    question about them is asked and answered there."""

    def __init__(self, runner: Runner, loop):
        self.r, self.loop = runner, loop

    def _there(self, fn, *args):
        async def call():
            return fn(*args)
        return asyncio.run_coroutine_threadsafe(call(), self.loop).result(timeout=5.0)

    def watched(self) -> set[str]:
        return set(self.r.markets)

    def book(self, slug: str):
        return self._there(self.r.book_now, slug)

    def step(self, slug: str) -> float | None:
        return self.r.live.tick.get(slug)

    def estimate(self, slug: str, side: str, price: float, qty: float, *old) -> dict | None:
        return self._there(self.r.estimate_now, slug, side, price, qty, *old)

    def market_of(self, order_id: str) -> str:
        return self._there(lambda: (self.r.mine.orders.get(order_id) or {}).get("s", ""))

    def changed_ago(self, slug: str) -> float | None:
        return self._there(lambda: self.r.mine.changed_ago(slug, time.time()))

    def cancel_sent(self, order_id: str) -> None:
        self._there(lambda: self.r.mine.cancel_sent(order_id, time.time()))

    def tapped(self, slug: str, side: str, price: float, qty: float, note: str) -> None:
        self._there(lambda: self.r.mine.tapped(slug, side, price, qty, note, time.time()))

    def paid(self, slug: str) -> float | None:
        return self._there(self.r.mine.paid_for, slug)

    def negative(self, slug: str, side: str, price: float, qty: float) -> dict:
        """What a fill takes of his money, with negative risk and without."""
        return self._there(lambda: negrisk.fill(self.r.mine.has(), slug, side, price, qty))

    def changed(self) -> None:
        self._there(lambda: self.r.mine.stir(time.time()))
        self.r._drops_cache = None
        self.r.look_again = True


def main() -> int:
    runner_env = os.environ
    if not (runner_env.get("POLYMARKET_KEY_ID") and runner_env.get("POLYMARKET_SECRET_KEY")):
        say("exchange keys not set — nothing to do")
        if port_from(runner_env):
            # the page still answers (and the platform's health check
            # passes), and says why nothing is recorded
            async def idle() -> None:
                await Server(Live(), password=runner_env.get("DASH_PASSWORD", ""),
                             note="The exchange keys are not set. Nothing is recorded."
                             ).start(port_from(runner_env))
                await asyncio.Event().wait()
            asyncio.run(idle())
        # stay up quietly: an exit would have the launcher restart this forever
        while True:
            time.sleep(3600)

    async def go() -> None:
        runner = Runner()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, runner.stop.set)
        await runner.run()

    asyncio.run(go())
    return 0


if __name__ == "__main__":
    sys.exit(main())
