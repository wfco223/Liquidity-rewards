"""The Recommended tab (owner, 2026-12-22: "a recommended tab on the
website, that the site opens to, with how to fix drops or if it's
something that can't really be fixed an explanation"): the cause of a
drop is named by the rule of the program, a fix really brings the reward
back, and what cannot be fixed says so."""

import asyncio
import collections
import json
import os
import re
import tempfile
import unittest
from unittest import mock

from recorder import drops, live, main, mine, spots, terms
from recorder.tests.test_live import get
from recorder.tests.test_orders import GOOD, OH, Whole, post

NOW = 1_797_950_700.0
VA = {"pid": "politics_5", "pool": 5.0, "target": 200.0, "df": 0.6, "max_spread": 0.055, "event_n": 2, "side_pool": 1.25}
# Virginia, Democrat, on 2026-12-22 at 9:44 AM as it was recorded: 124 shares had left the bids at 9:30:07
BIDS = {"0.838": "85.5", "0.837": "100.97", "0.738": "160", "0.737": "205", "0.43": "1"}
ASKS = {"0.839": "311.49", "0.867": "100", "0.941": "97", "0.942": "97"}


def his(side="ask", price=.839, qty=310.56, oid="a", intent=None, idle=600, **more):
    return {"id": oid, "side": side, "price": price, "qty": qty, "intent": intent or ("BUY_LONG" if side == "bid" else "BUY_SHORT"),
            "idle_ms": int((NOW - idle) * 1000) if idle else 0, "first_ms": 0, **more}


def market(bids=BIDS, asks=ASKS, orders=(), term=VA, tick=.001, rate=.2, cost=.003, avg=None, paid=None, low=None):
    """One market with his orders in it, as the server hands it over: `rate`
    fills a day, `cost` dollars a share that fills."""
    orders = [dict(o) for o in orders]
    if term is not None:
        for o, e in zip(orders, spots.own_estimates(bids, asks, tick, term, orders)):
            o.update(est_day=e["est_day"], pays=e["pays"], why=e["why"])
            o.setdefault("lately", o["est_day"])
            if o["pays"]:
                o["idle_ms"] = 0
    else:
        for o in orders:
            o.update(est_day=0.0, pays=False, why="no reward program on this market", lately=0.0)
    return {"net": 0.0, "bids": bids, "asks": asks, "tick": tick, "term": term, "his": orders, "fills_day": lambda s, p: rate,
            "average": lambda s, p, q: avg, "fill_cost": lambda s, p, q: cost * q, "while_paid": lambda o: paid, "last_short": lambda: low or {}}


def row(m, side="ask", was=1.2, **kw):
    return drops.row(m, side, was, NOW, **kw)


def after(m, r):
    """What all his orders in the market earn once he has tapped each button of the row."""
    off = tuple(o for o in m["his"] if any(f["do"] == "move" and f["id"] == o["id"] for f in r["fix"]))
    return drops.earns_with(m, [{k: f[k] for k in ("side", "price", "qty")} for f in r["fix"]], off)[0]


class Stopped(unittest.TestCase):
    def test_the_case_of_22_december_the_other_side_is_a_few_shares_short(self):
        m = market(orders=[his()])
        r = row(m)
        self.assertEqual((r["state"], r["now"], r["was"], r["since_ms"]), ("stopped", 0.0, 1.2, int((NOW - 600) * 1000)))
        self.assertEqual(r["why"], "The bid side has 186.47 shares within 5.5¢ of the midpoint. It must have 200, or nobody is paid here.")
        f, = r["fix"]                                    # 13.53 shares are missing; and a tenth of the target more
        self.assertEqual((f["do"], f["side"], f["price"], f["qty"], f["title"]), ("place", "bid", .789, 34.0, "Rest a bid: 34 at 78.9¢"))
        self.assertEqual(f["sub"], "$26.83 · about $1.25 a day more · almost never fills")
        self.assertEqual(f["also"], "By the order book now, your orders here earn about $1.25 a day more in total with it.")
        self.assertAlmostEqual(after(m, r) - 0.0, r["gain"], places=6)
        self.assertGreater(after(m, r), 1.2)             # his ask earns again; the new bid itself earns nothing

    def test_the_extra_shares_rest_where_they_are_the_last_to_go(self):
        """Owner, 2026-12-22: "put the extra shares far away from the midpoint so they are less likely to get snatched up"."""
        il = {**VA, "target": 500.0, "df": .5, "side_pool": 2.5}      # Illinois, Democrat, at 11:00 AM that day
        m = market({"0.937": "160.69", "0.936": "133.54", "0.927": "100", "0.442": "19"}, {"0.938": "2078.18", "0.94": "99"},
                   [his("bid", .937, 53.36)], il, cost=.028)
        r = row(m, "bid", was=.05)
        f, = r["fix"]
        self.assertEqual((f["title"], f["sub"]), ("Rest a bid: 156 at 88.8¢", "$138.53 · about $0.59 a day more · almost never fills"))
        near = drops.offer(m, [{"side": "bid", "price": .937, "qty": 156.0}])
        self.assertGreater(near["gain"], r["gain"])      # at the best price they would earn more, and be the first to go
        self.assertGreater(near["risk"], 50 * r["risk"])
        v = drops.now_of(m)
        for side in ("bid", "ask"):                      # on both sides: half a cent inside the 5.5 cents of the limit
            self.assertAlmostEqual(abs(drops.far_price(m, v, side) - v["mid"]), .05, delta=.001)

    def test_a_side_that_starts_and_stops(self):
        """Illinois, Democrat, on 2026-12-22: each six minutes somebody's 105.77 shares fill the bid side for half a minute, and
        with them come 161 more at 93.6 cents. So his order earned 41 cents a day while it was paid, and not 59."""
        il = {**VA, "target": 500.0, "df": .5, "side_pool": 2.5}
        bids, asks = {"0.937": "160.69", "0.936": "133.54", "0.927": "100", "0.442": "19"}, {"0.938": "2078.18", "0.94": "99"}
        hour = lambda: (.1, 60.0, 9)
        r = row(market(bids, asks, [his("bid", .937, 53.36)], il, cost=.028, paid=.405), "bid", was=1.2, hour=hour)
        f, = r["fix"]
        self.assertEqual((f["title"], f["sub"]), ("Rest a bid: 156 at 88.8¢", "$138.53 · about $0.41 a day more · almost never fills"))
        self.assertEqual(r["say"], "This market starts and stops: it paid 10% of the last hour.")
        self.assertEqual(f["also"], "By the order book now, your orders here earn about $0.59 a day more in total with it. It was about $0.41 while "
                                    "this market paid before, because other people's orders come back too.")
        # and in the half minute in which it is paid: the same order, for what the side holds when they are gone
        full = {"0.937": "181.69", "0.936": "294.68", "0.927": "100", "0.888": "105.77"}
        o = his("bid", .937, 53.36, idle=None, lately=.05)
        m = market(full, asks, [o], il, cost=.028, paid=.405, low={"bid": 394.23, "ask": 501.0})
        r = row(m, "bid", was=1.2, hour=hour)
        self.assertEqual((r["state"], r["why"]), ("back", "This market starts and stops: it paid 10% of the last hour. When it stops, the bid side has "
                                                          "394.23 shares, and it must have 500."))
        g, = r["fix"]                                    # the asks held enough: 501 is only as far as they were counted
        self.assertEqual((g["side"], g["price"], g["qty"]), (f["side"], f["price"], f["qty"]))
        self.assertAlmostEqual(r["gain"], .9 * m["his"][0]["est_day"], places=3)
        # one stop in the hour is no such market: then it earns less because other people came in
        self.assertEqual(row(market(full, asks, [o], il), "bid", was=1.2, hour=lambda: (.6, 60.0, 1))["state"], "less")
        # and it stays on the tab in the first minute of each stop
        just = [his("bid", .937, 53.36, idle=5)]
        self.assertEqual(row(market(bids, asks, just, il), "bid", was=1.2, hour=hour)["fix"][0]["qty"], 156.0)
        self.assertIsNone(row(market(bids, asks, just, il), "bid", was=1.2, hour=lambda: (.98, 60.0, 0)))

    def test_the_far_price_at_the_edges(self):
        for bids, asks, tick, spread, want in (({"0.03": "9"}, {"0.04": "9"}, .01, .045, (.01, .07)), ({"0.97": "9"}, {"0.98": "9"}, .01, .045, (.94, .99)),
                                               ({"0.970": "9"}, {"0.980": "9"}, .001, .045, (.935, .999)), ({"0.45": "9"}, {"0.55": "9"}, .01, .055, (.45, .55)),
                                               ({"0.450": "9"}, {"0.460": "9"}, .001, 0.0, (.001, .999))):
            m = market(bids, asks, tick=tick, term={**VA, "max_spread": spread})
            v = drops.now_of(m)
            got = tuple(drops.far_price(m, v, s) for s in ("bid", "ask"))
            if spread == .055 and tick == .01:           # the best price itself is near the limit: never in front of it
                self.assertEqual(got, want)
            for side, p in zip(("bid", "ask"), got):
                self.assertTrue(tick - 1e-9 <= p <= 1 - tick + 1e-9, (side, p))
                self.assertLessEqual(abs(p - v["mid"]), (spread or 1.0) + 1e-9)
                self.assertTrue(p <= v["best"]["bid"] + 1e-9 if side == "bid" else p >= min(v["best"]["ask"], 1 - tick) - 1e-9)
            if spread != .055:
                self.assertEqual(got, want)

    def test_extra_shares_never_go_to_the_best_price(self):
        """His ask earns less than a cent: 35 shares at the best bid would earn by themselves, but that is no fix, it is a new risk."""
        m = market({"0.838": "185", "0.738": "160"}, orders=[his(qty=2.0)], asks={"0.839": "400"}, rate=.02)
        self.assertTrue(drops.helps(drops.offer(m, [{"side": "bid", "price": .838, "qty": 35.0}])))
        r = row(m)
        self.assertEqual(r["fix"], [])
        self.assertTrue(r["say"].startswith("To fill it takes 35 shares in bids, for $27.62. That earns about $0.01 a day more, and fills cost about $0.00 a day."), r["say"])

    def test_after_the_fix_nothing_is_left_to_fix(self):
        m = market(orders=[his()])
        f, = row(m)["fix"]
        bids = {**BIDS, str(f["price"]): str(f["qty"])}
        again = market(bids, orders=[his(), his("bid", f["price"], f["qty"], "b", holds=True)])
        self.assertIsNone(row(again, was=1.2))
        self.assertIsNone(row(again, "bid", was=0.0))

    def test_shares_that_hold_the_side_move_with_the_midpoint(self):
        """The midpoint went up, and the shares that he put there for the Target Size are outside the limit."""
        m = market({"0.858": "85.5", "0.857": "100.97", "0.789": "34"}, {"0.859": "311.49", "0.90": "200"},
                   [his("ask", .859, 310.56), his("bid", .789, 34, "b", holds=True)])
        r = row(m)
        f, = r["fix"]
        self.assertEqual((f["do"], f["id"], f["side"], f["price"], f["qty"], f["title"]), ("move", "b", "bid", .809, 34, "Move your bid for 34 to 80.9¢"))
        self.assertEqual(f["sub"], "about $1.25 a day more · almost never fills")
        self.assertAlmostEqual(after(m, r), r["gain"], places=6)
        self.assertIsNone(row(m, "bid", was=0.0))        # it is no order that stopped
        few = market({"0.858": "45", "0.789": "34"}, {"0.859": "311.49"}, [his("ask", .859, 310.56), his("bid", .789, 34, "b", holds=True)])
        self.assertEqual([(f["do"], f["qty"]) for f in row(few)["fix"]], [("place", 175.0)])     # it is not enough any more: more shares

    def test_both_sides_are_short(self):
        m = market({"0.10": "150"}, {"0.11": "120"}, [his("ask", .11, 100)], {**VA, "max_spread": .055}, tick=.01)
        r = row(m)
        self.assertIn("Both sides are too small: 150 shares in bids and 120 in asks within 5.5¢ of the midpoint. Each side must have 200", r["why"])
        self.assertEqual([(f["side"], f["qty"]) for f in r["fix"]], [("bid", 70.0), ("ask", 100.0)])
        self.assertEqual(r["fix"][0]["sub"], "$4.20 · both orders are necessary")
        self.assertTrue(all(f["also"].endswith("a day more in total with both orders.") for f in r["fix"]))
        self.assertAlmostEqual(after(m, r), r["gain"], places=6)

    def test_more_money_than_he_has_or_than_it_brings_is_no_fix(self):
        m = market(orders=[his()])
        r = row(m, free_usd=20.0, six=lambda: (.84, 360.0))
        self.assertEqual((r["fix"], r["cancel"]), ([], ""))
        self.assertEqual(r["say"], "To fill it takes 34 shares in bids, for $26.83, and you have $20.00 free. This market paid 84% of the last 6 hours, "
                                   "so it can start again by itself. You can wait.")
        dear = market(orders=[his()], rate=200.0, cost=.05)
        r = row(dear, six=lambda: (.2, 360.0))
        self.assertIn("That earns about $1.25 a day more, and fills cost about $1.87 a day.", r["say"])
        self.assertIn("This market paid only 20% of the last 6 hours. An order that earns nothing can still fill. Cancel it", r["say"])
        self.assertEqual(r["cancel"], "a")
        self.assertIn("paid nobody in the last 45 minutes", row(dear, six=lambda: (0.0, 45.0))["say"])

    def test_an_exit_order_is_never_to_be_cancelled(self):
        m = market(orders=[his(intent="SELL_LONG")], rate=200.0, cost=.05)
        r = row(m, six=lambda: (0.0, 360.0))
        self.assertEqual((r["cancel"], r["say"].endswith("It still offers your shares. Leave it.")), ("", True))
        behind = market({"0.60": "900"}, {"0.61": "300", "0.70": "50"}, [his("ask", .65, 50, intent="SELL_LONG")], tick=.01)
        self.assertEqual((row(behind)["fix"], row(behind)["shares"]), ([], True))

    def test_better_prices_took_the_reward(self):
        asks = {"0.60": "250", "0.61": "100", "0.64": "80"}
        m = market({"0.59": "900"}, asks, [his("ask", .64, 80)], tick=.01)
        r = row(m)
        self.assertEqual(r["why"], "The best ask is 60¢ now. Yours is 4 steps behind it, and the orders in front of you take all of the reward.")
        f, = r["fix"]
        self.assertEqual((f["do"], f["id"], f["price"], f["qty"]), ("move", "a", .6, 80))
        self.assertIn("Move it to 60¢", f["title"])
        self.assertAlmostEqual(after(m, r), r["gain"], places=6)
        self.assertAlmostEqual(r["gain"], 1.25 * 80 / 330, places=6)
        r = row(market({"0.59": "900"}, asks, [his("ask", .64, 80)], tick=.01, rate=0.0, avg=.11))
        self.assertAlmostEqual(r["gain"], .11, places=6)    # over six hours it earned less than now: the button has the smaller number
        self.assertEqual((r["fix"][0]["sub"], r["fix"][0]["also"]),
                         ("about $0.11 a day more", "By the order book now, your orders here earn about $0.30 a day more in total with it."))
        dear = row(market({"0.59": "900"}, asks, [his("ask", .64, 80)], tick=.01, rate=5.0, cost=.02))
        self.assertEqual((dear["fix"], dear["cancel"]), ([], "a"))
        self.assertIn("At 60¢ it would earn about $0.30 a day more, and its fills would cost about $7.20 a day more. It earns again only when the price comes back to it.",
                      dear["say"])

    def test_a_move_needs_the_money_for_both_orders(self):
        m = market({"0.59": "900"}, {"0.60": "250", "0.61": "100", "0.64": "80"}, [his("ask", .64, 80)], tick=.01)
        self.assertEqual(row(m, free_usd=32.0)["fix"][0]["do"], "move")        # 80 short at 60¢ take $32.00
        r = row(m, free_usd=31.0)
        self.assertEqual((r["fix"], r["cancel"]), ([], "a"))
        self.assertEqual(r["say"], "At 60¢ it would earn about $0.30 a day more. The new order goes first, so a move takes $32.00, "
                                   "and you have $31.00 free. Cancel it, then place it there.")

    def test_too_far_from_the_midpoint(self):
        m = market({"0.59": "900"}, {"0.60": "150", "0.62": "100", "0.70": "80"}, [his("ask", .70, 80)], tick=.01)
        r = row(m)
        self.assertEqual(r["why"], "Your price is 10.5¢ from the midpoint. Only orders within 5.5¢ of it are paid.")
        # one step behind the best price: 30 of the 43 cents a day that can be had, and less than half of the fills
        self.assertEqual((r["fix"][0]["do"], r["fix"][0]["price"], r["fix"][0]["sub"]), ("move", .61, "about $0.30 a day more · fills cost about $0.02 a day more"))
        self.assertAlmostEqual(after(m, r), r["gain"], places=6)

    def test_alone_on_a_side_there_is_no_price_to_join(self):
        m = market({"0.40": "900"}, {"0.70": "300"}, [his("ask", .70, 300)], tick=.01)
        r = row(m, six=lambda: (0.0, 360.0))
        self.assertEqual((r["fix"], r["cancel"]), ([], "a"))
        self.assertIn("15¢ from the midpoint", r["why"])
        self.assertIn("are 30¢ apart, which is too far for this program. This market paid nobody in the last 6 hours.", r["say"])

    def test_the_spread_is_too_wide_an_empty_side_and_no_program(self):
        wide = row(market({"0.40": "100", "0.50": "20"}, {"0.70": "300", "0.55": "30"}, [his("ask", .55, 30)], tick=.01, term={**VA, "max_spread": .02}))
        self.assertIn("are 5¢ apart, which is too far for this program.", wide["say"])
        empty = row(market({}, ASKS, [his()]), six=lambda: (0.0, 360.0))
        self.assertEqual(empty["why"], "There are no bids in this market now, so there is no midpoint and nobody is paid.")
        ended = row(market(orders=[his()], term=None))
        self.assertEqual((ended["why"], ended["cancel"]), ("The reward program of this market ended.", "a"))
        self.assertTrue(ended["say"].startswith("You cannot change that."))

    def test_a_short_gap_says_nothing(self):
        m = market(orders=[his(idle=20)])
        self.assertIsNone(row(m))
        self.assertIsNone(row(market(orders=[his(idle=None)])))       # not known since when: the recorder is not sure


class NotNeeded(unittest.TestCase):
    """Support orders (owner, 2026-12-22: "add situations like that in the recommended tab to cancel")."""
    BOOK = {"0.108": "300", "0.147": "156"}

    def m(self, asks=None, support=None, **kw):
        o = his("ask", .147, 156.0, "s", idle=None, holds=True, far=True, **(support or {}))
        m = market({"0.097": "900"}, asks or self.BOOK, [o, his("bid", .097, 515.46, "b", idle=None)], **kw)
        m["his"][0].update(holds=True, far=True)
        return m

    def test_the_others_hold_the_side(self):
        r = drops.not_needed(self.m(), "ask", lambda o: 3 * 3600.0)
        self.assertEqual((r["state"], r["cancel"], r["money"], r["fix"]), ("spare", "s", 156 * .853, []))
        self.assertEqual(r["why"], "This order holds the ask side at its minimum of 200 shares, and the side does not need it: it has 300 without this "
                                   "order, and it had enough for the last 3 hours.")
        self.assertIn("A cancel takes $133.07 off the orders that can fill. Your other orders here earn $", r["say"])
        self.assertIsNone(drops.not_needed(self.m(), "bid", lambda o: 3 * 3600.0))       # his bid earns: it is no support order

    def test_when_it_stays(self):
        self.assertIsNone(drops.not_needed(self.m(), "ask", lambda o: 2 * 3600.0))                             # not long enough
        self.assertIsNone(drops.not_needed(self.m({"0.108": "210", "0.147": "156"}), "ask", lambda o: 1e9))    # only just enough
        self.assertIsNone(drops.not_needed({**self.m(), "net": 50.0}, "ask", lambda o: 1e9))                   # it takes his shares out
        self.assertIsNone(drops.not_needed(self.m(support={"intent": "SELL_LONG"}), "ask", lambda o: 1e9))
        self.assertIsNone(drops.not_needed(self.m(term=None), "ask", lambda o: 1e9))

    def test_a_fill_would_make_the_short_larger(self):
        self.assertIn("A fill would add to the 181.82 shares that you are short here.",
                      drops.not_needed({**self.m(), "net": -181.82}, "ask", lambda o: 1e9)["say"])

    def test_two_support_orders_go_one_at_a_time(self):
        m = self.m()
        m["his"].append({**m["his"][0], "id": "t", "price": .148, "qty": 20.0})
        m["asks"] = {**self.BOOK, "0.148": "20"}
        self.assertEqual(drops.not_needed(m, "ask", lambda o: 1e9)["cancel"], "s")

    def test_how_long_the_others_held_it(self):
        past, t0 = spots.Past(), NOW - 7200
        o = {"side": "ask", "price": .147, "qty": 156.0, "first_ms": (t0 + 1800) * 1000}
        full, short = ((.108, 300.0),), ((.108, 100.0), (.147, 156.0))
        past.snaps["m"] = collections.deque([(t0, .1, ((.097, 900.0),), full), (t0 + 3600, .1, ((.097, 900.0),), short),
                                             (t0 + 3660, .1, ((.097, 900.0),), full)])
        past.at = NOW
        self.assertEqual(past.held_for("m", o, .001, VA, NOW, 3 * 3600), 3540.0)          # from the end of the gap that his order covered
        past.snaps["m"][1] = (t0 + 3600, spots.UNKNOWN, (), ())
        self.assertEqual(past.held_for("m", o, .001, VA, NOW, 3 * 3600), 7140.0)          # not recorded: not counted
        self.assertEqual(past.held_for("m", o, .001, VA, NOW, 1800), 1800.0)
        self.assertEqual(past.held_for("other", o, .001, VA, NOW, 1800), 0.0)


class WornOut(unittest.TestCase):
    """An old order that no longer pays for its fills (owner, 2026-12-26: "I don't think [choosing each day]
    makes much sense where I'm in a stable market and making money")."""
    def look(self, earns=.03, cost=1.0, **kw):
        o = {**his("bid", .30, 100.0, "o"), "est_day": earns, "lately": earns, "share": .02, "life_s": 4 * 86400.0,
             "first_day": [.5, .55, 100.0], **kw}
        m = market({"0.30": "900"}, {"0.33": "900"}, [o])
        return drops.worn_out({**m, "his": [o], "fills_day": lambda side, price: .1, "fill_cost": lambda side, price, qty: cost}, o)

    def test_it_is_listed_with_a_cancel(self):
        r = self.look()
        self.assertEqual((r["state"], r["cancel"], r["fix"]), ("worn", "o", []))
        self.assertEqual(r["why"], "It earned $0.55 a day at the start, 4 days ago. Now you have 2% of the side.")
        self.assertEqual(r["say"], "It earns $0.03 a day now, and its fills cost about $0.10 a day. You can cancel it.")
        self.assertIn("was expected to earn $0.40", self.look(first_day=None, pred={"day": .4})["why"])

    def test_an_order_that_is_worth_something_stays(self):
        self.assertIsNone(self.look(earns=.12))
        self.assertIsNone(self.look(cost=.1))                             # much less than at the start, but its fills cost next to nothing
        self.assertIsNone(self.look(life_s=3600.0))
        self.assertIsNone(self.look(lately=.3))                           # only this minute is bad
        self.assertIsNone(self.look(intent="SELL_LONG"))
        self.assertIsNone(self.look(holds=True))


class Less(unittest.TestCase):
    BIDS, ASKS = {"0.30": "900"}, {"0.31": "250", "0.32": "400"}

    def m(self, asks=None, qty=80.0, price=.31, **kw):
        o = his("ask", price, qty, idle=None, lately=kw.pop("lately", 0.0), intent=kw.pop("intent", None))
        return market(self.BIDS, asks or self.ASKS, [o], tick=.01, **kw)

    def test_other_people_came_in(self):
        m = self.m(rate=5.0, cost=.02)                      # his 80 of the 250 at the best price
        then = (0.0, .305, ((.30, 900.0),), ((.31, 100.0), (.32, 400.0)))
        r = row(m, was=1.0, pool_then=1.25, then=then)
        self.assertEqual((r["state"], r["fix"]), ("less", []))
        self.assertEqual(r["why"], "Other people rest more here. Your part of the ask side was 80%. It is 32% now.")
        self.assertIn("so each person gets less. Your order earns $0.40 a day now, and its fills cost about $8.00 a day. Cancel it", r["say"])
        self.assertEqual(r["cancel"], "a")
        r = row(self.m(rate=.2, cost=.003), was=1.0, pool_then=1.25, then=then)
        f, = r["fix"]                                       # cheap fills: the same shares again pay
        self.assertEqual((f["do"], f["title"]), ("place", "Add 80 more at 31¢"))
        self.assertAlmostEqual(after(m, r) - m["his"][0]["est_day"], r["gain"], places=6)
        r = row(self.m(rate=1.4, cost=.004), was=.9, pool_then=1.25, then=then)
        self.assertEqual((r["fix"], r["cancel"]), ([], ""))     # they do not, and he reads the two numbers
        self.assertTrue(r["say"].endswith("so each person gets less. 80 more shares would earn about $0.21 a day more, and their fills "
                                          "cost about $0.45 a day. The order still earns. Leave it."), r["say"])
        r = row(self.m(rate=.2, cost=.003), was=1.0, pool_then=1.25, then=then, free_usd=10.0)
        self.assertEqual(r["fix"], [])                      # they do, and he has not the money
        self.assertIn("80 more shares take $55.20, and you have $10.00 free. The order still earns. Leave it.", r["say"])
        r = row(self.m(rate=.2, cost=.003, intent="SELL_LONG"), was=1.0, pool_then=1.25, then=then)
        self.assertTrue(r["say"].endswith("You cannot change that. The order still earns. Leave it."), r["say"])

    def test_a_fix_that_can_fill_must_be_worth_its_risk(self):
        """Owner, 2026-12-22: the fixes should add "the least amount of risk". That morning the tab wanted 9 shares more for
        6 cents a day, and 73 more for 36 cents with 29 cents of fills."""
        one = {"add": [], "off": (), "money": 9.0, "rare": False}
        for gain, risk, yes in ((.06, 0.0, False), (.36, .29, False), (.10, 0.0, True), (.36, .17, True), (.36, .19, False), (.12, .03, False), (.30, -.2, True)):
            self.assertEqual(drops.helps({**one, "gain": gain, "risk": risk}), yes, (gain, risk))
        self.assertTrue(drops.helps({**one, "gain": .06, "risk": 0.0, "rare": True}))        # one that almost never fills adds no such risk
        self.assertFalse(drops.helps({**one, "gain": .04, "risk": 0.0, "rare": True}))
        then = (0.0, .305, ((.30, 900.0),), ((.31, 100.0), (.32, 400.0)))
        r = row(self.m(rate=.75, cost=.004), was=1.0, pool_then=1.25, then=then)
        self.assertEqual((r["fix"], r["cancel"]), ([], ""))
        self.assertIn("80 more shares would earn about $0.21 a day more, and their fills cost about $0.24 a day. The order still earns. Leave it.", r["say"])

    def test_no_more_shares_than_the_drop_needs(self):
        then = (0.0, .305, ((.30, 900.0),), ((.31, 100.0), (.32, 400.0)))
        r = row(self.m(rate=.1, cost=.003), was=.6, pool_then=1.25, then=then)          # it must earn 8 cents more to be no drop
        self.assertEqual(r["fix"], [])                   # 28 shares do that: too little for a new risk, and more shares are more risk
        self.assertIn("28 more shares would earn only about $0.09 a day more. The order still earns. Leave it.", r["say"])
        f, = row(self.m(rate=.1, cost=.003), was=.7, pool_then=1.25, then=then)["fix"]
        self.assertEqual((f["title"], f["sub"]), ("Add 60 more at 31¢", "$41.40 · about $0.16 a day more · fills cost about $0.02 a day"))

    def test_the_best_price_moved_away(self):
        m = self.m({"0.31": "100", "0.32": "400"}, price=.32, qty=100.0)
        then = (0.0, .315, ((.31, 900.0),), ((.32, 400.0),))
        r = row(m, was=1.0, pool_then=1.25, then=then)
        self.assertEqual(r["why"], "The best ask is 31¢ now. Yours is 1 step behind it, and each step makes your part smaller (×0.6).")
        self.assertEqual((r["fix"][0]["do"], r["fix"][0]["price"]), ("move", .31))
        self.assertAlmostEqual(after(m, r) - m["his"][0]["est_day"], r["gain"], places=6)

    def test_the_reward_was_cut_and_a_part_filled(self):
        r = row(self.m(), was=1.0, pool_then=5.0)
        self.assertEqual(r["why"], "The reward for this side was $5.00 a day. It is $1.25 now.")
        self.assertTrue(r["say"].startswith("The exchange sets it, and you cannot change that."))
        r = row(self.m(), was=1.0, pool_then=1.25, filled=120.0)
        self.assertEqual(r["why"], "120 of its 200 shares filled, so a smaller order rests.")

    def test_a_small_or_a_new_change_is_no_drop(self):
        self.assertIsNone(row(self.m(lately=.4), was=.42, pool_then=1.25))       # 5% less
        self.assertIsNone(row(self.m(lately=1.0), was=1.0, pool_then=1.25))      # a minute ago it still earned
        self.assertIsNone(row(market(self.BIDS, self.ASKS, [his("ask", .31, 1, idle=None)], tick=.01), was=.05))

    def test_it_earns_again(self):
        m = self.m(lately=.1)
        r = row(m, was=.4, hour=lambda: (1.0, 60.0, 0))
        self.assertEqual((r["state"], r["why"], r["fix"], r["say"]), ("back", "", [], ""))
        thin = market({"0.30": "205"}, self.ASKS, [his("ask", .31, 80, idle=None, lately=.1)], tick=.01)
        r = row(thin, was=.4, hour=lambda: (.62, 60.0, 1))
        self.assertIn("this market paid only 62% of the last hour: the bid side has 205 shares and must have 200", r["why"])
        some = self.m(lately=.25)                        # it was never at nothing, and it is back: no card for that
        self.assertIsNone(row(some, was=.4, hour=lambda: (1.0, 60.0, 0)))
        self.assertEqual([(f["side"], f["qty"]) for f in r["fix"]], [("bid", 15.0)])
        self.assertRegex(r["fix"][0]["also"], r"with it\. It also keeps this market paid: the stops cost you about \$0\.1\d a day\.$")


class Gone(unittest.TestCase):
    def left(self, how, qty=80.0, side="ask"):
        return {"id": "z", "s": "x", "side": side, "price": .31, "qty": qty, "left_ms": int((NOW - 900) * 1000), "how": how}

    def m(self, **kw):
        return market(Less.BIDS, Less.ASKS, [], tick=.01, **kw)

    def test_what_left_can_go_back(self):
        r = row(self.m(), left=self.left("gone"))
        self.assertEqual((r["state"], r["now"], r["orders"][0]["qty"]), ("gone", 0, 80.0))
        self.assertIn("The exchange removed it, or you cancelled it in the app of the exchange.", r["why"])
        self.assertEqual((r["fix"][0]["do"], r["fix"][0]["title"]), ("place", "Rest it again: ask 80 at 31¢"))
        self.assertEqual(row(self.m(rate=9.0, cost=.05), left=self.left("gone"))["say"],
                         "At 31¢ the same order would earn about $0.30 a day now, and its fills would cost about $36.00 a day.")

    def test_a_fill_offers_the_way_out_first(self):
        own = {"free": 80.0, "best": "rest", "rest": {"side": "bid"}}
        r = row(self.m(), left=self.left("filled"), own=own)
        self.assertEqual((r["why"], r["fix"], r["own"]), ("It filled.", [], own))
        r = row(self.m(), left=self.left("filled"), own={"free": 0.0, "best": "rest"})
        self.assertEqual((r["fix"], r["say"]), ([], "The Shares tab shows what is best to do with the shares."))
        for s, where in (("x", ""), ("y", " on the other party")):          # the way out rests already
            r = row(self.m(), left=self.left("filled"), own={"free": 0.0, "best": "rest", "orders": [{"s": s, "side": "bid", "qty": 80.0, "price": .3}]})
            self.assertEqual((r["fix"], r["say"]), ([], f"Your exit order rests: bid 80 at 30¢{where}. There is nothing more to do now."))
        r = row(self.m(), left={**self.left("filled"), "intent": "SELL_LONG"})
        self.assertEqual((r["fix"], r["say"]), ([], "It took your shares out, so there is nothing to fix."))     # it did what it was for
        self.assertEqual(row(self.m(), left=self.left("filled"))["fix"][0]["title"], "Rest it again: ask 80 at 31¢")     # no shares left

    def test_his_own_cancel_and_what_is_not_explained_yet(self):
        self.assertEqual(row(self.m(), left=self.left("cancelled"))["state"], "yours")
        self.assertIsNone(row(self.m(), left=self.left("")))
        self.assertIsNone(row(self.m(), left=None))
        self.assertIsNone(row(self.m(), was=.04, left=self.left("gone")))


class Order(unittest.TestCase):
    def test_one_market_that_stopped_is_one_row_and_the_largest_fix_comes_first(self):
        m = market({"0.838": "85.5", "0.837": "60"}, ASKS, [his(), his("bid", .838, 40, "b", idle=700)])
        ask, bid = row(m), row(m, "bid", was=.3)
        rows = drops.together([{"s": "va", **bid}, {"s": "ga", **row(Less().m(rate=5.0, cost=.02), was=1.0, pool_then=1.25)}, {"s": "va", **ask},
                               {"s": "oh", **row(market({"0.59": "900"}, {"0.60": "250", "0.64": "80"}, [his("ask", .64, 80)], tick=.01))}])
        self.assertEqual([r["s"] for r in rows], ["va", "oh", "ga"])
        va = rows[0]
        self.assertAlmostEqual(va["was"], 1.5)
        self.assertEqual(([o["id"] for o in va["orders"]], va["since_ms"], len(va["fix"])), (["a", "b"], int((NOW - 700) * 1000), 1))


class Kept(unittest.TestCase):
    """What the tracker keeps for it (recorder/mine.py)."""

    def setUp(self):
        self.lv, self.tm = live.Live("a"), terms.Terms(get=lambda p: {})
        self.tm.by_slug, self.tm.read_at = {OH: dict(VA)}, 1.0
        self.lv.apply([{"t": "f", "s": OH, "r": int(NOW * 1e9), "b": [["0.838", "300"]], "a": [["0.839", "400"]], "st": {}}])
        self.m = mine.Mine(self.lv, self.tm)

    def rest(self, *rows):
        return [{"id": i, "s": OH, "side": s, "price": p, "qty": q, "intent": "BUY_LONG" if s == "bid" else "BUY_SHORT", "created": ""}
                for i, s, p, q in rows]

    def run_for(self, start, seconds, rows):
        t = start
        while t <= start + seconds:
            self.m.take_orders([dict(r) for r in rows], t)
            self.m.sample(t)
            t += 20
        return t

    def test_each_side_by_the_quarter_adds_up_to_the_picture(self):
        start = NOW // 900 * 900
        both = self.rest(("a", "ask", .839, 200), ("b", "bid", .838, 100))
        t = self.run_for(start, 1800, both)
        rate, q = self.m.best_quarter(t)
        got = self.m.earned_at(q)
        self.assertEqual(set(got), {f"{OH}|ask", f"{OH}|bid"})
        self.assertAlmostEqual(sum(r for r, _p in got.values()), rate, places=6)
        self.assertAlmostEqual(got[f"{OH}|ask"][0], 1.25 * .5, places=2)
        self.assertEqual({p for _r, p in got.values()}, {1.25})
        keep = json.loads(json.dumps(self.m.state()))              # it goes through a deploy
        other = mine.Mine(self.lv, self.tm)
        self.assertTrue(other.take_state(keep))
        self.assertEqual(other.earned_at(q), got)
        with tempfile.TemporaryDirectory() as tmp:
            self.m.path = os.path.join(tmp, "m.json")
            self.m.save(t + mine.SIDES_KEEP_S + 3600)
            self.assertEqual(self.m.sides, {})

    def test_a_quarter_from_before_the_sides_were_kept(self):
        start = NOW // 3600 * 3600
        t = self.run_for(start, 1800, self.rest(("a", "ask", .839, 200), ("b", "bid", .838, 100)))
        rate, q = self.m.best_quarter(t)
        was = self.m.earned_at(q)
        state = json.loads(json.dumps(self.m.state()))
        del state["sides"]
        old = mine.Mine(self.lv, self.tm)
        self.assertTrue(old.take_state(state))
        got = old.earned_at(q)
        self.assertAlmostEqual(sum(r for r, _p in got.values()), rate, places=6)
        for k, (r, pool) in got.items():
            self.assertAlmostEqual(r, was[k][0], places=2)
            self.assertIsNone(pool)

    def test_how_an_order_left(self):
        t = self.run_for(NOW, 100, self.rest(("a", "ask", .839, 200), ("b", "bid", .838, 100), ("c", "bid", .837, 50)))
        self.m.cancel_sent("c", t)
        self.m.take_orders(self.rest(("a", "ask", .839, 200), ("b", "bid", .838, 100)), t)
        self.assertEqual(self.m.left_after(OH, "bid", int(NOW * 1000))["how"], "cancelled")
        self.m.take_orders(self.rest(("a", "ask", .839, 200)), t + 20)
        self.assertEqual(self.m.left_after(OH, "bid", int(NOW * 1000))["how"], "")        # the trade record can still explain it
        self.m.take_trades([], t + 20 + mine.GONE_S)
        self.assertEqual(self.m.left_after(OH, "bid", int(NOW * 1000))["how"], "gone")
        self.m.fills["b"] = {"cum": 100, "of": 100, "all": True, "ms": 1}
        self.assertEqual(self.m.left_after(OH, "bid", int(NOW * 1000))["how"], "filled")
        self.assertIsNone(self.m.left_after(OH, "bid", int((t + 60) * 1000)))
        self.assertIsNone(self.m.left_after(OH, "ask", 0))

    def test_a_short_gap_does_not_move_what_it_earns_lately(self):
        rows = self.rest(("a", "ask", .839, 200))
        t = self.run_for(NOW, 900, rows)
        rec = self.m.orders["a"]
        full = rec["lately"]
        self.assertAlmostEqual(full, rec["est_day"], places=6)
        self.lv.apply([{"t": "d", "s": OH, "r": int(t * 1e9), "b": [["0.838", "150"]], "a": []}])
        t = self.run_for(t, 0, rows)
        self.assertEqual(rec["est_day"], 0.0)
        self.assertGreater(rec["lately"], .9 * full)
        self.run_for(t, 900, rows)
        self.assertLess(rec["lately"], .1 * full)

    def test_the_book_then_and_how_often_the_market_paid(self):
        past = spots.Past()
        for i in range(10):
            past.sample(self.lv, self.tm, NOW + 60 * i)
            if i == 5:
                self.lv.apply([{"t": "d", "s": OH, "r": 1, "b": [["0.838", "150"]], "a": []}])
        part, minutes, starts = past.paid_part(OH, dict(VA), NOW + 540, 3600)
        self.assertAlmostEqual(part, 6 / 9, places=6)
        self.assertAlmostEqual(minutes, 9.0)
        self.assertEqual(starts, 0)
        self.assertEqual(past.then(OH, NOW + 100)[2], ((.838, 300.0),))
        self.assertEqual(past.then(OH, NOW + 500)[2], ((.838, 150.0),))
        self.assertIsNone(past.then(OH, NOW - 1))
        self.assertIsNone(past.then("no-such-market", NOW))
        self.assertIsNone(past.paid_part("no-such-market", dict(VA), NOW, 3600))
        past.unknown_from(NOW + 560)
        self.assertIsNone(past.then(OH, NOW + 600))

    def test_what_an_order_earned_while_the_market_paid(self):
        """The bids fill up for two minutes of each six, and other people come in then."""
        past, o = spots.Past(), {"side": "ask", "price": .839, "qty": 100.0, "first_ms": int((NOW - 1) * 1000)}
        for i in range(30):
            pays = i % 6 < 2
            self.lv.apply([{"t": "f", "s": OH, "r": 1, "b": [["0.838", "300" if pays else "150"]],
                            "a": [["0.839", "400" if pays else "200"], ["0.90", "900"]], "st": {}}])
            past.sample(self.lv, self.tm, NOW + 60 * i)
        end, term = NOW + 60 * 29, self.tm.by_slug[OH]
        got = past.while_paid(OH, o, .001, term, end, 3600)
        self.assertAlmostEqual(got, 1.25 * 100 / 400, places=6)              # his 100 are in the 400 already: nothing is added
        self.assertIsNone(past.while_paid(OH, {**o, "first_ms": int(end * 1000) - 200_000}, .001, term, end, 3600))     # it was not there long enough
        self.assertEqual(past.while_paid(OH, {**o, "price": .85}, .001, term, end, 3600), 0.0)
        part, _m, starts = past.paid_part(OH, term, end, 3600)
        self.assertEqual((round(part, 2), starts), (round(10 / 29, 2), 4))
        self.assertEqual(past.last_short(OH, term, end, 3600), {"bid": 150.0, "ask": 200.0})
        self.assertEqual(past.last_short(OH, {**term, "target": 100.0}, end, 3600), {})      # it paid all the time for a smaller target
        self.assertEqual(past.last_short("no-such-market", term, end, 3600), {})
        # now he rests 60 shares near the limit, and the hour before them is read as if they had been there: no more starts and stops
        h = {"side": "bid", "price": .789, "qty": 60.0, "first_ms": int(end * 1000), "holds": True}
        self.assertEqual(past.paid_part(OH, term, end, 3600, [h])[::2], (1.0, 0))
        self.assertEqual(past.last_short(OH, term, end, 3600, [h]), {})
        for no_help in ({**h, "qty": 40.0}, {**h, "price": .75}, {**h, "side": "ask"}, {**h, "first_ms": int((NOW - 60) * 1000)}):
            # too few, outside the limit, on the other side, or in the book of those readings already
            self.assertEqual(past.paid_part(OH, term, end, 3600, [no_help])[2], 4, no_help)
        self.assertEqual(past.last_short(OH, term, end, 3600, [{**h, "qty": 40.0}])["bid"], 190.0)


class Running(Whole):
    async def test_the_tab_from_a_stop_to_the_fix(self):
        """The recorder as the server runs it: his ask earns, the bids get
        too small, the tab names the order that fixes it, and the order
        placed from it brings the reward back."""
        async def fix(port):
            code, _h, body = await get(port, "/live/drops.json", {"X-Dash-Key": "pw"})
            self.assertEqual(code, 200)
            return json.loads(body)

        async def until(port, test, s=12.0):
            for _ in range(int(s / .1)):
                d = await fix(port)
                if test(d):
                    return d
                await asyncio.sleep(.1)
            self.fail(d)

        async def during(port, ex):
            r = self.runner_now
            r.terms.by_slug, r.terms.read_at = {"m-0": {**VA, "target": 100.0, "max_spread": .055}}, 1.0
            self.assertEqual((await get(port, "/live/drops.json"))[0], 401)
            ex.market("m-0", [("0.080", 150)], [("0.090", 400)])
            oid = ex.rest("m-0", "ORDER_INTENT_BUY_SHORT", "0.090", 200)
            r.live.apply([{"t": "f", "s": "m-0", "r": 1, "b": [["0.080", "150"]], "a": [["0.090", "400"]], "st": {}}])
            d = await until(port, lambda d: d["earning"] == 1)
            self.assertEqual((d["rows"], d["orders"]), ([], 1))
            # an earlier quarter in which it earned, and then the bids go
            q = str(int(main.time.time() // 900 * 900 - 3600))
            r.mine.quarters[q], r.mine.sides["m-0|ask"] = [.006, 900.0, 900.0], {q: [.006, 1.25]}
            r.live.apply([{"t": "f", "s": "m-0", "r": 2, "b": [["0.080", "90"]], "a": [["0.090", "400"]], "st": {}}])
            ex.market("m-0", [("0.080", 90)], [("0.090", 400)])
            await until(port, lambda d: d["earning"] == 0)
            r.mine.orders[oid]["idle_ms"] -= 120_000
            d = await until(port, lambda d: d["rows"])
            x, = d["rows"]
            self.assertAlmostEqual(d["best_day"], .576)
            self.assertAlmostEqual(d["best_day"] - d["est_day"], d["other_day"] + sum(y["was"] - y["now"] for y in d["rows"]))
            self.assertEqual((x["state"], x["s"], x["fix"][0]["side"], x["fix"][0]["qty"]), ("stopped", "m-0", "bid", 20.0))
            f = x["fix"][0]
            _c, v = await post(port, "/live/order/review", json.dumps({"slug": x["s"], "side": f["side"], "price": f"{f['price'] * 100:g}",
                                                                       "qty": f"{f['qty']:g}"}).encode(), GOOD)
            self.assertEqual(v["title"], "Bid 20 shares at 3.5¢")         # far behind the best price: it only has to count
            self.assertIn("Its shares count for the 100 that the bid side must have.", " ".join(v["lines"]))
            _c, p = await post(port, "/live/order/place", json.dumps({"ticket": v["ticket"]}).encode(), GOOD)
            self.assertEqual(p["state"], "placed", p)
            r.live.apply([{"t": "f", "s": "m-0", "r": 3, "b": [["0.080", "90"], ["0.035", "20"]], "a": [["0.090", "400"]], "st": {}}])
            d = await until(port, lambda d: d["earning"] == 2)
            self.assertEqual([y["state"] for y in d["rows"] if y["fix"]], [])
            # the hour before his 20 shares had starts and stops: the tab does not ask for the same shares again (2026-12-22, Illinois)
            now, past = main.time.time(), r.past
            past.snaps["m-0"] = collections.deque([(now - 3000 + 300 * i, .085, ((.08, 90.0 if i % 2 else 130.0),), ((.09, 400.0),)) for i in range(10)])
            r.mine.sides["m-0|ask"], r.mine.quarters[q] = {q: [.02, 1.25]}, [.02, 900.0, 900.0]
            for o in r.mine.orders.values():
                o["lately"] = .01
            self.assertGreaterEqual(past.paid_part("m-0", r.terms.by_slug["m-0"], now, 3600.0)[2], drops.STARTS)
            d = await until(port, lambda d: d["best_day"] and d["best_day"] > 1.0)
            self.assertEqual([y["state"] for y in d["rows"] if y.get("starts") or any(f["side"] == "bid" for f in y["fix"])], [], d["rows"])
            held = next(o for o in r.mine.view(main.time.time())["orders"] if o["side"] == "bid")
            self.assertEqual((held["holds"], held["pays"], held["why"]), (True, True, "it keeps the bid side at its 100 shares"))
        await self.run_it(during)

    async def run_it(self, during, **more):
        made = main.Runner.__init__
        test = self

        def init(runner, *a, **kw):
            made(runner, *a, **kw)
            test.runner_now = runner
        with mock.patch.object(main.Runner, "__init__", init):
            return await super().run_it(during, **more)

    test_one_order_goes_out_and_comes_off = None            # the parent's own test runs in its own file


class Page(unittest.TestCase):
    def test_the_site_opens_on_it(self):
        page = live.page_text()
        tabs = re.findall(r'id="tabb-(\w+)"([^>]*)>([^<]+)', page)
        # owner, 2026-12-29: "a recommendations/status/summary page, a markets (that I'm not in), an orders (where I'm
        # resting but own no shares), and a shares page"
        self.assertEqual([(t[0], t[2]) for t in tabs], [("fix", "Summary"), ("rest", "Markets"), ("mine", "Orders"), ("own", "Shares")])
        self.assertEqual('class="on"' in tabs[0][1], True)
        self.assertIn('id="golive"', page)                       # the recorder's own page keeps a button, under "Show more detail"
        self.assertIn("body:not(.full) .x { display: none !important; }", page)
        self.assertIn("!heldWords(r).length", page)              # Markets leaves out the markets that he is in
        self.assertEqual(re.findall(r'<section id="tab-(\w+)"( hidden)?>', page)[0], ("fix", ""))
        self.assertEqual({h for _t, h in re.findall(r'<section id="tab-(\w+)"( hidden)?>', page)[1:]}, {" hidden"})
        self.assertIn("tab: 'fix'", page)


if __name__ == "__main__":
    unittest.main()
