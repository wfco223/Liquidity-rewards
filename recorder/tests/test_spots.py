"""Where an order would earn: the reward terms, the arithmetic, the
history behind "stable", and the answer the page is sent."""

import json
import random
import shutil
import subprocess
import unittest

from recorder import core, live, spots, terms
from recorder.tests.test_live import get, lines_for
from recorder.tests.test_recorder import book_frame, trade_frame

# two rows as the exchange sent them on 2026-12-21
ROWS = json.loads('''{"programs":[{"marketSlug":"ewc-usp-2028-11-07-jdvan","timePeriods":[{"programId":"politics_1000_20261207","programType":"liquidityProgram","start":"2026-12-10T00:00:00Z","rewardPool":1000,"status":"active","discountFactor":0.25,"targetSize":15000,"period":"daily_event","createdAt":"2026-12-07T23:47:52Z","maxSpread":0.045}],"instrumentState":"INSTRUMENT_STATE_OPEN","category":"POL","subcategory":"USPRES","eventStartTime":"2026-08-13T16:00:00.000Z","instrumentProduct":"ewc"},{"marketSlug":"pvwc-usp-mi-2028-11-07-dem","timePeriods":[{"programId":"politics_20_20261207","programType":"liquidityProgram","start":"2026-12-10T00:00:00Z","rewardPool":20,"status":"active","discountFactor":0.5,"targetSize":1000,"period":"daily_event","createdAt":"2026-12-07T23:57:56Z","maxSpread":0.045}],"instrumentState":"INSTRUMENT_STATE_OPEN","category":"POL","subcategory":"USPRES","eventStartTime":"2026-10-27T12:00:00-04:00","instrumentProduct":"pvwc"}],"nextPageToken":""}''')
MI = {"pid": "politics_20_20261207", "pool": 20.0, "target": 1000.0, "df": 0.5,
      "max_spread": 0.045, "event_n": 2, "side_pool": 5.0}


def book(levels):
    return {str(p): str(q) for p, q in levels}


class ReadingTerms(unittest.TestCase):
    def test_a_row_as_the_exchange_sends_it(self):
        t = terms.term_of(ROWS["programs"][1])
        self.assertEqual((t["pid"], t["pool"], t["target"], t["df"], t["max_spread"]),
                         ("politics_20_20261207", 20.0, 1000.0, 0.5, 0.045))

    def test_a_spilled_or_closed_program_is_not_the_markets_own(self):
        tp = dict(ROWS["programs"][1]["timePeriods"][0])
        self.assertIsNone(terms.pick_period([{**tp, "status": "closed"}]))
        self.assertIsNone(terms.pick_period([{**tp, "period": "live"}]))
        self.assertIsNone(terms.pick_period([{**tp, "rewardPool": 99999}]))
        self.assertIsNone(terms.pick_period([{**tp, "programId": "mlb_futures"}]))
        newer = {**tp, "programId": "elections_boosted_high_20261215", "rewardPool": 300,
                 "start": "2026-12-15T00:00:00Z"}
        self.assertEqual(terms.pick_period([newer, tp])["rewardPool"], 300)
        self.assertIsNone(terms.term_of({**ROWS["programs"][1],
                                         "instrumentState": "INSTRUMENT_STATE_CLOSED"}))

    def test_the_pool_is_the_events_split_by_its_markets_and_two_sides(self):
        asked = []

        def fake(params):
            asked.append(params)
            if ("category", "POL") in params:
                extra = [{**ROWS["programs"][0], "marketSlug": f"ewc-usp-2028-11-07-x{i}"}
                         for i in range(29)]
                other = {**ROWS["programs"][1], "marketSlug": "pvwc-usp-mi-2028-11-07-rep"}
                econ = {**ROWS["programs"][1], "marketSlug": "pol-cpi-2027-01-above3"}
                return {"programs": ROWS["programs"] + extra + [other, econ], "nextPageToken": ""}
            return ROWS
        t = terms.Terms(get=fake)
        watch = ["ewc-usp-2028-11-07-jdvan", "pvwc-usp-mi-2028-11-07-dem", "not-in-any-program"]
        self.assertEqual(t.read(watch), 2)
        self.assertEqual(t.no_program, ["not-in-any-program"])
        self.assertEqual(t.event_n_from, "the watch list")
        self.assertEqual(t.by_slug["pvwc-usp-mi-2028-11-07-dem"]["side_pool"], 10.0)   # 20 / 1 / 2
        t.read_list(watch)
        self.assertEqual(t.event_n_from, "the reward list")
        self.assertEqual(t.by_slug["pvwc-usp-mi-2028-11-07-dem"]["event_n"], 2)
        self.assertEqual(t.by_slug["pvwc-usp-mi-2028-11-07-dem"]["side_pool"], 5.0)    # 20 / 2 / 2
        self.assertEqual(t.by_slug["ewc-usp-2028-11-07-jdvan"]["event_n"], 30)
        self.assertAlmostEqual(t.by_slug["ewc-usp-2028-11-07-jdvan"]["side_pool"], 1000 / 30 / 2)
        # rewarded and not watched, by program; an econ market is never offered
        self.assertEqual(t.not_watched, {"politics_1000_20261207": 29, "politics_20_20261207": 1})
        self.assertTrue(terms.is_econ("pol-cpi-2027-01-above3"))

    def test_a_failed_read_keeps_the_last_terms_and_says_so(self):
        state = {"fail": False}

        def fake(params):
            if state["fail"]:
                raise RuntimeError("HTTP 503")
            return ROWS
        t = terms.Terms(get=fake)
        t.read(["pvwc-usp-mi-2028-11-07-dem"])
        state["fail"] = True
        t.read(["pvwc-usp-mi-2028-11-07-dem"])
        self.assertIn("pvwc-usp-mi-2028-11-07-dem", t.by_slug)
        self.assertIn("503", t.error)


class Arithmetic(unittest.TestCase):
    def test_it_is_the_repos_checked_arithmetic(self):
        from v3 import scoring
        rnd = random.Random(11)
        for _ in range(1500):
            tick = rnd.choice([0.01, 0.001])
            df = rnd.choice([0.25, 0.3, 0.5, 0.6])
            target = rnd.choice([200, 500, 1000, 5000, 15000])
            buy = rnd.random() < 0.5
            best = round(rnd.randint(5, 90) * 0.01, 3)
            lv = []
            for i in range(rnd.randint(1, 7)):
                step = i * tick * rnd.randint(1, 3)
                p = round(best - step if buy else best + step, 3)
                if 0 < p < 1 and all(abs(p - x[0]) > tick / 2 for x in lv):
                    lv.append((p, round(rnd.uniform(1, target * 0.8), 2)))
            lv.sort(key=lambda x: -x[0] if buy else x[0])
            qty = round(rnd.uniform(1, target), 2)
            ref = scoring.estimate_join("BUY" if buy else "SELL", lv, tick, df, target,
                                        lv[0][0], qty)
            self.assertAlmostEqual(spots.join_share(lv, buy, lv[0][0], qty, tick, df, target),
                                   ref.share, places=9)

    def test_a_market_that_pays_now(self):
        # Texas Democrat, the book of 2026-12-19: both sides hold 1,000 inside 4.5c
        m = spots.market_spots(book([(.400, 2767.82), (.016, 250)]),
                               book([(.401, 2835.99), (.410, 2048.94), (.414, 215.62)]),
                               0.001, MI, 100)
        bid = m["sides"]["bid"]
        self.assertEqual(bid["kind"], "pays")
        self.assertAlmostEqual(bid["qty"], 250.0)                       # $100 at 40c
        self.assertAlmostEqual(bid["share"], 250 / (2767.82 + 250))     # the best level alone is the window
        self.assertAlmostEqual(bid["est_day"], 5.0 * 250 / 3017.82)
        ask = m["sides"]["ask"]
        self.assertAlmostEqual(ask["qty"], 100 / 0.599)
        self.assertEqual(ask["kind"], "pays")

    def test_a_short_side_pays_nobody_until_it_is_filled(self):
        # Michigan Democrat, 2026-12-19: 156.2 asks inside the band, 1,000 needed
        m = spots.market_spots(book([(.724, 1694.02), (.704, 92), (.702, 882.37), (.700, 5014)]),
                               book([(.725, .2), (.726, 156), (.862, 456.93)]), 0.001, MI, 100)
        ask, bid = m["sides"]["ask"], m["sides"]["bid"]
        self.assertEqual((ask["kind"], bid["kind"]), ("wall", "other"))
        self.assertAlmostEqual(ask["gap"], 843.8)
        self.assertAlmostEqual(ask["qty"], 843.8)                      # the shortfall, more than $100 buys
        self.assertAlmostEqual(ask["need_usd"], 843.8 * 0.275)
        self.assertAlmostEqual(ask["share"], 843.8 / (0.2 + 843.8 + 156 * 0.5))
        self.assertAlmostEqual(ask["est_day"], 5.0 * ask["share"])
        self.assertEqual(bid["est_day"], 0.0)                          # earns nothing as things stand
        self.assertGreater(bid["share_if_other_fills"], 0)

    def test_an_order_far_from_the_midpoint_does_not_count(self):
        m = spots.market_spots(book([(.40, 2000)]), book([(.41, 50), (.50, 5000)]), 0.01, MI, 100)
        self.assertAlmostEqual(m["sides"]["ask"]["have"], 50.0)        # the 5,000 at 50c is 9.5c away
        self.assertEqual(m["sides"]["ask"]["kind"], "wall")

    def test_a_one_sided_book_pays_nothing(self):
        m = spots.market_spots({}, book([(.01, 400000)]), 0.01, MI, 100)
        self.assertEqual(m["sides"]["ask"]["kind"], "empty")
        self.assertEqual(m["sides"]["bid"]["est_day"], 0.0)

    def test_both_sides_short(self):
        m = spots.market_spots(book([(.40, 10)]), book([(.41, 10)]), 0.01, MI, 100)
        self.assertEqual(m["sides"]["bid"]["kind"], "both")
        self.assertEqual(m["sides"]["bid"]["est_day"], 0.0)


class IfFilled(unittest.TestCase):
    BIDS = book([(.653, 96), (.652, 400), (.640, 1000)])
    ASKS = book([(.654, 50), (.655, 700), (.700, 900)])
    TERM = {"pid": "politics_10", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055,
            "event_n": 2, "side_pool": 2.5}

    def test_a_filled_bid_can_rest_its_exit_trade_back_or_hedge(self):
        f = spots.if_filled("bid", 0.653, 100, self.BIDS, self.ASKS, 0.001, self.TERM,
                            book([(.340, 500)]), book([(.345, 60), (.350, 500)]))
        self.assertEqual((f["rest_price"], f["rest_kind"]), (0.654, "pays"))
        self.assertAlmostEqual(f["rest_gain"], 0.1)                     # 100 shares x 0.1c
        self.assertAlmostEqual(f["rest_est_day"], 2.5 * 100 / (150 + 700 * 0.5))
        self.assertAlmostEqual(f["back"], (0.652 - 0.653) * 100)        # into the bids left under it
        self.assertAlmostEqual(f["hedge"], (1 - 0.653 - (60 * .345 + 40 * .350) / 100) * 100)
        self.assertAlmostEqual(f["flat"], max(f["back"], f["hedge"]))

    def test_a_filled_ask_is_a_short(self):
        f = spots.if_filled("ask", 0.654, 100, self.BIDS, self.ASKS, 0.001, self.TERM,
                            book([(.340, 500)]), book([(.345, 60)]))
        self.assertEqual(f["rest_price"], 0.653)
        self.assertAlmostEqual(f["rest_gain"], 0.1)
        self.assertAlmostEqual(f["back"], (0.654 - 0.655) * 100)        # buy it back from the asks above
        self.assertAlmostEqual(f["hedge"], (0.654 + 0.340 - 1) * 100)   # sell the other outcome too

    def test_what_the_books_cannot_say_is_none(self):
        f = spots.if_filled("bid", 0.653, 5000, self.BIDS, self.ASKS, 0.001, self.TERM, None, None)
        self.assertEqual((f["back"], f["hedge"], f["flat"]), (None, None, None))
        self.assertIsNone(spots.pair_of("ewc-usp-2028-11-07-jdvan"))
        self.assertEqual(spots.pair_of("pvwc-usp-oh-2028-11-07-rep"), "pvwc-usp-oh-2028-11-07-dem")

    def test_an_exit_in_a_market_with_a_short_side_earns_nothing(self):
        f = spots.if_filled("ask", 0.654, 100, self.BIDS, book([(.654, 50)]), 0.001, self.TERM,
                            None, None)
        self.assertEqual(f["rest_est_day"], 0.0)
        self.assertNotEqual(f["rest_kind"], "pays")


class ThePast(unittest.TestCase):
    SLUG = "pvwc-usp-oh-2028-11-07-rep"
    TERM = {"pid": "politics_10", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055,
            "event_n": 2, "side_pool": 2.5}

    def world(self):
        lv = live.Live("b")
        lv.apply(lines_for([book_frame(self.SLUG, [("0.653", "96"), ("0.652", "400"), ("0.640", "1000")],
                                       [("0.654", "50"), ("0.655", "700"), ("0.700", "900")])]))
        tm = terms.Terms(get=lambda params: {"programs": []})
        tm.by_slug[self.SLUG] = dict(self.TERM)
        return lv, tm

    def test_the_average_the_range_and_the_time_it_earned(self):
        lv, tm = self.world()
        past = spots.Past()
        now_est = spots.market_spots(lv.books.bids[self.SLUG], lv.books.asks[self.SLUG], 0.001,
                                     self.TERM, 100)["sides"]["bid"]["est_day"]
        for i in range(30):
            past.sample(lv, tm, 1000.0 + 60 * i)
        lv.books.asks[self.SLUG] = {"0.654": "50"}                 # the ask side goes short: nobody is paid
        for i in range(30, 40):
            past.sample(lv, tm, 1000.0 + 60 * i)
        now = 1000.0 + 60 * 39
        v = past.view(self.SLUG, "bid", 100.0, 3600.0, now)
        self.assertAlmostEqual(v["avg"], now_est * 30 / 40, places=4)
        self.assertAlmostEqual(v["hi"], now_est, places=4)
        self.assertEqual((v["lo"], v["on"], v["min"]), (0.0, 0.75, 40.0))
        short = past.view(self.SLUG, "bid", 100.0, 300.0, now)     # the last 5 minutes only
        self.assertEqual((short["avg"], short["on"]), (0.0, 0.0))
        self.assertIsNone(past.view(self.SLUG, "bid", 123.0, 3600.0, now))     # not one of the page's sizes
        rows = spots.rows(lv, tm, 100.0, 60, int(now * 1000), past)
        bid = [r for r in rows if r["side"] == "bid"][0]
        self.assertAlmostEqual(bid["avg_1h"], v["avg"], places=3)
        self.assertEqual((bid["lo_1h"], bid["on_1h"], bid["est_day"]), (0.0, 0.75, 0.0))
        self.assertEqual((bid["name"], bid["group"]), ("Ohio, Republican", "States"))

    def test_it_keeps_six_hours_and_a_book_that_did_not_change_once(self):
        lv, tm = self.world()
        past = spots.Past()
        for i in range(400):
            past.sample(lv, tm, 60.0 * i)
        self.assertEqual(len(past.t[self.SLUG]), spots.PAST_KEEP)
        self.assertEqual(len(past.grid[(self.SLUG, "bid", 100.0)]), spots.PAST_KEEP)
        self.assertEqual(len(past.snaps[self.SLUG]), 1)
        del tm.by_slug[self.SLUG]
        past.sample(lv, tm, 60.0 * 400)
        self.assertEqual((past.t, past.grid, past.snaps), ({}, {}, {}))

    def test_an_order_at_any_price_and_size_is_priced_on_the_time_before_it(self):
        lv, tm = self.world()
        past = spots.Past()
        for i in range(60):
            past.sample(lv, tm, 60.0 * i)
        lv.books.bids[self.SLUG] = {"0.653": "1000"}
        for i in range(60, 120):
            past.sample(lv, tm, 60.0 * i)
        thin = 2.5 * 150 / (246 + 400 * 0.5)
        thick = 2.5 * 150 / 1150
        got = past.order(self.SLUG, "bid", 0.653, 150.0, 0.001, self.TERM, 60.0 * 119, 7200.0)
        self.assertAlmostEqual(got["avg"], (thin * 60 + thick * 59) / 119, places=6)
        behind = past.order(self.SLUG, "bid", 0.652, 150.0, 0.001, self.TERM, 60.0 * 59, 3600.0)
        self.assertAlmostEqual(behind["avg"], 2.5 * 150 * 0.5 / (96 + 550 * 0.5), places=6)   # one step back
        far = past.order(self.SLUG, "bid", 0.50, 150.0, 0.001, self.TERM, 60.0 * 59, 3600.0)
        self.assertEqual(far["avg"], 0.0)                              # outside the Max Spread
        self.assertIsNone(past.order(self.SLUG, "bid", 0.653, 150.0, 0.001, self.TERM, 30.0, 3600.0))
        self.assertIsNone(past.order("no-such", "bid", 0.5, 1.0, 0.01, self.TERM, 100.0, 3600.0))


class Stability(unittest.TestCase):
    def test_range_moves_and_taker_flow_in_the_window(self):
        h = spots.History()
        minute = 60000
        h.see_touch("m", 0, "0.40", "0.41")
        h.see_touch("m", 10 * minute, "0.40", "0.41")            # the same: not a move
        h.see_touch("m", 50 * minute, "0.41", "0.42")
        h.see_touch("m", 70 * minute, "0.41", "0.43")
        h.see_trade("m", 5 * minute, "sell", "30")
        h.see_trade("m", 65 * minute, "sell", "12.5")
        h.see_trade("m", 66 * minute, "buy", "7")
        m = h.metrics("m", 80 * minute, 60 * minute)             # the window opens at minute 20
        self.assertAlmostEqual(m["range_c"], 1.5)                # 40.5 -> 41.5 -> 42.0
        self.assertEqual((m["moves_bid"], m["moves_ask"]), (1, 2))
        self.assertEqual((m["sold"], m["bought"], m["trades"]), (12.5, 7.0, 2))
        self.assertFalse(m["stable"])
        calm = h.metrics("m", 40 * minute, 30 * minute)
        self.assertEqual((calm["range_c"], calm["moves_bid"], calm["stable"]), (0.0, 0, True))
        self.assertEqual(h.metrics("never-seen", 1, 1)["seen_min"], 0.0)

    def test_the_live_view_feeds_it_and_reads_the_price_step(self):
        lv = live.Live("b")
        lv.apply(lines_for([book_frame("pvwc-usp-mi-2028-11-07-dem", [("0.724", "1694")], [("0.725", "20")]),
                            book_frame("ewc-usp-2028-11-07-jdvan", [("0.20", "100")], [("0.21", "70")]),
                            trade_frame("ewc-usp-2028-11-07-jdvan", "0.21", "5")]))
        self.assertEqual(lv.tick["pvwc-usp-mi-2028-11-07-dem"], 0.001)
        self.assertEqual(lv.tick["ewc-usp-2028-11-07-jdvan"], 0.01)
        self.assertEqual(len(lv.hist.touch["ewc-usp-2028-11-07-jdvan"]), 1)
        self.assertEqual(lv.hist.trades["ewc-usp-2028-11-07-jdvan"][0][1:], ("buy", 5.0))
        lv.forget(set())
        self.assertEqual((lv.hist.touch, lv.tick), ({}, {}))


class Answer(unittest.IsolatedAsyncioTestCase):
    async def test_the_page_is_sent_rows_it_can_show(self):
        lv = live.Live("b")
        rec = core.Recorder()
        slug = "pvwc-usp-mi-2028-11-07-dem"
        lv.apply(rec.frame(book_frame(slug, [("0.724", "1694.02"), ("0.704", "92")],
                                      [("0.725", "0.2"), ("0.726", "156")]), 1_000_000_000))
        t = terms.Terms(get=lambda params: ROWS)
        t.read([slug])
        t.event_n = {terms.event_key(slug): 2}
        t._apply_event_n([slug])

        def view(stake, window):
            return {"stake": stake, "window_min": window, "terms": t.report(),
                    "rows": spots.rows(lv, t, stake, window, 2000)}
        srv = await live.Server(lv, password="pw", spots=view).start(0, "127.0.0.1")
        try:
            self.assertEqual((await get(srv.port, "/live/spots.json"))[0], 401)
            code, _h, body = await get(srv.port, "/live/spots.json?stake=250&window=30&key=pw")
            d = json.loads(body)
            self.assertEqual((code, d["stake"], d["window_min"]), (200, 250.0, 30.0))
            by = {r["side"]: r for r in d["rows"]}
            self.assertEqual((by["ask"]["kind"], by["bid"]["kind"]), ("wall", "other"))
            self.assertEqual(by["ask"]["name"], "Michigan, Democrat")
            self.assertAlmostEqual(by["ask"]["gap"], 843.8)
            self.assertAlmostEqual(by["ask"]["side_pool"], 5.0)
            self.assertEqual(by["ask"]["tick"], 0.001)
            for k in ("exit_price", "exit_est_day", "exit_gain", "exit_pays", "back", "hedge", "flat"):
                self.assertIn(k, by["ask"])
            self.assertEqual(by["ask"]["exit_price"], 0.724)
            self.assertFalse(by["ask"]["exit_pays"])       # the side it filled is short again
            code, _h, body = await get(srv.port, "/live/spots.json?stake=abc&window=9999&key=pw")
            d = json.loads(body)
            self.assertEqual((d["stake"], d["window_min"]), (100.0, 360.0))      # bad input, safe values
        finally:
            await srv.close()
        off = await live.Server(lv).start(0, "127.0.0.1")
        try:
            self.assertEqual((await get(off.port, "/live/spots.json"))[0], 404)
        finally:
            await off.close()

    def test_no_path_to_an_order(self):
        import os
        from recorder import main
        for name in ("spots.py", "terms.py"):
            with open(os.path.join(main.HERE, name), encoding="utf-8") as f:
                text = f.read()
            for word in ("/v1/order", "v3.orders", "OrderDesk", "from v3", "import v3", "from lite",
                         "/v1/account", "/v1/portfolio", "requests.post", "requests.delete",
                         "requests.put"):
                self.assertFalse(word in text, f"{name} mentions {word}")


class Expected(unittest.TestCase):
    def test_the_lower_of_the_two_and_less_for_a_large_part_of_the_side(self):
        self.assertAlmostEqual(spots.expected(.02, 1.0, 1.25), .02 * (1 - spots.CROWD * .016))
        self.assertAlmostEqual(spots.expected(1.0, .02, 1.25), spots.expected(.02, 1.0, 1.25))
        self.assertAlmostEqual(spots.expected(1.25, 1.25, 1.25), 1.25 * (1 - spots.CROWD))
        self.assertAlmostEqual(spots.expected(.5, None, 1.25), .5 * (1 - spots.CROWD * .4))      # no history yet
        self.assertEqual((spots.expected(0.0, 1.0, 1.25), spots.expected(.3, .2, 0.0)), (0.0, .2))

    def test_his_own_orders_correct_it(self):
        self.assertEqual(spots.learn([]), (1.0, 1.0, 1.0))
        got = spots.learn([(.05, 6.0, 12.0), (.2, 6.0, 6.0), (.6, 6.0, 0.0), (.9, 6.0, 0.0)])
        self.assertAlmostEqual(got[0], 1.5)
        self.assertEqual(got[1], 1.0)
        self.assertEqual(got[2], spots.LEARN_LOW)                       # never more than half off, or half on top
        self.assertAlmostEqual(spots.learn([(.6, .3, .1)])[2], 6.1 / 6.3, places=4)     # one small order changes little
        plain = spots.expected(.125, None, 1.25)                        # a tenth of the side: between small and middle
        self.assertAlmostEqual(spots.expected(.125, None, 1.25, (1.4, 1.0, .8)), plain * 1.3)
        self.assertAlmostEqual(spots.expected(1.25, None, 1.25, (1.4, 1.0, .8)), 1.25 * .6 * .8)

    def test_the_long_run_comes_from_the_recorded_week_and_then_from_his_newer_orders(self):
        self.assertAlmostEqual(spots.long_run(), (5.72 + 6) / (8.89 + 6), places=4)
        self.assertGreater(spots.long_run([(50.0, 50.0)]), .95)              # orders that go on as they began
        self.assertLess(spots.long_run([(50.0, 5.0)]), .3)
        self.assertEqual(spots.long_run([(1.0, 900.0)]), 1.2)

    def test_the_page_makes_the_same_sum(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("no node here")
        page = live.page_text()
        i = page.index("function crowd(")
        code = page[i:page.index("function below(", i)] + """
          console.log(JSON.stringify([0, .01, .1, .3, .6, 1, 2].map(function (x) { return crowd(x, 1.25, [1.3, 1.05, .8]); })));"""
        got = json.loads(subprocess.run([node, "-e", code], capture_output=True, text=True, check=True).stdout)
        for x, y in zip([0, .01, .1, .3, .6, 1, 2], got):
            self.assertAlmostEqual(spots.expected(x, None, 1.25, (1.3, 1.05, .8)), y, places=9)

    def test_more_now_is_never_expected_to_earn_less(self):
        got = [spots.expected(x / 50, 9.0, 1.25) for x in range(63)]
        self.assertEqual(got, sorted(got))


if __name__ == "__main__":
    unittest.main()
