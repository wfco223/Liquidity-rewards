"""The same record in a third of the space, for the store that grows for
years (recorder/private.py).

Owner, 2026-12-22: "most of the data that will be relevant to future plans
will be generated in the future." A day of the first format is 28 MB; at
that size a year does not fit where it is kept. A day of this one is about
9 MB:

  * the changes of one market within one second are one line, with the size
    each level had at the end of it. The exchange itself looks at a book one
    time a second when it counts the rewards. A trade is never moved over a
    change of its market: the second is cut in two there;
  * left out: the exchange's own time of a book change (`x`; `r`, when the
    line reached this machine, stays), the line numbers, and the books read
    over REST (they are a check; its result stays in status.json);
  * xz in place of gzip.

A trade keeps all of its fields. Each file still opens with every book, so
any one file can be read alone, and the same readers take both formats
(`unpack`).
"""

from __future__ import annotations

import gzip
import lzma

from .core import encode
from .sink import Chunk, iso

FORMAT = 2
# a small dictionary: the files are about 1 MB, and the server has little memory
XZ = [{"id": lzma.FILTER_LZMA2, "preset": 6, "dict_size": 1 << 21}]
ENDS = (".jsonl.gz", ".jsonl.xz")


def unpack(data: bytes) -> bytes:
    """What a kept file holds, whichever way it was packed."""
    if data[:6] == b"\xfd7zXZ\x00":
        return lzma.decompress(data)
    if data[:2] == b"\x1f\x8b":
        return gzip.decompress(data)
    return data


def open_text(path: str):
    """A kept file on the disk, as lines of text."""
    if str(path).endswith(".xz"):
        return lzma.open(path, "rt", encoding="utf-8")
    return (gzip.open if str(path).endswith(".gz") else open)(path, "rt", encoding="utf-8")


class SmallChunk(Chunk):
    """One file being written, in the second format."""

    def __init__(self, boot: str, seq: int, start: float, markets: int):
        super().__init__(boot, seq, start, markets)
        self.parts = [encode({"t": "h", "v": FORMAT, "boot": boot, "seq": seq, "start": iso(start), "markets": markets})]
        self.raw_bytes = len(self.parts[0])
        self.sec: int | None = None           # the second that is being put together
        self.open: dict[str, dict] = {}       # market -> its changes in it
        self.ready: list[dict] = []           # what else came in it, and changes cut off by a trade

    def add(self, lines) -> None:
        for line in lines:
            t, r, slug = line.get("t"), line.get("r"), line.get("s")
            if t == "rf":
                continue
            if r:
                sec = r // 1_000_000_000
                if sec != self.sec:
                    self._second()
                    self.sec = sec
            if t == "d":
                self._change(line)
                continue
            if slug in self.open:             # its changes until now stay before it
                self.ready.append(self.open.pop(slug))
            keep = {k: v for k, v in line.items() if k != "n" and not (k == "x" and t == "f")}
            self.ready.append(keep)

    def _change(self, line: dict) -> None:
        one = self.open.setdefault(line["s"], {"t": "d", "r": 0, "s": line["s"], "b": {}, "a": {}, "st": {}})
        one["r"] = max(one["r"], line["r"])
        for side in ("b", "a"):
            one[side].update(line.get(side) or ())
        one["st"].update(line.get("st") or {})
        if "ms" in line:
            one["ms"] = line["ms"]

    def _second(self) -> None:
        """The second is over: its lines in time order."""
        batch = self.ready + list(self.open.values())
        self.ready, self.open = [], {}
        batch.sort(key=lambda x: x.get("r") or 0)
        for one in batch:
            if one["t"] == "d":
                one = {k: ([[p, q] for p, q in v.items()] if k in ("b", "a") else v)
                       for k, v in one.items() if v or k in ("t", "r", "s", "ms")}
            data = encode(one)
            self.parts.append(data)
            self.lines += 1
            self.raw_bytes += len(data)

    def path(self) -> str:
        return super().path()[:-3] + ".xz"

    def cut(self, end: float, counts: dict) -> tuple[str, bytes]:
        self._second()
        self.parts.append(encode({"t": "z", "end": iso(end), "lines": self.lines, "counts": counts}))
        return self.path(), lzma.compress(b"".join(self.parts), filters=XZ)
