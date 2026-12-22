"""The small file format: the same books and trades in a third of the space."""

import json
import lzma
import os
import random
import tempfile
import unittest

from recorder import core, fills, refill, replay, sink, small
from recorder.tests.test_recorder import book_frame, trade_frame

T0 = 1_797_800_000
MARKETS = ("pvwc-usp-oh-2028-11-07-rep", "enwc-uspres-nom-dem-2028-markel", "m-3")


def frames(seconds=120, seed=3, per_second=6):
    """What a feed sends: [(time in ns, frame)], several of one market in a second."""
    rng, truth, out = random.Random(seed), {s: ({"0.080": "100.0000"}, {"0.090": "100.0000"}) for s in MARKETS}, []
    shares = dict.fromkeys(MARKETS, 1000.0)
    for s in MARKETS:
        out.append((T0 * 10**9, book_frame(s, list(truth[s][0].items()), list(truth[s][1].items()), shares="1000.0000")))
    for sec in range(1, seconds):
        for at in sorted(rng.random() for _ in range(rng.randint(0, 2 * per_second))):
            s, r = rng.choice(MARKETS), int((T0 + sec + at) * 10**9)
            side, lo = (truth[s][0], 40) if rng.random() < 0.5 else (truth[s][1], 90)
            price = f"0.{rng.randint(lo, lo + 9):03d}"
            if rng.random() < 0.25:
                side.pop(price, None)
            else:
                side[price] = f"{rng.randint(1, 5000)}.{rng.randint(0, 99):02d}00"
            if rng.random() < 0.3:
                shares[s] += 5
                out.append((r, trade_frame(s, "0.0900", "5.0000")))
            out.append((r + 1000, book_frame(s, list(truth[s][0].items()), list(truth[s][1].items()), shares=f"{shares[s]:.4f}")))
    return out, truth


def both(sent, cut_at=None):
    """The same frames in the first format and in the small one."""
    rec = core.Recorder()
    a, b = sink.Chunk("b0", 0, T0, 3), small.SmallChunk("b0", 0, T0, 3)
    for r, frame in sent:
        lines = rec.frame(frame, r)
        a.add(lines)
        b.add(lines)
    return a.cut(T0 + 900, {}), b.cut(T0 + 900, {})


def on_disk(got):
    folder = tempfile.mkdtemp()
    out = []
    for path, data in got:
        full = os.path.join(folder, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        out.append(full)
    return folder, out


def by_second(path):
    """{second: every book at its end}, the shares and state too."""
    books, out, now = replay.Books(), {}, None
    for line in replay.read_lines([path]):
        if line.get("r"):
            now = line["r"] // 10**9
        books.apply(line)
        if now is not None:
            out[now] = json.dumps([books.bids, books.asks, books.stats], sort_keys=True)
    return out


class Small(unittest.TestCase):
    def test_the_books_are_the_same_at_the_end_of_each_second(self):
        for seed in range(6):
            sent, _truth = frames(seed=seed)
            _folder, (a, b) = on_disk(both(sent))
            one, two = by_second(a), by_second(b)
            self.assertEqual(one, two)
            self.assertGreater(len(one), 80)

    def test_it_is_smaller_and_says_which_format_it_is(self):
        (pa, a), (pb, b) = both(frames(seconds=600, per_second=10)[0])
        self.assertEqual((pa[-9:], pb[-9:]), (".jsonl.gz", ".jsonl.xz"))
        self.assertEqual(pa[:-3], pb[:-3])
        self.assertLess(len(b), 0.75 * len(a))
        lines = [json.loads(x) for x in lzma.decompress(b).decode().splitlines()]
        self.assertEqual((lines[0]["t"], lines[0]["v"], lines[-1]["t"], lines[-1]["lines"]), ("h", 2, "z", len(lines) - 2))
        self.assertEqual(small.unpack(b), lzma.decompress(b))
        self.assertEqual(small.unpack(b'{"t":"h"}\n'), b'{"t":"h"}\n')

    def test_one_line_a_second_for_a_market_and_none_moves_over_a_trade(self):
        ns = 10**9
        c = small.SmallChunk("b", 0, T0, 1)
        base = T0 * ns
        c.add([{"t": "f", "r": base, "x": "t", "s": "m", "b": [["0.50", "9"]], "a": [["0.60", "5"]], "n": 1}])
        c.add([{"t": "d", "r": base + ns + 1, "x": "t", "s": "m", "b": [["0.50", "7"]], "n": 2},
               {"t": "d", "r": base + ns + 2, "x": "t", "s": "m", "b": [["0.50", "0"], ["0.49", "3"]], "st": {"v": "10"}, "n": 3},
               {"t": "tr", "r": base + ns + 3, "x": "when", "s": "m", "p": "0.49", "q": "3", "tk": ["SELL", "x"], "n": 4},
               {"t": "d", "r": base + ns + 4, "x": "t", "s": "m", "b": [["0.49", "0"]], "ms": "OPEN", "n": 5},
               {"t": "d", "r": base + ns + 5, "x": "t", "s": "other", "a": [["0.70", "1"]], "n": 6},
               {"t": "rf", "r": base + ns + 6, "s": "m", "b": [], "a": [], "n": 7}])
        c.add([{"t": "d", "r": base + 2 * ns, "x": "t", "s": "m", "b": [["0.48", "2"]], "n": 8}])
        lines = [json.loads(x) for x in small.unpack(c.cut(T0 + 3, {})[1]).decode().splitlines()][1:-1]
        self.assertEqual(lines, [
            {"t": "f", "r": base, "s": "m", "b": [["0.50", "9"]], "a": [["0.60", "5"]]},
            {"t": "d", "r": base + ns + 2, "s": "m", "b": [["0.50", "0"], ["0.49", "3"]], "st": {"v": "10"}},
            {"t": "tr", "r": base + ns + 3, "x": "when", "s": "m", "p": "0.49", "q": "3", "tk": ["SELL", "x"]},
            {"t": "d", "r": base + ns + 4, "s": "m", "b": [["0.49", "0"]], "ms": "OPEN"},
            {"t": "d", "r": base + ns + 5, "s": "other", "a": [["0.70", "1"]]},
            {"t": "d", "r": base + 2 * ns, "s": "m", "b": [["0.48", "2"]]}])

    def test_every_trade_is_there_as_it_was_and_the_lines_are_in_time_order(self):
        sent, _truth = frames(seed=11, seconds=300)
        _folder, (a, b) = on_disk(both(sent))
        trades = [[{k: v for k, v in ln.items() if k != "n"} for ln in replay.read_lines([p]) if ln["t"] == "tr"] for p in (a, b)]
        self.assertEqual(trades[0], trades[1])
        self.assertGreater(len(trades[1]), 50)
        times = [ln["r"] for ln in replay.read_lines([b]) if ln.get("r")]
        self.assertEqual(times, sorted(times))

    def test_the_other_readers_take_both(self):
        folder, (a, b) = on_disk(both(frames()[0]))
        self.assertEqual(refill.name_time(os.path.basename(a)), refill.name_time(os.path.basename(b)))
        with open(b, "rb") as f:
            self.assertEqual(len(list(refill.lines_of(f.read()))), len(list(replay.read_lines([b]))))
        self.assertEqual(replay.summary([a])["books"].bids, replay.summary([b])["books"].bids)
        self.assertEqual(fills.read([b]).numbers(1)["v"], fills.VERSION)

    def test_the_disk_of_the_server_does_not_fill(self):
        folder = tempfile.mkdtemp()
        store = sink.LocalStore(folder, keep_s=3600)
        store.put("rec/2026-12-20/old.jsonl.gz", b"1")
        old = os.path.join(folder, "rec/2026-12-20/old.jsonl.gz")
        os.utime(old, (1_000_000, 1_000_000))
        store.put("status.json", b"{}")
        store.put("rec/2026-12-21/new.jsonl.gz", b"2")
        self.assertFalse(os.path.exists(os.path.dirname(old)))
        self.assertTrue(os.path.exists(os.path.join(folder, "rec/2026-12-21/new.jsonl.gz")))
        self.assertTrue(os.path.exists(os.path.join(folder, "status.json")))
        plain = sink.LocalStore(folder)
        os.utime(os.path.join(folder, "rec/2026-12-21/new.jsonl.gz"), (1_000_000, 1_000_000))
        plain.put("status.json", b"{}")                              # a folder that was asked for keeps all
        self.assertTrue(os.path.exists(os.path.join(folder, "rec/2026-12-21/new.jsonl.gz")))


if __name__ == "__main__":
    unittest.main()
