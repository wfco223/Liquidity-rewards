"""The measured totals across a deploy: the old copy hands them to the new."""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from recorder import handover, live, main, mine
from recorder.tests.test_live import get
from recorder.tests.test_mine import SLUG, tracker

T0 = 1797811200.0            # 2026-12-21 00:00:00 UTC


def order(oid="a", price=0.653, qty=150.0):
    return {"id": oid, "s": SLUG, "side": "bid", "price": price, "qty": qty, "intent": "BUY_LONG",
            "created": ""}


def measured():
    """A tracker that has seen one order earn for ten minutes."""
    m = tracker()
    m.take_orders([order()], T0)
    for i in range(1, 31):
        m.take_orders([order()], T0 + i * 20)
        m.sample(T0 + i * 20)
    return m


class Signing(unittest.TestCase):
    def test_a_signature_holds_for_two_minutes_and_for_one_key(self):
        s = handover.sign("pw", 1000)
        self.assertTrue(handover.check("pw", s, 1000))
        self.assertTrue(handover.check("pw", s, 1119))
        self.assertFalse(handover.check("pw", s, 1121))
        self.assertFalse(handover.check("pw", s, 870))
        self.assertFalse(handover.check("other", s, 1000))
        self.assertFalse(handover.check("", s, 1000))
        for bad in ("", "pw", "1000", "1000.", ".abc", "x.y", "1000." + "0" * 64):
            self.assertFalse(handover.check("pw", bad, 1000), bad)
        self.assertNotIn("pw", s)

    def test_only_an_https_address_is_asked(self):
        self.assertEqual(handover.address("https://my-app.example.app"),
                         "https://my-app.example.app/live/handover.json")
        self.assertEqual(handover.address(" https://my-app.example.app/some/page?x=1 "),
                         "https://my-app.example.app/live/handover.json")
        self.assertEqual(handover.address("http://127.0.0.1:8080"), "http://127.0.0.1:8080/live/handover.json")
        for bad in ("", "my-app.example.app", "http://my-app.example.app", "ftp://x.y",
                    "https://user:pw@my-app.example.app"):
            self.assertIsNone(handover.address(bad), bad)

    def test_the_key_itself_is_never_sent(self):
        seen = []

        class S:
            def get(self, url, **kw):
                seen.append((url, kw))
                return mock.Mock(status_code=404, content=b"")
        got, note = handover.fetch("https://wrong.example.app", "page-key-1", session=S())
        self.assertIsNone(got)
        self.assertIn("no handover", note)
        url, kw = seen[0]
        self.assertFalse("page-key-1" in url or "page-key-1" in json.dumps(kw["headers"]))
        self.assertFalse(kw["allow_redirects"])
        self.assertEqual(handover.fetch("http://wrong.example.app", "k", session=S())[0], None)
        self.assertEqual(len(seen), 1)                          # a plain http address is not asked at all
        self.assertEqual(handover.fetch("https://x.example.app", "", session=S())[0], None)
        self.assertEqual(len(seen), 1)

    def test_an_answer_that_is_not_a_state_is_not_taken(self):
        for code, content, word in ((500, b"", "HTTP 500"), (200, b"<html>", "not a state"),
                                    (200, b'{"state": 5}', "not a state"), (200, b"[]", "not a state")):
            class S:
                def get(self, url, **kw):
                    return mock.Mock(status_code=code, content=content)
            got, note = handover.fetch("https://x.example.app", "k", session=S())
            self.assertIsNone(got)
            self.assertIn(word, note)

        class Down:
            def get(self, url, **kw):
                raise ConnectionError("refused")
        self.assertIn("no answer", handover.fetch("https://x.example.app", "k", session=Down())[1])


class State(unittest.TestCase):
    def test_a_new_tracker_takes_the_old_ones_state_and_goes_on(self):
        old = measured()
        before = old.orders["a"]["earned"]
        self.assertGreater(before, 0)
        new = tracker()
        self.assertTrue(new.empty())
        self.assertTrue(new.take_state(json.loads(json.dumps(old.state()))))
        self.assertFalse(new.empty())
        self.assertEqual(new.orders["a"]["first_ms"], old.orders["a"]["first_ms"])
        self.assertEqual(new.hours, old.hours)
        self.assertEqual(new.covered, old.covered)
        # the same order after the restart is the same order: not "found" again
        n_events = len(new.events)
        new.take_orders([order()], T0 + 700)
        new.sample(T0 + 700)
        self.assertEqual(len(new.events), n_events)
        # and the time of the restart itself is not billed
        self.assertAlmostEqual(new.orders["a"]["earned"], before, places=9)
        new.take_orders([order()], T0 + 720)
        new.sample(T0 + 720)
        self.assertGreater(new.orders["a"]["earned"], before)

    def test_a_state_of_the_wrong_shape_changes_nothing(self):
        m = measured()
        kept = json.dumps(m.state(), sort_keys=True)
        for bad in ({"hours": {"x": "y"}}, {"orders": {"a": {"id": "a"}}}, {"orders": {"a": 5}},
                    {"covered": {"not-a-time": 1}}, {"hours": {"no-bar": 1.0}}, {"orders": [1]},
                    {"orders": {"a": {"id": "a", "s": SLUG, "side": "up", "price": 1, "qty": 1}}}):
            self.assertFalse(m.take_state(bad), bad)
            self.assertEqual(json.dumps(m.state(), sort_keys=True), kept)


class Serving(unittest.IsolatedAsyncioTestCase):
    async def test_the_state_goes_only_to_a_signed_request(self):
        lv = live.Live("b")
        give = lambda: {"at_ms": 1, "boot": "old", "state": {"orders": {"secret-order": {}}}}  # noqa: E731
        open_srv = await live.Server(lv, handover=give).start(0, "127.0.0.1")     # no key set: never
        try:
            code, _h, body = await get(open_srv.port, handover.PATH)
            self.assertEqual(code, 404)
            self.assertNotIn(b"secret-order", body)
        finally:
            await open_srv.close()
        off = await live.Server(lv, password="pw").start(0, "127.0.0.1")          # orders off: never
        try:
            self.assertEqual((await get(off.port, handover.PATH,
                                        {"X-Handover": handover.sign("pw", time.time())}))[0], 404)
        finally:
            await off.close()
        srv = await live.Server(lv, password="pw", handover=give).start(0, "127.0.0.1")
        try:
            for headers in (None, {"X-Dash-Key": "pw"}, {"X-Handover": "pw"},
                            {"X-Handover": handover.sign("other", time.time())},
                            {"X-Handover": handover.sign("pw", time.time() - 600)}):
                code, _h, body = await get(srv.port, handover.PATH, headers)
                self.assertEqual(code, 401, headers)
                self.assertNotIn(b"secret-order", body)
            self.assertEqual((await get(srv.port, handover.PATH + "?key=pw"))[0], 401)
            code, _h, body = await get(srv.port, handover.PATH,
                                       {"X-Handover": handover.sign("pw", time.time())})
            self.assertEqual((code, json.loads(body)["boot"]), (200, "old"))
        finally:
            await srv.close()


class Deploy(unittest.IsolatedAsyncioTestCase):
    """The old copy serves; the new copy asks before it opens its port."""

    async def asyncSetUp(self):
        self.old = measured()
        self.srv = await live.Server(live.Live("old"), password="pw", handover=lambda: {
            "at_ms": int(time.time() * 1000), "boot": "old-boot", "state": self.old.state()
        }).start(0, "127.0.0.1")
        self.tmp = tempfile.mkdtemp()

    async def asyncTearDown(self):
        await self.srv.close()

    def new_copy(self, **env):
        r = main.Runner({"RECORDER_DIR": os.path.join(self.tmp, "out"), "DASH_PASSWORD": "pw",
                         "RECORDER_SELF_URL": f"http://127.0.0.1:{self.srv.port}", **env})
        r.mine = mine.Mine(r.live, r.terms, os.path.join(self.tmp, "state", "mine.json"))
        return r

    async def test_the_new_copy_takes_the_totals_and_saves_them(self):
        r = self.new_copy()
        with mock.patch.object(main, "say", lambda text: None):
            await r.take_handover()
        self.assertEqual((r.handover["state"], r.handover["orders"], r.handover["from_boot"]),
                         ("taken", 1, "old-boot"))
        self.assertEqual(r.mine.orders["a"]["earned"], self.old.orders["a"]["earned"])
        self.assertEqual(r.mine.hours, self.old.hours)
        self.assertEqual(r.live_status()["handover"]["state"], "taken")
        again = mine.Mine(r.live, r.terms, os.path.join(self.tmp, "state", "mine.json"))
        self.assertEqual(again.hours, self.old.hours)           # on this copy's own disk now
        # a restart of the program in the same container asks nobody
        r2 = self.new_copy()
        with mock.patch.object(main, "say", lambda text: None), \
                mock.patch.object(handover, "fetch", side_effect=AssertionError("asked")):
            await r2.take_handover()
        self.assertEqual(r2.handover["state"], "not needed")

    async def test_no_address_or_a_wrong_key_takes_nothing(self):
        with mock.patch.object(main, "say", lambda text: None):
            off = self.new_copy(RECORDER_SELF_URL="")
            await off.take_handover()
            self.assertEqual(off.handover["state"], "off")
            wrong = self.new_copy(DASH_PASSWORD="another")
            await wrong.take_handover()
            self.assertEqual(wrong.handover["state"], "none")
            self.assertIn("401", wrong.handover["note"])
            self.assertTrue(wrong.mine.empty())
            plain = self.new_copy(RECORDER_SELF_URL="http://example.com")
            await plain.take_handover()
            self.assertEqual(plain.handover["state"], "none")
            self.assertIn("https", plain.handover["note"])

    async def test_an_answer_from_this_copy_itself_is_not_taken(self):
        r = self.new_copy()
        r.boot = "old-boot"
        with mock.patch.object(main, "say", lambda text: None):
            await r.take_handover()
        self.assertEqual(r.handover["state"], "none")
        self.assertTrue(r.mine.empty())


if __name__ == "__main__":
    unittest.main()
