"""Negative risk on the page (owner, 2026-12-26: "I can't tell if any
negative risk is being taken into account"), and the line with what he
was paid at the top of it."""

import random
import unittest

from recorder import negrisk as n
from recorder.mine import Mine
from recorder.orders import negative_words

MID, MIR = "pvwc-usp-mi-2028-11-07-dem", "pvwc-usp-mi-2028-11-07-rep"
RUB, CRUZ = "enwc-uspres-nom-rep-2028-marrub", "enwc-uspres-nom-rep-2028-tedcru"


class Arithmetic(unittest.TestCase):
    def test_a_market_alone_holds_what_it_can_lose(self):
        self.assertAlmostEqual(n.held([n.leg(MID, 100, .7)]), 70)
        self.assertAlmostEqual(n.held([n.leg(MID, -100, .7)]), 30)

    def test_his_michigan_order_gives_the_money_back(self):
        has = [n.leg(MID, -181.82, .725)]
        self.assertAlmostEqual(n.held(has), 50.0, 2)
        got = n.fill(has, MIR, "ask", .284, 181.82)         # short both parties: one of them loses
        self.assertEqual(got, {"take": -50.0, "alone": 130.18})
        self.assertTrue(n.matters(got))
        self.assertIn("gives about $50.00 back", negative_words(got))

    def test_shorts_in_one_event_share_the_money_and_longs_do_not(self):
        self.assertAlmostEqual(n.held([n.leg(RUB, -100, .2), n.leg(CRUZ, -100, .1)]), 70)     # 80 and 90 alone
        self.assertAlmostEqual(n.held([n.leg(RUB, 100, .2), n.leg(CRUZ, 100, .1)]), 30)       # both can lose
        self.assertFalse(n.matters(n.fill([n.leg(RUB, 100, .2)], CRUZ, "bid", .1, 100)))

    def test_an_exit_order_is_not_called_negative_risk(self):
        has = [n.leg(RUB, 238.1, .21), n.leg(CRUZ, 357.14, .14)]
        self.assertFalse(n.matters(n.fill(has, RUB, "ask", .22, 238.1)))
        self.assertAlmostEqual(n.fill(has, RUB, "ask", .22, 238.1)["take"], -52.38, 2)

    def test_two_events_and_a_market_not_known_stand_alone(self):
        self.assertAlmostEqual(n.held([n.leg(RUB, -100, .2), n.leg(MID, -100, .2)]), 160)
        odd = ("tec-nfl-mvp-2027-02-11-w-joebur", "tec-nfl-mvp-2027-02-11-w-jontay")
        self.assertAlmostEqual(n.held([n.leg(s, -100, .2) for s in odd]), 160)

    def test_an_order_that_rests_gets_no_credit(self):
        rest = [{"s": MIR, "side": "ask", "price": .284, "qty": 181.82}]
        got = n.book([n.leg(MID, -181.82, .725)], rest)
        self.assertEqual((got["now"], got["now_saves"]), (50.0, 0.0))
        self.assertEqual((got["most"], got["most_saves"]), (50.0, 130.18))      # if the other party wins, his shares pay for it
        self.assertAlmostEqual(n.held([n.leg(MID, -100, .7, False), n.leg(MIR, -100, .3, False)]), 70)
        self.assertAlmostEqual(n.book([n.leg(RUB, 100, .2)], [{"s": RUB, "side": "ask", "price": .22, "qty": 100}])["most"], 20)

    def test_never_more_than_the_markets_alone_and_never_less_than_a_loss(self):
        rnd = random.Random(7)
        names = [RUB, CRUZ, "enwc-uspres-nom-rep-2028-rondes", MID, MIR]
        for _ in range(500):
            legs = [n.leg(rnd.choice(names), rnd.uniform(-90, 90), rnd.uniform(.01, .99), rnd.random() < .6) for _ in range(rnd.randint(1, 7))]
            net = n.held(legs)
            self.assertLessEqual(net, n.held(legs, True) + 1e-6)
            for a in [*names[:3], ""]:
                for b in [*names[3:], ""]:
                    real = sum(q * p - (q if s in (a, b) else 0) for s, q, p, sure in legs if sure)
                    self.assertGreaterEqual(net + 1e-6, real)


class Paid(unittest.TestCase):
    def test_the_last_posted_day_and_the_week_before_today(self):
        m = Mine.__new__(Mine)
        m.paid = {}
        now = 1798320000.0                                    # 2026-12-26 16:20 ET
        self.assertIsNone(m.paid_short(now))
        m.paid = {k: {"usd": v, "status": "PENDING"} for k, v in {
            "2026-12-25|a": 7.0, "2026-12-25|b": .53, "2026-12-24|a": 6.75, "2026-12-19|a": 1.0, "2026-12-18|a": 50.0}.items()}
        self.assertEqual(m.paid_short(now), {"day": "2026-12-25", "usd": 7.53, "week": 15.28})

    def test_the_paid_sum_and_the_part_for_tax(self):
        """Owner, 2026-12-29: "I got paid. Can you show what portion should be set aside for taxes?" Only money that the
        exchange has paid counts; a row that waits is shown beside it, a skipped row not at all."""
        m = Mine.__new__(Mine)
        m.paid = {}
        self.assertEqual(m.paid_sum(), {"paid": 0.0, "pending": 0.0, "tax_rate": 0.22, "tax": 0.0})
        m.paid = {"2026-01-01|a": {"usd": 2.0, "status": "PAID"}, "2026-01-02|a": {"usd": 10.0, "status": "PAID"},
                  "2026-01-02|b": {"usd": 8.0, "status": "PAID"}, "2026-01-05|a": {"usd": 5.0, "status": "PENDING"},
                  "2026-01-05|b": {"usd": 0.4, "status": "SKIPPED_BELOW_MINIMUM"}}
        self.assertEqual(m.paid_sum(), {"paid": 20.0, "pending": 5.0, "tax_rate": 0.22, "tax": 4.4})


if __name__ == "__main__":
    unittest.main()
