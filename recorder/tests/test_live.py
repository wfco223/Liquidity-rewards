"""The live page: its view of the books, its answers over HTTP, and the
whole path from a stand-in exchange to what a phone would be sent."""

import asyncio
import gzip
import json
import os
import tempfile
import unittest
from unittest import mock

from recorder import core, live, main
from recorder.tests.test_recorder import StandIn, book_frame, test_keys, trade_frame


def lines_for(frames, start_ns=1_797_782_400_000_000_000):
    rec = core.Recorder()
    out = []
    for i, f in enumerate(frames):
        out += rec.frame(f, start_ns + i * 1_000_000)
    return out


async def get(port, path, headers=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
    writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n{extra}\r\n".encode())
    await writer.drain()
    raw = await asyncio.wait_for(reader.read(), timeout=5)
    writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    code = int(head.split(b" ")[1])
    if b"content-encoding: gzip" in head.lower():
        body = gzip.decompress(body)
    return code, head.decode("latin-1"), body


class View(unittest.TestCase):
    def setUp(self):
        self.lv = live.Live("boot-1")
        self.lv.apply(lines_for([
            book_frame("ewc-usp-2028-11-07-jdvan", [("0.20", "100"), ("0.19", "50")], [("0.21", "70")]),
            book_frame("pvwc-usp-in-2028-11-07-dem", [("0.30", "10")], [("0.40", "20")]),
        ]))

    def test_the_first_answer_is_everything_with_names(self):
        d = self.lv.data(None, None)
        self.assertTrue(d["full"])
        self.assertEqual(d["markets"]["ewc-usp-2028-11-07-jdvan"][:4], ["0.2", "100", "0.21", "70"])
        self.assertEqual(d["labels"]["ewc-usp-2028-11-07-jdvan"], ["Winner", "JD Vance"])
        self.assertEqual(d["labels"]["pvwc-usp-in-2028-11-07-dem"], ["States", "Indiana, Democrat"])
        self.assertEqual(d["boot"], "boot-1")

    def test_the_next_answer_is_only_what_changed(self):
        v = self.lv.data(None, None)["v"]
        self.assertEqual(self.lv.data(v, "boot-1")["markets"], {})
        rec = core.Recorder()
        first = rec.frame(book_frame("ewc-usp-2028-11-07-jdvan",
                                     [("0.20", "100"), ("0.19", "50")], [("0.21", "70")]), 1)
        self.assertEqual(first[0]["t"], "f")
        change = rec.frame(book_frame("ewc-usp-2028-11-07-jdvan",
                                      [("0.19", "50")], [("0.21", "70")],
                                      t="2026-12-20T10:00:02Z"), 2_000_000_000)
        self.assertEqual(change[0]["t"], "d")
        self.lv.apply(change)
        d = self.lv.data(v, "boot-1")
        self.assertFalse(d["full"])
        self.assertEqual(list(d["markets"]), ["ewc-usp-2028-11-07-jdvan"])
        row = d["markets"]["ewc-usp-2028-11-07-jdvan"]
        self.assertEqual(row[:4], ["0.19", "50", "0.21", "70"])
        self.assertEqual((row[4], row[5]), (1, 1))            # one change, and it moved the best bid
        self.assertNotIn("labels", d)
        self.assertEqual(d["totals"]["changes"], 1)

    def test_a_trade_is_listed_once_and_counted_on_its_market(self):
        v = self.lv.data(None, None)["v"]
        self.lv.apply(lines_for([trade_frame("ewc-usp-2028-11-07-jdvan", "0.21", "5")]))
        d = self.lv.data(v, "boot-1")
        self.assertEqual(len(d["trades"]), 1)
        self.assertEqual((d["trades"][0]["p"], d["trades"][0]["q"]), ("0.21", "5"))
        self.assertEqual(d["markets"]["ewc-usp-2028-11-07-jdvan"][6], 1)
        self.assertEqual(self.lv.data(d["v"], "boot-1")["trades"], [])

    def test_another_boots_version_gets_everything(self):
        v = self.lv.data(None, None)["v"]
        self.assertTrue(self.lv.data(v, "an-older-boot")["full"])
        self.assertTrue(self.lv.data(v + 1000, "boot-1")["full"])

    def test_a_market_taken_off_the_list_leaves_the_page(self):
        self.lv.forget({"ewc-usp-2028-11-07-jdvan"})
        self.assertEqual(list(self.lv.data(None, None)["markets"]), ["ewc-usp-2028-11-07-jdvan"])
        self.assertIsNone(self.lv.book("pvwc-usp-in-2028-11-07-dem"))

    def test_one_book_best_levels_first(self):
        b = self.lv.book("ewc-usp-2028-11-07-jdvan")
        self.assertEqual(b["bids"], [["0.2", "100"], ["0.19", "50"]])
        self.assertEqual(b["asks"], [["0.21", "70"]])
        self.assertEqual(b["name"], "JD Vance")
        self.assertIsNone(self.lv.book("no-such-market"))

    def test_an_unknown_name_is_shown_as_it_is(self):
        self.assertEqual(live.label("something-new-2030"), ("Other", "something-new-2030"))
        self.assertEqual(live.label("ewc-usp-2028-11-07-newperson"), ("Winner", "newperson"))


class Http(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lv = live.Live("b")
        self.lv.apply(lines_for([book_frame("m-1", [("0.20", "100")], [("0.21", "70")])]))

    async def test_the_page_health_and_data(self):
        srv = await live.Server(self.lv, lambda: {"markets": {"listed": 1, "heard": 1}}).start(0, "127.0.0.1")
        try:
            code, head, body = await get(srv.port, "/")
            self.assertEqual(code, 200)
            self.assertIn("text/html", head)
            self.assertIn(b"/live/data.json", body)
            self.assertEqual((await get(srv.port, "/health"))[0::2], (200, b"ok"))
            code, _h, body = await get(srv.port, "/live/data.json", {"Accept-Encoding": "gzip"})
            d = json.loads(body)
            self.assertEqual(code, 200)
            self.assertEqual(d["markets"]["m-1"][:4], ["0.2", "100", "0.21", "70"])
            self.assertEqual(d["status"]["markets"]["heard"], 1)
            self.assertTrue(d["open"])
            code, _h, body = await get(srv.port, f"/live/data.json?since={d['v']}&boot=b")
            self.assertEqual(json.loads(body)["markets"], {})
            code, _h, body = await get(srv.port, "/live/book.json?s=m-1")
            self.assertEqual(json.loads(body)["bids"], [["0.2", "100"]])
            self.assertEqual((await get(srv.port, "/live/book.json?s=../../etc/passwd"))[0], 404)
            self.assertEqual((await get(srv.port, "/v1/orders"))[0], 404)
        finally:
            await srv.close()

    async def test_with_a_password_the_data_needs_the_key(self):
        srv = await live.Server(self.lv, password="s3cret").start(0, "127.0.0.1")
        try:
            self.assertEqual((await get(srv.port, "/live/data.json"))[0], 401)
            self.assertEqual((await get(srv.port, "/live/book.json?s=m-1"))[0], 401)
            self.assertEqual((await get(srv.port, "/live/data.json?key=wrong"))[0], 401)
            self.assertEqual((await get(srv.port, "/live/data.json", {"X-Dash-Key": "s3cret"}))[0], 200)
            code, _h, body = await get(srv.port, "/live/data.json?key=s3cret")
            self.assertEqual(code, 200)
            self.assertFalse(json.loads(body)["open"])
            self.assertNotIn(b"s3cret", (await get(srv.port, "/"))[2])      # the page itself is no secret
            self.assertEqual((await get(srv.port, "/health"))[0], 200)
        finally:
            await srv.close()

    async def test_anything_but_a_read_is_refused(self):
        srv = await live.Server(self.lv).start(0, "127.0.0.1")
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
            writer.write(b"POST /live/data.json HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
            raw = await asyncio.wait_for(reader.read(), timeout=5)
            writer.close()
            self.assertTrue(raw.startswith(b"HTTP/1.1 405"))
            reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
            writer.write(b"GET /" + b"a" * 20000 + b" HTTP/1.1\r\n\r\n")       # too long: dropped, no crash
            await asyncio.wait_for(reader.read(), timeout=5)
            writer.close()
            self.assertEqual((await get(srv.port, "/health"))[0], 200)
        finally:
            await srv.close()

    async def test_a_status_that_fails_does_not_stop_the_books(self):
        def boom():
            raise RuntimeError("no status")
        srv = await live.Server(self.lv, boom).start(0, "127.0.0.1")
        try:
            code, _h, body = await get(srv.port, "/live/data.json")
            self.assertEqual(code, 200)
            self.assertIn("no status", json.loads(body)["status"]["note"])
        finally:
            await srv.close()


class Port(unittest.TestCase):
    def test_off_unless_asked_for(self):
        self.assertEqual(live.port_from({}), 0)
        self.assertEqual(live.port_from({"PORT": "8080"}), 0)            # the app owns $PORT
        self.assertEqual(live.port_from({"RECORDER_HTTP_PORT": "9000"}), 9000)
        self.assertEqual(live.port_from({"APP": "recorder"}), 8080)
        self.assertEqual(live.port_from({"APP": "recorder", "PORT": "8081"}), 8081)
        self.assertEqual(live.port_from({"APP": "lite", "PORT": "8081"}), 0)

    def test_the_launcher_runs_the_recorder_alone_when_asked(self):
        import launcher
        keys = {"POLYMARKET_KEY_ID": "k", "POLYMARKET_SECRET_KEY": "s"}
        with mock.patch.dict(os.environ, {**keys, "APP": "recorder"}, clear=True):
            self.assertEqual(list(launcher.children()), ["recorder"])
        with mock.patch.dict(os.environ, {**keys, "APP": "recorder", "V3_ENABLED": "0"}, clear=True):
            self.assertEqual(list(launcher.children()), ["recorder"])
        with mock.patch.dict(os.environ, {"APP": "recorder"}, clear=True):
            self.assertEqual(list(launcher.children()), ["recorder"])     # no keys: its page says so
        with mock.patch.dict(os.environ, keys, clear=True):
            self.assertEqual(sorted(launcher.children()), ["lite", "recorder"])   # as before

    def test_the_live_page_never_speaks_to_the_exchange(self):
        """An order tap goes to recorder/orders.py (tests/test_orders.py);
        the page and its server know no address of the exchange."""
        for name in ("live.py", "live.html"):
            with open(os.path.join(main.HERE, name), encoding="utf-8") as f:
                text = f.read()
            for word in ("/v1/order", "v3.orders", "OrderDesk", "from v3", "import v3", "from lite",
                         "/v1/account", "/v1/portfolio", "requests.", "api.polymarket"):
                self.assertNotIn(word, text, f"{name} mentions {word}")


class EndToEnd(unittest.IsolatedAsyncioTestCase):
    async def test_the_page_is_sent_the_exchanges_books_and_trades(self):
        import websockets
        secret, public = test_keys()
        standin = StandIn(public)
        markets = [f"m-{i}" for i in range(6)]
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "markets.txt"), "w") as f:
            f.write("\n".join(markets) + "\n")
        async with websockets.serve(standin.handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            env = {"RECORDER_REFILL": "0", "POLYMARKET_KEY_ID": "key-1", "POLYMARKET_SECRET_KEY": secret,
                   "RECORDER_DIR": os.path.join(tmp, "out"), "RECORDER_CHUNK_S": "1",
                   "RECORDER_REST_S": "0", "RECORDER_WS_URL": f"ws://127.0.0.1:{port}",
                   "RECORDER_MARKETS_FILE": os.path.join(tmp, "markets.txt"),
                   "DASH_PASSWORD": "pw"}
            with mock.patch.object(main, "RECONNECT_MIN_S", 0.2), \
                    mock.patch.object(main, "FIRST_STATUS_S", 0.5), \
                    mock.patch.object(main, "say", lambda text: None), \
                    mock.patch.object(live, "port_from", lambda env: 0), \
                    mock.patch.object(main, "port_from", lambda env: 0):
                runner = main.Runner(env=env)
                task = asyncio.create_task(runner.run())
                srv = await live.Server(runner.live, runner.live_status, "pw").start(0, "127.0.0.1")
                await asyncio.sleep(1.5)
                code, _h, body = await get(srv.port, "/live/data.json", {"X-Dash-Key": "pw"})
                first = json.loads(body)
                await asyncio.sleep(1.5)
                code2, _h, body = await get(
                    srv.port, f"/live/data.json?since={first['v']}&boot={first['boot']}",
                    {"X-Dash-Key": "pw"})
                second = json.loads(body)
                runner.stop.set()
                await asyncio.wait_for(task, timeout=20)
                # the exchange has stopped sending: the view must equal its books
                final = runner.live.data(None, None)
                await srv.close()
        self.assertEqual((code, code2), (200, 200))
        self.assertTrue(first["full"])
        self.assertFalse(second["full"])
        self.assertEqual(sorted(first["markets"]), markets)
        self.assertGreater(second["v"], first["v"])
        self.assertEqual(first["status"]["markets"]["listed"], 6)
        self.assertEqual(first["status"]["connections"]["0"]["state"], "live")
        for slug in markets:
            bids, asks = standin.truth[slug]
            self.assertEqual(runner.live.books.bids[slug],
                             {core.canon(p): core.canon(q) for p, q in bids.items()})
            self.assertEqual(runner.live.books.asks[slug],
                             {core.canon(p): core.canon(q) for p, q in asks.items()})
        self.assertEqual(final["totals"]["trades"], standin.trades_sent)
        self.assertGreater(standin.trades_sent, 5)

    async def test_the_recorder_starts_the_page_on_its_port(self):
        import websockets
        secret, public = test_keys()
        standin = StandIn(public)
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "markets.txt"), "w") as f:
            f.write("m-0\nm-1\n")
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        async with websockets.serve(standin.handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            env = {"RECORDER_REFILL": "0", "POLYMARKET_KEY_ID": "key-1", "POLYMARKET_SECRET_KEY": secret,
                   "RECORDER_DIR": os.path.join(tmp, "out"), "RECORDER_CHUNK_S": "1",
                   "RECORDER_REST_S": "0", "RECORDER_WS_URL": f"ws://127.0.0.1:{port}",
                   "RECORDER_MARKETS_FILE": os.path.join(tmp, "markets.txt"),
                   "RECORDER_HTTP_PORT": str(free), "RECORDER_TERMS": "0"}
            with mock.patch.object(main, "RECONNECT_MIN_S", 0.2), \
                    mock.patch.object(main, "FIRST_STATUS_S", 0.5), \
                    mock.patch.object(main, "say", lambda text: None):
                runner = main.Runner(env=env)
                task = asyncio.create_task(runner.run())
                await asyncio.sleep(1.5)
                code, _h, body = await get(free, "/live/data.json")
                runner.stop.set()
                await asyncio.wait_for(task, timeout=20)
        self.assertEqual(code, 200)
        self.assertEqual(sorted(json.loads(body)["markets"]), ["m-0", "m-1"])
        with self.assertRaises(OSError):                       # the port is closed again
            await asyncio.open_connection("127.0.0.1", free)


if __name__ == "__main__":
    unittest.main()
