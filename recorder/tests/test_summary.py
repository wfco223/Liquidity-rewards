"""The phone widget's key-free summary: what it holds, and what it never does."""

import json
import os
import unittest

from recorder import live, main, summary
from recorder.tests.test_live import get


def spot(s, name, rate_now, **more):
    return {"s": s, "name": name, "group": "States", "side": "bid", "kind": "pays", "stable": True,
            "price": 0.5, "qty": 200.0, "cost": 100.0, "est_day": rate_now, "expect": rate_now, "flat": 0.0,
            "exit_est_day": 0.1, **more}


MINE = {"read_at_ms": 5, "error": "", "est_day": 3.0,
        "orders": [{"id": "SECRET-ID-1", "s": "m-oh", "name": "Ohio, Republican", "group": "States",
                    "side": "bid", "price": 0.653, "qty": 153.0, "est_day": 2.2, "avg_day": 2.1,
                    "earned": 0.33, "life_s": 12900, "pays": True, "why": "",
                    "pred": {"now": 2.2, "1h": 1.2, "6h": 1.3}},
                   {"id": "SECRET-ID-2", "s": "m-tx", "name": "Texas, Democrat", "group": "States",
                    "side": "bid", "price": 0.3, "qty": 300.0, "est_day": 0.0, "avg_day": 0.0,
                    "earned": 0.0, "life_s": 600, "pays": False,
                    "why": "the order is too far from the midpoint", "pred": {}}],
        "days": [{"day": "2026-12-21", "est": 0.4, "hours": 5.5, "paid": None, "est_posted": 0.0,
                  "ratio": None, "open": True, "markets": [{"s": "m-oh", "est": 0.4, "paid": None}]},
                 {"day": "2026-12-20", "est": 1.3, "hours": 23.9, "paid": 0.41, "est_posted": 1.3,
                  "ratio": 0.315, "open": False, "markets": []}],
        "calibration": {"1h": {"n": 1, "pred": 1.0, "meas": 1.2, "ratio": 1.2}}, "events": [{"id": "SECRET-ID-1"}]}
STATUS = {"markets": {"heard": 162, "listed": 162}, "last_frame_age_s": 0.4,
          "connections": {"0": {"state": "live"}, "1": {"state": "idle"}}}


class Building(unittest.TestCase):
    def rows(self):
        return [spot("m-a", "Stable thin", 1.0, avg_6h=1.4, lo_6h=1.0, hi_6h=1.7, on_6h=1.0, min_6h=360.0),
                spot("m-b", "No history yet", 1.2),
                spot("m-oh", "Ohio, Republican", 9.0),                       # he has an order there
                spot("m-c", "Moving", 5.0, stable=False),
                spot("m-d", "Costly to leave", 5.0, flat=-30.0),
                spot("m-e", "No way out known", 5.0, flat=None),
                spot("m-f", "Short side", 5.0, kind="wall"),
                spot("m-g", "Paid nothing on average", 0.5, expect=0.0, avg_6h=0.0, lo_6h=0.0, hi_6h=0.0, on_6h=0.0, min_6h=360.0)]

    def test_the_markets_he_is_not_in_the_best_first(self):
        got = summary.build(STATUS, self.rows(), MINE, {"m-oh", "m-tx"}, 1000, True)
        self.assertEqual([r["name"] for r in got["spots"]["rows"]], ["No history yet", "Stable thin"])
        first = got["spots"]["rows"][1]
        # the lower of the average (1.4) and the book now (1.0): what is expected
        self.assertEqual((first["rate"], first["reward"], first["now"], first["lo"], first["hi"], first["hist_min"]),
                         (1.0, 1.0, 1.0, 1.0, 1.7, 360.0))
        self.assertEqual(got["spots"]["rows"][0]["rate"], 1.2)               # the book now, with no history
        self.assertEqual(got["recorder"], {"live": True, "heard": 162, "listed": 162, "last_frame_age_s": 0.4,
                                           "store": "off", "saved_ms": 0})

    def test_the_measured_earnings_and_the_orders(self):
        m = summary.build(STATUS, self.rows(), MINE, {"m-oh", "m-tx"}, 1000, True)["mine"]
        self.assertEqual((m["n_orders"], m["earning"], m["rate_now"]), (2, 1, 3.0))
        self.assertEqual((m["today"]["day"], m["today"]["est"], m["today"]["hours"]), ("2026-12-21", 0.4, 5.5))
        self.assertEqual((m["yesterday"]["est"], m["yesterday"]["paid"], m["yesterday"]["ratio"]), (1.3, 0.41, 0.315))
        o = m["orders"][0]
        self.assertEqual((o["name"], o["side"], o["price"], o["qty"], o["est_day"], o["pred_1h"], o["pred_6h"]),
                         ("Ohio, Republican", "bid", 0.653, 153.0, 2.2, 1.2, 1.3))
        self.assertEqual(m["orders"][1]["why"], "the order is too far from the midpoint")

    def test_the_last_24_hours_go_with_the_earnings(self):
        river = {"last": 1997564, "usd": [None, 0.4], "n": [None, 36.5]}
        got = summary.build(STATUS, self.rows(), MINE, {"m-oh", "m-tx"}, 1000, True, None, river)
        self.assertEqual(got["mine"]["river"], river)
        self.assertIsNone(summary.build(STATUS, self.rows(), None, set(), 1000, True, None, river)["mine"])

    def test_it_never_carries_an_order_id_or_a_market_code(self):
        text = json.dumps(summary.build(STATUS, self.rows(), MINE, {"m-oh", "m-tx"}, 1000, True))
        for word in ("SECRET-ID", '"id"', '"s"', "events", "key", "token", "balance", "position"):
            self.assertFalse(word in text, word)

    def test_with_no_account_reads_it_still_lists_the_markets(self):
        got = summary.build({"markets": {}, "connections": {"0": {"state": "reconnecting"}},
                             "last_frame_age_s": 90}, self.rows(), None, set(), 1000, False)
        self.assertIsNone(got["mine"])
        self.assertFalse(got["recorder"]["live"])
        self.assertEqual(got["spots"]["rows"][0]["name"], "Ohio, Republican")   # nothing of his to leave out
        self.assertFalse(got["spots"]["terms"])

    def test_the_file_reads_nothing_itself(self):
        with open(os.path.join(main.HERE, "summary.py"), encoding="utf-8") as f:
            code = f.read().split('"""', 2)[2]
        for word in ("requests", "/v1/", "open(", "import os", "socket", "from v3", "from lite"):
            self.assertFalse(word in code, word)


class Serving(unittest.IsolatedAsyncioTestCase):
    async def test_it_needs_no_key_and_the_orders_tab_still_does(self):
        lv = live.Live("b")
        srv = await live.Server(lv, password="pw", mine=lambda: {"orders": [{"id": "SECRET-ID-1"}]},
                                widget=lambda: {"mine": {"n_orders": 1}}).start(0, "127.0.0.1")
        try:
            code, head, body = await get(srv.port, "/widget.json")
            self.assertEqual((code, json.loads(body)), (200, {"mine": {"n_orders": 1}}))
            self.assertIn("no-store", head)
            self.assertEqual((await get(srv.port, "/live/mine.json"))[0], 401)
            self.assertEqual((await get(srv.port, "/live/data.json"))[0], 401)
        finally:
            await srv.close()
        off = await live.Server(lv, password="pw").start(0, "127.0.0.1")
        try:
            self.assertEqual((await get(off.port, "/widget.json"))[0], 404)
        finally:
            await off.close()


if __name__ == "__main__":
    unittest.main()
