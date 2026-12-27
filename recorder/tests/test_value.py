"""The expected value: the sums, the file of fill numbers, and who uses them."""

import asyncio
import json
import math
import os
import unittest
from unittest import mock

from recorder import main, mine, refill, spots, summary, value

GOOD = {"v": 1, "made_ms": 1000, "hours": 21.0, "filled": 16.9, "order_days": 257.3,
        "rate": {"1c": {"cheap": 0.02, "other": 0.1},
                 "0.1c": {"none": 0.05, "some": 0.5, "busy": 2.0, "unknown": 0.08}},
        "loss_c": {"1c": 1.6, "0.1c": 1.0},
        "own": {"quiet|bid": [5.0, 0.0], "loud|ask": [1.0, 4.0]}}


def changed(**more):
    return {**json.loads(json.dumps(GOOD)), **more}


class Sums(unittest.TestCase):
    def setUp(self):
        self.v = value.Value(GOOD)

    def test_the_kind_of_order(self):
        self.assertEqual((value.step_of(0.01), value.step_of(0.001)), ("1c", "0.1c"))
        # with a 1-cent step it is the money a share takes, and never the trading
        self.assertEqual([value.kind_of("1c", m, 9, 6.0) for m in (0.03, 0.10, 0.11, 0.97)],
                         ["cheap", "cheap", "other", "other"])
        # with a 0.1-cent step it is the trading of the last hours, when enough of them are known
        self.assertEqual([value.kind_of("0.1c", 0.03, n, 6.0) for n in (0, 1, 2, 3, 40)],
                         ["none", "some", "some", "busy", "busy"])
        self.assertEqual(value.kind_of("0.1c", 0.5, 0, 1.9), "unknown")

    def test_the_place_in_the_line(self):
        for tick in (0.001, 0.01):
            row = [round(value.place(tick, c / 100), 9) for c in (0, .1, .15, .5, 1, 1.5, 2, 3, 4, 4.9, 5, 9, 60)]
            self.assertEqual((row[0], row), (1.0, sorted(row, reverse=True)))              # farther back it never fills more often
            self.assertGreater(row[-1], 0.0)
            self.assertEqual(value.place(tick, -tick), value.FRONT)                        # in front of everybody: more often
        self.assertAlmostEqual(value.place(0.001, 0.015), (0.37 + 0.20) / 2)               # between two measured places
        self.assertLess(value.place(0.001, 0.049), 0.01)
        self.assertAlmostEqual(value.place(0.001, 1e-12), 1.0)

    def test_a_side_with_no_record_has_the_rate_of_its_kind(self):
        self.assertAlmostEqual(self.v.fills_day("new", "bid", 0.001, 0.5, 0, 6.0), 0.05)
        self.assertAlmostEqual(self.v.fills_day("new", "bid", 0.01, 0.03, 0, 6.0), 0.02)

    def test_a_sides_own_record_moves_its_rate(self):
        # five days with no fill: lower. Four fills in one day: near four, not above it.
        self.assertAlmostEqual(self.v.fills_day("quiet", "bid", 0.001, 0.5, 0, 6.0), 0.25 / (0.25 / 0.05 + 5))
        self.assertAlmostEqual(self.v.fills_day("loud", "ask", 0.001, 0.5, 3, 6.0), 4.25 / (0.25 / 2.0 + 1))
        # the other side of the same market has its own record: none
        self.assertAlmostEqual(self.v.fills_day("quiet", "ask", 0.001, 0.5, 0, 6.0), 0.05)

    def test_what_a_fill_costs(self):
        # 200 shares at 50c: a cent a share, and $100 tied up three days at 0.5% a day
        self.assertAlmostEqual(self.v.fill_cost("bid", 0.5, 200.0, 0.001), 200 * 0.010 + 100 * 0.015)
        # an ask at 90c takes 10c a share
        self.assertAlmostEqual(self.v.fill_cost("ask", 0.9, 1000.0, 0.01), 1000 * 0.016 + 100 * 0.015)
        # 1c shares cannot lose 1.6c each: half of what was paid is counted
        self.assertAlmostEqual(self.v.fill_cost("bid", 0.01, 10000.0, 0.01), 10000 * 0.005 + 100 * 0.015)

    def test_the_cost_of_fills_a_day(self):
        got = self.v.of("new", "bid", 0.5, 200.0, 0.001, 0, 6.0)
        self.assertEqual(got, {"fill_day": 0.05, "fill_cost": 3.5, "risk_day": 0.175})


class TheFile(unittest.TestCase):
    def test_a_file_that_is_not_in_order_is_refused(self):
        bad_rate, bad_kind = changed(), changed()
        bad_rate["rate"]["1c"]["cheap"] = 0.0                  # nothing can be divided by it
        del bad_kind["rate"]["0.1c"]["busy"]
        for name, j in (("no rate", {k: x for k, x in GOOD.items() if k != "rate"}), ("a rate of zero", bad_rate),
                        ("a kind left out", bad_kind), ("a loss that is a word", changed(loss_c={"1c": "1.6", "0.1c": 1})),
                        ("not a number", changed(hours=math.nan)), ("a loss under zero", changed(loss_c={"1c": -1, "0.1c": 1})),
                        ("true", changed(made_ms=True)), ("own is a list", changed(own=[1])), ("own is short", changed(own={"a|bid": [1.0]})),
                        ("another version", changed(v=2)), ("a list", []), ("null", None)):
            with self.subTest(name), self.assertRaises(ValueError):
                value.Value(j)

    def test_the_one_that_is_shipped(self):
        v = value.shipped()
        self.assertGreater(v.about["hours"], 12)
        # more trading, more fills; and a cheap contract fills less often than another one
        r = v.rate["0.1c"]
        self.assertTrue(r["none"] < r["some"] < r["busy"], r)
        self.assertLess(v.rate["1c"]["cheap"], v.rate["1c"]["other"])
        self.assertTrue(all(0.5 <= 100 * x <= 5 for x in v.loss.values()), v.loss)

    def test_it_reads_one_file_and_calls_nobody(self):
        for name in ("value.py", "fills.py"):
            with open(os.path.join(main.HERE, name), encoding="utf-8") as f:
                code = f.read().split('"""', 2)[2]
            for word in ("requests", "/v1/", "urllib", "socket", "from v3", "import v3", "from lite", "orders import"):
                self.assertFalse(word in code, f"{name} mentions {word}")


class Trading(unittest.TestCase):
    def test_one_takers_sweep_counts_one_time(self):
        h, s = spots.History(), 1000
        h.see_touch("m", 0, "0.40", "0.41")
        for ms in (10 * s, 10 * s + 40, 11 * s, 12 * s + 900, 20 * s):     # one taker, order after order; then another
            h.see_trade("m", ms, "sell", "5")
        self.assertEqual(h.events("m", 30 * s), (2, 30 / 3600.0))
        self.assertEqual(h.events("m", 15 * s)[0], 1)              # nothing from after the asked time
        h.see_trade("m", 7 * 3600 * s, "sell", "5")
        self.assertEqual(h.events("m", 7 * 3600 * s), (1, 6.0))    # only the last six hours, and no more are "known"
        self.assertEqual(h.events("never-seen", 15 * s), (0, 0.0))


SLUG = "pvwc-usp-oh-2028-11-07-rep"
TERM = {"pid": "p", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055, "event_n": 2, "side_pool": 2.5}


class Rows(unittest.TestCase):
    def runner(self, **env):
        r = main.Runner({"RECORDER_DIR": "/tmp/test-value", **env})
        r.live.books.bids[SLUG] = {"0.653": "600", "0.652": "400"}
        r.live.books.asks[SLUG] = {"0.654": "700", "0.655": "300"}
        r.live.tick[SLUG] = 0.001
        r.terms.by_slug[SLUG] = dict(TERM)
        return r

    def test_a_row_says_what_its_fills_cost(self):
        r = self.runner()
        r.value = value.Value(GOOD)
        got = r.spots_view(100.0, 60.0)
        bid = next(x for x in got["rows"] if x["side"] == "bid")
        # nothing is known of the trading yet: the rate for that, and 153 shares at a cent, and the tie-up
        self.assertEqual((bid["fill_day"], bid["fill_cost"]), (0.08, round(100 / 0.653 * 0.01 + 1.5, 2)))
        self.assertAlmostEqual(bid["risk_day"], 0.08 * (100 / 0.653 * 0.01 + 1.5), places=4)
        self.assertEqual((got["value"]["hours"], got["value"]["from"]), (21.0, "the code"))

    def test_the_widget_gets_the_same_numbers_and_says_where_they_are_from(self):
        r = self.runner()
        r.value = value.Value(GOOD)
        got = r.widget_view()["spots"]
        page = {x["side"]: x for x in r.spots_view(100.0, 60.0)["rows"]}
        self.assertEqual({x["side"] for x in got["rows"]}, {"bid", "ask"})
        for x in got["rows"]:
            self.assertAlmostEqual(x["rate"], page[x["side"]]["expect"] - page[x["side"]]["risk_day"], places=4)
        self.assertEqual((got["model"]["hours"], got["model"]["filled"], got["model"]["from"]), (21.0, 16.9, "the code"))

    def test_a_new_order_takes_from_his_own_on_the_same_side(self):
        r = self.runner()
        r.mine = mine.Mine(r.live, r.terms)
        # 150 of the 600 shares at the best bid are his
        r.mine.take_orders([{"id": "a", "s": SLUG, "side": "bid", "price": 0.653, "qty": 150.0, "intent": "ORDER_INTENT_BUY_LONG",
                             "created_ms": 0}], 1000.0)
        by = {x["side"]: x for x in r.spots_view(100.0, 60.0)["rows"]}
        before = r.mine.orders["a"]["est_day"]
        self.assertGreater(before, 0)
        # the same book with the new order in it
        more = {**r.live.books.bids[SLUG], "0.653": str(600 + by["bid"]["qty"])}
        after = spots.own_estimates(more, r.live.books.asks[SLUG], 0.001, TERM,
                                    [{"id": "a", "side": "bid", "price": 0.653, "qty": 150.0}])[0]["est_day"]
        self.assertAlmostEqual(by["bid"]["less_day"], before - after, places=3)
        self.assertEqual(by["ask"]["less_day"], 0.0)

    def test_switched_off_there_is_the_reward_alone(self):
        r = self.runner(RECORDER_VALUE="0")
        got = r.spots_view(100.0, 60.0)
        self.assertIsNone(got["value"])
        self.assertNotIn("risk_day", got["rows"][0])
        self.assertGreater(got["rows"][0]["est_day"], 0)

    def test_the_widget_has_the_same_order(self):
        def row(name, reward, risk):
            return {"s": name, "name": name, "group": "States", "side": "bid", "kind": "pays", "stable": True, "price": 0.5,
                    "qty": 200.0, "cost": 100.0, "est_day": 9.0, "flat": 0.0, "avg_6h": reward, "expect": reward, "lo_6h": reward - 0.2,
                    "hi_6h": reward + 0.3, "on_6h": 1.0, "min_6h": 360.0, "fill_day": 0.1, "fill_cost": 1.0, "risk_day": risk}
        got = summary.spots_not_in([row("busy", 2.0, 2.5), row("fair", 1.0, 0.1), row("rich", 1.5, 0.9)], set())
        self.assertEqual([x["name"] for x in got], ["fair", "rich"])       # the busy one is worth less than nothing
        # many shares have come to a side that paid 1.0 on average: what it pays now counts
        full = {**row("full", 1.0, 0.1), "est_day": 0.3, "expect": 0.3}
        got2 = summary.spots_not_in([full, row("fair", 0.8, 0.1)], set())
        self.assertEqual([(x["name"], x["rate"], x["reward"], x["lo"]) for x in got2], [("fair", 0.7, 0.8, 0.5), ("full", 0.2, 0.3, 0.2)])
        self.assertEqual({k: got[1][k] for k in ("rate", "reward", "risk", "lo", "hi")},
                         {"rate": 0.6, "reward": 1.5, "risk": 0.9, "lo": 0.4, "hi": 0.9})


class NewerNumbers(unittest.IsolatedAsyncioTestCase):
    async def once(self, answer, **env):
        """One look at the data branch, which answers `answer`."""
        r, asked = main.Runner({"RECORDER_DIR": "/tmp/test-value", **env}), []

        def get(_self, url):
            asked.append(url)
            r.stop.set()
            if isinstance(answer, Exception):
                raise answer
            return answer
        with mock.patch.object(refill.Source, "get", get):
            await asyncio.wait_for(r.value_loop(), 10)
        return r, asked

    async def test_a_newer_file_takes_the_place_of_the_shipped_one(self):
        r, asked = await self.once(json.dumps(changed(made_ms=9e12, hours=99.0)).encode())
        self.assertEqual((r.value.about["hours"], r.value_view()["from"]), (99.0, "the data branch"))
        self.assertEqual(asked, ["https://raw.githubusercontent.com/wfco223/Liquidity-rewards/recorder-data/model/fills.json"])

    async def test_an_older_a_broken_and_a_missing_file_change_nothing(self):
        for answer in (json.dumps(changed(made_ms=5, hours=99.0)).encode(), b"{not json", json.dumps({"rate": 1}).encode(),
                       RuntimeError("HTTP 404 for a recorded file")):
            r, _asked = await self.once(answer)
            self.assertEqual(r.value_view()["from"], "the code")
            self.assertNotEqual(r.value.about["hours"], 99.0)

    async def test_with_no_file_shipped_the_branch_can_still_bring_one(self):
        with mock.patch.object(value, "HERE", "/no/such/file"):
            r, _asked = await self.once(json.dumps(GOOD).encode())
        self.assertEqual(r.value.about["hours"], 21.0)


if __name__ == "__main__":
    unittest.main()
