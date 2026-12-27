"""The Shares tab (owner, 2026-12-21: "a quick option on its own tab for
shares I own for doing what is best with it"): what he paid comes from
his own trades, the two ways out are compared fairly, and a trade at once
sells only what he has, at the price that he read or a better one."""

import asyncio
import json
import random
import unittest

from recorder import mine, spots
from recorder.shares import basis, exit_prices, ways_out
from recorder.tests.test_live import get
from recorder.tests.test_orders import GOOD, OH, Tap, Whole, post

TERM = {"target": 1000.0, "df": 0.5, "max_spread": 0.0, "side_pool": 5.0}
BIDS, ASKS = {"0.14": "3000", "0.13": "5000"}, {"0.15": "2500", "0.16": "4000"}


def bought(q, p):
    return {"side": "bid", "qty": q, "price": p}


def sold(q, p):
    return {"side": "ask", "qty": q, "price": p}


def out(net=30.0, bids=BIDS, asks=ASKS, tick=0.01, term=TERM, his=(), rate=0.1, avg=None, **kw):
    return ways_out(net, bids, asks, tick, term, list(his), lambda s, p: rate, lambda s, p, q: avg, **kw)


class Paid(unittest.TestCase):
    def test_the_price_comes_from_the_trades_since_he_had_nothing(self):
        self.assertAlmostEqual(basis(30.88, [bought(30.88, .14)]), .14)
        self.assertAlmostEqual(basis(40, [bought(30, .10), bought(10, .20)]), .125)
        self.assertAlmostEqual(basis(25, [bought(30, .10), bought(10, .20), sold(15, .30)]), .125)   # a sale keeps it
        self.assertAlmostEqual(basis(5, [bought(10, .1), sold(10, .2), bought(10, .3), sold(5, .4)]), .3)
        self.assertAlmostEqual(basis(-15, [sold(20, .40), bought(5, .30)]), .40)                     # a short
        self.assertAlmostEqual(basis(-5, [bought(10, .10), sold(15, .20)]), .20)                     # through zero

    def test_trades_that_do_not_explain_the_shares_say_nothing(self):
        self.assertIsNone(basis(20, []))
        self.assertIsNone(basis(20, [bought(10, .10)]))              # the others are older than the record
        self.assertIsNone(basis(20, [sold(5, .10)]))
        self.assertIsNone(basis(0, [bought(10, .10), sold(10, .10)]))

    def test_on_any_run_of_trades_it_is_the_average_cost(self):
        rnd = random.Random(4)
        for _ in range(400):
            have = avg = 0.0
            run = []
            for _ in range(rnd.randint(1, 14)):
                q, p, up = round(rnd.uniform(1, 60), 2), round(rnd.uniform(.02, .98), 3), rnd.random() < .5
                run.append(bought(q, p) if up else sold(q, p))
                d = q if up else -q
                if abs(have) < .005 or have * d > 0:
                    avg = (avg * abs(have) + p * q) / (abs(have) + q)
                elif (have + d) * have < 0:
                    avg = p
                have = round(have + d, 2)
            if abs(have) >= .02:
                # what came before the last time he had nothing does not matter; all of it is there, so it agrees
                self.assertAlmostEqual(basis(have, run), avg, places=6)


class Exit(unittest.TestCase):
    def test_the_best_price_then_one_step_in_front_where_there_is_room(self):
        a, b = [(.35, 10.0), (.36, 5.0)], [(.30, 9.0)]
        self.assertEqual(exit_prices(a, b, .01, True, None), [.35, .34])
        self.assertEqual(exit_prices([(.31, 10.0)], b, .01, True, None), [.31])       # one step in front would trade
        self.assertEqual(exit_prices(b, a, .01, False, None), [.30, .31])             # a short buys back: a bid
        self.assertEqual(exit_prices([(.01, 5.0)], [], .01, True, None), [.01])       # never under the lowest price

    def test_an_empty_side_starts_one_step_better_than_what_he_paid_or_than_the_other_side(self):
        self.assertEqual(exit_prices([], [(.30, 9.0)], .01, True, None), [.31])
        self.assertEqual(exit_prices([], [(.30, 9.0)], .01, True, .337), [.34])
        self.assertEqual(exit_prices([], [(.30, 9.0)], .01, True, .25), [.31])
        self.assertEqual(exit_prices([], [(.70, 9.0)], .01, False, .663), [.66])
        self.assertEqual(exit_prices([], [], .01, True, None), [])
        self.assertEqual(exit_prices([], [], .001, False, .5), [.499])


class Ways(unittest.TestCase):
    def test_the_case_of_21_december(self):
        """30.88 of 357.14 at 14c filled; the other 326.26 still rest."""
        rest = {"id": "a", "side": "bid", "price": .14, "qty": 326.26, "intent": "BUY_LONG"}
        r = out(30.88, his=[rest], paid=.14)
        self.assertEqual((r["qty"], r["free"], r["bid"], r["ask"], r["best"]), (30.88, 30.88, .14, .15, "rest"))
        self.assertEqual((r["rest"]["side"], r["rest"]["price"], r["rest"]["front"]), ("ask", .15, False))
        self.assertAlmostEqual(r["rest"]["gain"], .3088)
        self.assertAlmostEqual(r["rest"]["est_day"], spots.new_order(BIDS, ASKS, .01, TERM, "ask", .15, 30.88)["est_day"])
        # selling now: the best bid of the OTHER people, the fee off, and his own bid is in the way
        n = r["now"]
        self.assertEqual((n["price"], n["qty"], n["size"], [o["id"] for o in n["in_way"]]), (.14, 30.88, 2673.74, ["a"]))
        self.assertAlmostEqual(n["fee"], .07 * 30.88 * .14 * .86)
        self.assertAlmostEqual(n["gain"], -n["fee"])

    def test_which_way_is_better(self):
        # no reward, few fills: with free money the exit order still loses nothing by waiting ...
        r = out(term=None, rate=.01, used=0.0)
        self.assertEqual((r["best"], r["rest"]["est_day"], r["money_day"]), ("rest", 0.0, 0.0))
        # ... and with all his money in shares, a sale now frees money that can earn
        r = out(term=None, rate=.01, used=1.0)
        self.assertEqual(r["best"], "now")
        got, now = r["rest"]["usd"], 30 * .14 - .07 * 30 * .14 * .86
        self.assertAlmostEqual(r["edge_day"], .01 * (got - now) - now * .005)
        # a reward that pays for the money turns it round
        self.assertEqual(out(rate=.01, used=1.0)["best"], "rest")

    def test_the_reward_counted_is_the_lower_of_now_and_the_six_hours(self):
        high, low = out(avg=9.0), out(avg=0.0)
        self.assertAlmostEqual(high["edge_day"] - low["edge_day"], high["rest"]["est_day"])

    def test_one_step_in_front_only_when_a_day_of_reward_pays_for_it(self):
        bids, asks = {"0.300": "3000"}, {"0.320": "3000", "0.321": "3000"}
        r = out(50.0, bids, asks, tick=.001)                    # 0.1c x 50 = 5 cents a day needed: there is more
        self.assertEqual((r["rest"]["price"], r["rest"]["front"]), (.319, True))
        r = out(50.0, bids, asks, tick=.001, term={**TERM, "side_pool": .5})      # a small pool does not pay for it
        self.assertEqual((r["rest"]["price"], r["rest"]["front"]), (.32, False))
        # his own larger order at the best price would lose what the new one takes from it
        own = {"id": "b", "side": "ask", "price": .32, "qty": 2900.0, "intent": "BUY_SHORT"}
        self.assertFalse(out(3000.0, bids, asks, tick=.001, his=[own])["rest"]["front"])

    def test_shares_that_an_order_takes_out_already_are_not_offered_again(self):
        half = {"id": "x", "side": "ask", "price": .15, "qty": 20.0, "intent": "SELL_LONG", "est_day": 0.02}
        r = out(30.0, his=[half])
        self.assertEqual((r["free"], r["rest"]["qty"], r["now"]["qty"]), (10.0, 10.0, 10.0))
        r = out(30.0, his=[{**half, "qty": 30.0}])
        self.assertEqual((r["free"], r["now"]["qty"]), (0.0, 0.0))
        # an ask that opens a short also takes them out when it fills, but it does not hold them
        r = out(30.0, his=[{**half, "qty": 100.0, "intent": "BUY_SHORT"}])
        self.assertEqual((r["free"], r["now"]["qty"]), (0.0, 30.0))

    def test_now_is_never_against_his_own_order(self):
        own = {"id": "o", "side": "bid", "price": .14, "qty": 3000.0, "intent": "BUY_LONG"}
        r = out(his=[own])
        self.assertEqual((r["now"]["price"], [o["id"] for o in r["now"]["in_way"]]), (.13, ["o"]))
        r = out(his=[{**own, "price": .13, "qty": 10.0}])       # behind the best price: not in the way
        self.assertEqual((r["now"]["price"], r["now"]["in_way"]), (.14, []))
        self.assertIsNone(out(bids={"0.14": "50"}, his=[{**own, "qty": 50.0}])["now"])

    def test_a_thin_best_order_takes_only_its_size(self):
        r = out(30.0, bids={"0.14": "12", "0.13": "900"})
        self.assertEqual((r["now"]["price"], r["now"]["qty"]), (.14, 12.0))

    def test_leaving_now_is_priced_through_the_book(self):
        """The best order takes 12 of the 30 shares: the others go at the next price."""
        r = out(30.0, bids={"0.14": "12", "0.13": "900"}, term=None, rate=.1, used=1.0)
        now = 12 * .14 - .07 * 12 * .14 * .86 + 18 * .13 - .07 * 18 * .13 * .87
        self.assertAlmostEqual(r["edge_day"], .1 * (r["rest"]["usd"] - now) - now * .005)
        # a best order of almost nothing is no way out, whatever the sum says
        r = out(30.0, bids={"0.14": "0.02", "0.13": "900"}, term=None, rate=.0, used=1.0)
        self.assertEqual((r["now"]["thin"], r["now"]["qty"], r["best"]), (True, .02, "rest"))
        self.assertLess(r["edge_day"], 0)

    def test_empty_books(self):
        r = out(bids={}, asks={}, paid=.2)
        self.assertEqual((r["best"], r["rest"]["price"], r["now"]), ("rest", .21, None))
        r = out(bids={}, asks={})
        self.assertEqual((r["best"], r["rest"], r["now"]), ("", None, None))

    def test_a_short_is_a_long_in_the_mirror(self):
        """Shares that he is short at P are shares of the other outcome at 1 - P."""
        rnd = random.Random(9)
        for _ in range(300):
            tick = rnd.choice([.01, .001])
            mid = rnd.randint(8, 92) if tick == .01 else rnd.randint(30, 970)
            gap = rnd.randint(1, 5)
            b = {f"{(mid - i) * tick:.4f}": str(rnd.randint(5, 4000)) for i in range(4)}
            a = {f"{(mid + gap + i) * tick:.4f}": str(rnd.randint(5, 4000)) for i in range(4)}
            his = [{"id": str(i), "side": rnd.choice(["bid", "ask"]), "price": 0.0, "qty": float(rnd.randint(1, 45)),
                    "est_day": rnd.random(),
                    "intent": rnd.choice(["OPEN", "CLOSE"])} for i in range(rnd.randint(0, 2))]
            for o in his:
                o["price"] = float(rnd.choice(list(b if o["side"] == "bid" else a)))
            name = {("bid", "OPEN"): "BUY_LONG", ("bid", "CLOSE"): "SELL_SHORT", ("ask", "OPEN"): "BUY_SHORT",
                    ("ask", "CLOSE"): "SELL_LONG"}
            turn = {"bid": "ask", "ask": "bid"}
            flip = lambda d: {f"{1 - float(p):.4f}": q for p, q in d.items()}  # noqa: E731
            paid, used, avg = round(rnd.uniform(.05, .95), 3), rnd.random(), rnd.choice([None, rnd.random()])
            term = {**TERM, "max_spread": rnd.choice([0.0, .03])}
            q = float(rnd.randint(1, 60))
            x = out(q, b, a, tick, term, [{**o, "intent": name[(o["side"], o["intent"])]} for o in his], avg=avg,
                    paid=paid, used=used)
            y = out(-q, flip(a), flip(b), tick, term,
                    [{**o, "side": turn[o["side"]], "price": round(1 - o["price"], 4),
                      "intent": name[(turn[o["side"]], o["intent"])]} for o in his], avg=avg, paid=1 - paid, used=used)
            self.assertEqual((x["best"], x["free"], x["better"]), (y["best"], y["free"], y["better"]))
            for way in ("rest", "now"):
                self.assertEqual(x[way] is None, y[way] is None)
                if x[way] is not None:
                    self.assertAlmostEqual(x[way]["price"], 1 - y[way]["price"], places=6)
                    for k in ("qty", "usd", "gain"):
                        self.assertAlmostEqual(x[way][k], y[way][k], places=6, msg=(way, k))
            if x["edge_day"] is not None:
                self.assertAlmostEqual(x["edge_day"], y["edge_day"], places=6)
                self.assertAlmostEqual(x["rest"]["est_day"], y["rest"]["est_day"], places=6)


class OtherParty(unittest.TestCase):
    """Michigan, 2026-12-21 at 11:45 PM: his ask for 181.82 Democrat at
    72.5c filled, and nobody was left on that side of the book."""

    DEM = {"bids": {"0.725": "1506.51", "0.707": "26.34", "0.702": "523"},
           "asks": {"0.726": "0.02", "0.734": "0.01", "0.856": "0.2", "0.931": "243"}}
    REP = {"bids": {"0.283": "2991.56", "0.008": "300"},
           "asks": {"0.284": "149.81", "0.285": "54.48", "0.292": "354.94", "0.298": "77", "0.299": "331.25", "0.302": "50"}}
    TERM = {"target": 1000.0, "df": 0.5, "max_spread": 0.045, "side_pool": 5.0}

    def go(self, net=-181.82, there=0.0, his=(), over=(), paid=.725, **kw):
        flat = {"fills_day": lambda s, p: .05, "average": lambda s, p, q: None, "tick": .001, "term": self.TERM}
        return ways_out(net, his=list(his), paid=paid, pair={**self.REP, **flat, "net": there, "his": list(over)},
                        **self.DEM, **flat, **kw)

    def test_the_other_party_is_the_best_way_out(self):
        r = self.go()
        self.assertEqual((r["best"], r["free"], r["now"]["thin"]), ("pair", 181.82, True))
        w = r["pair"]
        self.assertEqual((w["side"], w["price"], w["qty"]), ("ask", .284, 181.82))
        self.assertAlmostEqual(w["gain"], (.725 + .284 - 1) * 181.82)
        self.assertAlmostEqual(w["est_day"], spots.new_order(self.REP["bids"], self.REP["asks"], .001, self.TERM, "ask",
                                                             .284, 181.82)["est_day"])
        self.assertGreater(w["est_day"], 2.5)
        self.assertEqual((r["rest"]["price"], r["rest"]["why"]), (.725, "the ask side is under the Target Size"))
        self.assertAlmostEqual(r["rest"]["gain"], 0.0)

    def test_what_it_locks_in_is_there_whoever_wins(self):
        rnd = random.Random(2)
        for _ in range(200):
            p, q = round(rnd.uniform(.05, .95), 3), float(rnd.randint(1, 300))
            w = self.go(-q, paid=p)["pair"]
            ends = [(p + w["price"] - pays) * q for pays in (1.0, 1.0, 0.0)]       # the one, the other, a third
            self.assertAlmostEqual(min(ends), w["gain"])
            self.assertAlmostEqual(w["usd"], (1 - (1 - w["price"])) * q)            # as bought back at 1 - R

    def test_shares_that_he_holds_do_not_have_this_way(self):
        r = self.go(100.0)
        self.assertEqual((r["pair"], r["locked"]), (None, 0.0))
        self.assertIn(r["best"], ("rest", "now"))

    def test_when_his_order_there_stopped_earning_it_says_what_is_better(self):
        """He had put the bid out already, and it earns nothing."""
        bid = {"id": "b", "side": "bid", "price": .725, "qty": 181.82, "intent": "SELL_SHORT", "est_day": 0.0}
        r = self.go(his=[bid])
        self.assertEqual((r["free"], r["best"], r["better"], r["pair"]["qty"]), (0.0, "pair", "pair", 181.82))
        self.assertGreater(r["pair"]["est_day"], 2.5)
        # with the ask on the other party out, the same sums are for it, not for a second one behind it
        ask = {"id": "a", "side": "ask", "price": .284, "qty": 181.82, "intent": "BUY_SHORT", "est_day": 2.5234}
        rep = {**self.REP, "asks": {**self.REP["asks"], "0.284": "331.63"}}
        old, self.REP = self.REP, rep
        try:
            r = self.go(over=[ask])
        finally:
            self.REP = old
        self.assertEqual((r["free"], r["best"], r["better"]), (0.0, "pair", ""))
        self.assertAlmostEqual(r["pair"]["est_day"], 2.5234, places=3)
        # a small gain is no reason to move an order
        self.assertEqual(self.go(his=[{**bid, "est_day": 2.75}])["better"], "")

    def test_an_exit_order_behind_the_best_price_is_seen(self):
        rest = {"id": "x", "side": "ask", "price": .17, "qty": 30.0, "intent": "SELL_LONG", "est_day": 0.0}
        r = out(30.0, asks={**ASKS, "0.17": "30"}, his=[rest])
        self.assertEqual((r["free"], r["better"], r["rest"]["price"]), (0.0, "rest", .15))
        rest = {**rest, "price": .15, "est_day": out(30.0)["rest"]["est_day"]}
        self.assertEqual(out(30.0, asks={"0.15": "2530", "0.16": "4000"}, his=[rest])["better"], "")

    def test_what_is_locked_in_or_on_order_there_is_not_offered_again(self):
        r = self.go(there=-100.0)
        self.assertEqual((r["locked"], r["free"], r["pair"]["qty"]), (100.0, 81.82, 81.82))
        ask = {"id": "x", "side": "ask", "price": .284, "qty": 50.0, "intent": "BUY_SHORT", "est_day": 0.5}
        self.assertEqual(self.go(there=-100.0, over=[ask])["free"], 31.82)
        self.assertEqual(self.go(there=-500.0)["free"], 0.0)
        self.assertEqual(self.go(there=60.0)["locked"], 0.0)          # shares of the other party that he holds lock nothing
        self.assertEqual(self.go(over=[{**ask, "side": "bid"}])["free"], 181.82)


class Now(Tap):
    """"Sell now": the one order that trades at once."""

    def setUp(self):
        super().setUp()
        self.ex.positions[OH] = 100.0

    def look(self, slug=OH, side="ask", qty="100"):
        return self.o.handle("review", {"slug": slug, "side": side, "qty": qty, "now": True})

    def go(self, **kw):
        d = self.look(**kw)
        self.assertTrue(d["ok"], d)
        return self.o.handle("place", {"ticket": d["ticket"]})

    def test_the_review_says_what_he_gets_and_sends_nothing(self):
        self.near.price = .35
        d = self.look()
        fee = .07 * 100 * .33 * .67
        self.assertEqual((d["title"], d["go"], d["price"], d["qty"]), ("Sell 100 shares now at 33¢", "Sell now", .33, 100.0))
        self.assertEqual(d["lines"], [f"You get about ${33 - fee:.2f}: $33.00 less a fee of about ${fee:.2f}.",
                                      f"Against your price of 35¢: −${2 + fee:.2f}."])
        self.assertEqual(d["notes"], ["This order trades at once."])
        self.assertEqual({m for m, _p, _b in self.ex.calls}, {"GET"})

    def test_the_fee_is_the_one_in_the_markets_own_record(self):
        self.ex.record[OH]["feeCoefficient"] = 0.0
        self.assertEqual(self.look()["lines"], ["You get about $33.00: $33.00 less a fee of about $0.00."])

    def test_it_sells_once_and_only_as_a_sale_of_what_he_holds(self):
        d = self.look()
        a = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertEqual((a["ok"], a["state"], a["note"]), (True, "filled", "Sold 100 shares at 33¢."))
        self.assertEqual(self.ex.placed(), [{
            "marketSlug": OH, "intent": "ORDER_INTENT_SELL_LONG", "type": "ORDER_TYPE_LIMIT",
            "price": {"value": "0.33", "currency": "USD"}, "quantity": 100.0,
            "tif": "TIME_IN_FORCE_GOOD_TILL_CANCEL", "participateDontInitiate": False}])
        self.assertEqual(self.ex.positions[OH], 0.0)
        self.assertEqual(self.o.handle("place", {"ticket": d["ticket"]}), a)       # the same tap again
        self.assertEqual(len(self.ex.placed()), 1)
        self.assertEqual((self.near.taps, self.near.changes), ([], 1))             # the trade record tells it
        self.assertEqual(self.look()["note"], "You have no shares here to sell now.")

    def test_a_short_is_bought_back_at_the_best_ask(self):
        self.ex.positions[OH], self.near.price = -40.0, .30
        d = self.look(side="bid", qty="40")
        self.assertEqual((d["title"], d["go"]), ("Buy back 40 shares now at 33.1¢", "Buy back now"))
        fee = .07 * 40 * .331 * .669
        self.assertEqual(d["lines"], [f"You pay $13.24 and a fee of about ${fee:.2f}.",
                                      f"Against your price of 30¢: −${40 * .031 + fee:.2f}."])
        a = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertEqual((a["state"], a["note"]), ("filled", "Bought back 40 shares at 33.1¢."))
        self.assertEqual((self.ex.placed()[0]["intent"], self.ex.positions[OH]), ("ORDER_INTENT_SELL_SHORT", 0.0))
        self.assertIn("no shares here to sell", self.look(side="ask", qty="40")["note"])      # not the other way round
        self.ex.positions[OH] = -40.0                                 # an order on the other party would then stand alone
        rep = OH[:-3] + "rep"
        self.ex.market(rep, [("0.669", 900)], [("0.670", 500)], step=0.001)
        self.ex.rest(rep, "ORDER_INTENT_BUY_SHORT", "0.670", 40)
        self.assertIn("Your ask for 40 shares on the other party still rests. Cancel it too, or it makes you short there.",
                      self.look(side="bid", qty="40")["notes"])

    def test_never_more_than_he_has(self):
        self.assertIn("You have only 100 shares here now", self.look(qty="100.01")["note"])
        d = self.look()
        self.ex.positions[OH] = 60.0                                # some of them left since the review
        a = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertIn("Nothing was sent", a["note"])
        self.assertEqual(self.ex.placed(), [])

    def test_shares_in_an_exit_order_are_not_sold_twice(self):
        oid = self.ex.rest(OH, "ORDER_INTENT_SELL_LONG", "0.331", 100)
        self.assertEqual(self.look()["note"], "These shares are in your ask for 100 shares at 33.1¢. Cancel it first.")
        self.ex.gone_lag = 300
        self.o.handle("cancel", {"id": oid})
        self.assertIn("Your cancel is not complete", self.look()["note"])
        self.clock.t += 301
        self.assertTrue(self.look()["ok"])

    def test_his_own_order_is_never_the_other_side(self):
        self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.330", 326.26)
        self.assertEqual(self.look()["note"], "Your own bid for 326.26 shares at 33¢ is in the way: you cannot trade "
                                              "with yourself. Cancel it first.")
        self.ex.rows.clear()
        self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.329", 50)       # behind the best one: not in the way
        d = self.look()
        self.assertTrue(d["ok"], d)
        self.ex.rest(OH, "ORDER_INTENT_BUY_LONG", "0.330", 5)        # one came between the two taps
        self.assertIn("in the way", self.o.handle("place", {"ticket": d["ticket"]})["note"])
        self.assertEqual(self.ex.placed(), [])

    def test_he_gets_the_price_that_he_read_or_a_better_one(self):
        d = self.look()
        self.ex.books[OH][0].pop("0.330")                            # the best bid left: 32.9 now
        a = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertEqual((a["ok"], self.ex.placed()), (False, []))
        self.assertIn("The best bid is 32.9¢ now, which is worse than you read. Nothing was sent.", a["note"])
        d = self.look()
        self.ex.books[OH] = ({"0.329": "40"}, self.ex.books[OH][1])  # not enough for all of it
        self.assertIn("takes only 40 shares now", self.o.handle("place", {"ticket": d["ticket"]})["note"])
        self.ex.books[OH] = ({"0.330": "600"}, {"0.340": "300"})
        d = self.look()
        self.ex.books[OH] = ({"0.331": "500", "0.330": "600"}, {"0.340": "300"})       # better than he read
        self.assertEqual(self.o.handle("place", {"ticket": d["ticket"]})["note"], "Sold 100 shares at 33.1¢.")
        self.assertEqual([b["price"]["value"] for b in self.ex.placed()], ["0.331"])

    def test_a_thin_best_bid_sells_only_what_it_takes(self):
        self.ex.books[OH] = ({"0.330": "12.5", "0.329": "500"}, self.ex.books[OH][1])
        d = self.look()
        self.assertEqual((d["title"], d["notes"][0]),
                         ("Sell 12.5 shares now at 33¢", "The best bid takes only 12.5 shares of your 100 shares now."))
        self.assertEqual(self.o.handle("place", {"ticket": d["ticket"]})["note"], "Sold 12.5 shares at 33¢.")
        self.assertEqual(self.ex.positions[OH], 87.5)

    def test_the_bid_went_away_on_the_way(self):
        d = self.look()
        near, self.near.book = self.near.book(OH), lambda slug: near               # the page's book is late
        self.ex.books[OH] = ({"0.329": "500"}, self.ex.books[OH][1])
        a = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertEqual((a["ok"], a["state"]), (True, "part"))
        self.assertEqual(a["note"], "The best bid was gone, so nothing traded at once. 100 shares rest as an ask at 33¢.")
        self.ex.rows.clear()
        self.ex.books[OH] = ({"0.330": "60", "0.329": "500"}, {"0.331": "700"})
        d = self.look()
        a = self.o.handle("place", {"ticket": d["ticket"]})
        self.assertEqual(a["note"], "Sold 60 of 100 shares at 33¢. 40 shares rest as an ask at 33¢.")

    def test_a_late_trade_record_and_an_answer_with_the_trade_in_it(self):
        self.ex.trade_lag = 4.0
        self.assertEqual(self.go()["note"], "Sold 100 shares at 33¢.")
        self.ex.trade_lag, self.ex.positions[OH], self.ex.mode = 60.0, 100.0, "told"
        self.assertEqual(self.go()["note"], "Sold 100 shares at 33¢.")             # the answer itself says it
        self.ex.positions[OH], self.ex.mode = 100.0, "ok"
        a = self.go()
        self.assertEqual((a["ok"], a["state"]), (False, "unknown"))
        self.assertIn("Look at the Shares tab in one minute", a["note"])
        self.ex.positions[OH] = 100.0
        self.assertIn("no clear answer", self.go()["note"])                        # the side waits a minute

    def test_a_lost_answer_is_looked_for(self):
        self.ex.mode = "silent"                                     # it traded, and the answer never came
        a = self.go()
        self.assertEqual((a["ok"], a["state"], a["note"]), (True, "filled", "Sold 100 shares at 33¢."))
        self.ex.positions[OH], self.ex.mode = 100.0, "lost"         # it never arrived
        self.clock.t += 100
        a = self.go()
        self.assertEqual((a["ok"], a["state"]), (False, "unknown"))
        self.assertEqual(len(self.ex.placed()), 2)                  # and it was not sent again

    def test_a_refusal_is_said_so(self):
        self.ex.mode = "vpn"
        a = self.go()
        self.assertIn("takes the address of this server for a VPN", a["note"])
        self.assertIn("Nothing was traded", a["note"])
        self.ex.mode = "refuse"
        self.assertIn("The exchange refused the order (HTTP 400)", self.go()["note"])
        self.ex.mode = "reject"
        self.assertIn("then removed it. Nothing was traded.", self.go()["note"])
        self.assertEqual(self.near.taps[-1][:4], (OH, "ask", .33, 100.0))          # these he finds in the changes

    def test_the_review_of_an_ask_on_the_other_party_says_what_it_locks_in(self):
        rep = OH[:-3] + "rep"
        self.ex.market(rep, [("0.669", 900)], [("0.670", 500)], step=0.001)
        self.near.watched = lambda: {OH, rep}
        d = self.review(rep, "ask", "67.5", "50")
        self.assertNotIn("other party", d["lines"][0])               # he holds the Democrat: this locks nothing in
        self.ex.positions[OH], self.near.price = -40.0, .33
        d = self.review(rep, "ask", "67.5", "50")
        self.assertIn("you sell 50 shares that you do not hold (a short)", d["lines"][0])
        self.assertIn("You are short 40 shares of the other party too, and at most one party can win: the two together "
                      "lock in a gain of $0.20.", d["lines"][0])
        self.near.price = .32
        self.assertIn("lock in a loss of $0.20.", self.review(rep, "ask", "67.5", "50")["lines"][0])
        self.near.price = None
        self.assertIn("at most one party can win.", self.review(rep, "ask", "67.5", "50")["lines"][0])
        self.assertNotIn("other party", self.review(rep, "bid", "66", "50")["lines"][0])

    def test_only_the_watched_markets_and_never_without_the_word_now(self):
        self.assertFalse(self.look(slug="another-market")["ok"])
        self.assertFalse(self.look(side="sell")["ok"])
        self.assertFalse(self.look(qty="")["ok"])
        d = self.review(side="ask", price="33", qty="100")          # the usual form never trades at once
        self.assertIn("would trade at once", d["note"])
        self.assertFalse(self.o.handle("review", {"slug": OH, "side": "ask", "price": "33", "qty": "100", "now": "yes"})["ok"])


class Tape(unittest.TestCase):
    """The tracker keeps what he paid."""

    def tracker(self):
        class Live:
            class books:
                bids, asks = {}, {}
            tick = {}
        class Terms:
            by_slug, read_at = {}, 0.0
        return mine.Mine(Live(), Terms())

    @staticmethod
    def row(tid, slug, intent, qty, price, at, oid="A1", taker=False):
        ex = {"order": {"id": oid, "marketSlug": slug, "intent": intent, "side": "", "quantity": qty, "cumQuantity": qty,
                        "leavesQuantity": 0}, "lastShares": str(qty), "lastPx": {"value": str(price), "currency": "USD"},
              "transactTime": at}
        return {"type": "ACTIVITY_TYPE_TRADE",
                "trade": {"id": tid, "marketSlug": slug, "createTime": at, "isAggressor": taker,
                          "aggressorExecution" if taker else "passiveExecution": ex}}

    def test_what_he_paid_is_there_after_a_restart_and_an_older_state_still_loads(self):
        m = self.tracker()
        rows = [self.row("t2", "m-1", "ORDER_INTENT_SELL_LONG", 5, .5, "2026-12-21T20:00:00Z", "A2"),
                self.row("t1", "m-1", "ORDER_INTENT_BUY_LONG", 15, .4, "2026-12-01T20:00:00Z"),
                self.row("t0", "m-old", "ORDER_INTENT_BUY_LONG", 15, .4, "2026-10-01T20:00:00Z", "A3")]
        now = 1_797_900_000.0
        m.take_trades(rows, now)
        m.take_positions({"m-1": 10.0}, now)
        self.assertAlmostEqual(m.paid_for("m-1"), .4)
        self.assertEqual(set(m.tape), {"m-1"})                       # no shares, and an old trade: not kept
        m.take_trades(rows, now + 60)                               # the same rows again change nothing
        self.assertAlmostEqual(m.paid_for("m-1"), .4)
        again = self.tracker()
        self.assertTrue(again.take_state(json.loads(json.dumps(m.state()))))
        again.take_positions({"m-1": 10.0}, now)
        self.assertAlmostEqual(again.paid_for("m-1"), .4)
        old = {k: v for k, v in m.state().items() if k != "tape"}
        self.assertTrue(again.take_state(old))
        self.assertIsNone(again.paid_for("m-1"))
        self.assertFalse(again.take_state({**old, "tape": {"m-1": {"t1": ["x"]}}}))

    def test_how_many_holdings_have_no_way_out_yet(self):
        m = self.tracker()
        m.take_positions({"m-1": 10.0, "m-2": -5.0, "m-3": 4.0, "not-watched": 9.0}, 1000.0)
        m.live.books.bids = {"m-1": {}, "m-2": {}, "m-3": {}}
        self.assertEqual(m.loose(1000.0), 3)
        m.by_market = {"m-1": [{"side": "ask", "qty": 10.0}], "m-2": [{"side": "ask", "qty": 5.0}],
                       "m-3": [{"side": "ask", "qty": 3.0}]}
        self.assertEqual(m.loose(1000.0), 2)
        d, r = "pvwc-usp-mi-2028-11-07-dem", "pvwc-usp-mi-2028-11-07-rep"
        m.live.books.bids = {d: {}, r: {}}
        m.by_market = {}
        m.take_positions({d: -10.0}, 1000.0)
        self.assertEqual(m.loose(1000.0), 1)
        m.by_market = {r: [{"side": "ask", "qty": 10.0}]}             # an ask on the other party takes them out
        self.assertEqual(m.loose(1000.0), 0)
        m.by_market = {}
        m.take_positions({d: -10.0, r: -10.0}, 1000.0)                # short both: locked in
        self.assertEqual(m.loose(1000.0), 0)
        m.take_positions({d: 10.0, r: 10.0}, 1000.0)
        self.assertEqual(m.loose(1000.0), 2)

    def test_the_free_money_is_the_row_with_the_money_in_it(self):
        def fake(host, path, params):
            self.assertEqual(path, "/v1/account/balances")
            return {"balances": [{"buyingPower": 0}, {"buyingPower": {"value": "1234.5", "currency": "USD"}}, {"x": 1}]}
        self.assertEqual(mine.Account(lambda m, p: {}, get=fake).power(), 1234.5)
        self.assertIsNone(mine.Account(lambda m, p: {}, get=lambda *a: {}).power())


class Running(Whole):
    """The recorder as the server runs it: he buys, the tab shows the way
    out, and one tap sells."""

    test_one_order_goes_out_and_comes_off = None
    test_turned_off_there_is_no_order_call = None

    async def test_from_a_fill_to_the_way_out(self):
        async def during(port, ex):
            async def tab(ready, tries=14):
                for _ in range(tries):
                    code, _h, body = await get(port, "/live/shares.json", {"X-Dash-Key": "pw"})
                    self.assertEqual(code, 200)
                    d = json.loads(body)
                    if ready(d):
                        return d
                    await asyncio.sleep(0.3)
                self.fail(d)
            self.assertEqual((await get(port, "/live/shares.json"))[0], 401)            # never without the key
            self.assertEqual((await tab(lambda d: d["read_at_ms"]))["rows"], [])
            ask = json.dumps({"slug": "m-0", "side": "bid", "price": "1", "qty": "10"}).encode()
            _c, d = await post(port, "/live/order/review", ask, GOOD)
            _c, p = await post(port, "/live/order/place", json.dumps({"ticket": d["ticket"]}).encode(), GOOD)
            self.assertEqual(p["state"], "placed")
            await asyncio.sleep(0.8)
            ex.fill(p["id"], 4)
            d = await tab(lambda d: d["rows"] and d["rows"][0]["paid"] is not None)
            r = d["rows"][0]
            self.assertEqual((r["s"], r["qty"], r["long"], r["paid"], r["free"]), ("m-0", 4.0, True, .01, 4.0))
            self.assertEqual((d["free_usd"], r["orders"]), (1000.0, []))
            self.assertEqual(r["best"], "rest")
            self.assertEqual([o["id"] for o in (r["now"] or {}).get("in_way", [])] or [p["id"]], [p["id"]])
            _c, _h, body = await get(port, "/live/spots.json?key=pw")
            self.assertEqual(json.loads(body)["loose"], 1)
            # the button's own order: the exit order it names, through the review
            e = r["rest"]
            ask = json.dumps({"slug": "m-0", "side": e["side"], "price": f"{e['price'] * 100:g}", "qty": str(e["qty"])})
            _c, d = await post(port, "/live/order/review", ask.encode(), GOOD)
            self.assertIn("you sell 4 of your 4 shares", d["lines"][0])
            _c, p2 = await post(port, "/live/order/place", json.dumps({"ticket": d["ticket"]}).encode(), GOOD)
            self.assertEqual(p2["state"], "placed")
            d = await tab(lambda d: d["rows"][0]["orders"])
            self.assertEqual((d["rows"][0]["free"], d["rows"][0]["orders"][0]["id"]), (0.0, p2["id"]))
        await self.run_it(during)


if __name__ == "__main__":
    unittest.main()
