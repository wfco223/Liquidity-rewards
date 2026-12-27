"""The owner's private store: the record and his own orders in one private
repository (recorder/private.py), against a stand-in GitHub."""

import asyncio
import gzip
import json
import os
import socket
import tempfile
import time
import unittest
from unittest import mock

from recorder import core, fills, live, main, mine, private, refill, replay, sink, small, value
from recorder.sink import stamp
from recorder.tests.exchange import Exchange
from recorder.tests.github import GitHub
from recorder.tests.test_fills import FINE, WHOLE, book, change, trade
from recorder.tests.test_live import get
from recorder.tests.test_recorder import StandIn, test_keys

NOW = 1_797_800_000.0
SET = {"DATA_REPO": "o/data", "DATA_TOKEN": "tok"}


def quiet():
    return mock.patch.object(main, "say", lambda text: None)


def store(gh, key="tok", repo="o/data"):
    return private.PrivateStore(repo, key, session=gh)


class Settings(unittest.TestCase):
    def test_both_or_nothing(self):
        self.assertEqual(private.settings({}), ("", "", ""))
        self.assertEqual(private.settings({"DATA_REPO": " ", "DATA_TOKEN": "\n"}), ("", "", ""))
        self.assertEqual(private.settings(SET), ("o/data", "tok", ""))
        self.assertIn("DATA_TOKEN is not set", private.settings({"DATA_REPO": "o/data"})[2])
        self.assertIn("DATA_REPO is not set", private.settings({"DATA_TOKEN": "tok"})[2])

    def test_a_name_typed_on_a_phone(self):
        for text in ("wfco223/liquidity-data", " wfco223/liquidity-data\n", "https://github.com/wfco223/liquidity-data",
                     "github.com/wfco223/liquidity-data/", "https://github.com/wfco223/liquidity-data.git",
                     '"wfco223/liquidity-data"'):
            self.assertEqual(private.settings({"DATA_REPO": text, "DATA_TOKEN": " to k\n"}), ("wfco223/liquidity-data", "tok", ""))

    def test_the_words_never_have_the_values_in_them(self):
        for repo in ("github_pat_SECRET", "liquidity-data", "a/b/c", "../x", "o/da ta"):
            got = private.settings({"DATA_REPO": repo, "DATA_TOKEN": "github_pat_SECRET"})
            self.assertEqual(got[:2], ("", ""))
            self.assertIn("must be a name such as", got[2])
            self.assertNotIn("SECRET", got[2])

    def test_with_one_setting_or_none_all_is_as_before(self):
        with mock.patch("requests.Session", side_effect=AssertionError("a connection")):
            for env in ({}, {"DATA_REPO": "o/data"}, {"DATA_TOKEN": "tok"}, {"DATA_REPO": "data", "DATA_TOKEN": "tok"}):
                r = main.Runner({**env, "RECORDER_DIR": tempfile.mkdtemp()})
                self.assertIsNone(r.private)
                self.assertIsNone(r.counts)
                self.assertIsInstance(r.spool.store, sink.LocalStore)
                self.assertIs(type(r.chunk), sink.Chunk)
                self.assertFalse(r.pools_on)
                r.cut(last=True)
                self.assertEqual((r.over, [p[-3:] for p, _d in r.spool.waiting]), ({}, [".gz"]))
                view = r.live_status()["store"]
                self.assertEqual((view["on"], bool(view["note"]), view["saved_ms"]), (False, bool(env), 0))
            self.assertEqual(main.Runner({}).spool.store.keep_s, main.LOCAL_KEEP_S)        # the server today
        self.assertIsInstance(main.Runner({"GITHUB_TOKEN": "t"}).spool.store, sink.GitHubStore)    # the 6-hour runs
        self.assertIsNone(main.Runner({"GITHUB_TOKEN": "t"}).private)


class Store(unittest.TestCase):
    def test_a_new_file_and_one_that_is_there_already(self):
        gh = GitHub()
        s = store(gh)
        s.put("rec/2026-12-22/a.jsonl.xz", b"one")
        s.put("rec/2026-12-22/a.jsonl.xz", b"one")                 # a retry of a success
        self.assertEqual((gh.files, s.trouble(NOW)), ({"rec/2026-12-22/a.jsonl.xz": b"one"}, ""))
        self.assertEqual(len(gh.history), 1)
        self.assertEqual(gh.wrong_place, [])

    def test_a_file_that_is_written_again_and_again(self):
        gh = GitHub()
        s = store(gh)
        for i in range(3):
            s.put_status({"n": i})
        self.assertEqual(json.loads(gh.files["status.json"]), {"n": 2})
        self.assertEqual(sum(1 for m, p in gh.calls if m == "GET" and p.startswith("/repos/o/data/contents")), 1)     # looked up once
        gh.files["status.json"] = b"the old copy wrote it"          # its mark changed
        with mock.patch.object(time, "sleep"):
            s.put_status({"n": 4})
        self.assertEqual(json.loads(gh.files["status.json"]), {"n": 4})
        # and between the look and the write
        gh.meanwhile = lambda: gh.files.update({"status.json": b"again"})
        with mock.patch.object(time, "sleep"):
            s.put_status({"n": 5})
        self.assertEqual((json.loads(gh.files["status.json"]), s.trouble(NOW)), ({"n": 5}, ""))

    def test_a_repository_with_nothing_in_it(self):
        gh = GitHub(empty=True)
        store(gh).put("rec/a", b"1")
        self.assertEqual(sorted(gh.files), ["README.md", "rec/a"])
        self.assertIn(b"Keep this repository private", gh.files["README.md"])

    def test_what_is_wrong_is_said_in_words(self):
        for gh, key, repo, words in ((GitHub(), "wrong", "o/data", "does not accept the key"),
                                     (GitHub(), "tok", "o/other", "does not see o/other"),
                                     (GitHub(writes=False), "tok", "o/data", "Contents: Read and write")):
            s = store(gh, key, repo)
            with self.assertRaises(RuntimeError) as e:
                s.put("rec/a", b"1")
            self.assertIn(words, str(e.exception))
            self.assertIn(words, s.trouble(NOW))
            self.assertNotIn(key, s.trouble(NOW).replace("key of", ""))
        gh = GitHub()
        gh.down = 1
        s = store(gh)
        with self.assertRaises(RuntimeError):
            s.put("rec/a", b"1")
        self.assertIn("does not answer", s.trouble(NOW))
        s.put("rec/a", b"1")                                         # it answers again: nothing to say
        self.assertEqual(s.trouble(NOW), "")

    def test_a_key_that_ends_soon_and_a_full_repository(self):
        gh = GitHub()
        s = store(gh)
        gh.ends = "2026-12-31 17:22:31 UTC"
        s.put("rec/a", b"1")
        s.check()
        at = 1_798_675_200.0                                         # 2026-12-31
        self.assertEqual(s.trouble(at - 20 * 86400), "")
        self.assertIn("ends on December 31", s.trouble(at - 13 * 86400))
        self.assertIn("ends on December 31", s.trouble(at + 86400))
        gh.ends, gh.size = "", 4_100_000
        s.check()
        self.assertIn("almost full", s.trouble(at))


class HisPart(unittest.TestCase):
    """Nothing goes to a repository that other people can read."""

    def test_a_public_repository_gets_nothing_until_he_makes_it_private(self):
        gh = GitHub(private=False)
        sp = sink.Spool(store(gh))
        for path in ("mine/2026-12-22/a.json.gz", "rec/a"):
            sp.add(path, b"x")
        self.assertEqual((sp.drain(), gh.files, len(sp.waiting)), (0, {}, 2))
        with self.assertRaises(RuntimeError):
            sp.store.overwrite("mine/state.json", b"{}")
        self.assertEqual(gh.files, {})
        self.assertIn("o/data is public. Nothing is saved there", sp.store.trouble(NOW))
        gh.private = True
        self.assertEqual((sp.drain(), sorted(gh.files), sp.waiting), (2, ["mine/2026-12-22/a.json.gz", "rec/a"], []))
        self.assertEqual(sp.store.trouble(NOW), "")

    def test_it_is_asked_before_each_write(self):
        gh = GitHub()
        s = store(gh)
        s.put("mine/2026-12-22/a.json.gz", b"1")
        gh.private = False                                           # he changes it while the server runs
        for write in (lambda: s.put("mine/2026-12-22/b.json.gz", b"2"), lambda: s.overwrite("mine/state.json", b"3"),
                      lambda: s.put_status({}), lambda: s.put("rec/a", b"4")):
            with self.assertRaises(RuntimeError):
                write()
        self.assertEqual(list(gh.files), ["mine/2026-12-22/a.json.gz"])

    def test_no_answer_to_that_question_is_no_yes(self):
        gh = GitHub()
        s = store(gh)
        s.put("rec/a", b"1")
        gh.down = 1
        with self.assertRaises(RuntimeError):
            s.put("mine/2026-12-22/a.json.gz", b"1")
        self.assertEqual(list(gh.files), ["rec/a"])

    def test_an_answer_that_does_not_say_private_is_no_yes(self):
        gh = GitHub(private=None)
        with self.assertRaises(RuntimeError):
            store(gh).put("rec/a", b"1")
        self.assertEqual(gh.files, {})

    def test_the_repository_of_the_code_is_never_the_store(self):
        for name in ("wfco223/Liquidity-rewards", "WFCO223/liquidity-rewards", "https://github.com/wfco223/Liquidity-rewards"):
            got = private.settings({"DATA_REPO": name, "DATA_TOKEN": "tok"})
            self.assertEqual((got[:2], "the repository of the code" in got[2]), (("", ""), True))
        self.assertEqual(private.settings({**SET, "GITHUB_REPOSITORY": "o/data"})[0], "")


def tracker(path=None):
    """What the page knows after an hour: two orders, a fill, a payout."""
    m = mine.Mine(live.Live("x"), main.Terms(), path)
    row = {"id": "a", "s": "m-1", "side": "bid", "price": 0.3, "qty": 50.0, "intent": "ORDER_INTENT_BUY_LONG"}
    m.take_orders([row, {**row, "id": "b", "price": 0.29}], NOW - 7200)
    m.orders["a"].update(earned=0.123456789012, life_s=3600.5, paid_s=3000.0, est_day=1.23456789)
    hour = int((NOW - 1800) // 3600 * 3600)
    m.hours = {f"m-1|{hour}": 0.0123456789, f"m-1|{hour - 86400}": 0.5}
    m.covered = {str(hour): 1800.0, str(hour - 86400): 3600.0}
    m.quarters = {str(hour): [0.01, 900.0, 900.0]}
    m.tape = {"m-1": {"t1": [int((NOW - 600) * 1000), "bid", 5.0, 0.3], "t0": [int((NOW - 90000) * 1000), "bid", 1.0, 0.3]}}
    m.net, m.free_usd = {"m-1": 6.0}, 512.25
    m.paid = {"2026-12-19|m-1": {"usd": 1.5, "status": "PAID"}}
    m.take_orders([{**row, "id": "b", "price": 0.29}], NOW - 300)                # "a" left the list
    return m


class Saving(unittest.TestCase):
    def test_the_first_file_has_all_and_the_next_one_what_is_new(self):
        m, h = tracker(), private.Hours()
        path, data = h.file(m, NOW, "boot")
        self.assertEqual(path, f"mine/2026-12-20/{stamp(NOW)}.json.gz")
        j = json.loads(gzip.decompress(data))
        self.assertEqual(([o["id"] for o in j["orders"]], [d["id"] for d in j["left"]]), (["b"], ["a"]))
        self.assertEqual((j["left"][0]["earned"], j["free_usd"], j["own"]), (0.123457, 512.25, {"m-1": [6.0, 0.3]}))
        self.assertEqual((len(j["hours"]), len(j["covered"]), len(j["paid"]), len(j["trades"])), (2, 2, 1, 2))
        self.assertEqual({e["kind"] for e in j["events"]}, {"found", "left"})
        # an hour later: one payout more, and nothing of before the hour that it goes back
        m.paid["2026-12-20|m-1"] = {"usd": 2.0, "status": "PAID"}
        hour = int((NOW + 3600) // 3600 * 3600)
        m.hours[f"m-1|{hour}"] = 0.02
        j = json.loads(gzip.decompress(h.file(m, NOW + 3600, "boot")[1]))
        self.assertEqual(j["paid"], {"2026-12-20|m-1": {"usd": 2.0, "status": "PAID"}})
        self.assertEqual([t[1] for t in j["trades"]], ["t1"])         # ten minutes before the first file: in both
        self.assertIn(f"m-1|{hour}", j["hours"])
        self.assertNotIn(f"m-1|{int((NOW - 1800) // 3600 * 3600 - 86400)}", j["hours"])
        self.assertEqual(j["since_ms"], int(NOW * 1000) - 3_600_000)

    def test_a_restart_goes_on_from_the_saved_state(self):
        gh, m = GitHub(), tracker()
        s = store(gh)
        s.overwrite(private.STATE, private.state_file(m, NOW, "old"))
        j, note = private.restore(store(gh), NOW + 600)
        self.assertEqual((note, j["boot"]), ("", "old"))
        new = mine.Mine(live.Live("y"), main.Terms())
        self.assertTrue(new.take_state(j["state"]))
        self.assertEqual((list(new.orders), [d["id"] for d in new.done]), (["b"], ["a"]))
        self.assertEqual(new.hours, {k: round(v, 6) for k, v in m.hours.items()})
        self.assertEqual((new.paid, new.covered, new.quarters), (m.paid, m.covered, m.quarters))
        self.assertAlmostEqual(new.done[0]["earned"], 0.123457)
        self.assertLess(len(gh.files[private.STATE]), 1.2 * len(json.dumps(m.state())))

    def test_the_days_are_the_same_after_a_restart(self):
        m = tracker()
        for h in range(24 * 9):                                       # nine days, by the hour, in two markets
            hour = int(NOW // 3600 * 3600) - 3600 * h
            m.covered[str(hour)] = 3000.0
            m.hours[f"m-1|{hour}"], m.hours[f"m-2|{hour}"] = 0.01 + h / 1e4, 0.02
        data = private.state_file(m, NOW, "b")
        new = mine.Mine(live.Live("y"), main.Terms())
        self.assertTrue(new.take_state(json.loads(data)["state"]))
        was, now_ = m.days(NOW), new.days(NOW)
        self.assertEqual([d["day"] for d in was], [d["day"] for d in now_])
        for a, b in zip(was, now_):
            self.assertAlmostEqual(a["est"], b["est"], places=4)
            self.assertAlmostEqual(a["hours"], b["hours"], places=2)
            self.assertEqual({x["s"]: round(x["est"], 4) for x in a["markets"]}, {x["s"]: round(x["est"], 4) for x in b["markets"]})
        self.assertLess(len(new.hours), 0.4 * len(m.hours))           # today and yesterday by the hour, the rest by the day
        self.assertEqual({k: v for k, v in new.covered.items() if float(k) < mine.midnight(NOW) - 2 * 86400}.keys(),
                         {str(mine.midnight(float(k))) for k in new.covered if float(k) < mine.midnight(NOW) - 2 * 86400})
        self.assertEqual({k: v for k, v in new.hours.items() if float(k.split("|")[1]) >= NOW - 86400},
                         {k: round(v, 6) for k, v in m.hours.items() if float(k.split("|")[1]) >= NOW - 86400})

    def test_old_payouts_stay_out_of_the_state_and_are_in_the_first_file(self):
        m = tracker()
        m.paid = {f"2026-{month:02d}-{d:02d}|m-{k}": {"usd": 0.5, "status": "PAID"} for month in (8, 9, 12) for d in range(1, 21) for k in range(40)}
        kept = json.loads(private.state_file(m, NOW, "b"))["state"]["paid"]
        self.assertEqual((min(kept)[:10], len(kept)), ("2026-12-01", 800))
        self.assertEqual(len(json.loads(gzip.decompress(private.Hours().file(m, NOW, "b")[1]))["paid"]), 2400)

    def test_no_state_or_one_that_is_not_in_order(self):
        gh = GitHub()
        self.assertEqual(private.restore(store(gh), NOW), (None, "nothing was saved there before"))
        for data in (b"", b"[]", b"{}", b'{"v":1,"at_ms":"x","state":{}}', b'{"v":1,"at_ms":1,"state":[]}', b"\xff"):
            gh.files[private.STATE] = data
            self.assertEqual(private.restore(store(gh), NOW), (None, "the saved state is not in order"), data)
        gh.files[private.STATE] = private.state_file(tracker(), NOW - 22 * 86400, "old")
        self.assertEqual(private.restore(store(gh), NOW), (None, "the saved state is too old"))
        with mock.patch.object(private, "READ_AGAIN_S", 0.0):
            n = len(gh.calls)
            self.assertIn("does not accept the key", private.restore(store(gh, key="no"), NOW)[1])
            self.assertEqual(len(gh.calls), n + 1)                   # a wrong key is not tried two times
            gh.files[private.STATE] = private.state_file(tracker(), NOW, "old")
            gh.down = 1                                              # no answer one time: it is asked again
            self.assertEqual(private.restore(store(gh), NOW)[0]["boot"], "old")
            gh.down = 9
            self.assertIn("does not answer", private.restore(store(gh), NOW)[1])

    def test_cut_numbers_are_as_good(self):
        self.assertEqual(private.short({"a": [0.1234567891, (1.0, "x", None, True, 3)]}), {"a": [0.123457, [1.0, "x", None, True, 3]]})


def day_of_lines(start, hours, seed=1):
    """A book each minute that moves, with trades: enough for fills."""
    import random
    rng, out, t = random.Random(seed), [], start
    out += [book(t, [["0.500", "300"], ["0.499", "50"]], [["0.505", "200"]]), book(t, [["0.03", "10"]], [["0.04", "10"]], WHOLE)]
    p = 500
    while t < start + hours * 3600:
        t += 60
        old, p = p, min(max(p + rng.choice((-2, -1, 0, 0, 1, 2)), 450), 550)
        out.append(change(t, [[f"0.{old:03d}", "0"], [f"0.{p:03d}", str(rng.randint(50, 400))]],
                          [[f"0.{old + 5:03d}", "0"], [f"0.{p + 5:03d}", str(rng.randint(50, 400))]]))
        if rng.random() < 0.2:
            out.append(trade(t + 1, f"0.{p:03d}", rng.randint(50, 600)))
        if rng.random() < 0.02:
            out.append(change(t + 2, [["0.03", str(rng.randint(1, 50))]], s=WHOLE))
    return out


class FillNumbers(unittest.TestCase):
    def test_the_same_numbers_as_from_the_files(self):
        lines = day_of_lines(NOW, 60)
        whole = fills.Tape()
        for j in lines:
            whole.line(j)
        want = fills.numbers_of(whole.sums(running=True), NOW + 60 * 3600)
        c, wrote = private.Counts("b1", NOW), {}
        for i, j in enumerate(lines):
            if i % 60 == 0:
                wrote.update(c.files(j["r"] / 1e9))
            c.lines([j])
        got = c.numbers(NOW + 60 * 3600)
        self.assertGreater(want["fills"], 100)
        self.assertEqual({k: got[k] for k in ("orders", "fills", "from_ms", "to_ms")}, {k: want[k] for k in ("orders", "fills", "from_ms", "to_ms")})
        self.assertAlmostEqual(got["hours"], want["hours"], places=1)
        for step, kinds in want["rate"].items():
            for k, v in kinds.items():
                self.assertAlmostEqual(got["rate"][step][k], v, places=3)
        self.assertEqual(got["loss_c"], want["loss_c"])
        value.Value(got)                                              # the page takes it
        # a part for each day, and all of them together are the whole
        self.assertEqual(sorted(wrote), [f"model/parts/2026-12-{d}-b1.json" for d in (20, 21, 22, 23)][:len(wrote)])
        again = private.Counts("b2", NOW + 61 * 3600)
        wrote.update({n: d for n, d in c.files(NOW + 60 * 3600).items()})
        again.take({n: json.loads(d) for n, d in wrote.items()})
        back = again.numbers(NOW + 61 * 3600)
        self.assertEqual((back["orders"], back["fills"], back["loss_c"]), (got["orders"], got["fills"], got["loss_c"]))
        self.assertAlmostEqual(back["order_days"], got["order_days"], places=1)

    def test_only_the_last_days_and_not_before_there_is_a_day(self):
        c = private.Counts("b1", NOW)
        for j in day_of_lines(NOW, 12):
            c.lines([j])
        self.assertIsNone(c.numbers(NOW + 12 * 3600))
        half = c.tape.sums(running=True)
        c.take({"model/parts/2026-12-19-b0.json": half, "model/parts/2026-12-20-b1.json": half})       # its own old file is not added twice
        self.assertIsNone(c.numbers(NOW + 12 * 3600)) if 2 * half["seconds"] < private.PART_MIN_H * 3600 else None
        c.take({"model/parts/2026-12-18-b0.json": half})
        self.assertAlmostEqual(c.numbers(NOW + 12 * 3600)["hours"], 3 * half["seconds"] / 3600, places=1)
        self.assertIsNone(c.numbers(NOW + 9 * 86400))                 # the parts are too old now
        c.take({"model/parts/2026-12-28-x.json": {"v": 99}, "model/parts/2026-12-28-y.json": {"v": 1}})
        self.assertIsNone(c.numbers(NOW + 9 * 86400))                 # parts that are not in order count nothing

    def test_a_fault_in_the_count_does_not_stop_the_record(self):
        c = private.Counts("b1", NOW)
        c.lines([{"t": "d", "r": int(NOW * 1e9), "s": "m", "b": 5}, {"t": "f", "r": int(NOW * 1e9), "s": "m", "b": 5}])
        self.assertIsNone(c.tape)
        c.lines([{"t": "f"}])
        c.forget({"m"})
        self.assertEqual((c.files(NOW), c.numbers(NOW)), ({}, None))
        self.assertIn("TypeError", c.error)

    def test_a_market_with_a_finer_step_later_and_one_that_leaves_the_list(self):
        t = fills.Tape()
        t.line(book(NOW, [["0.50", "10"]], [["0.51", "10"]]))
        for i in range(1, 10):
            t.line(change(NOW + 60 * i, [["0.10", str(i)]]))
        t.line(change(NOW + 600, [["0.505", "10"]]))                  # it has 0.1-cent prices now
        t.line(change(NOW + 4 * 3600, [["0.10", "3"]]))
        t.close()
        self.assertGreater(t.rate["1c"]["other"][1], 0)
        t = fills.Tape()
        for j in day_of_lines(NOW, 2):
            t.line(j)
        self.assertIn(FINE, {s for s, _side in t.rest})
        t.forget({WHOLE})
        self.assertEqual((sorted(t.rest), sorted(t.books)), ([(WHOLE, "ask"), (WHOLE, "bid")], [WHOLE]))
        for j in day_of_lines(NOW + 2 * 3600 + 60, 6)[1:]:            # its fills are priced hours later: they count nothing
            if j["s"] == WHOLE:
                t.line(j)
        t.close()
        self.assertNotIn(FINE, t.top)

    def test_whose_numbers_are_used(self):
        def n(hours, made=NOW):
            return {"hours": hours, "made_ms": made * 1000}
        self.assertFalse(private.own_is_better(None, n(10), NOW))
        self.assertTrue(private.own_is_better(n(24), None, NOW))
        self.assertFalse(private.own_is_better(n(24), n(60), NOW))
        self.assertTrue(private.own_is_better(n(60), n(60), NOW))
        self.assertTrue(private.own_is_better(n(24), n(60, NOW - 3 * 86400), NOW))


class WhoseNumbers(unittest.IsolatedAsyncioTestCase):
    """The page takes the numbers that the server counted itself, once there
    are enough of them."""

    async def look(self, gh, public, value_from=None):
        with mock.patch("requests.Session", gh.session), quiet():
            r = main.Runner({**SET, "RECORDER_MARKETS_FILE": "/none"})

            async def once(_s):
                r.stop.set()
            r._sleep = once
            with mock.patch.object(refill.Source, "get", public):
                await r.value_loop()
        return r

    def shared(self, hours, at):
        with open(value.HERE, encoding="utf-8") as f:
            return json.dumps({**json.load(f), "hours": hours, "made_ms": int(at * 1000)}).encode()

    async def test_his_own_or_those_of_the_six_hour_runs(self):
        now = time.time()
        day = sink.iso(now - 86400)[:10]
        c = private.Counts("b0", now - 40 * 3600)
        for j in day_of_lines(now - 40 * 3600, 30):
            c.lines([j])
        gh = GitHub()
        gh.files[f"model/parts/{day}-b0.json"] = private.small_json(private.short(c.tape.sums(running=True), 8))
        gh.files["model/parts/2026-01-01-b0.json"] = b"not one of the last days"
        # the 6-hour runs know 60 hours, and are of now
        r = await self.look(gh, lambda _s, url: self.shared(60, now - 3600))
        self.assertEqual((r.value_say["from"], r.value.about["hours"]), ("the data branch", 60.0))
        # they stopped three days ago
        r = await self.look(gh, lambda _s, url: self.shared(60, now - 3 * 86400))
        self.assertEqual((r.value_say["from"], round(r.value.about["hours"])), ("the private store", 30))
        self.assertGreater(r.value.about["filled"], 0)
        # they are not there any more
        r = await self.look(gh, mock.Mock(side_effect=RuntimeError("HTTP 404")))
        self.assertEqual(r.value_say["from"], "the private store")
        # and with an empty store the shipped numbers stand
        r = await self.look(GitHub(), mock.Mock(side_effect=RuntimeError("HTTP 404")))
        self.assertEqual(r.value_say["from"], "the code")


class Reading(unittest.TestCase):
    """The six hours after a start, from his store and from the public files."""

    class Fake:
        def __init__(self, names, fail=False):
            self.files, self.fail, self.asked = names, fail, 0

        def list_day(self, day):
            self.asked += 1
            if self.fail:
                raise RuntimeError("HTTP 404")
            return [(n, u) for n, u in self.files if n.startswith(day.replace("-", ""))]

    def name(self, minutes, end="xz"):
        return f"{stamp(NOW - 60 * minutes)}-6b2908d5-00001.jsonl.{end}"

    def test_the_public_ones_only_for_the_time_before_his_first(self):
        own = self.Fake([(self.name(m), f"rec/{m}") for m in (100, 85, 70)])
        public = self.Fake([(self.name(m, "gz"), f"https://raw/{m}") for m in (115, 101, 95, 80)])
        got = refill.Both(own, public).names(["2026-12-20"], NOW - 6 * 3600)
        self.assertEqual([u for _n, u in got], ["https://raw/115", "https://raw/101", "rec/100", "rec/85", "rec/70"])

    def test_his_own_are_enough_when_they_go_back_far_enough(self):
        own, public = self.Fake([(self.name(m), f"rec/{m}") for m in (365, 10)]), self.Fake([], fail=True)
        self.assertEqual(len(refill.Both(own, public).names(["2026-12-20"], NOW - 6 * 3600)), 2)
        self.assertEqual(public.asked, 0)

    def test_one_of_the_two_places_does_not_answer(self):
        some = [(self.name(10), "rec/10")]
        self.assertEqual(refill.Both(self.Fake(some), self.Fake([], fail=True)).names(["2026-12-20"], NOW - 21600), some)
        there = [(self.name(10, "gz"), "https://raw/10")]
        self.assertEqual(refill.Both(self.Fake([], fail=True), self.Fake(there)).names(["2026-12-20"], NOW - 21600), there)
        with self.assertRaises(RuntimeError):
            refill.Both(self.Fake([], fail=True), self.Fake([], fail=True)).names(["2026-12-20"], NOW - 21600)

    def test_the_files_come_from_the_store_with_the_key_and_the_rest_with_none(self):
        gh = GitHub()
        rec = core.Recorder()
        c = small.SmallChunk("6b2908d5", 0, NOW - 3600, 1)
        lines = [{"t": "f", "r": int((NOW - 3600) * 1e9), "s": "m", "b": [["0.50", "900"]], "a": [["0.51", "900"]]}]
        lines += [{"t": "d", "r": int((NOW - 3600 + 20 * i) * 1e9), "s": "m", "b": [["0.40", str(i)]]} for i in range(1, 60)]
        c.add(lines)
        path, data = c.cut(NOW - 2400, dict(rec.counts))
        store(gh).put(path, data)
        got = refill.build(refill.Both(private.Files(store(gh)), self.Fake([])), {"m": {
            "pid": "p", "pool": 10.0, "target": 500.0, "df": 0.5, "max_spread": 0.055, "event_n": 2, "side_pool": 2.5}}, NOW)
        self.assertEqual((got["report"]["files"], got["report"]["skipped"]), (1, 0))
        self.assertGreater(got["report"]["readings"], 15)
        self.assertEqual(gh.wrong_place, [])


class MarketList(unittest.TestCase):
    """With the private store the server follows the list on main alone."""

    def answers(self, r, *got):
        class R:
            def __init__(self, code, text):
                self.status_code, self.text = code, text
        seen = []

        def fake(url, timeout=None, **kw):
            seen.append((url, kw))
            one = got[min(len(seen), len(got)) - 1]
            if isinstance(one, Exception):
                raise one
            return R(*one)
        with mock.patch("requests.get", fake):
            out = [r._read_markets() for _ in got]
        return out, seen

    def test_it_is_read_from_main_with_no_key(self):
        with mock.patch("requests.Session", GitHub().session), quiet():
            r = main.Runner(dict(SET))
            (one, two, three), seen = self.answers(r, (200, "a-b-c\nd-e-f\n"), (404, "Not Found"), (200, "\n"))
        self.assertEqual(one, (["a-b-c", "d-e-f"], "main"))
        self.assertEqual((two[1], three[1]), ("image", "image"))      # nothing taken from main yet: the shipped list
        self.assertEqual(len(two[0]), 167)
        self.assertEqual({u for u, _k in seen}, {"https://raw.githubusercontent.com/wfco223/Liquidity-rewards/main/recorder/markets.txt"})
        self.assertTrue(all(not k for _u, k in seen))                 # no header, so no key

    def test_a_list_in_hand_stays_when_main_does_not_answer(self):
        with mock.patch("requests.Session", GitHub().session), quiet():
            r = main.Runner(dict(SET))
            r.markets, r.markets_from = ["a-b-c"], "main"
            got, _seen = self.answers(r, ConnectionError("x"), (500, ""))
            self.assertEqual((got, r.errors), ([(["a-b-c"], "main")] * 2, []))

    def test_without_the_store_main_is_not_asked(self):
        r = main.Runner({"RECORDER_DIR": tempfile.mkdtemp()})
        with mock.patch("requests.get", side_effect=AssertionError("asked")):
            self.assertEqual(r._read_markets()[1], "image")

    def test_a_market_that_he_is_in_is_watched_too(self):
        """Owner, 2026-12-27: his short on Abdul El-Sayed was in a market that the list did not have."""
        import asyncio
        from types import SimpleNamespace as NS
        new, order = "enwc-uspres-nom-dem-2028-abdels", "pvwc-usp-me-2028-11-07-dem"
        r = main.Runner({"RECORDER_DIR": tempfile.mkdtemp()})
        r.terms = NS(by_slug={new: {}, order: {}, "tec-nfl-x": {}, "enwc-uspres-nom-dem-2028-dust": {}})
        r.mine = NS(orders={}, net={})
        reads, seen = [], []
        r._read_markets = lambda: (reads.append(1), (["a-b-c"], "main"))[1]

        async def sleep(s):
            self.assertLessEqual(s, main.HIS_EVERY_S)
            seen.append((list(r.markets), r.generation))
            if len(seen) == 1:
                r.mine.net = {new: -25.0, "tec-nfl-x": 40.0, "enwc-uspres-nom-dem-2028-dust": .4, "enwc-uspres-nom-dem-2028-nopool": 9.0}
                r.mine.orders = {"1": {"s": order}}
            elif len(seen) == 3:
                r.mine.net, r.mine.orders = {}, {}
            elif len(seen) == 5:
                r.stop.set()
        r._sleep = sleep
        with quiet():
            asyncio.run(r.markets_loop())
        self.assertEqual(seen[0][0], ["a-b-c"])
        self.assertEqual(seen[1][0], ["a-b-c", order, new])
        self.assertEqual([x[1] for x in seen[1:]], [seen[1][1]] * 4)      # it stays, and the connection opens again one time only
        self.assertEqual(len(reads), 1)                                    # the list itself is still read every ten minutes


class EndToEnd(unittest.IsolatedAsyncioTestCase):
    """The server with a stand-in exchange and a stand-in GitHub: it saves
    all, stops, and a new one with an empty disk goes on from there."""

    async def asyncSetUp(self):
        self.secret, public = test_keys()
        self.gh, self.standin = GitHub(), StandIn(public)
        self.x = Exchange(public)
        for i in range(3):
            self.x.market(f"m-{i}", [("0.080", 100)], [("0.090", 100)])
        self.oid = self.x.rest("m-0", "ORDER_INTENT_BUY_LONG", 0.08, 40)
        self.api, self.said = self.x.start(), []
        self.addCleanup(self.x.stop)

    async def serve(self, seconds, gh_env=SET, **patches):
        import websockets
        tmp = tempfile.mkdtemp()                                     # each start: a new, empty disk
        with open(os.path.join(tmp, "markets.txt"), "w") as f:
            f.write("m-0\nm-1\nm-2\n")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        async with websockets.serve(self.standin.handler, "127.0.0.1", 0) as server:
            env = {"POLYMARKET_KEY_ID": "key-1", "POLYMARKET_SECRET_KEY": self.secret, **gh_env,
                   "RECORDER_CHUNK_S": "1", "RECORDER_REST_S": "0", "RECORDER_POOLS": "0", "RECORDER_REFILL": "0",
                   "RECORDER_WS_URL": f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}",
                   "RECORDER_MARKETS_FILE": os.path.join(tmp, "markets.txt"), "RECORDER_HTTP_PORT": str(free),
                   "RECORDER_TERMS": "0", "RECORDER_VALUE": "1", "RECORDER_TRADE_API": self.api,
                   "RECORDER_STATE_DIR": os.path.join(tmp, "state"), "DASH_PASSWORD": "pw"}
            with mock.patch("requests.Session", self.gh.session), \
                    mock.patch.object(main, "RECONNECT_MIN_S", 0.2), mock.patch.object(main, "FIRST_STATUS_S", 0.8), \
                    mock.patch.object(main, "MINE_EVERY_S", 0.3), mock.patch.object(main, "say", self.said.append):
                runner = main.Runner(env=env)
                task = asyncio.create_task(runner.run())
                await asyncio.sleep(seconds)
                page = json.loads((await get(free, "/live/data.json", {"X-Dash-Key": "pw"}))[2])
                mine_page = json.loads((await get(free, "/live/mine.json", {"X-Dash-Key": "pw"}))[2])
                widget = (await get(free, "/widget.json"))[2]
                runner.stop.set()
                await asyncio.wait_for(task, timeout=30)
        return runner, page, mine_page, widget

    async def test_all_is_saved_and_a_new_copy_goes_on_from_it(self):
        runner, page, mine_page, widget = await self.serve(3.5)
        files = dict(self.gh.files)
        self.assertEqual(page["status"]["store"]["note"], "")
        self.assertGreater(page["status"]["store"]["saved_ms"], 0)
        w = json.loads(widget)
        self.assertEqual((w["recorder"]["store"], w["recorder"]["saved_ms"] > 0), ("ok", True))
        self.assertNotIn(b"o/data", widget)                       # the name of his store needs the page key
        kinds = {p.split("/")[0] for p in files}
        self.assertEqual(kinds, {"rec", "mine", "model", "status.json"})
        self.assertEqual((runner.spool.waiting, runner.over, runner.spool.lost), ([], {}, []))
        # the markets: every file reads, and the last one ends with the exchange's own books
        rec = sorted(p for p in files if p.startswith("rec/"))
        self.assertGreaterEqual(len(rec), 3)
        self.assertTrue(all(p.endswith(".jsonl.xz") for p in rec))
        tmp = tempfile.mkdtemp()
        for p in rec:
            with open(os.path.join(tmp, p.rsplit("/", 1)[-1]), "wb") as f:
                f.write(files[p])
        s = replay.summary(sorted(os.path.join(tmp, n) for n in os.listdir(tmp)))
        for slug, (bids, asks) in self.standin.truth.items():
            self.assertEqual(s["books"].bids[slug], {core.canon(p): core.canon(q) for p, q in bids.items()})
            self.assertEqual(s["books"].asks[slug], {core.canon(p): core.canon(q) for p, q in asks.items()})
        self.assertEqual(sum(r["trades"] for r in s["per"].values()), self.standin.trades_sent)
        # his order
        own = [json.loads(gzip.decompress(files[p])) for p in sorted(files) if p.startswith("mine/2")]
        self.assertEqual({o["id"] for o in own[-1]["orders"]}, {self.oid})
        first = json.loads(files[private.STATE])["state"]["orders"][self.oid]["first_ms"]
        self.assertEqual(mine_page["orders"][0]["first_ms"], first)
        self.assertEqual(json.loads(files[[p for p in files if p.startswith("model/parts/")][0]])["v"], value.VERSION)

        # the server is gone, and there is no old copy to ask
        await asyncio.sleep(1.1)
        runner2, page, mine_page, _w = await self.serve(2.0)
        self.assertEqual((runner2.handover["state"], runner2.handover["note"]), ("taken", "from the private store"))
        self.assertEqual([(o["id"], o["first_ms"], o["found"]) for o in mine_page["orders"]], [(self.oid, first, True)])
        self.assertGreater(len(runner2.mine.covered), 0)
        # the key and the store's address: in no answer, no file and no line of the log
        everything = json.dumps([page, mine_page, self.said]).encode() + widget + b"".join(self.gh.files.values())
        self.assertNotIn(b"Bearer", everything)
        self.assertNotIn(b'"tok"', everything)
        self.assertEqual(self.gh.wrong_place, [])

    async def test_a_wrong_key_stops_nothing_and_is_said(self):
        runner, page, mine_page, widget = await self.serve(2.5, {"DATA_REPO": "o/data", "DATA_TOKEN": "old-key"})
        self.assertIn("does not accept the key", page["status"]["store"]["note"])
        self.assertEqual(json.loads(widget)["recorder"]["store"], "problem")
        self.assertEqual([o["id"] for o in mine_page["orders"]], [self.oid])
        self.assertEqual(self.gh.files, {})
        self.assertGreater(len(runner.spool.waiting), 2)              # they wait, and go when the key is right
        self.assertNotIn("old-key", json.dumps([page, self.said]))

    async def test_a_public_repository_gets_nothing_of_his(self):
        self.gh.private = False
        runner, page, _mine, _w = await self.serve(2.5)
        self.assertIn("is public", page["status"]["store"]["note"])
        self.assertEqual((self.gh.files, page["status"]["store"]["saved_ms"]), ({}, 0))
        self.assertGreater(len(runner.spool.waiting), 2)


if __name__ == "__main__":
    unittest.main()
