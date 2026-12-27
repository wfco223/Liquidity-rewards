"""Orders from the page (owner, 2026-12-21): the page key and nothing more
opens them; one review, one ticket, one order; a refusal, a lost answer
and a cut order are told apart; and nothing but his tap ever places or
cancels."""

import asyncio
import json
import os
import re
import threading
import time
import unittest
from unittest import mock

from recorder import core, live, main, mine, orders, spots
from recorder.tests.exchange import Exchange
from recorder.tests.test_live import get
from recorder.tests.test_recorder import book_frame, test_keys

HERE = main.HERE
OH = "pvwc-usp-oh-2028-11-07-dem"          # price step 0.1c
MK = "enwc-uspres-nom-dem-2028-markel"     # price step 1c
SECRET, PUBLIC = test_keys()


class Clock:
    """A clock that only a sleep moves: the waits take no real time."""

    def __init__(self):
        self.t = 1_797_900_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Near:
    """The running recorder, as a tap asks it."""

    def __init__(self, ex):
        self.ex, self.live_book = ex, True
        self.steps = {OH: 0.001, MK: 0.01}
        self.reward = {"program": True, "now": 1.5, "why": "", "avg": 1.4457, "min": 354.0, "expect": 1.3}
        self.known, self.ago, self.price = {}, None, None
        self.cancelled, self.taps, self.changes = [], [], 0

    def watched(self):
        return {OH, MK}

    def book(self, slug):
        if not self.live_book:
            return None
        b, a = self.ex.books[slug]
        return spots.levels_of(b, True), spots.levels_of(a, False)

    def step(self, slug):
        return self.steps.get(slug)

    def estimate(self, slug, side, price, qty, *old):
        return self.reward

    def market_of(self, oid):
        return self.known.get(oid, "")

    def changed_ago(self, slug):
        return self.ago

    def cancel_sent(self, oid):
        self.cancelled.append(oid)

    def paid(self, slug):
        return self.price

    def tapped(self, *a):
        self.taps.append(a)

    def changed(self):
        self.changes += 1


class Tap(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.ex = Exchange(PUBLIC, self.clock)
        self.ex.market(OH, [("0.330", 600), ("0.329", 500)], [("0.331", 700), ("0.340", 300)], step=0.001)
        self.ex.market(MK, [("0.03", 99000), ("0.02", 13.88), ("0.01", 12000)], [("0.04", 139000), ("0.05", 131000)],
                       step=0.01)
        url = self.ex.start()
        self.addCleanup(self.ex.stop)
        self.near = Near(self.ex)
        client = orders.TapClient("key-1", SECRET, url, url, clock=self.clock, sleep=self.clock.sleep)
        self.o = orders.Orders(client, self.near, clock=self.clock, sleep=self.clock.sleep)

    def review(self, slug=OH, side="bid", price="33", qty="100"):
        return self.o.handle("review", {"slug": slug, "side": side, "price": price, "qty": qty})

    def place(self, *a, **kw):
        d = self.review(*a, **kw)
        self.assertTrue(d["ok"], d)
        return self.o.handle("place", {"ticket": d["ticket"]})


class Review(Tap):
    def test_it_says_the_exact_order_and_sends_nothing(self):
        d = self.review()
        self.assertEqual((d["title"], d["market"]), ("Bid 100 shares at 33¢", "Ohio, Democrat (States)"))
        self.assertEqual(d["lines"], ["If all of it fills, you buy 100 shares for $33.00.",
                                      "Reward estimate: $1.3000 a day for the first 24 hours. The book now: $1.5000. "
                                      "The average of the last 6 hours: $1.4457."])
        self.assertEqual(d["notes"], [])
        self.assertEqual({m for m, _p, _b in self.ex.calls}, {"GET"})
        self.assertEqual(self.ex.unsigned, 0)

    def test_the_price_goes_to_the_markets_own_step_and_he_is_told(self):
        d = self.review(MK, "bid", "3.4", "100")
        self.assertEqual((d["price"], d["title"]), (0.03, "Bid 100 shares at 3¢"))
        self.assertIn("The price step of this market is 1¢, so the price is now 3¢.", d["notes"])
        d = self.review(MK, "ask", "4.4", "100")
        self.assertEqual(d["price"], 0.05)                          # an ask goes up, never down
        self.assertEqual(self.review(OH, "bid", "32.9")["notes"], [])  # a 0.1c market takes 32.9
        self.assertFalse(self.review(MK, "bid", "0.5")["ok"])       # under the lowest price there
        self.assertIn("1¢ to 99¢", self.review(MK, "bid", "0.5")["note"])

    def test_the_step_is_read_from_the_prices_when_the_record_cannot_be_read(self):
        self.ex.fail["/v1/market/slug/" + MK] = 404
        self.assertEqual(self.review(MK, "bid", "3.4")["price"], 0.03)
        self.near.steps = {}
        d = self.review(MK, "bid", "3")
        self.assertFalse(d["ok"])
        self.assertIn("could not be read", d["note"])

    def test_negative_risk_is_in_the_words_when_it_changes_the_money(self):
        first = lambda: self.review(side="ask", price="35")["lines"][0]  # noqa: E731
        for neg, says in (({"take": -50.0, "alone": 65.0}, "gives about $50.00 back to you."),
                          ({"take": 5.0, "alone": 65.0}, "takes about $5.00 of your free money, not $65.00."),
                          ({"take": 0.0, "alone": 65.0}, "takes none of your free money.")):
            self.near.negative = lambda *a, neg=neg: neg
            self.assertTrue(first().endswith("Negative risk: only one outcome here can win, so a fill " + says), first())
        self.near.negative = lambda *a: {"take": 65.0, "alone": 65.0}
        self.assertNotIn("Negative risk", first())

    def test_what_the_order_does_comes_from_what_he_holds(self):
        does = lambda **kw: self.review(**kw)["lines"][0]  # noqa: E731
        self.assertEqual(does(side="ask", price="35"),
                         "If all of it fills, you sell 100 shares that you do not hold (a short). "
                         "It takes up to $65.00 of your money.")
        self.ex.positions[OH] = 250.5
        self.assertEqual(does(side="ask", price="35"), "If all of it fills, you sell 100 of your 250.5 shares for $35.00.")
        self.ex.rest(OH, "ORDER_INTENT_SELL_LONG", "0.400", 200)      # 200 of them are offered already
        self.assertEqual(does(side="ask", price="36", qty="50.5"),
                         "If all of it fills, you sell 50.5 of your 250.5 shares for $18.18.")
        d = self.review(side="ask", price="35", qty="51")
        self.assertIn("that you do not hold (a short)", d["lines"][0])
        self.assertIn("You hold 250.5 shares here. To sell only these, use 50.5 shares or less.", d["notes"])
        self.ex.positions[OH] = -80
        self.assertEqual(does(side="bid", price="33", qty="80"),
                         "If all of it fills, you buy back 80 of the 80 shares that you are short, for $26.40.")
        d = self.review(side="bid", price="33", qty="81")
        self.assertEqual(d["lines"][0], "If all of it fills, you buy 81 shares for $26.73.")
        self.assertIn("You are short 80 shares here. To buy back only these, use 80 shares or less.", d["notes"])

    def test_an_order_of_an_unknown_kind_counts_as_offering_his_shares(self):
        self.ex.positions[OH] = 100
        self.ex.rest(OH, "ORDER_INTENT_SELL_LONG", "0.400", 60)
        self.ex.rows[-1]["intent_shown"] = "ORDER_INTENT_UNDEFINED"
        d = self.review(side="ask", price="35", qty="41")
        self.assertIn("that you do not hold (a short)", d["lines"][0])
        self.assertIn("You hold 100 shares here. To sell only these, use 40 shares or less.", d["notes"])
        self.ex.rows[-1]["intent_shown"] = "ORDER_INTENT_BUY_SHORT"      # a short of his: it offers none of the 100
        self.assertIn("you sell 41 of your 100 shares", self.review(side="ask", price="35", qty="41")["lines"][0])

    def test_an_order_that_would_trade_at_once_is_refused(self):
        for side, price in (("bid", "33.1"), ("bid", "50"), ("ask", "33"), ("ask", "1")):
            d = self.review(OH, side, price)
            self.assertFalse(d["ok"], (side, price))
            self.assertIn("would trade at once", d["note"])
        self.assertIn("the best ask is 33.1¢", self.review(OH, "bid", "33.1")["note"])

    def test_a_price_far_from_the_book_or_an_empty_side_is_pointed_out(self):
        self.ex.market(OH, [("0.280", 600)], [("0.350", 700)])
        self.assertEqual(self.review(OH, "bid", "29")["notes"], [])
        self.assertIn("Check your price: it is 6¢ better than the best bid (28¢).", self.review(OH, "bid", "34")["notes"])
        self.assertIn("Check your price: it is 5¢ better than the best ask (35¢).", self.review(OH, "ask", "30")["notes"])
        self.ex.market(OH, [("0.280", 600)], [])
        self.assertIn("There are no asks in this market now. Check your price.", self.review(OH, "bid", "28")["notes"])
        self.ex.market(OH, [], [])
        self.assertIn("There are no bids and no asks in this market now. Check your price.",
                      self.review(OH, "bid", "28")["notes"])

    def test_the_same_order_again_is_pointed_out(self):
        self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.330", 100)
        self.assertIn("You already have a bid for 100 shares at this price.", self.review()["notes"])
        self.assertEqual(self.review(price="32.9")["notes"], [])

    def test_more_than_his_money_is_pointed_out_and_not_refused(self):
        self.ex.power = 14.49
        d = self.review()
        self.assertTrue(d["ok"])
        self.assertIn("It takes more than your buying power ($14.49). The exchange can cut the order or refuse it.",
                      d["notes"])
        self.ex.fail["/v1/account/balances"] = 404                    # information, never a gate
        self.assertEqual((self.review()["ok"], self.review()["notes"]), (True, []))

    def test_an_order_that_earns_nothing_says_why(self):
        self.near.reward = {"program": True, "now": 0.0, "why": "orders at better prices fill the Target Size",
                            "avg": 0.2, "min": 48.0}
        d = self.review()
        self.assertIn("Reward estimate: $0.0000 a day for the first 24 hours. The book now: $0.0000. The average of the last 48 min: $0.2000.", d["lines"])
        self.assertIn("It earns nothing now: orders at better prices fill the Target Size.", d["notes"])
        self.near.reward = {"program": True, "now": 1.25, "why": "", "avg": None, "min": 0.0}
        self.assertIn("Reward estimate: $1.2500 a day for the first 24 hours. The book now: $1.2500.", self.review()["lines"])
        self.near.reward = {"program": False}
        self.assertIn("This market has no reward program now.", self.review()["lines"])
        self.near.reward = None
        self.assertEqual(len(self.review()["lines"]), 1)

    def test_an_order_that_only_fills_a_side_up_says_so(self):
        """The extra shares of the Recommended tab (owner, 2026-12-22): they rest far from the midpoint, where they only have to count."""
        self.near.reward = {"program": True, "now": 1e-15, "why": "", "avg": 0.0, "min": 360.0, "holds": True, "rare": True, "target": 500.0}
        d = self.review(OH, "bid", "28", "156")
        self.assertIn("It is far behind the best price, so it almost never fills, and it earns almost nothing itself. Its shares count for the 500 "
                      "that the bid side must have.", d["lines"])
        self.assertFalse([x for x in d["lines"] + d["notes"] if "Reward estimate" in x or "earns nothing now" in x])
        self.near.reward["rare"] = False                        # a 1-cent market: three steps behind, it fills now and then
        self.assertIn("so it seldom fills", " ".join(self.review(OH, "bid", "28", "156")["lines"]))

    def test_a_fill_moments_ago_is_pointed_out(self):
        self.near.ago = 20.0
        self.assertIn("An order of yours here filled or left 20 seconds ago. The exchange can be late with your position.",
                      self.review()["notes"])

    def test_what_is_not_an_order_is_refused_in_words(self):
        for kw in ({"side": "up"}, {"price": ""}, {"price": "abc"}, {"price": "3,3"}, {"price": "-3"}, {"price": "0"},
                   {"price": "100"}, {"price": "nan"}, {"price": "1e1"}, {"qty": ""}, {"qty": "0"}, {"qty": "0.001"},
                   {"qty": "-5"}, {"qty": "inf"}, {"qty": "20000.01"}, {"slug": ""}, {"slug": "some-other-market"},
                   {"slug": "cpi-december-2026"}, {"slug": "../orders"}):
            d = self.review(**kw)
            self.assertFalse(d["ok"], kw)
            self.assertNotIn("ticket", d)
            self.assertTrue(len(d["note"]) > 10, kw)
        self.assertEqual(self.review(qty="20000")["ok"], True)
        self.assertEqual(self.review(qty="12.349")["qty"], 12.34)     # never more than he typed

    def test_only_watched_markets_and_never_econ(self):
        for slug in ("pvwc-usp-xx-2028-11-07-dem", "cpi-december-2026"):
            self.ex.market(slug, [("0.330", 600)], [("0.400", 700)])
        self.near.watched = lambda: {OH, "cpi-december-2026"}
        for slug in ("pvwc-usp-xx-2028-11-07-dem", "cpi-december-2026"):
            d = self.review(slug=slug)
            self.assertEqual((d["ok"], d["note"]), (False, "This page does not place orders in this market."))
            self.assertFalse(self.o.desk.whitelist(slug))              # and the desk refuses it on its own
        self.assertEqual(self.ex.calls, [])
        self.assertTrue(self.o.desk.whitelist(OH))

    def test_a_fill_between_two_reads_never_leaves_shares_to_sell_twice(self):
        """His ask fills while the tap reads: the shares it sold must not
        read as free. (Orders first, then the position.)"""
        self.ex.positions[OH] = 100
        self.ex.rest(OH, "ORDER_INTENT_SELL_LONG", "0.350", 100)
        real, seen = self.ex.answer, []

        def answer(method, path, body):
            got = real(method, path, body)
            if path in ("/v1/orders/open", "/v1/portfolio/positions"):
                seen.append(path)
                if len(seen) == 1:                                     # it fills between the first read and the second
                    self.ex.rows[-1]["to"] = 0.0
                    self.ex.positions[OH] = 0
            return got
        self.ex.answer = answer
        d = self.review(side="ask", price="36")
        self.assertEqual(seen, ["/v1/orders/open", "/v1/portfolio/positions"])
        self.assertIn("that you do not hold (a short)", d["lines"][0])

    def test_a_closed_market_and_a_size_too_small_are_refused(self):
        self.ex.record[OH].update(status="MARKET_STATUS_CLOSED")
        self.assertIn("does not have this market open", self.review()["note"])
        self.o.markets.clear()
        self.ex.record[OH].update(status="MARKET_STATUS_OPEN", minimumTradeQty=1)
        self.assertIn("The smallest order in this market is 1 share.", self.review(qty="0.5")["note"])

    def test_a_failed_read_refuses_the_tap(self):
        for path in ("/v1/portfolio/positions", "/v1/orders/open"):
            self.ex.fail = {path: 500}
            d = self.review()
            self.assertFalse(d["ok"])
            self.assertEqual(d["note"], "The exchange could not be read (HTTP 500). Nothing was sent. Try again.")

    def test_the_public_book_stands_in_when_the_feed_is_not_sure(self):
        self.near.live_book = False
        self.assertTrue(self.review()["ok"])
        self.assertTrue(any(p.endswith("/book") for _m, p, _b in self.ex.calls))
        with mock.patch.object(self.near, "book", side_effect=TimeoutError):   # the recorder's loop is busy
            self.assertTrue(self.review()["ok"])
        self.ex.fail["/v1/markets/" + OH + "/book"] = 404
        self.assertFalse(self.review()["ok"])


class Place(Tap):
    def test_the_order_he_read_is_the_order_that_is_sent(self):
        d = self.place(MK, "bid", "3", "43.66")
        self.assertEqual((d["ok"], d["state"], d["final"]), (True, "placed", True))
        self.assertEqual(d["note"], "Placed: Bid 43.66 shares at 3¢. It rests in the book.")
        self.assertEqual(self.ex.placed(), [{
            "marketSlug": MK, "intent": "ORDER_INTENT_BUY_LONG", "type": "ORDER_TYPE_LIMIT",
            "price": {"value": "0.03", "currency": "USD"}, "quantity": 43.66,
            "tif": "TIME_IN_FORCE_GOOD_TILL_CANCEL", "participateDontInitiate": True}])      # post-only
        self.assertEqual((self.near.changes, self.near.taps), (1, []))
        self.assertEqual(self.ex.unsigned, 0)

    def test_each_kind_of_order_goes_out_as_itself(self):
        self.ex.positions[OH] = 60
        self.assertTrue(self.place(OH, "ask", "35", "60")["ok"])
        self.assertTrue(self.place(OH, "ask", "36", "60")["ok"])
        self.ex.positions[MK] = -30
        self.assertTrue(self.place(MK, "bid", "3", "30")["ok"])
        self.assertEqual([b["intent"] for b in self.ex.placed()],
                         ["ORDER_INTENT_SELL_LONG", "ORDER_INTENT_BUY_SHORT", "ORDER_INTENT_SELL_SHORT"])
        self.assertEqual([b["price"]["value"] for b in self.ex.placed()], ["0.35", "0.36", "0.03"])

    def test_one_ticket_is_one_order_however_often_it_is_sent(self):
        t = self.review()["ticket"]
        got = [self.o.handle("place", {"ticket": t}) for _ in range(5)]
        self.assertTrue(all(g == got[0] for g in got))
        self.assertEqual(len(self.ex.placed()), 1)

    def test_the_same_ticket_at_the_same_moment_is_one_order(self):
        t = self.review()["ticket"]
        real, inside, go = self.ex._place, threading.Event(), threading.Event()

        def slow(body):
            inside.set()
            go.wait(5)
            return real(body)
        self.ex._place = slow
        got = []
        first = threading.Thread(target=lambda: got.append(self.o.handle("place", {"ticket": t})))
        first.start()
        self.assertTrue(inside.wait(5))
        again = self.o.handle("place", {"ticket": t})                  # while the first is on its way
        self.assertEqual((again["ok"], again["state"], again.get("final")), (False, "sending", None))
        other = self.o.place("no-such-ticket")
        self.assertEqual(other["state"], "no_ticket")
        go.set()
        first.join(10)
        self.assertEqual(got[0]["state"], "placed")
        self.assertEqual(self.o.handle("place", {"ticket": t}), got[0])
        self.assertEqual(len(self.ex.placed()), 1)

    def test_a_second_order_waits_for_the_first(self):
        a, b = self.review()["ticket"], self.review(price="32.9")["ticket"]
        self.o.sending = True
        d = self.o.handle("place", {"ticket": b})
        self.assertEqual((d["ok"], d["state"], d.get("final")), (False, "wait", None))
        self.o.sending = False
        self.assertTrue(self.o.handle("place", {"ticket": b})["ok"])   # and its ticket is still good
        self.assertTrue(self.o.handle("place", {"ticket": a})["ok"])

    def test_an_old_review_and_an_unknown_one_send_nothing(self):
        t = self.review()["ticket"]
        self.clock.sleep(181)
        d = self.o.handle("place", {"ticket": t})
        self.assertEqual((d["state"], d["final"]), ("refused", True))
        self.assertIn("more than 3 minutes old", d["note"])
        for bad in ("", None, "x", t + "x"):
            d = self.o.handle("place", {"ticket": bad})
            self.assertEqual((d["ok"], d["state"], d.get("final")), (False, "no_ticket", None))
            self.assertNotIn("Nothing was sent", d["note"])            # another copy of the server can have sent it
        self.assertEqual(self.ex.placed(), [])

    def test_if_it_would_now_do_something_else_nothing_is_sent(self):
        self.ex.positions[OH] = 100
        t = self.review(side="ask", price="35")["ticket"]              # "you sell 100 of your 100 shares"
        self.ex.positions[OH] = 0                                      # sold somewhere else meanwhile
        d = self.o.handle("place", {"ticket": t})
        self.assertFalse(d["ok"])
        self.assertIn("Your position or your orders changed after the review. Nothing was sent.", d["note"])
        self.assertEqual(self.ex.placed(), [])

    def test_a_book_that_moved_through_the_price_sends_nothing(self):
        t = self.review(price="33")["ticket"]
        self.ex.market(OH, [("0.320", 600)], [("0.330", 700)])
        d = self.o.handle("place", {"ticket": t})
        self.assertFalse(d["ok"])
        self.assertIn("would trade at once, because the best ask is 33¢", d["note"])
        self.assertIn("Nothing was sent.", d["note"])
        self.assertEqual(self.ex.placed(), [])

    def test_the_list_shows_a_new_order_late(self):
        self.ex.new_lag = 4.0
        self.assertEqual(self.place()["state"], "placed")
        self.assertEqual(len(self.ex.placed()), 1)

    def test_an_order_cut_to_the_money_says_how_much_rests(self):
        self.ex.mode = "cut"
        d = self.place()
        self.assertEqual((d["ok"], d["state"]), (True, "part"))
        self.assertEqual(d["note"], "Placed, but only 50 of 100 shares rest. The exchange cut it, usually to the money "
                                    "that you have.")
        self.assertEqual(len(self.near.taps), 1)                       # kept in his list of changes, in words

    def test_a_part_or_all_of_it_filled_already(self):
        self.ex.mode = "part"
        d = self.place()
        self.assertEqual((d["state"], d["note"]), ("part", "Placed, but only 75 of 100 shares rest. 25 shares filled."))
        self.ex.mode = "fill"
        d = self.place(price="32.9")
        self.assertEqual((d["ok"], d["state"], d["note"]), (True, "filled", "Placed, and all of it filled already."))

    def test_a_refusal_is_a_refusal_and_the_side_stays_free(self):
        self.ex.mode = "refuse"
        d = self.place()
        self.assertEqual((d["ok"], d["state"]), (False, "refused"))
        self.assertEqual(d["note"], "The exchange refused the order (HTTP 400) and gave no reason. Nothing rests.")
        self.ex.mode = "ok"
        self.assertTrue(self.place()["ok"])                            # no wait after a clear no

    def test_an_address_taken_for_a_vpn_is_said_so(self):
        self.ex.mode = "vpn"
        d = self.place()
        self.assertEqual(d["state"], "refused")
        self.assertIn("takes the address of this server for a VPN. Deploy the app again in DigitalOcean", d["note"])
        self.assertEqual(self.ex.rows, [])

    def test_an_order_thrown_out_after_it_was_taken(self):
        self.ex.mode = "reject"
        d = self.place()
        self.assertEqual((d["ok"], d["state"]), (False, "refused"))
        self.assertIn("The exchange took the order and then removed it.", d["note"])

    def test_no_answer_but_the_order_rests(self):
        self.ex.new_lag = 4.0
        for mode in ("silent", "garbled"):
            self.ex.mode = mode
            d = self.place(price="33" if mode == "silent" else "32.9")
            self.assertEqual((d["ok"], d["state"]), (True, "placed"), mode)
            self.assertIn("gave no clear answer, but the order rests", d["note"])
        self.assertEqual(len(self.ex.placed()), 2)                     # never sent again

    def test_no_answer_and_no_order_holds_the_side_for_a_minute(self):
        for mode in ("lost", "busy", "hidden"):
            self.ex.mode = mode
            d = self.place(MK, "bid", "3", "10") if mode == "hidden" else self.place(
                OH, "bid" if mode == "lost" else "ask", "33" if mode == "lost" else "35")
            self.assertEqual((d["ok"], d["state"]), (False, "unknown"), mode)
            self.assertIn("The order can still appear. Look at My orders in one minute", d["note"])
        self.ex.mode = "ok"
        n = len(self.ex.placed())
        d = self.place()
        self.assertEqual(d["state"], "refused")
        self.assertIn("got no clear answer", d["note"])
        self.assertEqual(len(self.ex.placed()), n)
        self.clock.sleep(61)
        self.assertTrue(self.place()["ok"])

    def test_a_fault_of_our_own_is_not_called_a_refusal(self):
        t = self.review()["ticket"]
        with mock.patch.object(self.o, "_look", side_effect=lambda s: (_ for _ in ()).throw(KeyboardInterrupt)):
            with self.assertRaises(KeyboardInterrupt):
                self.o.place(t)
        t = self.review()["ticket"]
        with mock.patch.object(self.o, "_plan", side_effect=RuntimeError("bug")):
            d = self.o.place(t)
        self.assertEqual((d["state"], d["final"]), ("unknown", True))
        self.assertFalse(self.o.sending)                               # and the next tap is not blocked


class Cancel(Tap):
    def test_a_cancel_takes_one_order_off(self):
        oid = self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.330", 100)
        other = self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.329", 100)
        d = self.o.handle("cancel", {"id": oid})
        self.assertEqual((d["ok"], d["state"], d["note"]), (True, "cancelled", "Cancelled."))
        self.assertEqual(self.ex.cancels(), [f"/v1/order/{oid}/cancel"])
        self.assertEqual(self.near.cancelled, [oid])                   # the tracker measures it no more
        self.assertEqual([r["id"] for r in self.ex.answer("GET", "/v1/orders/open", None)[1]["orders"]], [other])

    def test_the_tracker_knows_the_market_so_the_list_is_not_needed_first(self):
        oid = self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.330", 100)
        self.near.known[oid] = OH
        self.assertTrue(self.o.handle("cancel", {"id": oid})["ok"])
        self.assertEqual(self.ex.calls[0][0], "POST")

    def test_an_order_the_exchange_still_lists_is_said_so(self):
        self.ex.gone_lag = 120.0
        oid = self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.330", 100)
        d = self.o.handle("cancel", {"id": oid})
        self.assertEqual((d["ok"], d["state"]), (True, "cancel_sent"))
        self.assertIn("it still lists the order", d["note"])

    def test_an_order_that_is_not_there(self):
        for oid in ("", None, "nope", "../orders", "x/modify"):
            d = self.o.handle("cancel", {"id": oid})
            self.assertFalse(d["ok"])
            self.assertIn("not on your open list", d["note"])
        self.assertEqual(self.ex.cancels(), [])

    def test_a_refused_and_a_lost_cancel_are_told_apart(self):
        oid = self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.330", 100)
        self.ex.cancel_mode = "refuse"
        d = self.o.handle("cancel", {"id": oid})
        self.assertEqual(d["note"], "The exchange refused the cancel (HTTP 400) and gave no reason. The order still rests.")
        self.ex.cancel_mode = "lost"
        self.assertEqual(self.o.handle("cancel", {"id": oid})["state"], "unknown")
        self.assertEqual(self.near.cancelled, [])                      # still measured: it still rests
        self.ex.cancel_mode = "silent"
        d = self.o.handle("cancel", {"id": oid})
        self.assertEqual((d["ok"], d["state"]), (True, "gone"))

    def test_shares_of_a_cancelled_ask_are_not_offered_again_while_it_is_listed(self):
        self.ex.positions[OH] = 100
        oid = self.ex.rest(OH, "ORDER_INTENT_SELL_LONG", "0.400", 100)
        self.ex.gone_lag = 60.0
        self.o.handle("cancel", {"id": oid})
        d = self.review(side="ask", price="35")
        self.assertFalse(d["ok"])
        self.assertEqual(d["note"], "Your cancel is not complete: the exchange still lists your order for 100 shares at "
                                    "40¢. Try again in one minute.")
        self.clock.sleep(61)
        self.assertEqual(self.review(side="ask", price="35")["lines"][0],
                         "If all of it fills, you sell 100 of your 100 shares for $35.00.")


class Guard(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.g = live.KeyGuard("pw", clock=lambda: self.t)

    def ask(self, ip, *given):
        return self.g.check({"do-connecting-ip": ip} if ip else {}, *given)

    def test_the_key_opens_and_nothing_else_does(self):
        self.assertEqual([self.ask("1.2.3.4", *k) for k in (("pw",), ("", "pw"), ("x", "pw"), ("",), (), ("Pw",), ("pw ",))],
                         [200, 200, 200, 401, 401, 401, 401])
        self.assertEqual(live.KeyGuard("").check({}, ""), 200)         # no key set: the page is open (and takes no order)

    def test_ten_wrong_keys_and_the_address_waits_until_the_first_is_ten_minutes_old(self):
        for i in range(10):
            self.assertEqual(self.ask("1.2.3.4", "guess"), 401)
            self.t += 10
        self.assertEqual((self.ask("1.2.3.4", "guess"), self.ask("1.2.3.4", "pw")), (429, 429))
        self.assertEqual((self.ask("1.2.3.5", "pw"), self.ask("", "pw")), (200, 200))
        self.t = 1000.0 + 599
        self.assertEqual(self.ask("1.2.3.4", "pw"), 429)
        self.t = 1000.0 + 601
        self.assertEqual(self.ask("1.2.3.4", "pw"), 200)
        self.assertEqual((self.ask("1.2.3.4", "guess"), self.ask("1.2.3.4", "guess")), (401, 429))      # one more, then wait

    def test_a_page_with_no_key_yet_is_not_a_guess(self):
        for _ in range(30):
            self.assertEqual(self.ask("1.2.3.4", ""), 401)
        self.assertEqual(self.ask("1.2.3.4", "pw"), 200)

    def test_with_no_address_given_nobody_is_locked_out(self):
        for ip in ("", "not an address"):
            for _ in range(30):
                self.assertEqual(self.ask(ip, "guess"), 401)
            self.assertEqual(self.ask(ip, "pw"), 200)
        self.assertEqual(self.g.wrong, {})

    def test_one_line_is_one_sender_and_the_memory_has_an_end(self):
        for i in range(10):
            self.ask(f"2001:db8:1:2::{i + 1:x}", "guess")
        self.assertEqual((self.ask("2001:db8:1:2::ffff", "pw"), self.ask("2001:db8:1:3::1", "pw")), (429, 200))
        for i in range(2500):
            self.ask(f"10.{i // 250}.{i % 250}.1", "guess")
        self.assertEqual(len(self.g.wrong), live.WRONG_KEEP)


async def post(port, path, body=b"{}", headers=None, chunked=False):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = {"Content-Type": "application/json", **(headers or {})}
    if chunked:
        head["Transfer-Encoding"] = "chunked"
        body = b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in (body[:5], body[5:]) if p) + b"0\r\n\r\n"
    else:
        head.setdefault("Content-Length", str(len(body)))
    writer.write((f"POST {path} HTTP/1.1\r\nHost: x\r\n"
                  + "".join(f"{k}: {v}\r\n" for k, v in head.items()) + "\r\n").encode() + body)
    await writer.drain()
    raw = await asyncio.wait_for(reader.read(), timeout=8)
    writer.close()
    h, _, b = raw.partition(b"\r\n\r\n")
    return int(h.split(b" ")[1]), json.loads(b) if b[:1] == b"{" else b


GOOD = {"X-Dash-Key": "pw", "X-Reprice": "1"}


class Move(Tap):
    """An order of his, the same shares at another price (the Recommended
    tab, 2026-12-22). He never has two orders by it, and never none by
    surprise; shares that he sells are never offered two times."""

    def setUp(self):
        super().setUp()
        self.old = self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.325", 100)
        self.ex.books[OH][0]["0.325"] = "100"

    def look(self, price="33", oid=None):
        return self.o.handle("review", {"move": oid or self.old, "price": price})

    def move(self, price="33", oid=None):
        d = self.look(price, oid)
        self.assertTrue(d["ok"], d)
        return self.o.handle("place", {"ticket": d["ticket"]})

    def resting(self):
        """His orders that the exchange has, whatever its list still shows."""
        return [(o["intent"][13:], float(o["price"]), o["left"]) for o in self.ex.rows
                if o["left"] > 0 and o["to"] >= 9e18 and o["state"] in ("ORDER_STATE_NEW", "ORDER_STATE_PARTIALLY_FILLED")]

    def sent(self):
        return ["cancel" if p.endswith("/cancel") else "place" for m, p, _b in self.ex.calls if m == "POST"]

    def test_the_review_says_the_order_of_things_and_sends_nothing(self):
        asked = []
        self.near.estimate = lambda *a: asked.append(a) or self.near.reward
        d = self.look()
        self.assertEqual((d["title"], d["go"], d["side"], d["price"], d["qty"]),
                         ("Move the bid for 100 shares from 32.5¢ to 33¢", "Move order", "bid", .33, 100.0))
        self.assertEqual(d["lines"], ["Reward estimate: $1.3000 a day for the first 24 hours. The book now: $1.5000. "
                                      "The average of the last 6 hours: $1.4457.",
                                      "If all of it fills, you buy 100 shares for $33.00.",
                                      "The new order goes first. The old one is cancelled when the new one rests."])
        self.assertEqual(asked, [(OH, "bid", .33, 100.0, .325, 100.0)])       # the book is taken without the old order
        self.assertEqual((self.sent(), d["notes"]), ([], []))

    def test_the_new_order_goes_first_and_the_old_one_off_when_it_rests(self):
        d = self.move()
        self.assertEqual((d["ok"], d["state"], d["note"]), (True, "moved", "Moved: Bid 100 shares at 33¢. The old order is cancelled."))
        self.assertEqual(self.sent(), ["place", "cancel"])
        self.assertEqual(self.resting(), [("BUY_LONG", .33, 100.0)])
        self.assertTrue(self.ex.placed()[0]["participateDontInitiate"])
        self.assertEqual((self.near.cancelled, self.near.taps), ([self.old], []))       # the tracker is told
        self.assertEqual(self.ex.unsigned, 0)

    def test_the_same_tap_again_is_the_same_answer(self):
        t = self.look()["ticket"]
        a, b = self.o.handle("place", {"ticket": t}), self.o.handle("place", {"ticket": t})
        self.assertEqual((a, self.sent()), (b, ["place", "cancel"]))

    def test_what_is_refused(self):
        for price, want in (("33.1", "would trade at once"), ("32.5", "The order is at 32.5¢ already."), ("0", "more than 0¢"),
                            ("x", "more than 0¢")):
            d = self.look(price)
            self.assertFalse(d["ok"], price)
            self.assertIn(want, d["note"])
        self.assertIn("not on your open list", self.look(oid="ABC")["note"])
        self.near.known["ABC"] = "a-market-that-is-not-watched"
        self.assertIn("does not place orders in this market", self.look(oid="ABC")["note"])
        self.assertEqual(self.sent(), [])

    def test_the_old_order_changed_after_the_review(self):
        t = self.look()["ticket"]
        self.ex.fill(self.old, 40)
        d = self.o.handle("place", {"ticket": t})
        self.assertEqual((d["ok"], d["note"]), (False, "A part of the old order filled after the review. Nothing was sent. Look at it again."))
        t = self.look()["ticket"]
        self.ex.fill(self.old, 60)
        self.assertIn("it filled, or it was cancelled. Nothing was sent.", self.o.handle("place", {"ticket": t})["note"])
        self.assertEqual(self.sent(), [])

    def test_a_refused_new_order_leaves_the_old_one(self):
        for mode, want in (("refuse", "gave no reason. The old order still rests."), ("vpn", "The old order still rests.")):
            self.ex.mode = mode
            d = self.move()
            self.assertEqual((d["ok"], d["state"]), (False, "refused"), d)
            self.assertIn(want, d["note"])
        self.assertEqual((self.resting(), self.ex.cancels()), ([("BUY_LONG", .325, 100)], []))

    def test_a_new_order_that_is_cut_to_the_money_comes_off_again(self):
        self.ex.mode = "cut"
        d = self.move()
        self.assertEqual((d["ok"], d["state"]), (False, "refused"))
        self.assertIn("cut the new order to 50 shares", d["note"])
        self.assertIn("It is cancelled again, and the old order still rests.", d["note"])
        self.assertEqual(self.resting(), [("BUY_LONG", .325, 100)])

    def test_a_new_order_that_fills_at_once_or_in_part(self):
        self.ex.mode = "part"
        d = self.move()
        self.assertEqual((d["ok"], d["state"]), (True, "moved"), d)
        self.assertEqual(d["note"], "Placed, but only 75 of 100 shares rest. 25 shares filled. The old order is cancelled.")
        self.assertEqual(self.resting(), [("BUY_LONG", .33, 75.0)])
        self.ex.mode, oid = "fill", self.ex.rows[-1]["id"]
        d = self.move("32.9", oid)
        self.assertIn("all of it filled already. The old order is cancelled.", d["note"])
        self.assertEqual(self.resting(), [])

    def test_a_lost_answer(self):
        self.ex.mode = "lost"                                   # it never arrived: nobody knows, so the old one stays
        d = self.move()
        self.assertEqual((d["ok"], d["state"]), (False, "unknown"))
        self.assertTrue(d["note"].endswith("The old order was not cancelled."), d["note"])
        self.assertEqual((self.resting(), self.ex.cancels()), ([("BUY_LONG", .325, 100)], []))
        self.clock.t += 61
        self.ex.mode = "silent"                                 # it arrived, and it is found on the list
        d = self.move()
        self.assertEqual((d["ok"], d["state"]), (True, "moved"), d)
        self.assertEqual(self.resting(), [("BUY_LONG", .33, 100.0)])

    def test_the_old_order_does_not_come_off(self):
        self.ex.cancel_mode = "refuse"
        d = self.move()
        self.assertEqual((d["ok"], d["state"]), (False, "unknown"))
        self.assertIn("The new order is in: Bid 100 shares at 33¢. But the old order was not cancelled, so both can rest now.", d["note"])
        self.ex.cancel_mode, self.ex.gone_lag = "ok", 300.0
        d = self.move("32.9", self.old)
        self.assertEqual((d["ok"], d["state"]), (True, "cancel_sent"))
        self.assertIn("it still lists it. Look again in one minute.", d["note"])
        self.assertIn("not on your open list", self.look("33")["note"])         # and it is not moved a second time

    def shares(self, qty=80, intent="ORDER_INTENT_SELL_LONG"):
        """He holds shares, and an exit order offers all of them."""
        self.ex.positions[OH] = qty
        self.ex.books[OH][1]["0.345"] = str(qty)
        return self.ex.rest(OH, intent, "0.345", qty)

    def test_shares_that_he_sells_are_never_offered_two_times(self):
        oid = self.shares()
        d = self.look("33.1", oid)
        self.assertEqual(d["lines"][1:], ["If all of it fills, you sell 80 of your 80 shares for $26.48.",
                                          "The old order is cancelled first, so that your shares are never offered two times. Then the new one goes."])
        d = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertEqual((d["ok"], d["state"]), (True, "moved"), d)
        self.assertEqual(self.sent(), ["cancel", "place"])
        self.assertEqual(self.resting(), [("BUY_LONG", .325, 100), ("SELL_LONG", .331, 80.0)])
        old, new = (o for o in self.ex.rows if o["intent"].endswith("SELL_LONG"))
        self.assertLessEqual(old["to"], new["from"])             # at no time did the two rest together

    def test_a_cover_of_a_short_moves_the_same_way(self):
        self.ex.positions[OH] = -60
        self.ex.books[OH][0]["0.320"] = "60"
        oid = self.ex.rest(OH, "ORDER_INTENT_SELL_SHORT", "0.320", 60)
        d = self.move("33", oid)
        self.assertEqual((d["state"], self.sent(), self.ex.placed()[0]["intent"]), ("moved", ["cancel", "place"], "ORDER_INTENT_SELL_SHORT"))

    def test_an_exit_order_that_does_not_come_off_is_not_followed(self):
        oid = self.shares()
        self.ex.gone_lag = 300.0
        d = self.move("33.1", oid)
        self.assertEqual((d["ok"], d["state"]), (True, "cancel_sent"))
        self.assertIn("it still lists it. The new order was not sent. Rest it from the Shares tab in one minute.", d["note"])
        self.ex.gone_lag, self.ex.cancel_mode = 0.0, "refuse"
        self.clock.t += 700
        oid = self.shares()
        d = self.move("33.1", oid)
        self.assertFalse(d["ok"])
        self.assertIn("The order still rests. The new order was not sent.", d["note"])
        self.assertEqual(self.ex.placed(), [])

    def test_an_exit_order_that_fills_on_the_way_is_not_followed(self):
        oid, real = self.shares(), self.ex._cancel

        def fills_first(i, body):
            self.ex.fill(i, 30)
            return real(i, body)
        d = self.look("33.1", oid)
        self.ex._cancel = fills_first
        d = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertEqual((d["ok"], self.ex.placed()), (False, []))
        self.assertIn("a part of it can have filled. The new order was not sent. Look at the Shares tab.", d["note"])

    def test_an_exit_order_whose_new_price_is_refused(self):
        oid = self.shares()
        d = self.look("33.1", oid)
        self.ex.mode = "refuse"
        d = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertFalse(d["ok"])
        self.assertIn("The old order is cancelled, so these shares have no order now. Look at the Shares tab.", d["note"])


class Serving(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.srv = await self.server(lambda op, body: self.calls.append((op, body)) or {"ok": True, "op": op})

    async def server(self, handler, password="pw"):
        srv = await live.Server(live.Live("b"), password=password, orders=handler).start(0, "127.0.0.1")
        self.addAsyncCleanup(srv.close)
        return srv

    async def test_the_calls_are_not_there_unless_they_are_on(self):
        for handler, password in ((None, "pw"), (lambda *a: {"ok": True}, "")):       # off, or a page with no key
            srv = await self.server(handler, password)
            got = await post(srv.port, "/live/order/place", headers={**GOOD, "X-Dash-Key": password})
            self.assertEqual((got[0], got[1]["ok"], got[1]["note"]), (404, False, "Orders from this page are off."))

    async def test_the_page_key_is_needed_only_in_its_header_and_is_enough(self):
        p, body = self.srv.port, b'{"ticket":"t"}'
        for headers, code in (({}, 401), ({"X-Reprice": "1"}, 401), ({**GOOD, "X-Dash-Key": "no"}, 401),
                              ({**GOOD, "X-Dash-Key": "PW"}, 401), ({"X-Dash-Key": "pw"}, 400)):
            got = await post(p, "/live/order/place", body, headers)
            self.assertEqual((got[0], got[1]["ok"], got[1]["state"]), (code, False, "refused"), headers)
        self.assertEqual((await post(p, "/live/order/place", body, {"X-Reprice": "1"}))[1]["note"],
                         "The page key is not correct. Nothing was sent.")
        self.assertEqual((await post(p, "/live/order/place?key=pw", body, {"X-Reprice": "1"}))[0], 401)
        self.assertEqual(self.calls, [])
        self.assertEqual(await post(p, "/live/order/place", body, GOOD), (200, {"ok": True, "op": "place"}))
        self.assertEqual(self.calls, [("place", {"ticket": "t"})])

    async def test_a_get_or_another_path_never_reaches_an_order(self):
        p = self.srv.port
        for path in ("/live/order/place", "/live/order/cancel", "/live/order/review"):
            self.assertEqual((await get(p, path, GOOD))[0], 404)
        self.assertEqual((await post(p, "/live/mine.json", headers=GOOD))[0], 405)
        self.assertEqual((await post(p, "/live/order/modify", headers=GOOD))[0], 404)
        self.assertEqual((await post(p, "/live/order/", headers=GOOD))[0], 404)
        self.assertEqual(self.calls, [])

    async def test_a_body_in_one_piece_or_in_chunks_and_nothing_else(self):
        p, body = self.srv.port, b'{"id":"abc"}'
        self.assertEqual((await post(p, "/live/order/cancel", body, GOOD, chunked=True))[1]["ok"], True)
        self.assertEqual(self.calls, [("cancel", {"id": "abc"})])
        for bad in (b"[1]", b"not json", b"", b'"x"'):
            self.assertEqual((await post(p, "/live/order/cancel", bad, GOOD))[0], 400)
        self.assertEqual((await post(p, "/live/order/cancel", b'{"id":"' + b"a" * 3000 + b'"}', GOOD))[0], 400)
        self.assertEqual((await post(p, "/live/order/cancel", body, {**GOOD, "Content-Length": "x"}))[0], 400)
        self.assertEqual(len(self.calls), 1)

    async def test_a_stranger_who_guesses_the_key_must_wait_and_nobody_else(self):
        p, him, me = self.srv.port, {"do-connecting-ip": "203.0.113.9"}, {"do-connecting-ip": "198.51.100.4"}
        for i in range(live.WRONG_KEYS):                               # on any of the ways in, together
            path = ("/live/data.json", "/live/mine.json", "/live/spots.json?key=guess")[i % 3]
            self.srv.his["/live/mine.json"] = lambda: {}
            self.assertEqual((await get(p, path, {**him, "X-Dash-Key": "guess"}))[0], 401)
        self.assertEqual((await get(p, "/live/data.json", {**him, "X-Dash-Key": "pw"}))[0], 429)       # right or not
        code, got = await post(p, "/live/order/place", headers={**GOOD, **him})
        self.assertEqual((code, got["ok"]), (429, False))
        self.assertIn("Too many wrong keys. Wait ten minutes", got["note"])
        self.assertEqual(self.calls, [])
        self.assertEqual((await post(p, "/live/order/place", headers={**GOOD, **me}))[0], 200)         # the owner goes on
        self.assertEqual((await get(p, "/live/data.json", {**me, "X-Dash-Key": "pw"}))[0], 200)
        self.srv.guard.clock = lambda: time.time() + 601
        self.assertEqual((await get(p, "/live/data.json", {**him, "X-Dash-Key": "pw"}))[0], 200)

    async def test_a_slow_exchange_is_answered_and_the_order_goes_on(self):
        done, go = [], threading.Event()

        def slow(op, body):
            go.wait(5)
            done.append(op)
            return {"ok": True}
        srv = await self.server(slow)
        with mock.patch.object(live, "ORDER_WAIT_S", 0.1):
            _c, place = await post(srv.port, "/live/order/place", headers=GOOD)
            _c, review = await post(srv.port, "/live/order/review", headers=GOOD)
            _c, cancel = await post(srv.port, "/live/order/cancel", headers=GOOD)
        self.assertEqual((place["ok"], place["state"]), (False, "sending"))
        self.assertIn("Nothing was sent", review["note"])
        self.assertEqual(cancel["state"], "unknown")
        go.set()
        for _ in range(50):
            if len(done) == 3:
                break
            await asyncio.sleep(0.05)
        self.assertEqual(sorted(done), ["cancel", "place", "review"])

    async def test_a_fault_is_said_and_not_called_a_success(self):
        def broken(op, body):
            raise RuntimeError("secret detail")
        srv = await self.server(broken)
        code, got = await post(srv.port, "/live/order/place", headers=GOOD)
        self.assertEqual((code, got["ok"], got["state"]), (200, False, "unknown"))
        self.assertNotIn("secret detail", json.dumps(got))

    async def test_the_page_cannot_be_put_inside_another_sites_page(self):
        code, head, _b = await get(self.srv.port, "/")
        self.assertEqual(code, 200)
        for want in ("X-Frame-Options: DENY", "frame-ancestors 'none'", "connect-src 'self'", "Referrer-Policy: no-referrer"):
            self.assertIn(want, head)


class Running(unittest.IsolatedAsyncioTestCase):
    """The whole path: the page's call, the server, the running recorder,
    the exchange (a stand-in), and the tracker of his orders."""

    async def asyncSetUp(self):
        self.ex = Exchange(PUBLIC)
        self.ex.market(OH, [("0.330", 600), ("0.329", 500)], [("0.331", 700), ("0.340", 300)])
        url = self.ex.start()
        self.addCleanup(self.ex.stop)
        self.env = {"RECORDER_DIR": "/tmp/recorder-test-orders", "DASH_PASSWORD": "pw", "POLYMARKET_KEY_ID": "key-1",
                    "POLYMARKET_SECRET_KEY": SECRET, "RECORDER_TRADE_API": url, "RECORDER_GATEWAY": url}
        self.said = []
        patch = mock.patch.object(main, "say", self.said.append)
        patch.start()
        self.addCleanup(patch.stop)

    def runner(self, **env):
        r = main.Runner({**self.env, **env})
        r.markets = [OH]
        r.terms.by_slug[OH] = {"pid": "p", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055,
                               "event_n": 2, "side_pool": 2.5}
        r.terms.read_at = 1.0
        r.mine = mine.Mine(r.live, r.terms, past=r.past)
        r.live.on_book = r.mine.on_book
        self.feed(r)
        r.conn_state[0] = {"state": "live"}
        return r

    def feed(self, r):
        bids, asks = self.ex.books[OH]
        r.live.apply(r.rec.frame(book_frame(OH, list(bids.items()), list(asks.items())), time.time_ns()))

    async def serve(self, r):
        srv = await live.Server(r.live, r.live_status, "pw", mine=lambda: r.mine.view(time.time()),
                                orders=r.orders.handle).start(0, "127.0.0.1")
        self.addAsyncCleanup(srv.close)
        return srv

    async def read_orders(self, r):
        acct = main.Account(lambda m, p: main.auth_headers("key-1", SECRET, m, p), trade_api=self.env["RECORDER_TRADE_API"])
        rows = await asyncio.to_thread(acct.open_orders)
        r.mine.take_orders(rows, time.time())
        r.mine.sample(time.time())

    async def test_review_place_and_cancel_from_end_to_end(self):
        r = self.runner()
        r.start_orders()
        self.ex.on_change = lambda slug: r._loop.call_soon_threadsafe(self.feed, r)
        r._loop = asyncio.get_running_loop()
        srv = await self.serve(r)
        for i in range(3):
            r.past.sample(r.live, r.terms, time.time() - 180 + 60 * i)
        await self.read_orders(r)

        _c, d = await post(srv.port, "/live/order/review", json.dumps(
            {"slug": OH, "side": "bid", "price": "33", "qty": "100"}).encode(), GOOD)
        self.assertTrue(d["ok"], d)
        self.assertRegex(d["lines"][1], r"^Reward estimate: \$0\.\d{4} a day for the first 24 hours\. The book now: \$0\.\d{4}\. The average of the last \d+ min: \$0\.\d{4}\.$")
        before = d["lines"][1]
        _c, p = await post(srv.port, "/live/order/place", json.dumps({"ticket": d["ticket"]}).encode(), GOOD)
        self.assertEqual((p["ok"], p["state"]), (True, "placed"), p)
        self.assertTrue(r.look_again)                                  # the open list is read at once
        await asyncio.sleep(0.05)
        await self.read_orders(r)
        seen = r.mine.view(time.time())
        self.assertEqual([(o["id"], o["price"], o["qty"], o["pays"]) for o in seen["orders"]], [(p["id"], 0.33, 100.0, True)])
        self.assertAlmostEqual(seen["orders"][0]["est_day"], float(re.search(r"now: \$(\d+\.\d+)", before).group(1)), places=3)
        self.assertEqual(seen["events"][0]["kind"], "placed")

        self.ex.gone_lag = 30.0                                        # the list shows it for a while more
        with mock.patch.object(orders, "GONE_S", 0.2):
            _c, c = await post(srv.port, "/live/order/cancel", json.dumps({"id": p["id"]}).encode(), GOOD)
        self.assertEqual((c["ok"], c["state"]), (True, "cancel_sent"))
        await self.read_orders(r)
        seen = r.mine.view(time.time())
        self.assertEqual((len(seen["orders"]), seen["est_day"]), (1, 0.0))
        self.assertTrue(seen["orders"][0]["cancel_ms"])
        self.assertEqual(seen["orders"][0]["why"], mine.CANCEL_SENT)
        for o in self.ex.rows:
            o["to"] = 0.0
        await self.read_orders(r)
        seen = r.mine.view(time.time())
        self.assertEqual((seen["orders"], seen["events"][0]["kind"]), ([], "cancelled"))
        self.assertEqual(self.ex.unsigned, 0)

    async def test_on_with_the_page_key_alone_and_off_where_there_is_none(self):
        r = self.runner()
        r.start_orders()
        self.assertIsNotNone(r.orders)
        self.assertEqual(r.live_status()["orders"], {"on": True, "note": "", "most": 20000.0})
        self.assertFalse(r.status()["read_only"])
        self.assertNotIn(SECRET, json.dumps(self.said) + json.dumps(r.status()) + json.dumps(r.live_status()))
        off = []
        r = self.runner(RECORDER_ORDERS="0")                           # turned off in the settings
        off.append(r)
        r = self.runner(DASH_PASSWORD="")                              # a page with no key
        off.append(r)
        r = self.runner()                                              # his orders are not read there
        r.mine = None
        off.append(r)
        for r in off:
            r.start_orders()
            self.assertIsNone(r.orders)
            self.assertEqual(r.live_status()["orders"], {"on": False, "note": ""})
            self.assertTrue(r.status()["read_only"])

    async def test_when_it_cannot_start_the_page_says_so_and_goes_on(self):
        r = self.runner(POLYMARKET_SECRET_KEY="not a key")
        with mock.patch.object(orders, "Orders", side_effect=ValueError("x")):
            r.start_orders()
        self.assertIsNone(r.orders)
        self.assertEqual(r.live_status()["orders"], {"on": False, "note": "Orders from this page did not start: ValueError."})

    async def test_the_order_file_is_not_loaded_with_the_recorder(self):
        import subprocess
        import sys
        out = subprocess.run([sys.executable, "-c",
                              "import sys, recorder.main; print('recorder.orders' in sys.modules, "
                              "any(m == 'v3' or m.startswith('v3.') for m in sys.modules))"],
                             cwd=os.path.dirname(HERE), capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.split(), ["False", "False"], out.stderr)

    async def test_the_live_book_is_used_only_while_it_is_sure(self):
        r = self.runner()
        self.assertEqual(r.book_now(OH)[0][0], (0.33, 600.0))
        r.conn_state[0]["state"] = "reconnecting"
        self.assertIsNone(r.book_now(OH))
        r.conn_state[0]["state"] = "live"
        r.rec.heard[OH] -= int(30e9)
        self.assertIsNone(r.book_now(OH))                              # not heard for 30 s
        self.feed(r)
        self.assertIsNotNone(r.book_now(OH))
        r.rec.connection_opened(time.time_ns(), 0, [OH])
        self.assertIsNone(r.book_now(OH))                              # connected again, the book not sent yet
        self.assertIsNone(r.book_now("a-market-not-watched"))


class Whole(unittest.IsolatedAsyncioTestCase):
    """The recorder as the server runs it, on a real port, with the feed and
    the exchange as stand-ins."""

    async def run_it(self, during, **more):
        import socket
        import tempfile

        import websockets

        from recorder.tests.test_recorder import StandIn
        ex = Exchange(PUBLIC)
        for m in ("m-0", "m-1"):
            ex.market(m, [("0.080", 100)], [("0.090", 100)])
        url = ex.start()
        self.addCleanup(ex.stop)
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "markets.txt"), "w") as f:
            f.write("m-0\nm-1\n")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        async with websockets.serve(StandIn(PUBLIC).handler, "127.0.0.1", 0) as feed:
            env = {"RECORDER_REFILL": "0", "RECORDER_TERMS": "0", "RECORDER_REST_S": "0", "RECORDER_CHUNK_S": "1",
                   "POLYMARKET_KEY_ID": "key-1", "POLYMARKET_SECRET_KEY": SECRET, "DASH_PASSWORD": "pw",
                   "RECORDER_DIR": os.path.join(tmp, "out"), "RECORDER_STATE_DIR": os.path.join(tmp, "state"),
                   "RECORDER_MARKETS_FILE": os.path.join(tmp, "markets.txt"), "RECORDER_HTTP_PORT": str(port),
                   "RECORDER_WS_URL": f"ws://127.0.0.1:{feed.sockets[0].getsockname()[1]}",
                   "RECORDER_TRADE_API": url, "RECORDER_GATEWAY": url, **more}
            with mock.patch.object(main, "say", lambda text: None), mock.patch.object(main, "MINE_EVERY_S", 0.3), \
                    mock.patch.object(main, "FIRST_STATUS_S", 0.5):
                runner = main.Runner(env=env)
                task = asyncio.create_task(runner.run())
                await asyncio.sleep(1.2)
                try:
                    await during(port, ex)
                finally:
                    runner.stop.set()
                    await asyncio.wait_for(task, timeout=20)
        with open(os.path.join(tmp, "out", "status.json"), encoding="utf-8") as f:
            return ex, f.read()

    async def test_one_order_goes_out_and_comes_off(self):
        async def taps(port, ex):
            await asyncio.sleep(1.0)
            self.assertEqual([c for c in ex.calls if c[0] == "POST"], [])          # by itself it only reads
            _c, d = await post(port, "/live/order/review", b'{"slug":"m-0","side":"bid","price":"1","qty":"10"}', GOOD)
            self.assertEqual(d["title"], "Bid 10 shares at 1¢", d)
            _c, p = await post(port, "/live/order/place", json.dumps({"ticket": d["ticket"]}).encode(), GOOD)
            self.assertEqual((p["ok"], p["state"]), (True, "placed"), p)
            await asyncio.sleep(0.8)
            _c, _h, body = await get(port, "/live/mine.json", {"X-Dash-Key": "pw"})
            self.assertEqual([(o["id"], o["price"]) for o in json.loads(body)["orders"]], [(p["id"], 0.01)])
            _c, c = await post(port, "/live/order/cancel", json.dumps({"id": p["id"]}).encode(), GOOD)
            self.assertEqual((c["ok"], c["state"]), (True, "cancelled"), c)
            await asyncio.sleep(0.8)
            _c, _h, body = await get(port, "/live/mine.json", {"X-Dash-Key": "pw"})
            mine_now = json.loads(body)
            self.assertEqual((mine_now["orders"], [e["kind"] for e in mine_now["events"]]), ([], ["cancelled", "placed"]))
        ex, status = await self.run_it(taps)
        self.assertEqual((len(ex.placed()), len(ex.cancels()), ex.unsigned), (1, 1, 0))
        # what can go to the public repository says nothing of the order or the key
        for word in ("DN0", "1¢", '"pw"', "ticket", "placed"):
            self.assertNotIn(word, status)

    async def test_turned_off_there_is_no_order_call(self):
        async def taps(port, ex):
            for op in ("review", "place", "cancel"):
                got = await post(port, "/live/order/" + op, b'{"slug":"m-0","side":"bid","price":"1","qty":"10"}', GOOD)
                self.assertEqual((got[0], got[1]["note"]), (404, "Orders from this page are off."))
        ex, _status = await self.run_it(taps, RECORDER_ORDERS="0")
        self.assertEqual({m for m, _p, _b in ex.calls}, {"GET"})


class Tracker(unittest.TestCase):
    T0 = 1797811200.0

    def setUp(self):
        from recorder.tests.test_mine import SLUG, tracker
        self.slug, self.m = SLUG, tracker()

    def order(self, oid="a", price=0.653, qty=150.0):
        return {"id": oid, "s": self.slug, "side": "bid", "price": price, "qty": qty, "intent": "BUY_LONG", "created": ""}

    def test_a_cancelled_order_is_measured_no_more_while_it_is_listed(self):
        m, t = self.m, self.T0
        m.take_orders([self.order("a"), self.order("b", 0.652, 50)], t)
        m.sample(t)
        m.take_orders([self.order("a"), self.order("b", 0.652, 50)], t + 20)
        m.sample(t + 20)
        m.cancel_sent("a", t + 20)
        earned, life = m.orders["a"]["earned"], m.orders["a"]["life_s"]
        self.assertGreater(earned, 0)
        for i in range(2, 12):
            m.take_orders([self.order("a"), self.order("b", 0.652, 50)], t + 20 * i)
            m.sample(t + 20 * i)
        self.assertEqual((m.orders["a"]["earned"], m.orders["a"]["life_s"]), (earned, life))
        self.assertGreater(m.orders["b"]["life_s"], life)              # the other order goes on
        self.assertEqual(m.view(t + 230)["orders"][-1]["why"], mine.CANCEL_SENT)
        m.take_orders([self.order("b", 0.652, 50)], t + 240)
        self.assertEqual(m.events[-1]["kind"], "cancelled")
        self.assertIsNone(m.changed_ago(self.slug, t + 241))           # his own cancel is not a surprise

    def test_still_listed_after_ten_minutes_it_counts_as_resting(self):
        m, t = self.m, self.T0
        m.take_orders([self.order("a")], t)
        m.sample(t)
        m.cancel_sent("a", t)
        m.take_orders([self.order("a")], t + 601)
        m.sample(t + 601)
        self.assertGreater(m.orders["a"]["est_day"], 0)
        self.assertEqual(m.view(t + 601)["orders"][0]["cancel_ms"], 0)

    def test_a_fill_or_a_change_is_remembered_for_two_minutes(self):
        m, t = self.m, self.T0
        m.take_orders([self.order("a")], t)
        self.assertIsNone(m.changed_ago(self.slug, t + 1))
        m.take_orders([self.order("a", qty=90.0)], t + 20)
        self.assertEqual(m.changed_ago(self.slug, t + 30), 10.0)
        self.assertIsNone(m.changed_ago("another-market", t + 30))
        self.assertIsNone(m.changed_ago(self.slug, t + 141))

    def test_a_tap_that_placed_nothing_is_kept_in_words(self):
        m = self.m
        m.tapped(self.slug, "bid", 0.65, 10.0, "The exchange refused the order.", self.T0)
        e = m.view(self.T0 + 1)["events"][0]
        self.assertEqual((e["kind"], e["note"]), ("tap", "The exchange refused the order."))
        self.assertTrue(m.take_state(json.loads(json.dumps(m.state()))))  # and goes through a restart


class Estimate(unittest.TestCase):
    TERM = {"pid": "p", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055, "event_n": 2, "side_pool": 2.5}

    def test_the_review_number_is_the_first_tabs_number(self):
        bids, asks = {"0.653": "600", "0.652": "400"}, {"0.654": "700", "0.655": "300"}
        row = spots.market_spots(bids, asks, 0.001, self.TERM, 100.0)["sides"]["bid"]
        got = spots.new_order(bids, asks, 0.001, self.TERM, "bid", row["price"], row["qty"])
        self.assertGreater(got["est_day"], 0)
        self.assertAlmostEqual(got["est_day"], row["est_day"], places=9)

    def test_it_agrees_with_the_exchanges_arithmetic_of_v3(self):
        import random
        from v3 import scoring
        rng, n = random.Random(3), 0
        for _ in range(400):
            tick = rng.choice((0.001, 0.01))
            mid = rng.randint(30, 60)
            bids = {f"{(mid - i) * tick:.3f}": str(rng.randint(1, 900)) for i in range(1, 6) if rng.random() < .8}
            asks = {f"{(mid + i) * tick:.3f}": str(rng.randint(1, 900)) for i in range(1, 6) if rng.random() < .8}
            if not bids or not asks:
                continue
            term = {**self.TERM, "max_spread": 0.0, "target": float(rng.choice((200, 500, 1500))), "df": rng.choice((.3, .5))}
            side = rng.choice(("bid", "ask"))
            price = round((mid - rng.randint(1, 5) if side == "bid" else mid + rng.randint(1, 5)) * tick, 3)
            qty = float(rng.randint(1, 800))
            got = spots.new_order(bids, asks, tick, term, side, price, qty)
            own = spots.levels_of(bids if side == "bid" else asks, side == "bid")
            want = scoring.estimate_join("BUY" if side == "bid" else "SELL", own, tick, term["df"], term["target"],
                                         price, qty)
            other = sum(float(q) for q in (asks if side == "bid" else bids).values())
            if other >= term["target"]:
                self.assertAlmostEqual(got["est_day"], want.share * 2.5, places=9)
                n += want.share > 0
            else:
                self.assertEqual(got["est_day"], 0.0)                  # both sides must hold the Target Size
            self.assertTrue(got["est_day"] > 0 or got["why"])
        self.assertGreater(n, 60)

    def test_why_a_new_order_earns_nothing(self):
        bids, asks = {"0.03": "99000", "0.01": "12000"}, {"0.04": "139000"}
        term = {**self.TERM, "target": 15000.0, "df": 0.25, "max_spread": 0.045}
        got = spots.new_order(bids, asks, 0.01, term, "bid", 0.02, 1666.6)
        self.assertEqual((got["est_day"], got["why"]), (0.0, "orders at better prices fill the Target Size"))
        self.assertEqual(spots.new_order(bids, {}, 0.01, term, "bid", 0.03, 10)["why"], "one side of the book is empty")


class NothingActsOnItsOwn(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return f.read()

    def test_only_the_order_file_can_reach_an_order(self):
        for name in sorted(os.listdir(HERE)):
            if not name.endswith(".py") or name == "orders.py":
                continue
            text = self.read(name)
            for word in ("from v3", "import v3", "OrderDesk", "place_resting", "cancel_all", "/v1/order/", "requests.post"):
                self.assertFalse(word in text, f"{name} mentions {word}")
        used = re.findall(r"self\.orders\.(\w+)|orders\.(place|cancel|review)\(", self.read("main.py"))
        self.assertEqual({a or b for a, b in used}, {"handle"})        # handed to the server, called by nobody else
        self.assertEqual(len(re.findall(r"self\.orders, op, body", self.read("live.py"))), 1)

    def test_the_change_order_call_and_the_cancel_all_call_are_never_used(self):
        text = self.read("orders.py") + self.read("live.html")
        for word in ("/modify", "reprice(", "cancel_all"):
            self.assertFalse(word in text, word)

    def test_one_place_only_can_trade_at_once_and_only_with_a_ticket_of_that_kind(self):
        text = self.read("orders.py")
        self.assertEqual(re.findall(r"taker=\S+", text), ['taker="sweep")'])
        send = text[text.index("def _send_now"):text.index("def _dealt")]
        self.assertIn('taker="sweep"', send)
        self.assertEqual(re.findall(r"self\._send_now\(", text), ["self._send_now("])
        self.assertIn('if o["now"]:\n            return self._send_now(o, look)', text)
        self.assertEqual(re.findall(r"_ticket\(slug, side, [^)]*, (True|False)\)", text), ["True", "False"])

    def test_the_page_sends_the_key_in_a_header_and_only_to_its_own_server(self):
        text = self.read("live.html")
        self.assertEqual(text.count("method: 'POST'"), 1)
        self.assertEqual(text.count("fetch('/live/order/' + op, { method: 'POST'"), 1)
        i = text.index("function tap(op, body)")
        self.assertTrue("'X-Dash-Key': S.key" in text[i:i + 700] and "'X-Reprice': '1'" in text[i:i + 700])
        self.assertFalse(re.search(r"innerHTML|insertAdjacentHTML|document\.write|eval\(", text))


if __name__ == "__main__":
    unittest.main()
