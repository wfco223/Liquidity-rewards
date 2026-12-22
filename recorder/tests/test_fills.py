"""The paper orders that the fill numbers are counted on."""

import gzip
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from recorder import fills, value
from recorder.sink import stamp

T0 = 1_797_800_000.0
HOUR = 3600.0
FINE, WHOLE = "pvwc-usp-oh-2028-11-07-rep", "enwc-uspres-nom-dem-2028-markel"


def book(t, bids, asks, s=FINE):
    return {"t": "f", "r": int(t * 1e9), "s": s, "b": bids, "a": asks}


def change(t, bids=(), asks=(), s=FINE):
    return {"t": "d", "r": int(t * 1e9), "s": s, "b": list(bids), "a": list(asks)}


def trade(t, price, qty, taker="SELL", s=FINE):
    return {"t": "tr", "r": int(t * 1e9), "s": s, "p": str(price), "q": str(qty), "tk": [taker, "x"], "mk": ["x", "x"]}


def beats(a, b, s="other-market-2028"):
    """The feed goes on: a line a minute, so that the time counts as recorded."""
    out = [book(a, [["0.20", "10"]], [["0.80", "10"]], s)]
    t = a + 60
    while t < b:
        out.append(change(t, [["0.10", str(int(t) % 97 + 1)]], s=s))
        t += 60
    return out


def run(lines):
    tape = fills.Tape()
    for j in sorted(lines, key=lambda j: j["r"]):
        tape.line(j)
    tape.close()
    return tape


# best bid 50.0c with 300 shares ahead, best ask 50.5c
OPEN = book(T0, [["0.500", "300"], ["0.499", "50"]], [["0.505", "200"]])


class Filling(unittest.TestCase):
    def filled(self, *lines, until=3 * HOUR):
        tape = run([OPEN, *beats(T0, T0 + until), *lines])
        return tape, tape.own.get(FINE + "|bid", [0, 0]), tape.own.get(FINE + "|ask", [0, 0])

    def test_the_shares_ahead_go_first(self):
        # a $100 bid at 50c is 200 shares, with 300 ahead of it
        _t, bid, _a = self.filled(trade(T0 + 600, 0.5, 250))
        self.assertEqual(bid[1], 0.0)
        _t, bid, _a = self.filled(trade(T0 + 600, 0.5, 250), trade(T0 + 700, 0.5, 150))
        self.assertAlmostEqual(bid[1], 100 / 200)                      # 400 sold: 300 ahead, then 100 of ours

    def test_shares_that_leave_the_line_move_it_up(self):
        got = self.filled(change(T0 + 500, [["0.500", "40"]]), trade(T0 + 600, 0.5, 90))[1]
        self.assertAlmostEqual(got[1], 50 / 200)

    def test_a_trade_beyond_the_price_fills_what_it_traded(self):
        self.assertAlmostEqual(self.filled(trade(T0 + 600, 0.499, 1))[1][1], 1 / 200)      # one share is one share
        self.assertAlmostEqual(self.filled(trade(T0 + 600, 0.499, 900))[1][1], 1.0)        # and never more than the order
        self.assertAlmostEqual(self.filled(trade(T0 + 600, 0.506, 900, "BUY"))[2][1], 1.0)
        # the 300 ahead were at the price: what trades beyond it does not wait for them
        self.assertAlmostEqual(self.filled(trade(T0 + 600, 0.5, 250), trade(T0 + 601, 0.499, 30))[1][1], 30 / 200)

    def test_an_order_of_the_other_side_that_reaches_the_price_fills_what_it_holds(self):
        came = change(T0 + 600, asks=[["0.500", "5"]])
        self.assertAlmostEqual(self.filled(came)[1][1], 5 / 200)
        # it stands there: nothing more. It grows to 30: 25 more. It leaves and 10 come: 10 more.
        more = [came, change(T0 + 700, [["0.480", "1"]]), change(T0 + 800, asks=[["0.500", "30"]]),
                change(T0 + 900, asks=[["0.500", "0"]]), change(T0 + 1000, asks=[["0.499", "10"]])]
        self.assertAlmostEqual(self.filled(*more)[1][1], 40 / 200)
        self.assertAlmostEqual(self.filled(change(T0 + 600, asks=[["0.500", "150"], ["0.498", "150"]]))[1][1], 1.0)

    def test_a_buyer_does_not_fill_a_bid(self):
        _t, bid, _a = self.filled(trade(T0 + 600, 0.5, 5000, "BUY"))
        self.assertEqual(bid[1], 0.0)

    def test_the_next_order_goes_out_a_quarter_of_an_hour_after_a_full_fill(self):
        # filled at minute 10; a second sale two minutes later finds no order there, one at minute 30 does
        soon = self.filled(trade(T0 + 600, 0.499, 200), trade(T0 + 720, 0.499, 200))[1]
        later = self.filled(trade(T0 + 600, 0.499, 200), trade(T0 + 1800, 0.499, 200))[1]
        self.assertAlmostEqual(soon[1], 1.0)
        self.assertAlmostEqual(later[1], 2.0)
        self.assertAlmostEqual(soon[0], (600 - 120 + 3 * HOUR - 60 - 600 - 900) / 86400, places=4)     # days it rested


class Elsewhere(unittest.TestCase):
    """Paper orders that do not join the best price: how the table PLACE of recorder/value.py was measured."""

    def filled(self, behind, *lines):
        tape = fills.Tape(behind)
        for j in sorted([OPEN, *beats(T0, T0 + 3 * HOUR), *lines], key=lambda j: j["r"]):
            tape.line(j)
        tape.close()
        return tape.own.get(FINE + "|bid", [0, 0])[1]

    def test_behind_the_best_price(self):
        # 200 shares at 49.9c, behind the 50 that rest there
        self.assertEqual(self.filled(0.1, trade(T0 + 600, 0.5, 300)), 0.0)                 # the best price takes all of it
        self.assertEqual(self.filled(0.1, trade(T0 + 600, 0.499, 50)), 0.0)
        self.assertAlmostEqual(self.filled(0.1, trade(T0 + 600, 0.499, 150)), 0.5, places=2)
        self.assertEqual(self.filled(2.0, trade(T0 + 600, 0.499, 5000)), 0.0)
        self.assertEqual(self.filled(2.0, trade(T0 + 600, 0.47, 5000)), 1.0)
        # who left the line at that price is not ahead any more
        self.assertAlmostEqual(self.filled(0.1, change(T0 + 500, [["0.499", "0"]]), trade(T0 + 600, 0.499, 100)), 0.5, places=2)

    def test_in_front_of_it(self):
        self.assertAlmostEqual(self.filled(-1, trade(T0 + 600, 0.501, 100)), 0.5, places=2)       # nobody is ahead at 50.1c
        shut = change(T0 + 1, [["0.504", "5"]])
        self.assertEqual(self.filled(-1, shut, trade(T0 + 600, 0.505, 100)), 0.0)          # no room: there it would trade at once

    def test_the_tool_says_it_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            with gzip.open(os.path.join(d, f"{stamp(T0)}-6b2959d9-00000.jsonl.gz"), "wt") as f:
                f.write("".join(json.dumps(j) + "\n" for j in sorted([OPEN, trade(T0 + 600, 0.47, 5000), *beats(T0, T0 + HOUR)], key=lambda j: j["r"])))
            said, out = io.StringIO(), os.path.join(d, "x.json")
            with redirect_stdout(said):
                self.assertEqual(fills.main([d, "--behind", "2", "--out", out]), 0)
            self.assertFalse(os.path.exists(out))
        self.assertRegex(said.getvalue(), r"0\.1c markets, 2 cents behind: 1\.00 fills in 0\.\d days of orders")


class Counting(unittest.TestCase):
    def test_a_hole_in_the_recording_is_not_time(self):
        a, b = beats(T0, T0 + HOUR), beats(T0 + 5 * HOUR, T0 + 6 * HOUR)
        tape = run([OPEN, *a, *b])
        self.assertAlmostEqual(tape.seconds / HOUR, 2 - 2 * (120 + 60) / HOUR, places=2)
        self.assertAlmostEqual(tape.own[FINE + "|bid"][0], (HOUR - 180) / 86400, places=4)
        self.assertEqual(tape.books, {})                                   # after a hole the books are asked for again

    def test_the_kind_is_the_price_step_and_the_trading_before(self):
        whole = book(T0, [["0.03", "900"]], [["0.04", "900"]], WHOLE)
        sweep = [trade(T0 + 600 + i * 0.2, 0.505, 1, "BUY") for i in range(30)]    # one taker, thirty rows
        tape = run([OPEN, whole, *sweep, *beats(T0, T0 + 7 * HOUR)])
        days = {s: {k: round(d, 3) for k, (_n, d) in kinds.items()} for s, kinds in tape.rate.items()}
        seven = (7 * HOUR - 180) / 86400                                   # from minute 2 to the last line
        self.assertAlmostEqual(days["1c"]["cheap"], seven, places=2)       # the 3c bid. "other": its 96c ask, and the third market
        self.assertAlmostEqual(days["1c"]["other"], 3 * seven, places=2)
        self.assertAlmostEqual(days["0.1c"]["unknown"], 2 * 3 / 24, places=2)    # the first three hours, both sides
        self.assertAlmostEqual(days["0.1c"]["some"], 2 * (seven - 3 / 24), places=2)     # then: one taker seen, not thirty
        self.assertEqual(days["0.1c"]["busy"], 0.0)
        self.assertEqual(days["0.1c"]["none"], 0.0)

    def test_a_fill_is_priced_at_what_getting_out_brings_later(self):
        # bought at 50.0c; three hours on the best bid is 48.8c
        lines = [OPEN, trade(T0 + 600, 0.499, 200), change(T0 + HOUR, [["0.500", "0"], ["0.499", "0"], ["0.488", "70"]]),
                 *beats(T0, T0 + 4 * HOUR)]
        cents, part = run(lines).loss["0.1c"]
        self.assertAlmostEqual(cents / part, 1.2)
        # a recording that ends an hour or more after a fill prices it then; one that ends sooner does not
        self.assertEqual(run([OPEN, trade(T0 + 600, 0.499, 200), *beats(T0, T0 + 1800)]).loss["0.1c"][1], 0.0)

    def test_a_few_hours_of_data_stay_near_the_first_guess(self):
        got = run([OPEN, *beats(T0, T0 + 3 * HOUR)]).numbers(5.0)
        self.assertEqual((got["fills"], got["made_ms"]), (0, 5000))
        self.assertAlmostEqual(got["rate"]["0.1c"]["busy"], 1.0)           # nothing seen: the guess
        self.assertTrue(0.05 < got["rate"]["0.1c"]["unknown"] < 0.1)       # a quarter of a day with no fill: a little less
        self.assertEqual(got["loss_c"], {"1c": 2.1, "0.1c": 1.2})
        value.Value(got)                                                   # and the page takes it


class TheTool(unittest.TestCase):
    def test_it_writes_a_file_that_the_page_takes(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "model", "fills.json")
            for i, (t, lines) in enumerate(((T0, [OPEN, trade(T0 + 600, 0.499, 200), *beats(T0, T0 + HOUR)]),
                                            (T0 + HOUR, beats(T0 + HOUR, T0 + 2 * HOUR)), (T0 - 30 * 86400, [OPEN]))):
                folder = os.path.join(d, "rec", f"day{i}")
                os.makedirs(folder)
                with gzip.open(os.path.join(folder, f"{stamp(t)}-6b2959d9-{i:05d}.jsonl.gz"), "wt") as f:
                    f.write('{"t":"h"}\n' + "".join(json.dumps(j) + "\n" for j in sorted(lines, key=lambda j: j["r"])) + '{"t":"d","cut')
            with open(os.path.join(d, "rec", "day0", f"{stamp(T0 + 900)}-6b2959d9-00009.jsonl.gz"), "wb") as f:
                f.write(b"no gzip file")
            said, errs = io.StringIO(), io.StringIO()
            with redirect_stdout(said), redirect_stderr(errs):
                self.assertEqual(fills.main([d, "--days", "7", "--out", out]), 0)
                self.assertEqual(fills.main([os.path.join(d, "model")]), 1)            # no recorded files there
            self.assertIn("3 files", said.getvalue())                                  # the file of a month ago is left out
            self.assertIn("left out", errs.getvalue())
            with open(out, encoding="utf-8") as f:
                got = json.load(f)
        self.assertEqual(got["fills"], 1)
        self.assertGreaterEqual(got["from_ms"], T0 * 1000 - 1)
        value.Value(got)


if __name__ == "__main__":
    unittest.main()
