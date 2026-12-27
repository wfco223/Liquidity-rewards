"""The account's own orders: read, estimated, and held against the pay."""

import asyncio
import calendar
import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from recorder import core, live, main, mine, spots, terms
from recorder.tests.test_live import get
from recorder.tests.test_recorder import StandIn, book_frame, test_keys

TERM = {"pid": "politics_10", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055,
        "event_n": 2, "side_pool": 2.5}
SLUG = "pvwc-usp-oh-2028-11-07-rep"


def book(levels):
    return {str(p): str(q) for p, q in levels}


def row(oid, intent, price, qty, slug=SLUG, state="ORDER_STATE_NEW", **more):
    return {"id": oid, "marketSlug": slug, "intent": intent, "price": str(price),
            "quantity": str(qty), "leavesQuantity": str(qty), "state": state, **more}


class Reading(unittest.TestCase):
    def test_each_intent_rests_on_its_own_side(self):
        side = lambda intent: mine.order_of(row("1", intent, 0.4, 10))["side"]  # noqa: E731
        self.assertEqual(side("ORDER_INTENT_BUY_LONG"), "bid")
        self.assertEqual(side("ORDER_INTENT_SELL_SHORT"), "bid")      # buying a short back is a bid
        self.assertEqual(side("ORDER_INTENT_BUY_SHORT"), "ask")       # opening a short is an ask
        self.assertEqual(side("ORDER_INTENT_SELL_LONG"), "ask")
        self.assertEqual(mine.order_of({**row("1", "", 0.4, 10), "side": "ORDER_SIDE_BUY"})["side"], "bid")

    def test_the_price_is_read_when_it_comes_as_a_record(self):
        # 2026-12-21: the real open list sent the price as a record, the
        # reader took plain numbers only, and the page said "Bid 0c"
        for sent in ({"value": "0.03", "currency": "USD"}, {"units": 0, "nanos": 30000000},
                     {"amount": 0.03}, "0.03", 0.03):
            got = mine.order_of({**row("1", "ORDER_INTENT_BUY_LONG", 0, 43.7), "price": sent})
            self.assertAlmostEqual(got["price"], 0.03, places=9, msg=repr(sent))
        got = mine.order_of({**row("1", "ORDER_INTENT_BUY_LONG", 0.03, 1),
                             "leavesQuantity": {"value": "43.7"}})
        self.assertEqual(got["qty"], 43.7)
        self.assertEqual(mine.num({"what": 1}), 0.0)
        self.assertEqual(mine.num(None), 0.0)

    def test_a_finished_or_empty_row_is_not_an_order(self):
        self.assertIsNone(mine.order_of(row("1", "ORDER_INTENT_BUY_LONG", 0.4, 10, state="ORDER_STATE_FILLED")))
        self.assertIsNone(mine.order_of(row("", "ORDER_INTENT_BUY_LONG", 0.4, 10)))
        part = mine.order_of({**row("1", "ORDER_INTENT_BUY_LONG", 0.4, 100), "leavesQuantity": "40"})
        self.assertEqual(part["qty"], 40.0)                           # what still rests

    def test_the_two_reads_are_signed_gets_and_follow_pages(self):
        calls, signed = [], []

        def fake(host, path, params):
            calls.append((host, path, dict(params or {})))
            if path == mine.ORDERS_PATH:
                if not params:
                    return {"orders": [row("1", "ORDER_INTENT_BUY_LONG", 0.4, 10)], "nextCursor": "c2"}
                return {"orders": [row("2", "ORDER_INTENT_BUY_SHORT", 0.6, 5)], "eof": True}
            if host.endswith("exchange.com"):
                raise RuntimeError("HTTP 503")
            if "pageToken" not in params:
                return {"rewards": [{"date": "2026-12-21T00:00:00Z", "marketSlug": SLUG, "reward": "1.25",
                                     "status": "paid"}], "nextPageToken": "t2"}
            return {"rewards": [{"date": "2026-12-21", "marketSlug": "m-2", "reward": 0.5, "status": "PENDING"}]}
        acct = mine.Account(lambda m, p: signed.append((m, p)) or {}, get=fake)
        self.assertEqual([o["id"] for o in acct.open_orders()], ["1", "2"])
        paid = acct.earnings("2026-12-07")
        self.assertEqual([(r["date"], r["s"], r["usd"], r["status"]) for r in paid],
                         [("2026-12-21", SLUG, 1.25, "PAID"), ("2026-12-21", "m-2", 0.5, "PENDING")])
        self.assertEqual(calls[-1][0], mine.TRADE_API)                # the second host, after the first failed

    def test_the_file_reads_five_paths_and_writes_nothing(self):
        with open(os.path.join(main.HERE, "mine.py"), encoding="utf-8") as f:
            text = f.read()
        code = text.split('"""', 2)[2]
        self.assertEqual(set(re.findall(r'"(/v1/[^"]*)"', code)),
                         {"/v1/orders/open", "/v1/incentives/earnings", "/v1/portfolio/activities",
                          "/v1/portfolio/positions", "/v1/account/balances"})
        for word in ("requests.post", "requests.put", "requests.delete", "requests.patch", ".post(",
                     "/cancel", "/modify", "from v3", "import v3", "from lite", "OrderDesk"):
            self.assertFalse(word in code, f"mine.py mentions {word}")
        self.assertEqual(len(re.findall(r"requests\.\w+\(", code)), 1)       # the one GET


class Estimate(unittest.TestCase):
    BIDS = [(.653, 96), (.652, 400), (.640, 1000)]
    ASKS = [(.654, 50), (.655, 700), (.700, 900)]

    def test_an_order_in_the_book_earns_what_joining_would_have(self):
        me = {"id": "a", "side": "bid", "price": 0.653, "qty": 150.0}
        with_me = book([(.653, 96 + 150)] + self.BIDS[1:])
        got = spots.own_estimates(with_me, book(self.ASKS), 0.001, TERM, [me])[0]
        band = spots.in_band(spots.levels_of(book(self.BIDS), True), (0.653 + 0.654) / 2, 0.055)
        want = spots.join_share(band, True, 0.653, 150.0, 0.001, 0.5, 500.0)
        self.assertAlmostEqual(got["share"], want)
        self.assertAlmostEqual(got["est_day"], want * 2.5)
        self.assertTrue(got["pays"])

    def test_two_orders_on_one_side_each_get_their_part(self):
        mine_ = [{"id": "a", "side": "bid", "price": 0.653, "qty": 100.0},
                 {"id": "b", "side": "bid", "price": 0.652, "qty": 100.0}]
        got = spots.own_estimates(book([(.653, 196), (.652, 500), (.640, 1000)]), book(self.ASKS),
                                  0.001, TERM, mine_)
        denom = 196 + 500 * 0.5
        self.assertAlmostEqual(got[0]["share"], 100 / denom)
        self.assertAlmostEqual(got[1]["share"], 100 * 0.5 / denom)

    def test_why_an_order_earns_nothing(self):
        far = spots.own_estimates(book(self.BIDS + [(.500, 300)]), book(self.ASKS), 0.001, TERM,
                                  [{"id": "a", "side": "bid", "price": 0.5, "qty": 300.0}])[0]
        self.assertEqual((far["est_day"], far["why"]), (0.0, "the order is too far from the midpoint"))
        behind = spots.own_estimates(book([(.653, 600), (.652, 400)]), book(self.ASKS), 0.001, TERM,
                                     [{"id": "a", "side": "bid", "price": 0.652, "qty": 400.0}])[0]
        self.assertEqual(behind["why"], "orders at better prices fill the Target Size")
        short = spots.own_estimates(book([(.653, 100)]), book(self.ASKS), 0.001, TERM,
                                    [{"id": "a", "side": "bid", "price": 0.653, "qty": 100.0}])[0]
        self.assertEqual(short["why"], "the bid side is under the Target Size")
        other = spots.own_estimates(book(self.BIDS), book([(.654, 50)]), 0.001, TERM,
                                    [{"id": "a", "side": "bid", "price": 0.653, "qty": 96.0}])[0]
        self.assertEqual((other["est_day"], other["why"]), (0.0, "the ask side is under the Target Size"))

    def test_the_list_ahead_of_the_book_counts_the_order_at_its_size(self):
        got = spots.own_estimates(book(self.BIDS), book(self.ASKS), 0.001, TERM,
                                  [{"id": "a", "side": "bid", "price": 0.653, "qty": 300.0}])[0]
        self.assertAlmostEqual(got["share"], 300 / (300 + 400 * 0.5))


def tracker(tmp=None):
    lv = live.Live("b")
    rec = core.Recorder()
    lv.apply(rec.frame(book_frame(SLUG, [("0.653", "246"), ("0.652", "400"), ("0.640", "1000")],
                                  [("0.654", "50"), ("0.655", "700"), ("0.700", "900")]), 1_000_000_000))
    tm = terms.Terms(get=lambda params: {"programs": []})
    tm.by_slug[SLUG] = dict(TERM)
    tm.read_at = 1.0
    return mine.Mine(lv, tm, os.path.join(tmp, "mine.json") if tmp else None)


class Tracking(unittest.TestCase):
    T0 = 1797811200.0            # 2026-12-21 00:00:00 UTC

    def order(self, oid="a", price=0.653, qty=150.0, side="bid", slug=SLUG):
        return {"id": oid, "s": slug, "side": side, "price": price, "qty": qty, "intent": "BUY_LONG",
                "created": ""}

    def test_found_placed_changed_left(self):
        m = tracker()
        m.take_orders([self.order("a")], self.T0)
        m.take_orders([self.order("a"), self.order("b", 0.652, 50)], self.T0 + 20)
        m.take_orders([self.order("a", qty=100.0)], self.T0 + 40)
        self.assertEqual([(e["kind"], e["id"]) for e in m.events],
                         [("found", "a"), ("placed", "b"), ("changed", "a"), ("left", "b")])
        self.assertEqual(m.events[2]["was"], "150 at 0.653")
        self.assertEqual(list(m.orders), ["a"])

    def test_the_estimate_adds_up_while_the_order_rests_and_not_across_a_gap(self):
        m = tracker()
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        rate = m.orders["a"]["est_day"]
        self.assertAlmostEqual(rate, 2.5 * 150 / (246 + 400 * 0.5))
        self.assertEqual(m.orders["a"]["est_at_place"], rate)
        self.assertEqual(m.events[0]["est_day"], round(rate, 4))        # the rate at the start, on its line
        for i in range(1, 4):
            m.take_orders([self.order("a")], self.T0 + 20 * i)
            m.sample(self.T0 + 20 * i)
        self.assertAlmostEqual(m.orders["a"]["earned"], rate * 60 / 86400)
        m.sample(self.T0 + 60 + 3600)                                   # the list not read for an hour: nothing added
        self.assertAlmostEqual(m.orders["a"]["earned"], rate * 60 / 86400)
        m.take_orders([self.order("a")], self.T0 + 3700)                # read again: the meter starts again from here
        m.sample(self.T0 + 3700)
        m.sample(self.T0 + 3720)
        self.assertAlmostEqual(m.orders["a"]["earned"], rate * 80 / 86400)
        self.assertAlmostEqual(sum(m.hours.values()), rate * 80 / 86400)
        self.assertAlmostEqual(sum(m.covered.values()), 80.0)
        self.assertAlmostEqual(m.orders["a"]["life_s"], 80.0)

    def test_the_measurement_follows_each_change_of_the_book(self):
        """Not samples: a book change between two passes is added up at
        the second it happened, at the rate that held until then."""
        m = tracker()
        rec = core.Recorder()
        rec.frame(book_frame(SLUG, [("0.653", "246"), ("0.652", "400"), ("0.640", "1000")],
                             [("0.654", "50"), ("0.655", "700"), ("0.700", "900")]), 1)
        m.live.on_book = m.on_book
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        r1 = m.orders["a"]["est_day"]
        # 5 s later 754 more shares join our price: our part of the side falls
        t1 = self.T0 + 5
        m.live.apply(rec.frame(book_frame(SLUG, [("0.653", "1000"), ("0.652", "400"), ("0.640", "1000")],
                                          [("0.654", "50"), ("0.655", "700"), ("0.700", "900")],
                                          t="2026-12-21T00:00:05Z"), int(t1 * 1e9)))
        r2 = m.orders["a"]["est_day"]
        self.assertAlmostEqual(r2, 2.5 * 150 / 1000)
        self.assertLess(r2, r1)
        self.assertAlmostEqual(m.orders["a"]["earned"], r1 * 5 / 86400)          # the old rate, to the change
        # 3 s later the ask side empties: nobody is paid
        t2 = self.T0 + 8
        m.live.apply(rec.frame(book_frame(SLUG, [("0.653", "1000"), ("0.652", "400"), ("0.640", "1000")],
                                          [("0.654", "50")], t="2026-12-21T00:00:08Z"), int(t2 * 1e9)))
        self.assertEqual(m.orders["a"]["est_day"], 0.0)
        self.assertEqual(m.orders["a"]["why"], "the ask side is under the Target Size")
        m.take_orders([self.order("a")], self.T0 + 20)
        m.sample(self.T0 + 20)
        want = (r1 * 5 + r2 * 3 + 0.0 * 12) / 86400
        self.assertAlmostEqual(m.orders["a"]["earned"], want)
        self.assertAlmostEqual(m.orders["a"]["paid_s"], 8.0)
        self.assertAlmostEqual(m.orders["a"]["life_s"], 20.0)
        # a 20-second sampler would have billed the first rate for all 20 s
        self.assertLess(want, r1 * 20 / 86400 * 0.5)

    def test_a_stale_feed_stops_the_meter(self):
        m = tracker()
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        rate = m.orders["a"]["est_day"]
        m.sample(self.T0 + 20, fresh=False)                            # the pass finds the feed stale
        for i in (2, 3, 4):
            m.take_orders([self.order("a")], self.T0 + 20 * i)
            m.sample(self.T0 + 20 * i, fresh=False)
        self.assertEqual(m.orders["a"]["earned"], 0.0)                 # nothing while it is stale
        m.sample(self.T0 + 100)                                        # fresh again: from here on
        m.take_orders([self.order("a")], self.T0 + 120)
        m.sample(self.T0 + 120)
        self.assertAlmostEqual(m.orders["a"]["earned"], rate * 20 / 86400)
        self.assertAlmostEqual(sum(m.covered.values()), 20.0)

    def test_an_order_with_no_price_is_not_scored_and_says_so(self):
        m = tracker()
        m.take_orders([self.order("a"), self.order("p", price=0.0)], self.T0)
        m.sample(self.T0)
        self.assertEqual(m.orders["p"]["why"], mine.NO_PRICE)
        self.assertEqual((m.orders["p"]["est_day"], m.orders["p"]["pays"]), (0.0, False))
        alone = tracker()
        alone.take_orders([self.order("a")], self.T0)
        alone.sample(self.T0)
        self.assertGreater(m.orders["a"]["est_day"], 0)
        self.assertEqual(m.orders["a"]["est_day"], alone.orders["a"]["est_day"])   # the other order is untouched

    def test_an_order_in_a_market_with_no_terms_or_no_book_says_why(self):
        m = tracker()
        m.take_orders([self.order("z", slug="some-other-market")], self.T0)
        m.sample(self.T0)
        self.assertEqual(m.orders["z"]["why"], "no reward program on this market")
        self.assertEqual(m.orders["z"]["est_day"], 0.0)

    def test_the_estimate_is_held_against_the_exchanges_own_rows(self):
        m = tracker()
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        rate = m.orders["a"]["est_day"]
        for i in range(1, 181):                                        # one hour, every 20 s
            m.take_orders([self.order("a")], self.T0 + 20 * i)
            m.sample(self.T0 + 20 * i)
        d = m.days(self.T0 + 3600)[0]
        self.assertEqual((d["day"], d["paid"], d["ratio"], d["open"]), ("2026-12-20", None, None, True))
        self.assertAlmostEqual(d["est"], rate / 24, places=3)
        self.assertEqual(d["hours"], 1.0)
        m.take_earnings([{"date": "2026-12-20", "s": SLUG, "usd": 0.02, "status": "PAID"},
                         {"date": "2026-12-20", "s": "never-estimated", "usd": 0.5, "status": "PAID"},
                         {"date": "2026-12-20", "s": "skipped-one", "usd": 9.0, "status": "SKIPPED"}],
                        self.T0 + 90000)
        d = m.days(self.T0 + 90000)[0]
        self.assertFalse(d["open"])
        self.assertAlmostEqual(d["paid"], 0.52)                        # the skipped row pays nothing
        self.assertAlmostEqual(d["est_posted"], rate / 24, places=3)
        self.assertAlmostEqual(d["ratio"], 0.52 / (rate / 24), places=1)
        own = [x for x in d["markets"] if x["s"] == SLUG][0]
        self.assertEqual(own["paid"], 0.02)

    def test_a_day_is_midnight_to_midnight_eastern_time(self):
        """The exchange's own reward day, as its payouts of 2026-12-21 showed."""
        utc = lambda *a: calendar.timegm((*a, 0, 0, 0)[:6])  # noqa: E731
        self.assertEqual([mine.reward_day(utc(2026, 12, 22, h)) for h in (0, 4, 5, 23)],
                         ["2026-12-21", "2026-12-21", "2026-12-22", "2026-12-22"])
        self.assertEqual(mine.reward_day(utc(2026, 12, 22, 5) - 0.001), "2026-12-21")
        self.assertEqual(mine.midnight(utc(2026, 12, 22, 4)), utc(2026, 12, 21, 5))
        self.assertEqual(mine.midnight(utc(2026, 7, 4, 4)), utc(2026, 7, 4, 4))          # summer time
        self.assertEqual(mine.midnight(utc(2027, 3, 14, 23)), utc(2027, 3, 14, 5))       # the day that the clock changes
        m = tracker()
        m.covered = {str(utc(2026, 12, 21, 5) + 3600 * h): 3600.0 for h in range(30)}
        m.hours = {f"{SLUG}|{h}": 0.01 for h in m.covered}
        m.take_earnings([{"date": "2026-12-21", "s": SLUG, "usd": 0.24, "status": "PENDING"}], 0.0)
        got = [(d["day"], d["est"], d["hours"], d["paid"], d["ratio"], d["open"]) for d in m.days(utc(2026, 12, 22, 11))]
        self.assertEqual(got, [("2026-12-22", 0.06, 6.0, None, None, True), ("2026-12-21", 0.24, 24.0, 0.24, 1.0, False)])

    def test_the_state_file_brings_the_hours_back(self):
        tmp = tempfile.mkdtemp()
        m = tracker(tmp)
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        m.take_orders([self.order("a")], self.T0 + 20)
        m.sample(self.T0 + 20)
        m.save(self.T0 + 20)
        again = tracker(tmp)
        self.assertEqual(again.hours, m.hours)
        self.assertEqual(list(again.orders), ["a"])
        again.take_orders([self.order("a")], self.T0 + 40)             # the same order is not "placed" again
        self.assertEqual([e["kind"] for e in again.events], ["found"])

    def rested(self, m, orders, first, last):
        """The orders on the list from one pass to another, a pass each 20 s."""
        for i in range(first, last + 1):
            m.take_orders(orders, self.T0 + 20 * i)
            m.sample(self.T0 + 20 * i)

    def test_the_quarters_of_an_hour_for_the_lock_screen(self):
        m = tracker()
        self.rested(m, [self.order("a"), self.order("b", 0.652, 50)], 0, 45)            # 15 minutes: two orders
        two = m.orders["a"]["est_day"] + m.orders["b"]["est_day"]
        self.rested(m, [self.order("a")], 46, 90)                                       # the next 15: one is left
        one = m.orders["a"]["est_day"]
        m.sample(self.T0 + 2 * 3600)                                                    # then nothing is read for a while
        got = m.river(self.T0 + 2 * 3600 + 40)
        self.assertEqual((got["last"], len(got["usd"]), len(got["n"])), (int(self.T0 // 900) + 8, 96, 96))
        known = [i for i, v in enumerate(got["usd"]) if v is not None]
        self.assertEqual(known, [87, 88])                                               # two hours ago, half an hour of it
        self.assertEqual([i for i, v in enumerate(got["n"]) if v is not None], known)
        self.assertAlmostEqual(got["usd"][87], two / 24, places=3)
        self.assertAlmostEqual(got["usd"][88], one / 24, places=2)
        self.assertEqual((got["n"][87], got["n"][88]), (2.0, 1.0))
        self.assertEqual(m.river(self.T0 + 30 * 3600)["usd"], [None] * 96)

    def test_the_quarters_add_up_to_the_hours(self):
        m = tracker()
        self.rested(m, [self.order("a"), self.order("b", 0.652, 50)], 0, 200)
        self.assertAlmostEqual(sum(q[0] for q in m.quarters.values()), sum(m.hours.values()))
        self.assertAlmostEqual(sum(q[1] for q in m.quarters.values()), sum(m.covered.values()))

    def test_a_quarter_with_no_order_that_earns_is_a_zero_and_not_unknown(self):
        m = tracker()
        self.rested(m, [], 0, 9)
        got = m.river(self.T0 + 200)
        self.assertEqual((got["usd"][-1], got["n"][-1], got["usd"][-2]), (0.0, 0.0, None))

    def test_the_quarters_come_through_a_restart(self):
        tmp = tempfile.mkdtemp()
        m = tracker(tmp)
        self.rested(m, [self.order("a"), self.order("b", 0.652, 50)], 0, 60)
        m.save(self.T0 + 1200)
        self.assertEqual(tracker(tmp).river(self.T0 + 1200), m.river(self.T0 + 1200))
        self.assertFalse(tracker().take_state({**json.loads(json.dumps(m.state())), "quarters": {"0": ["x"]}}))
        m.save(self.T0 + 3 * 86400)
        self.assertEqual(m.quarters, {})
        self.assertTrue(m.hours)                                                        # the hours are kept for longer

    def test_the_hours_of_an_older_copy_are_laid_over_their_quarters(self):
        t = int(self.T0)
        old = {"hours": {f"{SLUG}|{t}": 0.05, f"m-x|{t}": 0.05, f"{SLUG}|{t + 3600}": 0.4, f"{SLUG}|{t + 7200}": 0.3},
               "covered": {str(t): 1000.0, str(t + 3600): 3600.0, str(t + 7200): 2000.0},
               "paying": {str(t + 3600): 36000.0, str(t + 7200): 24000.0}}
        m = tracker()
        self.assertTrue(m.take_state(old))
        got = m.river(self.T0 + 7200 + 2000)
        self.assertEqual(got["last"], t // 900 + 10)
        self.assertEqual([None if v is None else round(v, 2) for v in got["usd"][-11:]],
                         [None, None, 0.36, 0.36, 0.4, 0.4, 0.4, 0.4, 0.54, 0.54, 0.54])
        # with no count of the orders: the markets that earned in that hour
        self.assertEqual(got["n"][-11:], [None, None, 2.0, 2.0, 10.0, 10.0, 10.0, 10.0, 12.0, 12.0, 12.0])
        self.assertAlmostEqual(sum(q[0] for q in m.quarters.values()), 0.8)

    def test_the_prediction_is_made_once_from_the_time_before_the_order(self):
        m = tracker()
        m.past = spots.Past()
        calm = m.live.books.bids[SLUG].copy()
        # 4 hours with 1,000 at the best bid, then 2 hours as the book is now (96 there)
        m.live.books.bids[SLUG] = {"0.653": "1000", "0.652": "400", "0.64": "1000"}
        for i in range(240):
            m.past.sample(m.live, m.terms, self.T0 + 60 * i)
        m.live.books.bids[SLUG] = {"0.653": "96", "0.652": "400", "0.64": "1000"}
        for i in range(240, 360):
            m.past.sample(m.live, m.terms, self.T0 + 60 * i)
        t = self.T0 + 360 * 60
        m.take_orders([], t - 30)                                       # the server was up, with no order
        m.live.books.bids[SLUG] = calm                                  # the book with our 150 in it
        m.take_orders([self.order("a")], t)
        m.sample(t)
        pred = m.orders["a"]["pred"]
        thin = 2.5 * 150 / (246 + 400 * 0.5)
        thick = 2.5 * 150 / 1150
        self.assertAlmostEqual(pred["now"], thin, places=3)
        self.assertAlmostEqual(pred["1h"], thin, places=3)             # the last hour was all thin
        self.assertAlmostEqual(pred["6h"], (thick * 240 + thin * 119.5) / 359.5, places=2)
        self.assertFalse(m.orders["a"]["found"])
        m.live.books.bids[SLUG] = {"0.653": "5000"}
        m.sample(t + 20)
        self.assertEqual(m.orders["a"]["pred"], pred)                   # never rewritten

    def test_an_order_that_was_there_before_the_server_has_no_before(self):
        m = tracker()
        m.past = spots.Past()
        for i in range(60):
            m.past.sample(m.live, m.terms, self.T0 + 60 * i)
        m.take_orders([self.order("a")], self.T0 + 3600)                # the first read ever: found
        m.sample(self.T0 + 3600)
        self.assertEqual(sorted(m.orders["a"]["pred"]), ["now"])
        self.assertTrue(m.orders["a"]["found"])

    def test_each_way_of_predicting_is_graded_against_the_measurement(self):
        m = tracker()
        m.take_orders([], self.T0 - 30)
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        rate = m.orders["a"]["est_day"]
        m.orders["a"]["pred"].update({"1h": rate * 2, "6h": rate / 2})
        self.assertEqual(m.calibration()["now"]["n"], 0)                # under ten minutes: not graded
        for i in range(1, 46):
            m.take_orders([self.order("a")], self.T0 + 20 * i)
            m.sample(self.T0 + 20 * i)
        c = m.calibration()
        self.assertEqual((c["now"]["n"], c["now"]["ratio"]), (1, 1.0))
        self.assertEqual((c["1h"]["ratio"], c["6h"]["ratio"]), (0.5, 2.0))
        m.take_orders([], self.T0 + 920)                                # it left: still graded
        self.assertEqual(m.calibration()["now"]["n"], 1)
        self.assertEqual(len(m.done), 1)

    def test_the_first_24_hours_are_what_is_graded(self):
        """Owner, 2026-12-26: "This is clearly not well correlated"."""
        m = tracker()
        m.take_orders([], self.T0 - 30)
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        rec = m.orders["a"]
        rate, pool = rec["est_day"], m.terms.by_slug[SLUG]["side_pool"]
        rec["pred"].update({"6h": rate * 3})
        m._day_of(rec)
        want = rate * (1 - spots.CROWD * rate / pool)                   # the book now is the lower one
        self.assertAlmostEqual(rec["pred"]["day"], want, places=3)
        t = self.T0
        for _ in range(60):
            t += 60
            m.take_orders([self.order("a")], t)
            m.sample(t)
        c = m.calibration()["day"]
        self.assertEqual(c["n"], 1)
        self.assertAlmostEqual(c["ratio"], rate / want, places=2)
        self.assertAlmostEqual(c["miss"], 1 - want / rate, places=2)
        held = list(rec["first_day"])
        rec["life_s"] = 86400.0                                         # its second day: no more is added
        for _ in range(5):
            t += 60
            m.take_orders([self.order("a")], t)
            m.sample(t)
        self.assertEqual(rec["first_day"], held)
        m.take_orders([], t + 20)                                       # it left: its first day is still graded
        self.assertEqual(m.calibration()["day"]["n"], 1)

    def test_the_long_run_of_an_order_is_measured_after_two_days(self):
        m, t = tracker(), spots.SEEN_MS / 1000.0 + 5000
        m.take_orders([], t - 30)
        m.take_orders([self.order("a")], t)
        m.sample(t)
        rec = m.orders["a"]
        rec["pred"].update({"day": 1.0})

        def go(n):
            nonlocal t
            for _ in range(n):
                t += 60
                m.take_orders([self.order("a")], t)
                m.sample(t)
        go(3)
        self.assertNotIn("later", rec)
        self.assertEqual(m.fade(), spots.long_run())
        rec["life_s"], rec["first_day"][1] = 2 * 86400.0, 2.0
        go(10)
        self.assertAlmostEqual(rec["later"][1], 600.0)
        self.assertAlmostEqual(rec["later"][0], rec["est_day"] / 144, places=6)
        self.assertEqual(m.fade(), spots.long_run([(2.0 / 144, rec["later"][0])]))
        rec["first_ms"] = spots.SEEN_MS - 1                               # it is in the numbers of that week already
        self.assertEqual(m.fade(), spots.long_run())

    def test_an_order_from_before_the_first_day_was_kept(self):
        m = tracker()
        part = {"s": SLUG, "side": "bid", "price": .653, "qty": 10.0, "first_ms": 1, "pred": {"now": 1.0, "6h": .5}, "holds": False}
        m.done.append({**part, "id": "x", "life_s": 43200.0, "earned": .2})
        m.done.append({**part, "id": "y", "life_s": 200000.0, "earned": .2, "pred": dict(part["pred"])})      # its first day is not known
        c = m.calibration()["day"]
        day = spots.expected(1.0, .5, m.terms.by_slug[SLUG]["side_pool"])
        self.assertEqual(c["n"], 1)
        self.assertAlmostEqual(c["pred"], day / 2, places=3)
        # and what is learned from it: .2 measured, day / 2 predicted, for a part of the side of .5 / the pool
        part = .5 / m.terms.by_slug[SLUG]["side_pool"]
        self.assertEqual(m.learned(1000.0), spots.learn([(part, day / 2, .2)]))
        again = tracker()
        self.assertTrue(again.take_state(json.loads(json.dumps(m.state()))))
        self.assertEqual(again.learned(1000.0), m.learned(1000.0))

    def test_the_view_has_what_the_page_shows(self):
        m = tracker()
        m.take_orders([self.order("a")], self.T0)
        m.sample(self.T0)
        v = m.view(self.T0 + 5)
        o = v["orders"][0]
        self.assertEqual((o["name"], o["group"], o["side"], o["pays"]), ("Ohio, Republican", "States", "bid", True))
        self.assertEqual(o["exit_price"], 0.654)
        self.assertAlmostEqual(v["est_day"], o["est_day"])
        for k in ("pred", "life_s", "avg_day", "found"):
            self.assertIn(k, o)
        self.assertEqual(sorted(v["calibration"]), ["1h", "6h", "day", "now"])
        json.dumps(v)


class Page(unittest.IsolatedAsyncioTestCase):
    async def test_the_orders_are_never_served_without_a_key(self):
        lv = live.Live("b")
        view = lambda: {"orders": [{"id": "secret-order"}]}  # noqa: E731
        open_srv = await live.Server(lv, mine=view).start(0, "127.0.0.1")        # no password set
        try:
            code, _h, body = await get(open_srv.port, "/live/mine.json")
            self.assertEqual(code, 404)
            self.assertNotIn(b"secret-order", body)
        finally:
            await open_srv.close()
        srv = await live.Server(lv, password="pw", mine=view).start(0, "127.0.0.1")
        try:
            self.assertEqual((await get(srv.port, "/live/mine.json"))[0], 401)
            self.assertEqual((await get(srv.port, "/live/mine.json?key=no"))[0], 401)
            code, _h, body = await get(srv.port, "/live/mine.json", {"X-Dash-Key": "pw"})
            self.assertEqual((code, json.loads(body)["orders"][0]["id"]), (200, "secret-order"))
        finally:
            await srv.close()

    async def test_the_recorder_reads_the_orders_only_with_the_page_and_a_key(self):
        import websockets
        hits = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                hits.append((self.command, self.path.split("?")[0], bool(self.headers.get("X-PM-Signature"))))
                body = json.dumps({"orders": [row("o-1", "ORDER_INTENT_BUY_LONG", "0.3", "25", slug="m-0")],
                                   "rewards": [], "eof": True}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        stub = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        secret, public = test_keys()
        standin = StandIn(public)
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "markets.txt"), "w") as f:
            f.write("m-0\nm-1\n")
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        try:
            async with websockets.serve(standin.handler, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                env = {"RECORDER_REFILL": "0", "POLYMARKET_KEY_ID": "key-1", "POLYMARKET_SECRET_KEY": secret,
                       "RECORDER_DIR": os.path.join(tmp, "out"), "RECORDER_CHUNK_S": "1",
                       "RECORDER_REST_S": "0", "RECORDER_WS_URL": f"ws://127.0.0.1:{port}",
                       "RECORDER_MARKETS_FILE": os.path.join(tmp, "markets.txt"),
                       "RECORDER_HTTP_PORT": str(free), "RECORDER_TERMS": "0",
                       "RECORDER_TRADE_API": f"http://127.0.0.1:{stub.server_address[1]}",
                       "RECORDER_STATE_DIR": os.path.join(tmp, "state"), "DASH_PASSWORD": "pw"}
                with mock.patch.object(main, "RECONNECT_MIN_S", 0.2), \
                        mock.patch.object(main, "FIRST_STATUS_S", 0.5), \
                        mock.patch.object(main, "MINE_EVERY_S", 0.3), \
                        mock.patch.object(main, "say", lambda text: None):
                    runner = main.Runner(env=env)
                    task = asyncio.create_task(runner.run())
                    await asyncio.sleep(2.0)
                    code, _h, body = await get(free, "/live/mine.json", {"X-Dash-Key": "pw"})
                    none = (await get(free, "/live/mine.json"))[0]
                    wcode, _h, wbody = await get(free, "/widget.json")
                    runner.stop.set()
                    await asyncio.wait_for(task, timeout=20)
                    # without a page key the account is not read at all
                    before = len(hits)
                    runner2 = main.Runner(env={**{k: v for k, v in env.items() if k != "DASH_PASSWORD"},
                                               "RECORDER_WIDGET": "0"})
                    task2 = asyncio.create_task(runner2.run())
                    await asyncio.sleep(1.2)
                    wcode2 = (await get(free, "/widget.json"))[0]
                    runner2.stop.set()
                    await asyncio.wait_for(task2, timeout=20)
        finally:
            stub.shutdown()
            stub.server_close()
        d = json.loads(body)
        self.assertEqual((code, none), (200, 401))
        self.assertEqual([(o["id"], o["s"], o["side"], o["qty"]) for o in d["orders"]], [("o-1", "m-0", "bid", 25.0)])
        self.assertEqual(d["orders"][0]["why"], "the reward terms are not read yet")
        self.assertTrue(all(h[0] == "GET" and h[2] for h in hits))               # signed GETs only
        self.assertEqual({h[1] for h in hits}, {"/v1/orders/open", "/v1/incentives/earnings",
                                                "/v1/portfolio/activities", "/v1/portfolio/positions",
                                                "/v1/account/balances"})
        w = json.loads(wbody)
        self.assertEqual((wcode, wcode2), (200, 404))                              # no key; and the off switch
        self.assertEqual((w["mine"]["n_orders"], w["mine"]["orders"][0]["qty"]), (1, 25.0))
        self.assertNotIn(b"o-1", wbody)                                            # no order id
        self.assertIsNone(runner2.mine)
        self.assertEqual(len(hits), before)
        self.assertTrue(os.path.exists(os.path.join(tmp, "state", "mine.json")))  # saved at the stop


if __name__ == "__main__":
    unittest.main()
