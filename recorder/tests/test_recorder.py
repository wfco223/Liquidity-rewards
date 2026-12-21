"""The recorder (owner, 2026-12-20): what it writes can be replayed into
exactly the books the exchange sent; a hole in the connection is marked,
never papered over; a file that cannot be uploaded waits; and nothing in
the package can reach an order."""

import asyncio
import base64
import gzip
import json
import os
import random
import tempfile
import unittest
from unittest import mock

from recorder import core, main, replay, sink

A = "ewc-usp-2028-11-07-jdvan"
B = "ewc-usp-2028-11-07-gavnew"


def px(v):
    return {"value": v, "currency": "USD"}


def book_frame(slug, bids, asks, shares="0", t="2026-12-20T10:00:00.000000001Z",
               last="0.09", state="MARKET_STATE_OPEN"):
    return json.dumps({"requestId": "b0-0", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
                       "marketData": {
                           "marketSlug": slug,
                           "bids": [{"px": px(p), "qty": q} for p, q in bids],
                           "offers": [{"px": px(p), "qty": q} for p, q in asks],
                           "state": state,
                           "stats": {"lastTradePx": px(last), "sharesTraded": shares,
                                     "openInterest": "100.0000"},
                           "transactTime": t}})


def trade_frame(slug, price, qty, t="2026-12-20T10:00:01Z"):
    return json.dumps({"requestId": "t0-0", "subscriptionType": "SUBSCRIPTION_TYPE_TRADE",
                       "trade": {"marketSlug": slug, "price": px(price),
                                 "quantity": px(qty), "tradeTime": t,
                                 "maker": {"side": "ORDER_SIDE_SELL",
                                           "intent": "ORDER_INTENT_SELL_SHORT"},
                                 "taker": {"side": "ORDER_SIDE_BUY",
                                           "intent": "ORDER_INTENT_BUY_LONG"}}})


class Numbers(unittest.TestCase):
    def test_the_exchanges_decimals_are_kept_as_text(self):
        self.assertEqual(core.canon("0.0900"), "0.09")
        self.assertEqual(core.canon({"value": "138858.5200", "currency": "USD"}), "138858.52")
        self.assertEqual(core.canon("0.0000"), "0")
        self.assertEqual(core.canon("1E+3"), "1000")
        self.assertEqual(core.canon("0.001"), "0.001")
        for bad in (None, "", "abc", True, "NaN"):
            self.assertIsNone(core.canon(bad))

    def test_exchange_time_to_nanoseconds(self):
        self.assertEqual(main.x_ns("1970-01-01T00:00:01.000000005Z"), 1_000_000_005)
        self.assertEqual(main.x_ns("1970-01-01T00:00:02Z"), 2_000_000_000)
        self.assertIsNone(main.x_ns(""))
        self.assertIsNone(main.x_ns("yesterday"))


class BookLines(unittest.TestCase):
    def setUp(self):
        self.rec = core.Recorder()

    def test_first_frame_is_whole_then_only_what_changed(self):
        first = self.rec.frame(book_frame(A, [("0.0800", "66257.1600"), ("0.0700", "1.0000")],
                                          [("0.0900", "138858.5200")]), 1)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["t"], "f")
        self.assertEqual(first[0]["b"], [["0.08", "66257.16"], ["0.07", "1"]])
        self.assertEqual(first[0]["a"], [["0.09", "138858.52"]])
        self.assertEqual(first[0]["ms"], "OPEN")
        # the same book again: nothing to write
        again = self.rec.frame(book_frame(A, [("0.0800", "66257.1600"), ("0.0700", "1.0000")],
                                          [("0.0900", "138858.5200")]), 2)
        self.assertEqual(again, [])
        self.assertEqual(self.rec.counts["books_same"], 1)
        # one level grows, one leaves, one arrives
        change = self.rec.frame(book_frame(A, [("0.0800", "70000.0000")],
                                           [("0.0900", "138858.5200"), ("0.1000", "5")]), 3)
        self.assertEqual(change[0]["t"], "d")
        self.assertEqual(change[0]["b"], [["0.08", "70000"], ["0.07", "0"]])
        self.assertEqual(change[0]["a"], [["0.1", "5"]])
        self.assertNotIn("st", change[0])

    def test_a_trade_count_alone_is_a_line(self):
        self.rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")], shares="10"), 1)
        out = self.rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")], shares="12.5"), 2)
        self.assertEqual(out[0]["t"], "d")
        self.assertEqual(out[0]["st"], {"v": "12.5"})
        self.assertNotIn("b", out[0])

    def test_market_state_change_is_a_line(self):
        self.rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")]), 1)
        out = self.rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")],
                                        state="MARKET_STATE_HALTED"), 2)
        self.assertEqual(out[0]["ms"], "HALTED")

    def test_line_numbers_never_repeat(self):
        lines = []
        for i in range(5):
            lines += self.rec.frame(book_frame(A, [("0.08", str(i + 1))], []), i)
        self.assertEqual([ln["n"] for ln in lines], list(range(1, 6)))

    def test_a_trade_is_written_as_sent(self):
        out = self.rec.frame(trade_frame(A, "0.0900", "50.5500"), 7)
        self.assertEqual(out[0]["t"], "tr")
        self.assertEqual((out[0]["p"], out[0]["q"]), ("0.09", "50.55"))
        self.assertEqual(out[0]["mk"], ["SELL", "SELL_SHORT"])
        self.assertEqual(out[0]["tk"], ["BUY", "BUY_LONG"])
        self.assertEqual(out[0]["x"], "2026-12-20T10:00:01Z")

    def test_an_unrecognised_frame_is_kept_raw_then_counted(self):
        kept = sum(len(self.rec.frame('{"hello": "there"}', i)) for i in range(core.UNKNOWN_KEEP + 5))
        self.assertEqual(kept, core.UNKNOWN_KEEP)
        self.assertEqual(self.rec.counts["unknown"], core.UNKNOWN_KEEP + 5)
        self.rec.new_file()
        self.assertEqual(len(self.rec.frame("not json", 99)), 1)

    def test_a_refused_subscription_is_a_line(self):
        out = self.rec.frame('{"requestId": "b0-1", "error": "unknown market"}', 1)
        self.assertEqual(out[0]["t"], "e")
        self.assertEqual(out[0]["id"], "b0-1")


class Gaps(unittest.TestCase):
    def test_after_a_reconnect_the_next_book_is_whole_and_marked(self):
        rec = core.Recorder()
        rec.connection_opened(1, 0, [A, B])
        rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")]), 2)
        rec.frame(book_frame(B, [("0.08", "7")], [("0.09", "7")]), 3)
        closed = rec.connection_closed(4, 0, "ConnectionClosedError: gone")
        self.assertEqual(closed[0]["ev"], "close")
        rec.connection_opened(5, 0, [A, B])
        # the book did not change while we were away — it is still written
        out = rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")]), 6)
        self.assertEqual((out[0]["t"], out[0].get("g")), ("f", 1))
        # and only once
        self.assertEqual(rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")]), 7), [])
        # B has not been heard since: its checkpoint says so
        marks = {ln["s"]: ln.get("stale") for ln in rec.checkpoint(8)}
        self.assertEqual(marks, {A: None, B: 1})

    def test_one_connections_gap_does_not_mark_the_others_markets(self):
        rec = core.Recorder()
        rec.frame(book_frame(A, [("0.08", "5")], []), 1)
        rec.frame(book_frame(B, [("0.08", "7")], []), 2)
        rec.connection_opened(3, 1, [B])
        self.assertEqual(rec.frame(book_frame(A, [("0.08", "5")], []), 4), [])
        self.assertEqual(rec.frame(book_frame(B, [("0.08", "7")], []), 5)[0].get("g"), 1)

    def test_forgetting_a_market_drops_its_book(self):
        rec = core.Recorder()
        rec.frame(book_frame(A, [("0.08", "5")], []), 1)
        rec.frame(book_frame(B, [("0.08", "7")], []), 2)
        rec.forget({A})
        self.assertEqual([ln["s"] for ln in rec.checkpoint(3)], [A])


class Replay(unittest.TestCase):
    def test_replaying_the_lines_rebuilds_every_book_the_exchange_sent(self):
        rng = random.Random(20261220)
        slugs = [f"m-{i}" for i in range(6)]
        truth = {s: ({}, {}) for s in slugs}
        rec, books = core.Recorder(), replay.Books()
        for step in range(3000):
            slug = rng.choice(slugs)
            bids, asks = truth[slug]
            for side, lo in ((bids, 1), (asks, 50)):
                for _ in range(rng.randint(0, 2)):
                    price = f"0.{rng.randint(lo, lo + 40):03d}"
                    if rng.random() < 0.3:
                        side.pop(price, None)
                    else:
                        side[price] = f"{rng.randint(1, 99999)}.{rng.randint(0, 9999):04d}"
            if step == 1500:
                for line in rec.connection_closed(step, 0, "test") + rec.connection_opened(step, 0, slugs):
                    books.apply(line)
            for line in rec.frame(book_frame(slug, list(bids.items()), list(asks.items()),
                                             shares=str(step)), step):
                books.apply(line)
            want_b = {core.canon(p): core.canon(q) for p, q in bids.items()}
            want_a = {core.canon(p): core.canon(q) for p, q in asks.items()}
            self.assertEqual(books.bids[slug], want_b, f"bids differ at step {step}")
            self.assertEqual(books.asks[slug], want_a, f"asks differ at step {step}")
        self.assertGreater(rec.counts["books_changed"], 1000)

    def test_a_file_replays_alone_from_its_checkpoint(self):
        rec = core.Recorder()
        rec.frame(book_frame(A, [("0.08", "5"), ("0.07", "9")], [("0.09", "5")]), 1)
        rec.frame(book_frame(B, [("0.03", "1")], [("0.04", "2")]), 2)
        # the second file: checkpoint, then a change
        lines = rec.checkpoint(3) + rec.frame(book_frame(A, [("0.08", "6")], [("0.09", "5")]), 4)
        books = replay.Books()
        for line in lines:
            books.apply(line)
        self.assertEqual(books.bids[A], {"0.08": "6"})
        self.assertEqual(books.asks[B], {"0.04": "2"})
        self.assertEqual(books.best(A), (("0.08", "6"), ("0.09", "5")))


class TradeCheck(unittest.TestCase):
    def test_trades_on_the_feed_match_the_books_own_count(self):
        rec = core.Recorder()
        rec.connection_opened(0, 0, [A, B])
        rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "5")], shares="1000"), 1)
        rec.frame(trade_frame(A, "0.09", "2.5"), 2)
        rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "2.5")], shares="1002.5"), 3)
        self.assertEqual(rec.tally.report()["differ"], 0)
        self.assertEqual(rec.tally.report()["agree"], 1)
        # a trade the feed never sent shows up as a difference
        rec.frame(book_frame(A, [("0.08", "5")], [("0.09", "1")], shares="1004"), 4)
        report = rec.tally.report()
        self.assertEqual(report["differ"], 1)
        self.assertEqual(report["differ_sample"][A], ["2.5", "4"])


class Files(unittest.TestCase):
    def test_a_file_has_a_header_the_lines_and_a_trailer(self):
        chunk = sink.Chunk("abc", 3, 1797782400.0, 2)       # 2026-12-20T16:00:00Z
        chunk.add([{"t": "d", "n": 1}, {"t": "tr", "n": 2}])
        path, data = chunk.cut(1797783300.0, {"frames": 2})
        self.assertEqual(path, "rec/2026-12-20/20261220T160000Z-abc-00003.jsonl.gz")
        lines = [json.loads(x) for x in gzip.decompress(data).decode().splitlines()]
        self.assertEqual([ln["t"] for ln in lines], ["h", "d", "tr", "z"])
        self.assertEqual(lines[0]["v"], core.FORMAT_VERSION)
        self.assertEqual(lines[-1]["lines"], 2)

    def test_a_failed_upload_waits_and_goes_in_order(self):
        class Flaky:
            note = "flaky"

            def __init__(self):
                self.up, self.got = False, []

            def put(self, path, data):
                if not self.up:
                    raise RuntimeError("HTTP 502")
                self.got.append(path)

        store = Flaky()
        spool = sink.Spool(store)
        spool.add("rec/a", b"1")
        spool.add("rec/b", b"2")
        self.assertEqual(spool.drain(), 0)
        self.assertEqual(spool.report()["files_waiting"], 2)
        self.assertIn("502", spool.report()["last_error"])
        store.up = True
        spool.add("rec/c", b"3")
        self.assertEqual(spool.drain(), 3)
        self.assertEqual(store.got, ["rec/a", "rec/b", "rec/c"])
        self.assertEqual(spool.report()["files_waiting"], 0)

    def test_past_the_cap_the_oldest_is_dropped_and_named(self):
        class Down:
            def put(self, path, data):
                raise RuntimeError("down")

        spool = sink.Spool(Down(), max_bytes=10)
        for name in "abc":
            spool.add(name, b"123456")
            spool.drain()
        self.assertEqual([p for p, _d in spool.waiting], ["c"])
        self.assertEqual(spool.report()["files_lost"], 2)
        self.assertEqual(spool.report()["lost_sample"], ["a", "b"])


class FakeResp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeGitHub:
    """The few GitHub calls the store makes."""

    def __init__(self, branch_exists=False, orphan_ok=True):
        self.branch_exists, self.orphan_ok = branch_exists, orphan_ok
        self.calls, self.files = [], {}

    def request(self, method, url, headers=None, json=None, timeout=None):
        tail = url.split("/repos/o/r/", 1)[1]
        self.calls.append((method, tail))
        assert headers["Authorization"] == "Bearer tok"
        if tail == "git/ref/heads/recorder-data":
            return FakeResp(200 if self.branch_exists else 404)
        if tail in ("git/blobs", "git/trees", "git/commits"):
            return FakeResp(201, {"sha": tail[-5:] + "-sha"}) if self.orphan_ok else FakeResp(403)
        if tail == "git/ref/heads/main":
            return FakeResp(200, {"object": {"sha": "main-sha"}})
        if tail == "git/refs":
            self.branch_exists = True
            self.made_from = json["sha"]
            return FakeResp(201)
        if tail.startswith("contents/"):
            path = tail[len("contents/"):].split("?")[0]
            if method == "GET":
                return (FakeResp(200, {"sha": self.files[path]["sha"]})
                        if path in self.files else FakeResp(404))
            if path in self.files and json.get("sha") != self.files[path]["sha"]:
                return FakeResp(409)
            assert json["branch"] == "recorder-data"
            sha = f"sha{len(self.calls)}"
            self.files[path] = {"sha": sha, "data": base64.b64decode(json["content"]),
                                "message": json["message"]}
            return FakeResp(201, {"content": {"sha": sha}})
        raise AssertionError(tail)


class GitHubStore(unittest.TestCase):
    def test_the_data_branch_is_made_once_with_its_own_history(self):
        gh = FakeGitHub()
        store = sink.GitHubStore("o/r", "tok", "recorder-data", session=gh)
        store.put("rec/2026-12-20/x.jsonl.gz", b"\x1f\x8bdata")
        store.put("rec/2026-12-20/y.jsonl.gz", b"more")
        self.assertEqual(gh.made_from, "mmits-sha")          # the parentless commit
        self.assertEqual([c for c in gh.calls if c[1] == "git/refs"], [("POST", "git/refs")])
        self.assertEqual(gh.files["rec/2026-12-20/x.jsonl.gz"]["data"], b"\x1f\x8bdata")
        self.assertIn("[skip ci]", gh.files["rec/2026-12-20/x.jsonl.gz"]["message"])

    def test_a_token_that_cannot_build_a_branch_takes_mains_head(self):
        gh = FakeGitHub(orphan_ok=False)
        sink.GitHubStore("o/r", "tok", "recorder-data", session=gh).put("rec/a", b"1")
        self.assertEqual(gh.made_from, "main-sha")

    def test_an_existing_branch_is_left_alone(self):
        gh = FakeGitHub(branch_exists=True)
        sink.GitHubStore("o/r", "tok", "recorder-data", session=gh).put("rec/a", b"1")
        self.assertNotIn(("POST", "git/refs"), gh.calls)

    def test_status_is_rewritten_in_place(self):
        gh = FakeGitHub(branch_exists=True)
        store = sink.GitHubStore("o/r", "tok", "recorder-data", session=gh)
        store.put_status({"n": 1})
        store.put_status({"n": 2})
        self.assertEqual(json.loads(gh.files["status.json"]["data"]), {"n": 2})
        # someone else rewrote it: the stale sha is read again, once
        gh.files["status.json"]["sha"] = "changed-elsewhere"
        store.put_status({"n": 3})
        self.assertEqual(json.loads(gh.files["status.json"]["data"]), {"n": 3})


class MarketList(unittest.TestCase):
    def test_one_name_a_line_comments_and_junk_dropped(self):
        text = "# header\n\nabc-def-2028\nABC-DEF-2028  # same again\n bad name \nx\nghi-jkl # note\n"
        self.assertEqual(main.parse_markets(text), ["abc-def-2028", "ghi-jkl"])

    def test_the_shipped_list_is_clean(self):
        with open(os.path.join(main.HERE, "markets.txt"), encoding="utf-8") as f:
            text = f.read()
        got = main.parse_markets(text)
        named = [ln.split("#")[0].strip() for ln in text.splitlines() if ln.split("#")[0].strip()]
        self.assertEqual(got, named)                         # nothing dropped, no repeats
        self.assertEqual(len(got), 162)
        conns, over = main.plan(got)
        self.assertEqual((len(conns), over), (1, []))

    def test_the_exchanges_limits_are_kept(self):
        slugs = [f"m-{i:04d}" for i in range(1234)]
        conns, over = main.plan(slugs)
        self.assertEqual([len(c) for c in conns], [500, 500])
        self.assertEqual(len(over), 234)
        msgs = main.subscribe_messages(conns[0], 0)
        self.assertEqual(len(msgs), main.SUBS_PER_CONN)
        self.assertTrue(all(len(m["subscribe"]["marketSlugs"]) <= main.PER_SUB for m in msgs))
        kinds = [m["subscribe"]["subscriptionType"] for m in msgs]
        self.assertEqual(kinds.count("SUBSCRIPTION_TYPE_MARKET_DATA"), 5)
        self.assertEqual(kinds.count("SUBSCRIPTION_TYPE_TRADE"), 5)
        self.assertEqual(len({m["subscribe"]["requestId"] for m in msgs}), 10)


class ReadOnly(unittest.TestCase):
    def test_no_code_path_to_an_order(self):
        """The package never imports the order code and never names an
        order endpoint or a write to the exchange."""
        here = main.HERE
        for name in ("core.py", "sink.py", "main.py", "replay.py"):
            with open(os.path.join(here, name), encoding="utf-8") as f:
                text = f.read()
            for word in ("/v1/order", "v3.orders", "OrderDesk", "from v3", "import v3",
                         "from lite", "/v1/account", "/v1/portfolio", "requests.post",
                         "requests.delete", "requests.put"):
                self.assertNotIn(word, text, f"{name} mentions {word}")

    def test_the_launcher_starts_it_only_with_keys_and_the_marker(self):
        import launcher
        keys = {"POLYMARKET_KEY_ID": "k", "POLYMARKET_SECRET_KEY": "s"}
        with mock.patch.dict(os.environ, keys, clear=True):
            self.assertTrue(launcher.recorder_wanted())      # recorder/ACTIVE ships
            self.assertEqual(launcher.children()["recorder"][-2:], ["-m", "recorder.main"])
        with mock.patch.dict(os.environ, {**keys, "RECORDER": "0"}, clear=True):
            self.assertFalse(launcher.recorder_wanted())
            self.assertNotIn("recorder", launcher.children())
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(launcher.recorder_wanted())


# -- end to end against a stand-in exchange ---------------------------------

def test_keys():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    key = Ed25519PrivateKey.generate()
    seed = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())
    return base64.b64encode(seed).decode(), key.public_key()


class StandIn:
    """A websocket server that behaves like the exchange's markets feed:
    checks the signature, answers a book subscription with every book,
    then plays a script of book changes and trades."""

    def __init__(self, public_key, refuse_if=None, drop_after=None):
        self.public_key = public_key
        self.refuse_if = refuse_if
        self.drop_after = drop_after
        self.truth: dict[str, tuple[dict, dict]] = {}
        self.shares: dict[str, float] = {}
        self.trades_sent = 0
        self.connections = 0
        self.signed_ok = []
        self.requests = []
        self.rng = random.Random(7)

    def frame(self, slug):
        bids, asks = self.truth[slug]
        return book_frame(slug, list(bids.items()), list(asks.items()),
                          shares=f"{self.shares[slug]:.4f}",
                          t=f"2026-12-20T10:00:00.{self.rng.randint(0, 999999999):09d}Z")

    async def handler(self, ws):
        self.connections += 1
        mine = self.connections
        h = ws.request.headers
        try:
            self.public_key.verify(base64.b64decode(h["X-PM-Signature"]),
                                   f"{h['X-PM-Timestamp']}GET/v1/ws/markets".encode())
            self.signed_ok.append(h["X-PM-Access-Key"] == "key-1")
        except Exception:  # noqa: BLE001
            self.signed_ok.append(False)
        book_slugs, trade_slugs = [], set()
        try:
            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.2)
                except asyncio.TimeoutError:
                    break
                sub = json.loads(raw)["subscribe"]
                self.requests.append(sub)
                if self.refuse_if and any(self.refuse_if(s) for s in sub["marketSlugs"]):
                    await ws.send(json.dumps({"requestId": sub["requestId"],
                                              "error": "unknown market"}))
                    continue
                if sub["subscriptionType"].endswith("MARKET_DATA"):
                    book_slugs += sub["marketSlugs"]
                else:
                    trade_slugs |= set(sub["marketSlugs"])
            for slug in book_slugs:
                self.truth.setdefault(slug, ({"0.080": "100.0000"}, {"0.090": "100.0000"}))
                self.shares.setdefault(slug, 1000.0)
                await ws.send(self.frame(slug))
            for step in range(120):
                if not book_slugs:
                    await asyncio.sleep(0.01)
                    continue
                if self.drop_after and mine == 1 and step == self.drop_after:
                    await ws.close(code=1011)
                    return
                slug = self.rng.choice(book_slugs)
                bids, asks = self.truth[slug]
                side, lo = (bids, 40) if self.rng.random() < 0.5 else (asks, 90)
                price = f"0.{self.rng.randint(lo, lo + 30):03d}"
                if self.rng.random() < 0.25:
                    side.pop(price, None)
                else:
                    side[price] = f"{self.rng.randint(1, 5000)}.{self.rng.randint(0, 99):02d}00"
                if self.rng.random() < 0.3 and slug in trade_slugs:
                    qty = self.rng.randint(1, 50)
                    self.shares[slug] += qty
                    self.trades_sent += 1
                    await ws.send(trade_frame(slug, "0.0900", f"{qty}.0000"))
                await ws.send(self.frame(slug))
                await asyncio.sleep(0.01)
            await ws.wait_closed()
        except Exception:  # noqa: BLE001 — the client went away
            return


class EndToEnd(unittest.IsolatedAsyncioTestCase):
    async def run_recorder(self, markets, standin_kw=None, seconds=4.0, patch_exists=None):
        import websockets
        secret, public = test_keys()
        standin = StandIn(public, **(standin_kw or {}))
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "markets.txt"), "w") as f:
            f.write("\n".join(markets) + "\n")
        async with websockets.serve(standin.handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            env = {"POLYMARKET_KEY_ID": "key-1", "POLYMARKET_SECRET_KEY": secret,
                   "RECORDER_DIR": os.path.join(tmp, "out"), "RECORDER_CHUNK_S": "1",
                   "RECORDER_REST_S": "0", "RECORDER_WS_URL": f"ws://127.0.0.1:{port}",
                   "RECORDER_MARKETS_FILE": os.path.join(tmp, "markets.txt")}
            with mock.patch.object(main, "RECONNECT_MIN_S", 0.2), \
                    mock.patch.object(main, "FIRST_STATUS_S", 0.5), \
                    mock.patch.object(main, "say", lambda text: None):
                runner = main.Runner(env=env)
                if patch_exists is not None:
                    runner._market_exists = patch_exists
                task = asyncio.create_task(runner.run())
                await asyncio.sleep(seconds)
                runner.stop.set()
                await asyncio.wait_for(task, timeout=20)
        out = os.path.join(tmp, "out")
        files = sorted(os.path.join(root, name) for root, _d, names in os.walk(out)
                       for name in names if name.endswith(".jsonl.gz"))
        with open(os.path.join(out, "status.json")) as f:
            status = json.load(f)
        return standin, runner, files, status

    async def test_the_record_replays_into_the_exchanges_books(self):
        markets = [f"m-{i}" for i in range(8)]
        standin, runner, files, status = await self.run_recorder(markets)
        self.assertEqual(standin.signed_ok, [True])
        kinds = sorted(r["subscriptionType"] for r in standin.requests)
        self.assertEqual(kinds, ["SUBSCRIPTION_TYPE_MARKET_DATA", "SUBSCRIPTION_TYPE_TRADE"])
        self.assertGreaterEqual(len(files), 3)
        s = replay.summary(files)
        for slug in markets:
            bids, asks = standin.truth[slug]
            self.assertEqual(s["books"].bids[slug], {core.canon(p): core.canon(q) for p, q in bids.items()})
            self.assertEqual(s["books"].asks[slug], {core.canon(p): core.canon(q) for p, q in asks.items()})
        self.assertEqual(sum(r["trades"] for r in s["per"].values()), standin.trades_sent)
        self.assertGreater(standin.trades_sent, 10)
        # every file but the first opens with a checkpoint and replays alone
        last = replay.summary(files[-1:])
        self.assertEqual(last["books"].bids["m-0"], s["books"].bids["m-0"])
        # line numbers across all files: no repeats, no holes
        ns = [ln["n"] for ln in replay.read_lines(files) if "n" in ln]
        self.assertEqual(ns, list(range(1, len(ns) + 1)))
        self.assertEqual(status["read_only"], True)
        self.assertEqual(status["markets"]["heard"], 8)
        self.assertEqual(status["trade_check"]["differ"], 0)
        self.assertEqual(status["files"]["files_waiting"], 0)
        self.assertEqual(status["files"]["files_lost"], 0)
        self.assertEqual(status["connections"]["0"]["connects"], 1)

    async def test_a_dropped_connection_is_marked_and_the_record_stays_right(self):
        markets = [f"m-{i}" for i in range(4)]
        standin, runner, files, status = await self.run_recorder(
            markets, standin_kw={"drop_after": 40}, seconds=5.0)
        self.assertEqual(standin.connections, 2)
        lines = list(replay.read_lines(files))
        events = [(ln["ev"]) for ln in lines if ln["t"] == "c"]
        self.assertEqual(events[:3], ["open", "close", "open"])
        self.assertTrue(any(ln.get("g") == 1 for ln in lines if ln["t"] == "f"))
        s = replay.summary(files)
        self.assertEqual(s["holes"] >= 1, True)
        for slug in markets:
            bids, asks = standin.truth[slug]
            self.assertEqual(s["books"].bids[slug], {core.canon(p): core.canon(q) for p, q in bids.items()})
            self.assertEqual(s["books"].asks[slug], {core.canon(p): core.canon(q) for p, q in asks.items()})
        self.assertEqual(status["connections"]["0"]["connects"], 2)

    async def test_a_market_the_exchange_does_not_know_is_dropped_not_fatal(self):
        markets = ["m-0", "m-1", "nope-1", "m-2"]
        standin, runner, files, status = await self.run_recorder(
            markets, standin_kw={"refuse_if": lambda s: s.startswith("nope")},
            seconds=14.0, patch_exists=lambda slug: not slug.startswith("nope"))
        self.assertEqual(status["markets"]["unknown_to_exchange"], ["nope-1"])
        self.assertEqual(status["markets"]["listed"], 3)
        self.assertEqual(status["markets"]["heard"], 3)
        s = replay.summary(files)
        for slug in ("m-0", "m-1", "m-2"):
            bids, _asks = standin.truth[slug]
            self.assertEqual(s["books"].bids[slug], {core.canon(p): core.canon(q) for p, q in bids.items()})
        self.assertTrue(any(ln["t"] == "e" for ln in replay.read_lines(files)))


if __name__ == "__main__":
    unittest.main()
