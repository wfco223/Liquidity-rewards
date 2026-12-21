"""The averages after a restart: the last hours read back from the files."""

import asyncio
import calendar
import gzip
import json
import time
import unittest
from unittest import mock

from recorder import main, refill, spots
from recorder.sink import stamp

TERM = {"pid": "politics_10", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055,
        "event_n": 2, "side_pool": 2.5}
SLUG = "pvwc-usp-oh-2028-11-07-rep"
NOW = float(calendar.timegm((2026, 12, 21, 21, 0, 0)))


def ns(t: float) -> int:
    return int(t * 1e9)


def full(t, bids, asks, slug=SLUG):
    return {"t": "f", "r": ns(t), "s": slug, "b": [[p, q] for p, q in bids],
            "a": [[p, q] for p, q in asks]}


def change(t, bids=(), asks=(), slug=SLUG):
    return {"t": "d", "r": ns(t), "s": slug, "b": [[p, q] for p, q in bids],
            "a": [[p, q] for p, q in asks]}


def packed(lines) -> bytes:
    head = json.dumps({"t": "h", "v": 1}) + "\n"
    return gzip.compress((head + "".join(json.dumps(x) + "\n" for x in lines)).encode())


BIDS = [("0.653", "600"), ("0.652", "400")]
ASKS = [("0.654", "700"), ("0.655", "300")]


def a_file(start: float, minutes: int, bids=BIDS, asks=ASKS):
    """A recorded file: every book in full, then a small change each 20 s."""
    lines = [full(start, bids, asks)]
    for i in range(1, minutes * 3 + 1):
        lines.append(change(start + i * 20, bids=[("0.640", str(100 + i))]))
    return f"{stamp(start)}-6b2908d5-{int(start) % 1000:05d}.jsonl.gz", packed(lines)


class Files:
    """Stands in for the data branch."""

    def __init__(self, files, lost=()):
        self.files, self.lost, self.asked = dict(files), set(lost), []

    def list_day(self, day):
        self.asked.append(day)
        return [(n, "u:" + n) for n in self.files
                if time.strftime("%Y-%m-%d", time.gmtime(refill.name_time(n))) == day]

    def get(self, url):
        name = url[2:]
        if name in self.lost:
            raise RuntimeError("HTTP 500 for a recorded file")
        return self.files[name]


class Names(unittest.TestCase):
    def test_a_file_name_gives_its_start(self):
        self.assertEqual(refill.name_time("20261221T204500Z-6b2959d9-00016.jsonl.gz"),
                         calendar.timegm((2026, 12, 21, 20, 45, 0)))
        self.assertIsNone(refill.name_time("status.json"))
        self.assertIsNone(refill.name_time("20269999T999999Z-6b2959d9-00016.jsonl.gz"))

    def test_a_span_over_midnight_reads_both_days(self):
        t = calendar.timegm((2026, 12, 21, 23, 0, 0))
        self.assertEqual(refill.days_of(t, t + 2 * 3600), ["2026-12-21", "2026-12-22"])
        self.assertEqual(refill.days_of(t, t + 60), ["2026-12-21"])


class Reading(unittest.TestCase):
    def test_one_reading_a_minute_of_recorded_time(self):
        files = dict([a_file(NOW - 3600, 15), a_file(NOW - 2700, 15)])
        got = refill.build(Files(files), {SLUG: TERM}, NOW)
        rep, past = got["report"], got["past"]
        self.assertEqual((rep["files"], rep["gaps"], rep["skipped"]), (2, 0, 0))
        times = list(past.t[SLUG])
        self.assertEqual(len(times), rep["readings"])
        self.assertTrue(28 <= len(times) <= 30)
        self.assertTrue(all(abs(b - a - 60.0) < 1e-6 for a, b in zip(times, times[1:])))
        v = past.view(SLUG, "bid", 100.0, 6 * 3600, NOW)
        want = spots.market_spots(dict(BIDS + [("0.640", "101")]), dict(ASKS), 0.001, TERM,
                                  100.0)["sides"]["bid"]["est_day"]
        self.assertGreater(want, 0)
        self.assertAlmostEqual(v["avg"], want, places=4)      # the same number the live reading gives
        self.assertEqual(v["min"], float(len(times)))
        self.assertIn(SLUG, got["hist"].touch)                 # the best prices are kept for "how stable"

    def test_nothing_older_than_the_span_and_no_file_from_before_it(self):
        old = a_file(NOW - 8 * 3600, 15)                       # two hours before the span
        edge = a_file(NOW - 6 * 3600 - 600, 15)                # began before it, ends inside
        src = Files(dict([old, edge]))
        got = refill.build(src, {SLUG: TERM}, NOW)
        self.assertEqual(got["report"]["files"], 1)
        self.assertTrue(all(t >= NOW - 6 * 3600 for t in got["past"].t[SLUG]))
        self.assertTrue(3 <= len(got["past"].t[SLUG]) <= 5)

    def test_a_hole_in_the_files_gets_no_reading(self):
        a, b = a_file(NOW - 3600, 15), a_file(NOW - 1800, 15)  # nothing from -45 to -30 min
        got = refill.build(Files(dict([a, b])), {SLUG: TERM}, NOW)
        times = list(got["past"].t[SLUG])
        self.assertEqual(got["report"]["gaps"], 1)
        self.assertFalse(any(NOW - 2700 + 30 < t < NOW - 1800 for t in times))
        marks = [x for x in got["past"].snaps[SLUG] if x[1] == spots.UNKNOWN]
        self.assertEqual(len(marks), 1)
        # an order priced over the last hour counts only the recorded half
        o = got["past"].order(SLUG, "bid", 0.653, 100.0, 0.001, TERM, NOW - 900, 2700)
        self.assertTrue(28 <= o["min"] <= 31)

    def test_a_file_that_cannot_be_read_is_a_hole_not_the_end(self):
        a, b, c = a_file(NOW - 3600, 15), a_file(NOW - 2700, 15), a_file(NOW - 1800, 15)
        got = refill.build(Files(dict([a, b, c]), lost=[b[0]]), {SLUG: TERM}, NOW)
        self.assertEqual((got["report"]["files"], got["report"]["skipped"], got["report"]["gaps"]),
                         (2, 1, 1))
        self.assertTrue(26 <= len(got["past"].t[SLUG]) <= 30)

    def test_a_list_that_fails_is_an_error_and_a_missing_day_is_not(self):
        class Bad(Files):
            def list_day(self, day):
                raise RuntimeError("HTTP 403 for the list of " + day)
        with self.assertRaises(RuntimeError):
            refill.build(Bad({}), {SLUG: TERM}, NOW)
        got = refill.build(Files({}), {SLUG: TERM}, NOW)
        self.assertEqual((got["report"]["files"], got["report"]["readings"]), (0, 0))

    def test_no_key_is_sent(self):
        seen = []

        class S:
            def get(self, url, **kw):
                seen.append((url, kw))
                return mock.Mock(status_code=404, content=b"")
        self.assertEqual(refill.Source("o/r", session=S()).list_day("2026-12-21"), [])
        self.assertIn("/repos/o/r/contents/rec/2026-12-21", seen[0][0])
        self.assertFalse(any("authorization" in k.lower() for k in seen[0][1].get("headers", {})))

    def test_the_token_goes_only_after_a_refusal_for_too_many_requests(self):
        seen = []

        class S:
            def get(self, url, **kw):
                seen.append(kw.get("headers", {}))
                keyed = "Authorization" in kw.get("headers", {})
                return mock.Mock(status_code=200 if keyed else 403, json=lambda: [
                    {"name": "20261221T204500Z-6b2959d9-00016.jsonl.gz", "download_url": "https://x/y"}])
        got = refill.Source("o/r", session=S(), token="t-1").list_day("2026-12-21")
        self.assertEqual(len(got), 1)
        self.assertEqual(["Authorization" in h for h in seen], [False, True])
        with self.assertRaises(RuntimeError):                  # no token: the refusal stands
            refill.Source("o/r", session=S()).list_day("2026-12-21")


class Joining(unittest.TestCase):
    def live_past(self, first: float, n: int):
        lv = main.Live("b")
        lv.apply([full(first, BIDS, ASKS)])
        p = spots.Past()
        tm = mock.Mock(by_slug={SLUG: TERM})
        for i in range(n):
            p.sample(lv, tm, first + i * 60)
        return p

    def test_old_readings_go_in_front_of_the_live_ones(self):
        old = refill.build(Files(dict([a_file(NOW - 3600, 15), a_file(NOW - 2700, 15)])),
                           {SLUG: TERM}, NOW)["past"]
        n_old = len(old.t[SLUG])
        new = self.live_past(NOW - 300, 5)
        added = new.prepend(old)
        times = list(new.t[SLUG])
        self.assertEqual(added, n_old)
        self.assertEqual(len(times), n_old + 5)
        self.assertEqual(times, sorted(times))
        for stake in spots.GRID:
            for side in ("bid", "ask"):
                self.assertEqual(len(new.grid[(SLUG, side, stake)]), len(times))
        self.assertEqual(new.view(SLUG, "bid", 100.0, 6 * 3600, NOW)["min"], float(n_old + 5))
        self.assertEqual(new.view(SLUG, "bid", 100.0, 240.0, NOW)["min"], 4.0)
        # the time between the last file and the start is not priced from the old book
        snaps = list(new.snaps[SLUG])
        self.assertEqual([x[0] for x in snaps], sorted(x[0] for x in snaps))
        self.assertTrue(any(x[1] == spots.UNKNOWN for x in snaps))
        o = new.order(SLUG, "bid", 0.653, 100.0, 0.001, TERM, NOW, 3600)
        self.assertTrue(n_old <= o["min"] <= n_old + 6)

    def test_a_reading_the_server_already_has_is_not_taken_twice(self):
        old = refill.build(Files(dict([a_file(NOW - 1800, 15), a_file(NOW - 900, 15)])),
                           {SLUG: TERM}, NOW)["past"]
        new = self.live_past(NOW - 600, 10)                   # the server began inside the files
        new.prepend(old)
        times = list(new.t[SLUG])
        self.assertEqual(times, sorted(set(times)))
        self.assertTrue(all(b - a > 29 for a, b in zip(times, times[1:])))
        self.assertEqual(new.prepend(old), 0)                 # and a second join adds nothing

    def test_six_hours_are_kept_and_no_more(self):
        old = spots.Past()
        lv = main.Live("b")
        lv.apply([full(NOW - 7 * 3600, BIDS, ASKS)])
        tm = mock.Mock(by_slug={SLUG: TERM})
        for i in range(spots.PAST_KEEP):
            old.sample(lv, tm, NOW - 6 * 3600 - 600 + i * 60)
        new = self.live_past(NOW - 600, 10)
        new.prepend(old)
        self.assertEqual(len(new.t[SLUG]), spots.PAST_KEEP)
        self.assertEqual(len(new.grid[(SLUG, "ask", 50.0)]), spots.PAST_KEEP)
        self.assertEqual(new.t[SLUG][-1], NOW - 60)

    def test_the_best_prices_and_trades_join_too(self):
        old, new = spots.History(), spots.History()
        old.see_touch(SLUG, 1000, "0.65", "0.66")
        old.see_touch(SLUG, 2000, "0.64", "0.66")
        old.see_trade(SLUG, 1500, "sell", "10")
        old.see_touch(SLUG, 9000, "0.60", "0.66")             # later than the live start: not taken
        new.see_touch(SLUG, 5000, "0.64", "0.66")
        new.prepend(old)
        self.assertEqual([e[0] for e in new.touch[SLUG]], [1000, 2000, 5000])
        self.assertEqual(len(new.trades[SLUG]), 1)
        self.assertEqual(new.first_ms[SLUG], 1000)


class Starting(unittest.IsolatedAsyncioTestCase):
    async def test_the_recorder_reads_back_once_and_says_what_it_got(self):
        r = main.Runner({"RECORDER_DIR": "/tmp/recorder-test-refill"})
        r.live.apply([full(time.time(), BIDS, ASKS)])
        r.terms.by_slug[SLUG] = dict(TERM)
        now = time.time()
        r.past.sample(r.live, r.terms, now)
        files = dict([a_file(now - 3600, 15), a_file(now - 2700, 15)])
        with mock.patch.object(refill, "Source", lambda repo, branch, token="": Files(files)):
            await asyncio.wait_for(r.refill_loop(), timeout=20)
        self.assertEqual(r.refill["state"], "done")
        self.assertEqual(r.refill["files"], 2)
        self.assertTrue(28 <= r.refill["minutes"] <= 30)
        self.assertEqual(len(r.past.t[SLUG]), r.refill["minutes"] + 1)
        self.assertEqual(r.live_status()["refill"]["state"], "done")

    async def test_a_failed_read_leaves_the_live_readings_as_they_are(self):
        r = main.Runner({"RECORDER_DIR": "/tmp/recorder-test-refill"})
        r.live.apply([full(time.time(), BIDS, ASKS)])
        r.terms.by_slug[SLUG] = dict(TERM)
        r.past.sample(r.live, r.terms, time.time())

        class Bad:
            def list_day(self, day):
                raise RuntimeError("HTTP 403 for the list of " + day)

        async def no_wait(seconds):
            return None
        with mock.patch.object(refill, "Source", lambda repo, branch, token="": Bad()), \
                mock.patch.object(r, "_sleep", no_wait):
            await asyncio.wait_for(r.refill_loop(), timeout=20)
        self.assertEqual(r.refill["state"], "failed")
        self.assertIn("403", r.refill["error"])
        self.assertEqual(len(r.past.t[SLUG]), 1)


if __name__ == "__main__":
    unittest.main()
