"""The reward list kept over time (recorder/pools.py)."""

import asyncio
import copy
import json
import os
import tempfile
import unittest
from unittest import mock

from recorder import main, pools, terms
from recorder.sink import LocalStore, Spool
from recorder.tests.test_spots import ROWS

JD, MI = ROWS["programs"]


def row(slug, base=MI, sub="USPRES", **terms_):
    r = copy.deepcopy(base)
    r.update(marketSlug=slug, subcategory=sub)
    r["timePeriods"][0].update(terms_)
    return r


class Listing(unittest.TestCase):
    def test_the_markets_are_kept_under_the_terms_that_they_share(self):
        rep = row("pvwc-usp-mi-2028-11-07-rep")
        got = pools.listing([MI, JD, rep])
        self.assertEqual(got, [
            {"pid": "politics_1000_20261207", "pool": 1000.0, "target": 15000.0, "df": 0.25, "max_spread": 0.045,
             "period": "daily_event", "start": "2026-12-10T00:00:00Z", "slugs": {"USPRES": ["ewc-usp-2028-11-07-jdvan"]}},
            {"pid": "politics_20_20261207", "pool": 20.0, "target": 1000.0, "df": 0.5, "max_spread": 0.045,
             "period": "daily_event", "start": "2026-12-10T00:00:00Z",
             "slugs": {"USPRES": ["pvwc-usp-mi-2028-11-07-dem", "pvwc-usp-mi-2028-11-07-rep"]}}])
        self.assertEqual(pools.count(got), 3)
        self.assertEqual(pools.listing([rep, JD, MI]), got)          # the order of the list is no change

    def test_a_program_with_two_sets_of_terms_is_two_entries(self):
        got = pools.listing([MI, row("pvwc-usp-oh-2028-11-07-dem", rewardPool=40)])
        self.assertEqual([(t["pid"], t["pool"], t["slugs"]) for t in got],
                         [("politics_20_20261207", 20.0, {"USPRES": ["pvwc-usp-mi-2028-11-07-dem"]}),
                          ("politics_20_20261207", 40.0, {"USPRES": ["pvwc-usp-oh-2028-11-07-dem"]})])

    def test_what_is_left_out(self):
        closed = {**copy.deepcopy(MI), "instrumentState": "INSTRUMENT_STATE_CLOSED"}
        self.assertEqual(pools.listing([row("pol-cpi-2027-01-above3"), closed, row("a-b", status="closed"), {}]), [])

    def test_a_kept_file_gives_the_terms_back(self):
        path, data = pools.file_of(pools.listing([MI, JD, row("usse-x-y", sub="USSEN")]), 1797962400.0)
        self.assertEqual(path, "terms/2026-12-22/20261222T180000Z.json.gz")
        back = pools.read_file(data)
        self.assertEqual(sorted(back), ["ewc-usp-2028-11-07-jdvan", "pvwc-usp-mi-2028-11-07-dem", "usse-x-y"])
        self.assertEqual(back["usse-x-y"], {"pid": "politics_20_20261207", "pool": 20.0, "target": 1000.0, "df": 0.5,
                                            "max_spread": 0.045, "period": "daily_event", "start": "2026-12-10T00:00:00Z", "sub": "USSEN"})


class TheList(unittest.TestCase):
    def test_every_page_is_read_and_a_market_counts_once(self):
        asked = []

        def fake(params):
            asked.append(dict(params))
            return ({"programs": [MI, JD], "nextPageToken": "p2"} if len(asked) == 1
                    else {"programs": [JD, row("c-d")], "nextPageToken": ""})
        with mock.patch.object(terms.time, "sleep"):
            got = terms.Terms(get=fake).list_rows()
        self.assertEqual([r["marketSlug"] for r in got], [MI["marketSlug"], JD["marketSlug"], "c-d"])
        self.assertEqual([a.get("page_token") for a in asked], [None, "p2"])

    def test_a_page_that_fails_is_never_a_shorter_list(self):
        calls = []

        def fake(params):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("HTTP 503")
            return {"programs": [MI], "nextPageToken": "p2"}
        with mock.patch.object(terms.time, "sleep"), self.assertRaises(RuntimeError):
            terms.Terms(get=fake).list_rows()


class TheLoop(unittest.IsolatedAsyncioTestCase):
    def runner(self, **env):
        self.tmp = tempfile.mkdtemp()
        with mock.patch.object(main, "say", lambda text: None):
            r = main.Runner({"RECORDER_DIR": self.tmp, **env})
        return r

    async def test_a_file_at_the_start_and_one_for_each_change(self):
        r = self.runner(RECORDER_POOLS="1")
        more = row("pvwc-usp-mi-2028-11-07-dem", rewardPool=200)
        lists = [[MI, JD], [JD, MI], RuntimeError("HTTP 503"), [], [more, JD], [more, JD]]
        seen = []

        def rows(_self):
            got = lists[len(seen)]
            seen.append(1)
            if len(seen) == len(lists):
                r.stop.set()
            if isinstance(got, Exception):
                raise got
            return got
        with mock.patch.object(terms.Terms, "list_rows", rows), mock.patch.object(main, "say", lambda text: None), \
                mock.patch.object(main, "POOLS_EVERY_S", 0.02), mock.patch.object(main, "POOLS_AGAIN_S", 0.02), \
                mock.patch.object(pools, "stamp", lambda now: f"T{len(seen)}"):
            await asyncio.wait_for(r.pools_loop(), timeout=10)
        self.assertEqual([p.rsplit("/", 1)[1] for p, _d in r.spool.waiting], ["T1.json.gz", "T5.json.gz"])
        self.assertEqual([pools.read_file(d)["pvwc-usp-mi-2028-11-07-dem"]["pool"] for _p, d in r.spool.waiting], [20.0, 200.0])
        self.assertEqual((r.pools_say["files"], r.pools_say["markets"], r.pools_say["error"]), (2, 2, ""))
        self.assertEqual(len([e for e in r.errors if "reward list, to keep" in e]), 2)       # the failed read, and the empty one
        self.assertEqual(r.status()["reward_list"]["files"], 2)
        r.spool.drain()
        kept = sorted(os.path.join(root, n)[len(self.tmp) + 1:] for root, _d, names in os.walk(self.tmp) for n in names)
        self.assertEqual([k.split("/")[0] for k in kept], ["terms", "terms"])

    async def test_only_where_the_files_are_kept(self):
        self.assertFalse(self.runner().pools_on)                     # a folder: a test, or the server with the page
        self.assertEqual(self.runner().status()["reward_list"], "off")
        with mock.patch.object(main, "say", lambda text: None):
            self.assertTrue(main.Runner({"GITHUB_TOKEN": "t"}).pools_on)
            self.assertFalse(main.Runner({"GITHUB_TOKEN": "t", "RECORDER_POOLS": "0"}).pools_on)

    async def test_the_run_starts_it(self):
        r = self.runner(RECORDER_POOLS="1", RECORDER_REST_S="0", RECORDER_MARKETS_FILE=os.path.join(tempfile.mkdtemp(), "none.txt"))
        with mock.patch.object(terms.Terms, "list_rows", lambda _self: [MI, JD]), mock.patch.object(main, "say", lambda text: None):
            task = asyncio.create_task(r.run())
            for _ in range(200):
                await asyncio.sleep(0.02)
                if r.pools_say["files"]:
                    break
            r.stop.set()
            await asyncio.wait_for(task, timeout=20)
        files = [os.path.join(root, n) for root, _d, names in os.walk(os.path.join(self.tmp, "terms")) for n in names]
        self.assertEqual(len(files), 1)                              # it went out with the last upload
        with open(files[0], "rb") as f:
            self.assertEqual(len(pools.read_file(f.read())), 2)
        with open(os.path.join(self.tmp, "status.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["reward_list"]["markets"], 2)


class TheStore(unittest.TestCase):
    def test_it_waits_in_line_with_the_other_files(self):
        tmp = tempfile.mkdtemp()
        spool = Spool(LocalStore(tmp))
        spool.add("rec/2026-12-22/a.jsonl.gz", b"x")
        spool.add(*pools.file_of(pools.listing([MI]), 1797962400.0))
        self.assertEqual(spool.drain(), 2)
        self.assertTrue(os.path.exists(os.path.join(tmp, "terms/2026-12-22/20261222T180000Z.json.gz")))


if __name__ == "__main__":
    unittest.main()
