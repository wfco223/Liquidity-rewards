"""Negative risk bundles (owner, 2026-12-26: "make negative risk bundles
that earn the maximum amount and use that when doing the ev calculation
since those orders share collateral")."""

import itertools
import random
import unittest

from recorder import bundles as b, negrisk

EV = "enwc-uspres-nom-dem-2028"


def leg(i, price, money, reward=.3, fills=.05, lost=.5):
    return {"s": f"{EV}-n{i}", "price": price, "qty": money / (1 - price), "money": money, "reward": reward, "fill_day": fills,
            "gain": reward - fills * lost, "on": 1 - 2.718281828459045 ** (-3 * fills)}


def row(i, price=.2, est=.3, qty=62.5, **kw):
    return {"s": f"{EV}-n{i}", "name": f"N{i}", "group": "Democratic nominee", "side": "ask", "kind": "pays", "tick": .01, "price": price,
            "qty": qty, "est_day": est, "expect": est, "risk_day": .01, "fill_day": .05, "fill_cost": 1.5, **kw}


def cost(side, price, qty, tick):
    return .01 * qty + qty * (1 - price) * .015


class Money(unittest.TestCase):
    def test_whichever_fill_the_bundle_never_takes_more_than_its_largest_ask(self):
        rnd = random.Random(3)
        for _ in range(200):
            legs = [leg(i, rnd.uniform(.01, .6), rnd.uniform(5, 100)) for i in range(rnd.randint(2, 5))]
            top = b.most(legs, [], EV)
            self.assertAlmostEqual(top, max(x["money"] for x in legs))
            for n in range(1, len(legs) + 1):
                for some in itertools.combinations(legs, n):
                    self.assertLessEqual(negrisk.held([negrisk.leg(x["s"], -x["qty"], x["price"]) for x in some]), top + 1e-6)

    def test_beside_a_short_that_he_has_it_takes_less(self):
        legs = [leg(1, .2, 50), leg(2, .1, 50)]
        has = [negrisk.leg(f"{EV}-n9", -100, .3)]
        self.assertAlmostEqual(b.most(legs, has, EV), 0.0)          # 70 is held already; 50 less 30 is less than that

    def test_the_average_money_is_that_of_every_case_weighed(self):
        rnd = random.Random(5)
        for _ in range(60):
            legs = [leg(i, rnd.uniform(.01, .2), rnd.uniform(5, 100), fills=rnd.uniform(.01, .5)) for i in range(4)]
            true = 0.0
            for mask in itertools.product((0, 1), repeat=4):
                w = 1.0
                for x, m in zip(legs, mask):
                    w *= x["on"] if m else 1 - x["on"]
                some = [x for x, m in zip(legs, mask) if m]
                if some:
                    true += w * (max(x["qty"] for x in some) - sum(x["qty"] * x["price"] for x in some))
            self.assertAlmostEqual(b.average_held(legs), max(true, 0.0), 6)


class Best(unittest.TestCase):
    def test_no_other_choice_is_better(self):
        rnd = random.Random(11)
        for _ in range(60):
            options = {}
            for i in range(4):
                options[f"{EV}-n{i}"] = [leg(i, rnd.uniform(.02, .4), m, reward=rnd.uniform(0, .3), fills=rnd.uniform(.01, .4))
                                          for m in (50, 100)]
            got = b.ev(b.best(options))
            top = max(b.ev([x for x in pick if x]) for pick in itertools.product(*([None, *o] for o in options.values())))
            self.assertGreaterEqual(got, top - 2 * b.LEAST_DAY - 1e-9)

    def test_sharing_the_money_is_worth_more_than_the_asks_alone(self):
        legs = [leg(i, .1, 100) for i in range(5)]
        self.assertGreater(b.ev(legs), sum(b.ev([x]) for x in legs))


class Build(unittest.TestCase):
    def build(self, rows, size=50.0, has=(), his=None, owns=(), now=lambda s, side, p, q: 1e-6):
        return b.build({size: rows}, list(has), his or {}, set(owns), now, cost)

    def test_it_takes_what_pays_and_leaves_out_what_does_not(self):
        good, no = self.build([row(1), row(2), row(3, est=.001), row(4, kind="wall"), {**row(5), "side": "bid"}])
        self.assertEqual([x["name"] for x in good[0]["legs"]], ["N1", "N2"])
        self.assertAlmostEqual(good[0]["money"], 50.0, 1)
        self.assertAlmostEqual(good[0]["alone"], 100.0, 1)
        self.assertAlmostEqual(good[0]["ev"], sum(x["ev"] for x in good[0]["legs"]), 3)
        self.assertLessEqual(max(x["money"] for x in good[0]["legs"]), 50.0)
        self.assertEqual(no, [])

    def test_his_ask_is_in_the_bundle_as_it_is(self):
        ask = {"price": .2, "qty": 60.0, "est_day": .25, "intent": "BUY_SHORT"}
        good, _no = self.build([row(1), row(2), row(3)], his={f"{EV}-n3": [ask]})
        g = good[0]
        self.assertEqual([(x["name"], x["his"]) for x in g["legs"]], [("N3", "ask"), ("N1", ""), ("N2", "")])
        self.assertEqual((g["legs"][0]["qty"], g["legs"][0]["reward"], g["n"]), (60.0, .25, 3))
        self.assertAlmostEqual(g["money"], 50.0, 1)                  # his takes 48: the new ones share with it
        self.assertAlmostEqual(g["alone"], 148.0, 1)
        self.assertGreater(g["ev"], g["adds"])
        one, _no = self.build([row(1), row(3)], his={f"{EV}-n3": [ask]})
        self.assertEqual([x["his"] for x in one[0]["legs"]], ["ask", ""])       # one more ask is enough for a bundle

    def test_shares_that_he_is_short_are_in_it_and_make_the_others_cheaper(self):
        has = [negrisk.leg(f"{EV}-n3", -100, .3)]
        good, _no = self.build([row(1), row(2), row(3)], has=has)
        g = good[0]
        self.assertEqual([x["his"] for x in g["legs"]], ["short", "", ""])
        self.assertAlmostEqual(g["money"], 0.0)                      # 70 is held: an ask of 50 less the 30 needs no more
        plain, _no = self.build([row(1), row(2)])
        self.assertGreaterEqual(g["adds"], plain[0]["ev"] - 1e-9)

    def test_an_exit_ask_shares_no_money_so_it_makes_no_bundle(self):
        has = [negrisk.leg(f"{EV}-n3", 100, .3)]
        ask = {"price": .35, "qty": 100.0, "est_day": .1, "intent": "SELL_LONG"}
        kw = {"has": has, "his": {f"{EV}-n3": [ask]}, "owns": [f"{EV}-n3"]}
        self.assertEqual(self.build([row(1), row(3)], **kw), ([], []))
        good, _no = self.build([row(1), row(2), row(3)], **kw)
        self.assertEqual([x["name"] for x in good[0]["legs"]], ["N1", "N2"])

    def test_every_bundle_takes_less_than_its_asks_alone(self):
        ask = {"price": .2, "qty": 60.0, "est_day": .25, "intent": "BUY_SHORT"}
        for his in ({}, {f"{EV}-n3": [ask]}, {f"{EV}-n2": [ask], f"{EV}-n3": [ask]}):
            for g in self.build([row(i) for i in range(1, 5)], his=his)[0]:
                self.assertGreaterEqual(g["n"], 2)
                self.assertGreater(g["alone"] - g["money"], 1.0)

    def test_shares_that_he_holds_are_not_offered(self):
        good, _no = self.build([row(1), row(2), row(3)], owns=[f"{EV}-n3"])
        self.assertEqual(len(good[0]["legs"]), 2)

    def test_nothing_to_add_to_two_of_his(self):
        ask = {"price": .2, "qty": 60.0, "est_day": .25, "intent": "BUY_SHORT"}
        good, no = self.build([row(1), row(2), row(3, est=.0001)], his={f"{EV}-n1": [ask], f"{EV}-n2": [ask]})
        self.assertEqual((good[0]["adds"], [x["his"] for x in good[0]["legs"]], no), (0.0, ["ask", "ask"], []))

    def test_an_event_with_no_good_bundle_says_so(self):
        good, no = self.build([row(i, est=.001) for i in range(4)])
        self.assertEqual((good, no[0]["n"], no[0]["name"]), ([], 4, "Democratic nominee"))
        self.assertLess(no[0]["ev"], 0)

    def test_a_price_behind_the_best_is_taken_when_it_is_worth_more(self):
        good, _no = self.build([row(1, fill_day=.4), row(2, fill_day=.4)], now=lambda s, side, p, q: .28)
        self.assertEqual({x["behind"] for x in good[0]["legs"]} & {0}, set())

    def test_markets_not_known_to_be_exclusive_have_no_bundle(self):
        rows = [{**row(i), "s": f"tec-nfl-mvp-2027-02-11-w-n{i}"} for i in range(3)]
        self.assertEqual(self.build(rows), ([], []))


if __name__ == "__main__":
    unittest.main()
