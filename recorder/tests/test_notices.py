"""What he must see until he clears it (owner, 2026-12-21): an order that
filled, stopped earning, or is gone. And what he owns, on the first tab."""

import asyncio
import json
import os
import time
import unittest

from recorder import mine, notices, summary
from recorder.tests.test_live import get
from recorder.tests.test_mine import SLUG, TERM, tracker
from recorder.tests.test_orders import GOOD, SECRET, Whole, post

T0 = 1797811200.0
DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data")


def order(oid="a", price=0.653, qty=150.0, side="bid", slug=SLUG):
    return {"id": oid, "s": slug, "side": side, "price": price, "qty": qty, "intent": "BUY_LONG", "created": ""}


def trade(oid, qty, cum, of, at, n=1, price="0.653", intent="ORDER_INTENT_BUY_LONG", taker=False, slug=SLUG,
          other="ORDER_INTENT_UNDEFINED", left=None):
    """One row of the trade record, in the exchange's own shape."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + ".250000000Z"
    his = {"order": {"id": oid, "marketSlug": slug, "side": "ORDER_SIDE_BUY", "intent": intent, "quantity": of,
                     "price": {"value": price, "currency": "USD"}, "cumQuantity": cum,
                     "leavesQuantity": of - cum if left is None else left},
           "lastShares": f"{qty:.4f}", "lastPx": {"value": price, "currency": "USD"}, "transactTime": stamp}
    theirs = {"order": {"id": f"their-{oid}-{n}", "side": "ORDER_SIDE_SELL", "intent": other, "quantity": 9000,
                        "cumQuantity": 9000, "leavesQuantity": 0},
              "lastShares": f"{qty:.4f}", "lastPx": {"value": price, "currency": "USD"}, "transactTime": stamp}
    return {"type": "ACTIVITY_TYPE_TRADE",
            "trade": {"id": f"T-{oid}-{n}", "marketSlug": slug, "createTime": stamp, "isAggressor": taker,
                      "passiveExecution": theirs if taker else his, "aggressorExecution": his if taker else theirs}}


def kept(m):
    """The tracker of a new copy of the server, with the state of the old one."""
    new = tracker()
    assert new.take_state(json.loads(json.dumps(m.state())))
    return new


class Reading(unittest.TestCase):
    def test_his_side_of_each_real_trade(self):
        """The exchange's own answer of 2026-08-14: 60 trades, 42 of them
        with an intent on both sides."""
        with open(os.path.join(DATA, "probe_activities.json"), encoding="utf-8") as f:
            rows = [a for a in json.load(f)["activities"] if a.get("trade")]
        got = mine.fills_of(rows, set())
        self.assertEqual((len(rows), len(got)), (60, 60))
        for a, f in zip(rows, got):
            t = a["trade"]
            his = t["aggressorExecution" if t["isAggressor"] else "passiveExecution"]
            self.assertEqual(f["id"], his["order"]["id"])
            self.assertNotEqual(his["order"]["intent"], "ORDER_INTENT_UNDEFINED")
            self.assertEqual((f["qty"], f["s"]), (float(t["qtyDecimal"]), t["marketSlug"]))
            self.assertTrue(0 < f["price"] < 1 and f["cum"] >= f["qty"] and f["of"] >= f["cum"] and f["ms"] > 1.7e12)
            self.assertEqual(f["left"], his["order"]["leavesQuantity"])
        # an order known to be his decides, whatever the trade says
        t = rows[0]["trade"]
        other = t["passiveExecution" if t["isAggressor"] else "aggressorExecution"]["order"]["id"]
        self.assertEqual([f["id"] for f in mine.fills_of(rows[:1], {other})], [other])

    def test_what_is_not_a_trade_of_his_is_nothing(self):
        both = trade("a", 5, 5, 10, T0, other="ORDER_INTENT_BUY_SHORT")
        del both["trade"]["isAggressor"]
        for bad in ({}, {"trade": None}, {"trade": {}}, {"trade": {"passiveExecution": {}}}, trade("a", 0, 0, 10, T0), both):
            self.assertEqual(mine.fills_of([bad], set()), [])
        self.assertEqual(len(mine.fills_of([both], {"a"})), 1)

    def test_the_time_stamp(self):
        self.assertEqual(mine.when_ms("1970-01-01T00:00:01.788381279Z"), 1788)
        self.assertEqual((mine.when_ms("1970-01-01T00:00:01Z"), mine.when_ms(""), mine.when_ms(None), mine.when_ms("no")),
                         (1000, 0, 0, 0))

    def test_the_reads_are_signed_gets_and_stop_where_they_must(self):
        calls = []

        def fake(host, path, params):
            calls.append((path, dict(params)))
            if path == mine.POSITIONS_PATH:
                if "cursor" in params:
                    return {"positions": {"m-3": {"netPosition": "-80"}}, "eof": True}
                return {"positions": {"m-1": {"netPosition": "12", "netPositionDecimal": "12.5000"},
                                      "m-2": {"netPosition": "0", "netPositionDecimal": "0.0000"}}, "nextCursor": "c"}
            n = int(params.get("cursor") or 0)
            return {"activities": [trade("a", 1, 1, 9, T0 - 600 * n, n=n)], "nextCursor": str(n + 1)}
        acct = mine.Account(lambda m, p: {}, get=fake)
        self.assertEqual(acct.positions(), {"m-1": 12.5, "m-3": -80.0})
        calls.clear()
        self.assertEqual(len(acct.trades(int((T0 - 1100) * 1000))), 3)               # one page past the time asked for
        self.assertEqual(calls[0][1]["types"], ["ACTIVITY_TYPE_TRADE"])
        self.assertEqual(len(acct.trades(0)), mine.TRADE_PAGES)                      # and never without an end


class Filled(unittest.TestCase):
    def setUp(self):
        self.m, self.t = tracker(), T0
        self.m.take_trades([], T0 - 20)
        self.go([order("a")])

    def go(self, rows, trades=None, dt=20.0):
        """One pass of the loop, as main.mine_loop does it."""
        self.t += dt
        if self.m.trades_due(rows, self.t) and trades is not None:
            self.m.take_trades(trades, self.t)
        self.m.take_orders(rows, self.t)
        self.m.sample(self.t)

    def kinds(self):
        return [(e["kind"], e["qty"]) for e in self.m.events if e["kind"] != "found"]

    def news(self):
        return [(n["kind"], n["qty"], n.get("of")) for n in self.m.notice_rows()]

    def test_how_far_back_it_reads(self):
        new = tracker()
        self.assertEqual(new.trades_since(T0), int((T0 - 600) * 1000))               # a first start: ten minutes
        new.take_trades([], T0)
        self.assertEqual(new.trades_since(T0 + 9999), int((T0 - 600) * 1000))        # nothing seen yet: from there on
        new.take_trades([trade("z", 5, 5, 5, T0 + 5000)], T0 + 5010)
        self.assertEqual(new.trades_since(T0 + 9999), int((T0 + 5000.25 - 900) * 1000))

    def test_all_of_it_filled(self):
        self.go([], [trade("a", 150, 150, 150, self.t + 5)])
        self.assertEqual(self.kinds(), [("filled", 150.0)])                          # and not "left the list" beside it
        n = self.m.notice_rows()[0]
        self.assertEqual((n["kind"], n["name"], n["side"], n["price"], n["qty"], n["of"]),
                         ("filled", "Ohio, Republican", "bid", 0.653, 150.0, 150.0))
        self.assertEqual((n["exit_price"], n["exit_est_day"] > 0), (0.654, True))
        self.assertEqual(n["earned"], round(self.m.done[-1]["earned"], 6))
        self.assertGreater(n["earned"], 0)
        self.assertEqual((self.m.missing, self.m.changed_ago(SLUG, self.t) is not None), ({}, True))
        for _ in range(20):
            self.go([], [trade("a", 150, 150, 150, T0 + 25)])                        # the record names it at each read
        self.assertEqual((self.news(), len(self.kinds())), ([("filled", 150.0, 150.0)], 1))
        self.assertGreater([e for e in self.m.events if e["kind"] == "filled"][0]["earned"], 0)

    def test_a_part_and_then_the_rest(self):
        self.go([order("a", qty=90.0)], [trade("a", 60, 60, 150, self.t + 5)])
        self.assertEqual((self.kinds(), self.news()), ([("filled", 60.0)], [("filled", 60.0, 150.0)]))
        first = self.m.notice_rows()[0]
        self.go([], [trade("a", 90, 150, 150, self.t + 5, n=2), trade("a", 60, 60, 150, T0 + 25)])
        self.assertEqual((self.kinds(), self.news()), ([("filled", 150.0)], [("filled", 150.0, 150.0)]))
        again = self.m.notice_rows()[0]
        self.assertEqual(again["key"], first["key"])
        self.assertGreater(again["at"], first["at"])                                 # news: it comes back if he cleared it

    def test_many_small_trades_are_one_notice(self):
        rows = [trade("a", 1, i, 150, self.t + 1, n=i) for i in range(1, 151)][::-1]
        self.go([], rows)
        self.assertEqual((self.kinds(), self.news()), ([("filled", 150.0)], [("filled", 150.0, 150.0)]))

    def test_the_trade_record_is_late(self):
        self.go([], [])
        self.assertEqual((self.kinds(), self.news()), ([("left", 150.0)], []))
        self.assertTrue(self.m.trades_due([], self.t + 1))                           # it is read again at each pass
        self.go([], [])
        self.go([], [trade("a", 150, 150, 150, T0 + 21)])
        self.assertEqual((self.kinds(), self.news()), ([("filled", 150.0)], [("filled", 150.0, 150.0)]))
        self.assertFalse(self.m.trades_due([], self.t + 1))

    def test_the_trade_record_is_early(self):
        self.go([order("a")], [trade("a", 60, 60, 150, self.t + 5)], dt=61)          # the open list still shows all of it
        self.go([order("a", qty=90.0)], [])
        self.assertEqual((self.kinds(), self.news()), ([("filled", 60.0)], [("filled", 60.0, 150.0)]))
        self.go([], [trade("a", 90, 150, 150, self.t + 5, n=2)])
        self.assertEqual(self.kinds(), [("filled", 150.0)])

    def test_an_order_cut_by_the_exchange_is_a_change_and_no_fill(self):
        self.go([order("a", qty=80.0)], [])
        self.assertEqual((self.kinds(), self.news()), ([("changed", 80.0)], []))
        self.go([], [trade("a", 80, 80, 150, self.t + 5, left=0)])                   # and then all that was left of it filled
        self.assertEqual(self.news(), [("filled", 80.0, 80.0)])

    def test_what_filled_before_the_server_knew_him_is_no_news(self):
        m = tracker()
        m.take_trades([trade("new", 5, 5, 5, T0 - 300), trade("old", 5, 5, 5, T0 - 86400)], T0)
        self.assertEqual([(n["qty"], n["at"]) for n in m.notice_rows()], [(5.0, int((T0 - 300) * 1000) + 250)])

    def test_an_order_he_gave_to_trade_at_once_elsewhere_is_no_news(self):
        self.go([order("a")], [trade("x", 40, 40, 40, self.t + 5, taker=True)], dt=61)
        self.assertEqual((self.kinds(), self.news()), ([("filled", 40.0)], []))      # in the changes, not on the widget
        self.go([order("a")], [trade("y", 40, 40, 40, self.t + 5)], dt=61)           # one that rested for a moment is
        self.assertEqual(self.news(), [("filled", 40.0, 40.0)])

    def test_it_is_kept_through_a_restart_and_an_older_state_is_taken(self):
        self.go([], [trade("a", 150, 150, 150, self.t + 5)])
        kept = json.loads(json.dumps(self.m.state()))
        new = tracker()
        self.assertTrue(new.take_state(kept))
        self.assertEqual(new.notice_rows(), self.m.notice_rows())
        new.take_trades([trade("a", 150, 150, 150, T0 + 25)], self.t + 60)           # the same trade is not news again
        self.assertEqual(new.notice_rows(), self.m.notice_rows())
        older = {k: v for k, v in kept.items() if k in ("hours", "covered", "paid", "orders", "events", "done")}
        self.assertTrue(new.take_state(older))
        self.assertEqual((new.notice_rows(), new.fills, new.missing), ([], {}, {}))
        self.assertTrue(new.take_state({**kept, "notices": {"filled|a": {"at": "x"}, "what": 1, "gone|b": None}}))
        self.assertEqual(new.notice_rows(), [])


class Stopped(unittest.TestCase):
    def setUp(self):
        self.m, self.t = tracker(), T0
        self.m.take_trades([], T0)
        self.rows = [order("a")]
        self.pass_(10)

    def pass_(self, n=1, trades=()):
        for _ in range(n):
            self.t += 20
            if self.m.trades_due(self.rows, self.t):
                self.m.take_trades(list(trades), self.t)
            self.m.take_orders(self.rows, self.t)
            self.m.sample(self.t)

    def book(self, pays):
        self.m.live.books.asks[SLUG] = {"0.654": "50", "0.655": "700", "0.700": "900"} if pays else {"0.654": "50"}
        self.m.on_book(SLUG, self.t)

    def news(self):
        return [(n["kind"], n.get("why")) for n in self.m.notice_rows()]

    def test_after_five_minutes_and_away_by_itself(self):
        self.assertGreater(self.m.orders["a"]["paid_s"], 60)
        self.book(False)
        self.pass_(15)
        self.assertEqual(self.news(), [])                                            # under five minutes
        self.pass_(2)
        self.assertEqual(self.news(), [("stopped", "Asks are under the target")])
        n = self.m.notice_rows()[0]
        self.assertEqual((n["name"], n["side"], n["price"], n["qty"]), ("Ohio, Republican", "bid", 0.653, 150.0))
        self.pass_(100)
        self.assertEqual([x["at"] for x in self.m.notice_rows()], [n["at"]])         # one notice, not a new one each pass
        self.book(True)
        self.pass_()
        self.assertEqual(self.news(), [])                                            # it earns again: gone by itself
        self.book(False)
        self.pass_(17)
        self.assertGreater(self.m.notice_rows()[0]["at"], n["at"])                   # a second stop is news

    def test_one_that_never_earned_is_no_news(self):
        self.rows = [order("a"), order("b", price=0.52)]
        self.pass_(40)
        self.assertEqual((self.m.orders["b"]["why"], self.news()), ("the order is too far from the midpoint", []))

    def test_an_order_that_only_holds_its_side_is_never_not_earning(self):
        """Owner, 2026-12-22: the extra shares rest far from the midpoint. They earn nothing there, and that is no news."""
        self.rows = [order("a"), order("h", price=0.61, qty=700.0)]
        self.m.live.books.bids[SLUG] = {"0.653": "400", "0.61": "700"}
        self.m.on_book(SLUG, self.t)
        self.pass_(10)
        h = self.m.orders["h"]
        self.assertEqual((h["holds"], h["pays"], h["why"]), (True, True, f"it keeps the bid side at its {TERM['target']:g} shares"))
        self.assertLess(h["earned"], 1e-6)
        self.assertGreater(self.m.orders["a"]["est_day"], 0.1)                       # and the other one earns because of it
        row = next(o for o in self.m.view(self.t)["orders"] if o["id"] == "h")
        self.assertEqual((row["holds"], row["pays"]), (True, True))
        self.m.live.books.bids[SLUG] = {"0.653": "1400", "0.61": "700"}              # other people fill the side: it is not necessary now
        self.m.on_book(SLUG, self.t)
        self.pass_(40)
        self.assertEqual((h["pays"], h["why"], self.news()), (True, f"the bid side has its {TERM['target']:g} shares without it now, but other people can leave", []))
        self.book(False)                                                             # the asks are too small: the order that earned is news
        self.pass_(20)
        self.assertEqual((h["pays"], [n["price"] for n in self.m.notice_rows()]), (False, [0.653]))
        kept = json.loads(json.dumps(self.m.state()))                                # and it is still known after a deploy
        self.assertTrue(kept["orders"]["h"]["holds"])

    def test_an_order_that_the_price_left_behind_is_no_such_order(self):
        self.pass_(5)                                                                # it was at the best price when he placed it
        self.m.live.books.bids[SLUG] = {"0.653": "150", "0.670": "900"}
        self.m.live.books.asks[SLUG] = {"0.671": "900"}
        self.m.on_book(SLUG, self.t)
        self.pass_(20)
        self.assertEqual((self.m.orders["a"].get("holds"), self.news()), (False, [("stopped", "Better prices fill the target")]))

    def test_nothing_is_said_on_what_is_not_known(self):
        self.m.terms.by_slug.clear()
        self.m.terms.read_at = 0.0                                                   # the terms are not read yet
        self.pass_(40)
        self.assertEqual(self.news(), [])
        self.m.terms.by_slug[SLUG] = dict(TERM)
        self.book(False)
        for _ in range(40):                                                          # the feed is down
            self.t += 20
            self.m.sample(self.t, fresh=False)
        self.assertEqual(self.news(), [])
        self.m.terms.by_slug.clear()                                                 # the program is over
        self.m.terms.read_at = 5.0
        self.pass_(20)
        self.assertEqual(self.news(), [("stopped", "The reward program ended")])

    def test_it_goes_when_he_cancels_the_order_or_it_fills(self):
        self.book(False)
        self.pass_(17)
        self.assertEqual(len(self.news()), 1)
        self.m.cancel_sent("a", self.t)
        self.pass_()
        self.assertEqual(self.news(), [])
        self.rows = []
        self.pass_(20)
        self.assertEqual(self.news(), [])                                            # and his own cancel is never "gone"

    def test_an_order_the_exchange_took_off(self):
        self.rows = []
        self.pass_(9)
        self.assertEqual(self.news(), [])                                            # the trade record can be late
        self.pass_(1)
        self.assertEqual(self.news(), [("gone", None)])
        n = self.m.notice_rows()[0]
        self.assertEqual((n["qty"], n["at"]), (150.0, int((T0 + 220) * 1000)))       # the time it left
        self.pass_(1, [trade("a", 150, 150, 150, T0 + 215)])                         # later still: it did fill
        self.pass_(4, [trade("a", 150, 150, 150, T0 + 215)])
        self.assertEqual(self.news(), [("filled", None)])

    def test_an_order_the_list_leaves_out_for_a_read_goes_on_as_it_was(self):
        was = dict(self.m.orders["a"])
        self.rows = []
        self.pass_(1)
        self.assertEqual([e["kind"] for e in self.m.events], ["found", "left"])
        self.rows = [order("a")]
        self.pass_(30)
        a = self.m.orders["a"]
        self.assertEqual((self.news(), [e["kind"] for e in self.m.events], len(self.m.done)), ([], ["found"], 0))
        self.assertEqual((a["first_ms"], a["found"], a["est_at_place"]), (was["first_ms"], was["found"], was["est_at_place"]))
        self.assertGreater(a["earned"], was["earned"])
        self.assertAlmostEqual(a["life_s"], was["life_s"] + 30 * 20, delta=41)       # the time off the list is not measured

    def test_gone_goes_away_by_itself_when_the_order_is_back(self):
        self.rows = []
        self.pass_(12)
        self.assertEqual(self.news(), [("gone", None)])
        self.m = kept(self.m)                                                        # also through a restart
        self.rows = [order("a", qty=110)]
        self.pass_()
        self.assertEqual((self.news(), self.m.orders["a"]["qty"], len(self.m.done)), ([], 110.0, 0))
        self.assertGreater(self.m.orders["a"]["paid_s"], 60)

    def test_an_order_he_cancelled_stays_cancelled_when_the_list_shows_it_once_more(self):
        self.m.cancel_sent("a", self.t)
        for rows in ([], [order("a")], []):
            self.rows = rows
            self.pass_()
        self.assertEqual([e["kind"] for e in self.m.events], ["found", "cancelled"])
        self.pass_(15)
        self.assertEqual((self.news(), len(self.m.done)), ([], 1))

    def test_gone_only_if_it_earned_and_the_record_was_read(self):
        self.rows = [order("a"), order("b", price=0.52)]
        self.pass_(3)
        self.rows = [order("a")]
        self.pass_(20)
        self.assertEqual(self.news(), [])                                            # "b" never earned
        self.rows = []
        for _ in range(40):                                                          # the trade record cannot be read
            self.t += 20
            self.m.take_orders(self.rows, self.t)
            self.m.sample(self.t)
        self.assertEqual(self.news(), [])
        self.pass_()
        self.assertEqual(self.news(), [("gone", None)])


class Keeping(unittest.TestCase):
    REC = {"s": SLUG, "side": "bid", "price": 0.5, "qty": 10.0}

    def test_old_ones_go_and_the_newest_stay(self):
        n = notices.Notices()
        for i in range(80):
            n.put(f"o{i}", "filled", int((T0 + i) * 1000), self.REC)
        n.put("old", "gone", int((T0 - 40 * 86400) * 1000), self.REC)
        n.trim(T0 + 100)
        self.assertEqual((len(n.rows), n.get("o79", "filled") is not None, n.get("o0", "filled"), n.get("old", "gone")),
                         (notices.KEEP_N, True, None, None))
        self.assertEqual([x["at"] for x in n.view()], sorted((x["at"] for x in n.view()), reverse=True))

    def test_the_widget_gets_no_order_id_and_no_list_of_what_he_owns(self):
        m = tracker()
        m.take_trades([], T0)
        m.take_orders([order("SECRET-ORDER-ID")], T0 + 20)
        m.take_trades([trade("SECRET-ORDER-ID", 150, 150, 150, T0 + 30)], T0 + 40)
        m.take_positions({SLUG: 150.0, "another-market": 33.0}, T0 + 40)
        view = m.view(T0 + 60)
        self.assertEqual((view["own"][SLUG], view["own_at_ms"]), (150.0, int((T0 + 40) * 1000)))
        got = summary.build({}, [], view, set(), 1000, True)
        self.assertEqual(len(got["notices"]), 1)
        n = got["notices"][0]
        self.assertEqual({k: n[k] for k in ("kind", "name", "side", "price", "qty", "of")},
                         {"kind": "filled", "name": "Ohio, Republican", "side": "bid", "price": 0.653, "qty": 150.0, "of": 150.0})
        text = json.dumps(got)
        for word in ("SECRET", "another-market", '"own', "33.0", SLUG):
            self.assertNotIn(word, text)
        self.assertEqual(summary.build({}, [], None, set(), 1000, True)["notices"], [])


class Running(Whole):
    """The recorder as the server runs it: an order fills at the exchange,
    and the widget's data says so."""

    test_one_order_goes_out_and_comes_off = None
    test_turned_off_there_is_no_order_call = None

    async def test_a_fill_reaches_the_widget(self):
        async def during(port, ex):
            async def widget():
                _c, _h, body = await get(port, "/widget.json")
                return json.loads(body)
            _c, d = await post(port, "/live/order/review", b'{"slug":"m-0","side":"bid","price":"1","qty":"10"}', GOOD)
            _c, p = await post(port, "/live/order/place", json.dumps({"ticket": d["ticket"]}).encode(), GOOD)
            self.assertEqual(p["state"], "placed")
            await asyncio.sleep(0.8)
            self.assertEqual((await widget())["notices"], [])
            ex.fill(p["id"], 4)
            await asyncio.sleep(0.9)
            got = (await widget())["notices"]
            self.assertEqual([(n["kind"], n["name"], n["side"], n["price"], n["qty"], n["of"]) for n in got],
                             [("filled", "m-0", "bid", 0.01, 4.0, 10.0)])
            ex.fill(p["id"], 6)
            await asyncio.sleep(0.9)
            again = (await widget())["notices"]
            self.assertEqual([(n["key"], n["qty"], n["of"]) for n in again], [(got[0]["key"], 10.0, 10.0)])
            self.assertGreater(again[0]["at"], got[0]["at"])
            for _ in range(10):                     # the position is read at most once a second
                _c, _h, body = await get(port, "/live/mine.json", {"X-Dash-Key": "pw"})
                m = json.loads(body)
                if m["own"] == {"m-0": 10.0}:
                    break
                await asyncio.sleep(0.3)
            self.assertEqual((m["own"], m["orders"], [e["kind"] for e in m["events"]]), ({"m-0": 10.0}, [], ["filled", "placed"]))
            self.assertNotIn(p["id"], json.dumps(await widget()))
        ex, status = await self.run_it(during)
        self.assertEqual((ex.unsigned, {m for m, q, _b in ex.calls if q.startswith("/v1/portfolio")}), (0, {"GET"}))
        for word in ("m-0\", \"side", "filled", "0.01"):
            self.assertNotIn(word, status)                          # nothing of it in the public file

    async def test_the_trade_record_does_not_answer_for_a_time(self):
        async def during(port, ex):
            async def read(path, **head):
                _c, _h, body = await get(port, path, head or {"X-Dash-Key": "pw"})
                return json.loads(body)
            _c, d = await post(port, "/live/order/review", b'{"slug":"m-0","side":"bid","price":"1","qty":"10"}', GOOD)
            _c, p = await post(port, "/live/order/place", json.dumps({"ticket": d["ticket"]}).encode(), GOOD)
            await asyncio.sleep(0.8)
            ex.fail["/v1/portfolio/activities"] = ex.fail["/v1/portfolio/positions"] = 500
            ex.fill(p["id"], 10)
            await asyncio.sleep(0.9)
            m = await read("/live/mine.json")
            self.assertEqual((m["orders"], m["error"], [e["kind"] for e in m["events"]], m["notices"]),
                             ([], "", ["left", "placed"], []))                       # the open list is read all the same
            ex.fail.clear()
            await asyncio.sleep(0.9)
            m = await read("/live/mine.json")
            self.assertEqual(([e["kind"] for e in m["events"]], [n["kind"] for n in m["notices"]], m["own"]),
                             (["filled", "placed"], ["filled"], {"m-0": 10.0}))
        _ex, status = await self.run_it(during)
        self.assertIn("my orders, trades: RuntimeError: /v1/portfolio/activities: HTTP 500", status)
        self.assertEqual(status.count("my orders, trades"), 1)                       # said once, not at each pass

    async def test_the_first_tab_knows_his_orders_and_shares(self):
        from recorder import main
        r = main.Runner({"RECORDER_DIR": "/tmp/recorder-test-notices", "DASH_PASSWORD": "pw",
                         "POLYMARKET_KEY_ID": "k", "POLYMARKET_SECRET_KEY": SECRET})
        m = tracker()
        r.live, r.terms = m.live, m.terms
        rows = r.spots_view(100.0, 60.0)["rows"]
        self.assertTrue(rows and all("own" not in x and "my" not in x for x in rows))     # no key: nothing of the account
        r.mine = m
        r._spots_cache.clear()
        got = r.spots_view(100.0, 60.0)
        self.assertEqual((got["own_read"], got["rows"][0]["my"]), (False, []))
        m.take_orders([order("a"), order("b", price=0.7, qty=40, side="ask")], T0)
        m.take_positions({SLUG: -80.0}, T0)
        r._spots_cache.clear()
        got = r.spots_view(100.0, 60.0)
        self.assertEqual((got["own_read"], {(x["side"], x["own"]) for x in got["rows"]}), (True, {("bid", -80.0), ("ask", -80.0)}))
        self.assertEqual(got["rows"][0]["my"], [{"side": "bid", "price": 0.653, "qty": 150.0}, {"side": "ask", "price": 0.7, "qty": 40}])


if __name__ == "__main__":
    unittest.main()
