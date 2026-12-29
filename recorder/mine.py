"""The account's own resting orders: what each earns, and the estimate
held against what the exchange pays.

READ-ONLY, and the one part of the recorder that reads the ACCOUNT
(owner, 2026-12-21: "Can you code the recorder to keep track of the
bids / asks I place"; "each time I place one, the recorder should
estimate the rewards rate that it then validates against the official
api when that info comes out"). Five signed GETs and nothing else:

    GET https://api.polymarket.us/v1/orders/open
    GET .../v1/incentives/earnings?startDate=YYYY-MM-DD
    GET .../v1/portfolio/activities        the trade record: what filled
    GET .../v1/portfolio/positions         what he owns
    GET .../v1/account/balances            the money he has free

It places nothing, moves nothing and cancels nothing: there is no such
call in this file, and a test holds it to these five GETs.

What it keeps:
  * each resting order, from the read that first shows it to the read
    that no longer does. The open list does not say why an order left;
    the trade record names the order in each trade, so a fill is told
    from a cancel;
  * what he must see until he clears it: an order that filled, stopped
    earning, or is gone (recorder/notices.py);
  * the shares he owns in each market, and what he paid for them, from
    his own trades (recorder/shares.py works out what is best to do);
  * PREDICTED, once, when an order is first seen: the book at that
    moment, and the time-weighted average of what that order would have
    earned over the hour and the six hours before it (recorder/spots.py,
    Past) — so the ways of predicting can be graded;
  * MEASURED, as it rests: the reward arithmetic on the book as it
    really stood, added up from one book change to the next, per market
    per hour. Nothing is added across a gap of more than five minutes or
    while the feed is down (the owner's 2026-09-11 rule: an estimate is
    not billed across time the orders were not verified);
  * the exchange's own payout rows, per market per day, beside the
    estimate for the same market and day.

A day is midnight to midnight Eastern Time, the exchange's own reward day.
The first payout rows of this season (for 2026-12-21, posted the next day)
settled it: what was measured up to 05:00 UTC is what was paid, and in 36
of 38 markets to the cent. (Until then the days here were UTC days.) The
exchange cuts each market's day down to a whole cent.

Nothing here goes to GitHub: the repository is public. The state is one
file on the container's disk; a new deployment starts it again.
"""

from __future__ import annotations

import calendar
import collections
import datetime
import json
import math
import os
import re
import time

from . import negrisk
from .notices import EARNED_S, GONE_S, STOPPED_S, WHY, Notices
from .shares import basis
from .spots import WINDOWS, expected, LATER_S, SEEN_MS, if_filled, learn, long_run, own_estimates, pair_of
from .words import count

TRADE_API = "https://api.polymarket.us"
ORDERS_PATH = "/v1/orders/open"
EARNINGS_PATH = "/v1/incentives/earnings"
TRADES_PATH = "/v1/portfolio/activities"
POSITIONS_PATH = "/v1/portfolio/positions"
BALANCES_PATH = "/v1/account/balances"
EARNINGS_HOSTS = ("https://api.prod.polymarketexchange.com", TRADE_API)
DEAD = frozenset({"ORDER_STATE_REPLACED", "ORDER_STATE_CANCELED", "ORDER_STATE_CANCELLED",
                  "ORDER_STATE_FILLED", "ORDER_STATE_EXPIRED", "ORDER_STATE_REJECTED",
                  "ORDER_STATE_DONE_FOR_DAY"})
# which side of the book each intent rests on (v3/intents.py: two of the
# four rest on the side their name does not suggest)
REST_SIDE = {"ORDER_INTENT_BUY_LONG": "bid", "ORDER_INTENT_SELL_SHORT": "bid",
             "ORDER_INTENT_BUY_SHORT": "ask", "ORDER_INTENT_SELL_LONG": "ask"}
MINE_EVERY_S = 20.0
EARNINGS_EVERY_S = 1800.0
TRADES_EVERY_S = 60.0         # and at each pass while an order that left is not explained
POSITIONS_EVERY_S = 60.0      # and at each pass for MOVED_S after a trade or a change
MOVED_S = 180.0
TRADE_PAGES = 5
FIRST_BACK_S = 600.0          # a first start looks this far back for fills
BACK_S = 900.0                # each later read goes this far behind the newest trade seen
FILLS_KEEP, SEEN_KEEP = 300, 3000
TAPE_KEEP, TAPE_S = 400, 2 * 86400.0      # his trades in one market; and those of a market he has no shares in
QTY_EPS = 0.005
# what an order keeps when it leaves the list, and has again when it is back
GOES_ON = ("first_ms", "earned", "life_s", "paid_s", "pred", "est_at_place", "found", "cancel_ms", "holds", "first_day", "later")
GAP_MAX_S = 300.0
EVENTS_KEEP = 300
DONE_KEEP = 300
CALIB_MIN_S = 600.0
DAY_S = 86400.0
DAYS_KEEP = 21
QUARTER_S = 900
QUARTERS_KEEP_S = 2 * 86400.0
RIVER_N = 96                  # quarters of an hour sent for the Lock Screen picture: 24 hours
RIVER_MIN_S = 60.0            # a quarter measured for less than this is not known
DROP_N = 24                   # "before", for what dropped: the best quarter of the last six hours (recorder/drops.py)
SIDES_KEEP_S = 7 * 3600.0
LATELY_S = 300.0              # what an order earns, smoothed over about five minutes: a short gap is no drop


TAX_RATE = 0.22               # the part of the paid rewards that the page shows to set aside for tax (owner's number, from his old pay page)


def num(v) -> float:
    """A number as the exchange sends it: a plain number, a string, or a
    small record ({"value": "0.03", "currency": "USD"}, or units and
    nanos). The same reading as v3/programs.to_num, which the older app
    uses on the real open list. 2026-12-21: this read plain numbers
    only, the price of an order came as a record, and every order showed
    a price of 0 and "earns nothing"."""
    if isinstance(v, bool) or v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return 0.0
    if isinstance(v, dict):
        if "units" in v or "nanos" in v:
            return num(v.get("units")) + num(v.get("nanos")) / 1e9
        for key in ("value", "amount", "px", "price", "qty", "quantity", "decimal"):
            if key in v:
                return num(v[key])
    return 0.0


NO_PRICE = "the price of this order was not read - not scored"
# after a cancel from the page (recorder/orders.py) the exchange's list can
# show the order for some minutes more: it is not measured any more, and
# the page says so. Still listed after this long, it counts as resting again
CANCEL_LAG_S = 600.0
CANCEL_SENT = "cancel sent - the exchange still lists it"
CHANGED_LATELY_S = 120.0


def order_of(o: dict) -> dict | None:
    """One row of the open list, as the tracker keeps it; None for a row
    that no longer rests."""
    if str(o.get("state") or "") in DEAD:
        return None
    md = o.get("marketMetadata") or {}
    slug = str(o.get("marketSlug") or md.get("slug") or "")
    intent = str(o.get("intent") or "")
    side = REST_SIDE.get(intent)
    if side is None:
        side = "bid" if str(o.get("side") or "").upper().endswith("BUY") else "ask"
    qty = num(o.get("leavesQuantity")) or num(o.get("quantity"))
    oid = str(o.get("id") or "")
    if not (oid and slug and qty > 0):
        return None
    return {"id": oid, "s": slug, "side": side, "price": num(o.get("price")), "qty": qty,
            "intent": intent.replace("ORDER_INTENT_", ""), "created": str(o.get("createTime") or "")}


STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?")


def when_ms(text) -> int:
    """The exchange's time stamp in milliseconds; 0 when it is none."""
    m = STAMP.match(str(text or ""))
    if not m:
        return 0
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) * 1000 + int(((m.group(2) or "") + "000")[:3])


def fills_of(rows: list[dict], known) -> list[dict]:
    """His executions in rows of the trade record. A trade carries both
    sides, and often both with an intent. His is the side whose order is
    known to be his; else the side the trade's own `isAggressor` names (in
    the recorded answer of 2026-08-14 it is the side that is never
    redacted, 60 of 60); else the only side with an intent."""
    out = []
    for a in rows:
        t = a.get("trade") if isinstance(a.get("trade"), dict) else {}
        sides = [(name == "aggressorExecution", t.get(name)) for name in ("passiveExecution", "aggressorExecution")
                 if isinstance(t.get(name), dict) and isinstance(t[name].get("order"), dict)]
        intent = lambda ex: str(ex["order"].get("intent") or "")  # noqa: E731
        mine = [x for x in sides if str(x[1]["order"].get("id") or "") in known]
        if not mine and isinstance(t.get("isAggressor"), bool):
            mine = [x for x in sides if x[0] == t["isAggressor"]]
        if not mine:
            mine = [x for x in sides if intent(x[1]) in REST_SIDE]
            mine = mine if len(mine) == 1 else []
        for taker, ex in mine:
            o = ex["order"]
            oid, slug, qty = str(o.get("id") or ""), str(t.get("marketSlug") or o.get("marketSlug") or ""), num(ex.get("lastShares"))
            if not (oid and slug and qty > 0):
                continue
            side = REST_SIDE.get(intent(ex)) or ("bid" if str(o.get("side") or "").upper().endswith("BUY") else "ask")
            left = None if o.get("leavesQuantity") is None else num(o["leavesQuantity"])
            out.append({"tid": f"{t.get('id') or ex.get('id') or ''}|{oid}", "id": oid, "s": slug, "side": side,
                        "qty": qty, "price": num(ex.get("lastPx")) or num(o.get("price")),
                        "cum": num(o.get("cumQuantity")), "of": num(o.get("quantity")), "left": left,
                        "taker": taker, "ms": when_ms(ex.get("transactTime") or t.get("createTime"))})
    return out


def leaving(rec: dict, now: float) -> bool:
    """His cancel of this order was taken by the exchange not long ago."""
    return now - (rec.get("cancel_ms") or 0) / 1000.0 < CANCEL_LAG_S


class Account:
    """The five signed reads. `sign(method, path)` returns the headers."""

    def __init__(self, sign, get=None, trade_api: str = TRADE_API, earnings_hosts=EARNINGS_HOSTS):
        self.sign = sign
        self._get = get or self._http_get
        self.trade_api = trade_api
        self.earnings_hosts = tuple(earnings_hosts)

    def _http_get(self, host: str, path: str, params: dict | None) -> dict:
        import requests
        # the trade record and the positions come between two reads of the
        # open list, and the trade record has hung before: they wait less
        r = requests.get(host + path, headers=self.sign("GET", path), params=params,
                         timeout=8 if path in (TRADES_PATH, POSITIONS_PATH, BALANCES_PATH) else 20)
        if r.status_code != 200:
            raise RuntimeError(f"{path}: HTTP {r.status_code}")
        j = r.json()
        if not isinstance(j, dict):
            raise RuntimeError(f"{path}: not an object")
        return j

    def open_orders(self) -> list[dict]:
        rows, cursor, token = [], None, None
        for _ in range(20):
            params = {}
            if cursor:
                params["cursor"] = cursor
            if token:
                params["page_token"] = token
            j = self._get(self.trade_api, ORDERS_PATH, params or None)
            rows.extend(j.get("orders") or [])
            cursor, token = j.get("nextCursor"), j.get("nextPageToken")
            if j.get("eof") or not (cursor or token):
                break
        return [x for x in (order_of(o) for o in rows) if x is not None]

    def trades(self, since_ms: int) -> list[dict]:
        """The rows of the trade record, newest first, back to `since_ms`."""
        rows, cursor = [], None
        for _ in range(TRADE_PAGES):
            params = {"types": ["ACTIVITY_TYPE_TRADE"], "limit": 100, "sortOrder": "SORT_ORDER_DESCENDING"}
            if cursor:
                params["cursor"] = cursor
            j = self._get(self.trade_api, TRADES_PATH, params)
            page = [a for a in j.get("activities") or [] if isinstance(a, dict)]
            rows.extend(page)
            cursor = j.get("nextCursor")
            last = when_ms((page[-1].get("trade") or {}).get("createTime")) if page else 0
            if j.get("eof") or not cursor or not page or last < since_ms:
                break
        return rows

    def positions(self) -> dict[str, float]:
        """Shares he owns in each market; less than 0 is a short."""
        out, cursor = {}, None
        for _ in range(20):
            params = {"limit": 100, **({"cursor": cursor} if cursor else {})}
            j = self._get(self.trade_api, POSITIONS_PATH, params)
            for slug, p in (j.get("positions") or {}).items():
                net = num(p["netPositionDecimal"] if p.get("netPositionDecimal") is not None else p.get("netPosition"))
                if abs(net) >= QTY_EPS:
                    out[str(slug)] = round(net, 2)
            cursor = j.get("nextCursor")
            if j.get("eof") or not cursor:
                return out
        raise RuntimeError("the positions list did not end")

    def power(self) -> float | None:
        """The money he has free. The answer can have a row of zeros before
        the row with the money in it, so the largest is taken (v3/api.py)."""
        rows = self._get(self.trade_api, BALANCES_PATH, None).get("balances") or []
        return max((num(r["buyingPower"]) for r in rows if isinstance(r, dict) and r.get("buyingPower") is not None),
                   default=None)

    def earnings(self, start_date: str) -> list[dict]:
        last = None
        for host in self.earnings_hosts:
            try:
                rows, params = [], {"startDate": start_date, "pageSize": 500}
                for _ in range(100):
                    j = self._get(host, EARNINGS_PATH, params)
                    for r in j.get("rewards") or []:
                        rows.append({"date": str(r.get("date", ""))[:10],
                                     "s": str(r.get("marketSlug") or ""),
                                     "usd": num(r.get("reward")),
                                     "status": str(r.get("status") or "").upper()})
                    token = j.get("nextPageToken")
                    if not token:
                        return rows
                    params["pageToken"] = token
                raise RuntimeError("the earnings list did not end")
            except Exception as e:  # noqa: BLE001 — the next host
                last = e
        raise RuntimeError(f"earnings: {last}")


try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001 — a machine with no time zone data: the winter offset
    ET = datetime.timezone(datetime.timedelta(hours=-5))


def reward_day(ts: float) -> str:
    """The day that the exchange pays this moment under."""
    return datetime.datetime.fromtimestamp(ts, ET).strftime("%Y-%m-%d")


def midnight(ts: float) -> int:
    """When that day began, in seconds since 1970."""
    return int(datetime.datetime.fromtimestamp(ts, ET).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def in_quarters(hours: dict[str, float], covered: dict[str, float], paying: dict[str, float]) -> dict[str, list[float]]:
    """What a copy from before 2026-12-22 kept by the hour, laid evenly
    over its quarters: the last hour from its start, the others up to
    their end. With no count of the orders, its markets that earned."""
    usd: dict[str, float] = {}
    markets: dict[str, int] = {}
    for key, v in hours.items():
        hour = key.rsplit("|", 1)[1]
        usd[hour] = usd.get(hour, 0.0) + v
        markets[hour] = markets.get(hour, 0) + (v > 0)
    newest = max(covered, key=float, default="")
    out = {}
    for hour, s in covered.items():
        n = min(4, max(1, math.ceil(s / QUARTER_S)))
        first = 0 if hour == newest else 4 - n
        held = paying.get(hour, markets.get(hour, 0) * s)
        for i in range(first, first + n):
            out[str(int(float(hour)) + QUARTER_S * i)] = [usd.get(hour, 0.0) / n, s / n, held / n]
    return out


class Mine:
    def __init__(self, live, terms, path: str | None = None, past=None):
        self.live, self.terms, self.path, self.past = live, terms, path, past
        self.orders: dict[str, dict] = {}
        self.by_market: dict[str, list[dict]] = {}
        self.mark: dict[str, float] = {}        # slug -> the time its orders were last added up to
        self.done: collections.deque = collections.deque(maxlen=DONE_KEEP)
        self.events: collections.deque = collections.deque(maxlen=EVENTS_KEEP)
        self.hours: dict[str, float] = {}       # "slug|hour start (s)" -> measured dollars
        self.covered: dict[str, float] = {}     # "hour start (s)" -> seconds measured
        # "start of a quarter of an hour (s)" -> [measured dollars, seconds measured, seconds that orders earned, all added up]
        self.quarters: dict[str, list[float]] = {}
        # "slug|side" -> start of a quarter -> [measured dollars of his orders there, what that side's pool was a day]
        self.sides: dict[str, dict[str, list[float]]] = {}
        self.paid: dict[str, dict] = {}         # "date|slug" -> {"usd", "status"}
        self.read_at = 0.0
        self.sample_at = 0.0
        self.paid_at = 0.0
        self.saved_at = 0.0
        self.first = True
        self.ok = False                         # orders verified lately and the feed fresh
        self.notices = Notices()                # what he must see until he clears it
        self.fills: dict[str, dict] = {}        # order id -> how much of it filled, from the trade record
        self.seen: dict[str, int] = {}          # trades taken already -> their time (ms)
        self.fills_from_ms = 0                  # trades before this are history, not news
        self.missing: dict[str, dict] = {}      # orders that left and are not explained yet
        self.net: dict[str, float] = {}         # market -> shares he owns (less than 0: short)
        self.net_at = 0.0
        self.tape: dict[str, dict] = {}         # market -> trade -> [ms, side, shares, price]: what he paid
        self._learned: tuple | None = None
        self.free_usd: float | None = None      # his buying power, when it was read
        self.trades_at = 0.0
        self.moved_at = 0.0
        self.error = ""
        self._load()
        self._index()

    def _index(self) -> None:
        self.by_market = {}
        for rec in self.orders.values():
            self.by_market.setdefault(rec["s"], []).append(rec)

    # -- the open list -------------------------------------------------------
    def take_orders(self, rows: list[dict], now: float) -> None:
        for slug in list(self.by_market):       # what rested until now is added up first
            self._accrue(slug, now)
        seen = {r["id"] for r in rows}
        ms = int(now * 1000)
        touched = set()
        for r in rows:
            rec = self.orders.get(r["id"])
            if rec is None:
                back = self._back(r["id"])
                rec = self.orders[r["id"]] = {**r, "first_ms": ms, "est_at_place": None, "pred": {},
                                              "est_day": 0.0, "share": 0.0, "pays": False,
                                              "why": "", "earned": 0.0, "paid_s": 0.0, "life_s": 0.0, **back}
                if not back:
                    self._event(ms, "found" if self.first else "placed", rec)
                    rec["found"] = self.first
                touched.add(r["s"])
            elif abs(rec["price"] - r["price"]) > 1e-9 or abs(rec["qty"] - r["qty"]) > 1e-9:
                was = f"{rec['qty']:g} at {rec['price']:g}"
                less = rec["qty"] - r["qty"] if abs(rec["price"] - r["price"]) <= 1e-9 else 0.0
                filled = rec.get("new_fill") or 0.0
                rec.update(price=r["price"], qty=r["qty"], new_fill=max(filled - max(less, 0.0), 0.0))
                if not (less > 0 and filled >= less - QTY_EPS):     # else the "filled" line says it
                    self._event(ms, "changed", rec, was)
                    self.events[-1]["less"] = less > 0
                self.moved_at = now
                touched.add(r["s"])
        for oid in [k for k in self.orders if k not in seen]:
            rec = self.orders.pop(oid)
            self.notices.drop(oid, "stopped")
            self.moved_at = now
            fill, news = self.fills.get(oid) or {}, self.notices.get(oid, "filled")
            if news is not None:
                news["earned"] = round(rec.get("earned") or 0.0, 6)
            if leaving(rec, now):
                self._event(ms, "cancelled", rec)
            elif fill.get("all") or (rec.get("new_fill") or 0.0) >= rec["qty"] - QTY_EPS:
                for e in self.events:                               # the "filled" line says it
                    if e["id"] == oid and e["kind"] == "filled":
                        e["earned"] = round(rec.get("earned") or 0.0, 6)
            else:
                self._event(ms, "left", rec)
                self.missing[oid] = {"at": now, "rec": {k: rec.get(k) for k in ("s", "side", "price", "qty",
                                                                                "paid_s", "earned")}}
            self.done.append({k: rec.get(k) for k in ("id", "s", "side", "price", "qty", "intent", *GOES_ON)} | {"left_ms": ms})
            touched.add(rec["s"])
        self.first = False
        self.read_at = now
        self._index()
        for slug in touched:
            self.mark.setdefault(slug, now)
            if slug in self.by_market:
                self._reprice(slug, now)
            else:
                self.mark.pop(slug, None)

    def _back(self, oid: str) -> dict:
        """The exchange's list can leave an order out for a read, or for
        some minutes, while it rests. Here it is again: it goes on as it
        was, and it neither left nor is gone. Returns what it had."""
        self.missing.pop(oid, None)
        self.notices.drop(oid, "gone")
        was = next((d for d in reversed(self.done) if d["id"] == oid), None)
        if was is None:
            return {}
        self.done.remove(was)
        keep = [e for e in self.events if not (e["id"] == oid and e["kind"] in ("left", "cancelled"))]
        self.events.clear()
        self.events.extend(keep)
        return {k: was[k] for k in GOES_ON if was.get(k) is not None}

    # -- what the page's order taps tell the tracker (recorder/orders.py) ------
    def cancel_sent(self, order_id: str, now: float) -> None:
        """His tap cancelled this order and the exchange took the cancel.
        It is added up to now and measured no more, listed or not."""
        rec = self.orders.get(order_id)
        if rec is None:
            return
        self._accrue(rec["s"], now)
        rec["cancel_ms"] = int(now * 1000)
        self._reprice(rec["s"], now)

    def tapped(self, slug: str, side: str, price: float, qty: float, note: str, now: float) -> None:
        """An order tap that did not end as a resting order: kept in the
        list of changes with the answer in words. (One that rests shows
        itself, as "placed", at the next read of the open list.)"""
        self.events.append({"ms": int(now * 1000), "kind": "tap", "id": "", "s": slug, "side": side,
                            "price": price, "qty": qty, "est_day": 0.0, "earned": 0.0, "was": "",
                            "note": str(note)[:300]})

    def changed_ago(self, slug: str, now: float) -> float | None:
        """Seconds since an order of his in this market last filled, left
        the list or changed its size, when that is under two minutes and
        was not his own cancel: the exchange's position can be behind that."""
        for e in reversed(self.events):
            ago = now - e["ms"] / 1000.0
            if ago > CHANGED_LATELY_S:
                return None
            if e["s"] == slug and e["kind"] in ("left", "changed", "filled"):
                return max(ago, 0.0)
        return None

    # -- the trade record and what he owns --------------------------------------
    def trades_due(self, rows: list[dict], now: float) -> bool:
        """Is it time to read the trade record? Once a minute; at once when
        this read of the open list shows an order gone or smaller; and at
        each pass until that is explained."""
        if self.missing or now - self.trades_at >= TRADES_EVERY_S:
            return True
        have = {r["id"]: r["qty"] for r in rows}
        return any(have.get(oid, 0.0) < rec["qty"] - QTY_EPS and not leaving(rec, now)
                   for oid, rec in self.orders.items())

    def trades_since(self, now: float) -> int:
        """How far back the next read of the trade record must go (ms)."""
        return max(self.fills_from_ms or int((now - FIRST_BACK_S) * 1000),
                   max(self.seen.values(), default=0) - int(BACK_S * 1000))

    def take_trades(self, rows: list[dict], now: float) -> None:
        """Rows of the trade record. Each trade of his that is new makes a
        "filled" line in the changes and a notice. Called BEFORE the open
        list of the same pass is taken, so that a fill explains what left."""
        if not self.fills_from_ms:
            self.fills_from_ms = int((now - FIRST_BACK_S) * 1000)
        known = {*self.orders, *self.fills, *self.missing, *(d["id"] for d in self.done)}
        new: dict[str, list[dict]] = {}
        for f in fills_of(rows, known):
            self.tape.setdefault(f["s"], {})[f["tid"]] = [f["ms"], f["side"], f["qty"], f["price"]]
            if f["ms"] >= self.fills_from_ms and f["tid"] not in self.seen:
                self.seen[f["tid"]] = f["ms"]
                new.setdefault(f["id"], []).append(f)
        for oid, fs in new.items():
            self._filled(oid, sorted(fs, key=lambda f: f["ms"]), oid in known, now)
        self.trades_at = now
        for oid, g in list(self.missing.items()):
            if now - g["at"] >= GONE_S:             # the record was read well after it left, and names no fill
                del self.missing[oid]
                if (g["rec"].get("paid_s") or 0.0) >= EARNED_S:
                    self.notices.put(oid, "gone", int(g["at"] * 1000), g["rec"])
        self.fills = dict(list(self.fills.items())[-FILLS_KEEP:])
        self.seen = dict(list(self.seen.items())[-SEEN_KEEP:])
        self.notices.trim(now)

    def _filled(self, oid: str, fs: list[dict], known: bool, now: float) -> None:
        last, qty = fs[-1], sum(f["qty"] for f in fs)
        was = self.fills.pop(oid, None) or {"cum": 0.0, "of": 0.0}
        cum = max([was["cum"], *(f["cum"] for f in fs)]) if last["cum"] else was["cum"] + qty
        whole = last["left"] is not None and last["left"] <= QTY_EPS or last["of"] > 0 and cum >= last["of"] - QTY_EPS
        of = cum if whole else max(last["of"], was["of"], cum)
        self.fills[oid] = {"cum": round(cum, 2), "of": round(of, 2), "all": bool(whole), "ms": last["ms"]}
        rec = self.orders.get(oid)
        if rec is not None:
            rec["new_fill"] = (rec.get("new_fill") or 0.0) + qty
        gone = self.missing.get(oid)
        if whole or gone and qty >= gone["rec"]["qty"] - QTY_EPS:
            self.missing.pop(oid, None)
            self.notices.drop(oid, "gone")
        # one line an order: this one takes the place of the "left" or
        # "smaller" line that it explains, and of its own earlier line
        earned, keep = (rec or {}).get("earned") or 0.0, []
        for e in self.events:
            mine = e["id"] == oid and last["ms"] - e["ms"] < 6 * 3600 * 1000
            if mine and (e["kind"] == "filled" or e["kind"] == "changed" and e.get("less")
                         or e["kind"] == "left" and oid not in self.missing):
                earned = max(earned, e.get("earned") or 0.0)
            else:
                keep.append(e)
        self.events.clear()
        self.events.extend(keep)
        row = {"s": last["s"], "side": last["side"], "price": last["price"], "qty": round(cum, 2)}
        row["earned"] = earned
        self._event(last["ms"], "filled", {**row, "id": oid})
        self.events[-1]["of"] = round(of, 2)
        # an order he gave to trade at once, somewhere else, is no news to him
        if known or not last["taker"]:
            self.notices.put(oid, "filled", last["ms"], row, of=round(of, 2))
        self.moved_at = now

    def net_due(self, now: float) -> bool:
        """The exchange's position can be behind a fill, so it is read at
        each pass for some minutes after one."""
        return now - self.net_at >= (POSITIONS_EVERY_S if now - self.moved_at > MOVED_S else 1.0)

    def take_positions(self, net: dict[str, float], now: float) -> None:
        self.net, self.net_at = dict(net), now
        old = (now - TAPE_S) * 1000
        for slug, t in list(self.tape.items()):
            if slug not in self.net and all(f[0] < old for f in t.values()):
                del self.tape[slug]
            elif len(t) > TAPE_KEEP:
                self.tape[slug] = dict(sorted(t.items(), key=lambda x: x[1][0])[-TAPE_KEEP:])

    def take_power(self, usd: float | None, now: float) -> None:
        self.free_usd = usd

    def paid_for(self, slug: str) -> float | None:
        """The average price of the shares he has in this market, when the
        trades that were read explain them."""
        return basis(self.net.get(slug, 0.0), [{"side": f[1], "qty": f[2], "price": f[3]}
                                               for f in sorted(self.tape.get(slug, {}).values())])

    def has(self) -> list[tuple]:
        """The shares he has, for recorder/negrisk.py. A price that is not
        known is the middle of the book; with neither, the market is left
        out (that is dust from before the record)."""
        out = []
        for slug, net in self.net.items():
            price = self.paid_for(slug)
            if price is None:
                bids, asks = self.live.books.bids.get(slug), self.live.books.asks.get(slug)
                if not bids or not asks:
                    continue
                price = (max(map(float, bids)) + min(map(float, asks))) / 2
            out.append(negrisk.leg(slug, net, price))
        return out

    def paid_short(self, now: float) -> dict | None:
        """The line at the top of the page: the last reward day that the
        exchange posted, and the seven days before today. Owner,
        2026-12-26: "I have to scroll down too far just to see how much I
        got paid"."""
        days: dict[str, float] = {}
        for key, p in self.paid.items():
            day = key.split("|", 1)[0]
            days[day] = days.get(day, 0.0) + p["usd"]
        today = reward_day(now)
        week = reward_day(midnight(now) - 7 * 86400 + 43200)     # noon, so that a change of the clocks moves no day
        if not days:
            return None
        last = max(days)
        return {"day": last, "usd": round(days[last], 2),
                "week": round(sum(v for d, v in days.items() if week <= d < today), 2)}

    def loose(self, now: float) -> int:
        """In how many markets he has shares that no order of his takes out
        (the same count as recorder/shares.py makes for its "free")."""
        def out(slug: str, side: str) -> float:
            return sum(o["qty"] for o in self.by_market.get(slug, ()) if o["side"] == side and not leaving(o, now))
        n = 0
        for slug, net in self.net.items():
            if slug not in self.live.books.bids:                    # not watched: the Shares tab has no way out for it either
                continue
            done, other = out(slug, "ask" if net > 0 else "bid"), pair_of(slug)
            if net < 0 and other in self.live.books.bids:           # short the other party too, or an ask on it
                done += max(-self.net.get(other, 0.0), 0.0) + out(other, "ask")
            n += abs(net) - done >= QTY_EPS
        return n

    def stir(self, now: float) -> None:
        """An order of his just went out: the next pass reads the trade
        record and the positions, and the passes after it too."""
        self.trades_at, self.moved_at = 0.0, now

    def _watch(self, now: float) -> None:
        """An order that earned before and earns nothing now: a notice
        after STOPPED_S. It goes away by itself when the order earns."""
        ms = int(now * 1000)
        for oid, rec in self.orders.items():
            if rec["pays"] or rec.get("holds") or leaving(rec, now):
                rec["idle_ms"] = 0
                self.notices.drop(oid, "stopped")
            elif not self.ok or rec["why"] not in WHY:
                continue                            # not known: nothing is said
            elif not rec.get("idle_ms"):
                rec["idle_ms"] = ms
            elif ms - rec["idle_ms"] >= STOPPED_S * 1000 and (rec.get("paid_s") or 0.0) >= EARNED_S:
                n = self.notices.get(oid, "stopped")
                if n is None:
                    self.notices.put(oid, "stopped", rec["idle_ms"], rec, why=WHY[rec["why"]])
                else:
                    n.update(why=WHY[rec["why"]], qty=rec["qty"], earned=round(rec["earned"], 6))

    def notice_rows(self) -> list[dict]:
        """The notices as the widget shows them: with the market's name,
        and for a fill the exit order that would rest on the other side."""
        from .live import label
        out = []
        for n in self.notices.view():
            slug = n.pop("s")
            group, name = label(slug)
            row = {**n, "group": group, "name": name}
            term = self.terms.by_slug.get(slug)
            if n["kind"] == "filled" and term is not None and slug in self.live.books.bids:
                f = if_filled(n["side"], n["price"], n["qty"], self.live.books.bids[slug],
                              self.live.books.asks.get(slug) or {}, self.live.tick.get(slug, 0.01), term, None, None)
                row.update(exit_price=f["rest_price"], exit_est_day=round(f["rest_est_day"], 4))
            out.append(row)
        return out

    def _event(self, ms: int, kind: str, rec: dict, was: str = "") -> None:
        self.events.append({"ms": ms, "kind": kind, "id": rec["id"], "s": rec["s"],
                            "side": rec["side"], "price": rec["price"], "qty": rec["qty"],
                            "est_day": round(rec.get("est_day") or 0.0, 4),
                            "earned": round(rec.get("earned") or 0.0, 6), "was": was})

    # -- the measurement -----------------------------------------------------
    # MEASURED (after the fact): each order's estimate on the book as it
    # really stood, added up from one book change to the next — not from
    # samples. The exchange scores a second at a time; this is finer.
    def _accrue(self, slug: str, now: float) -> None:
        """Add the time since this market's last mark at the rates that
        held over it (the rates are re-read AFTER this, on the change)."""
        last = self.mark.get(slug)
        if last is not None and now <= last:
            return
        self.mark[slug] = now
        if last is None or now - last > GAP_MAX_S or not self.ok:
            return
        dt = now - last
        hour = str(int(now // 3600 * 3600))
        for rec in self.by_market.get(slug, ()):
            if leaving(rec, now):
                continue
            self._first_day(rec, dt)
            if (rec.get("life_s") or 0.0) >= LATER_S:           # its long run: [dollars, seconds]
                later = rec.setdefault("later", [0.0, 0.0])
                later[0] += rec["est_day"] * dt / DAY_S
                later[1] += dt
            rec["life_s"] = rec.get("life_s", 0.0) + dt
            if rec["est_day"] > 0:
                usd = rec["est_day"] * dt / 86400.0
                rec["earned"] += usd
                rec["paid_s"] += dt
                key = f"{slug}|{hour}"
                self.hours[key] = self.hours.get(key, 0.0) + usd
                quarter = self._quarter(now)
                quarter[0] += usd
                quarter[2] += dt
                part = self.sides.setdefault(f"{slug}|{rec['side']}", {}).setdefault(
                    str(int(now // QUARTER_S * QUARTER_S)), [0.0, 0.0])
                part[0] += usd
                part[1] = rec.get("pool") or 0.0

    @staticmethod
    def _first_day(rec: dict, dt: float) -> None:
        """The first 24 hours that an order rests, which are what is
        predicted: [dollars predicted, dollars measured, shares at the
        start]. An order that a fill made smaller is predicted smaller."""
        day, life = (rec.get("pred") or {}).get("day"), rec.get("life_s") or 0.0
        if day is None or life >= DAY_S:
            return
        got = rec.get("first_day")
        if got is None:
            if life > 0:                        # it rested before this was kept
                got = rec["first_day"] = [day * life / DAY_S, rec.get("earned") or 0.0, rec["qty"]]
            else:
                got = rec["first_day"] = [0.0, 0.0, rec["qty"]]
        dt = min(dt, DAY_S - life)
        got[0] += day * min(rec["qty"] / got[2], 1.0) * dt / DAY_S
        got[1] += rec["est_day"] * dt / DAY_S

    def _quarter(self, now: float) -> list[float]:
        return self.quarters.setdefault(str(int(now // QUARTER_S * QUARTER_S)), [0.0, 0.0, 0.0])

    def _reprice(self, slug: str, now: float) -> None:
        recs = self.by_market.get(slug) or []
        term = self.terms.by_slug.get(slug)
        if term is None or slug not in self.live.books.bids:
            why = ("no reward program on this market" if term is None and self.terms.read_at
                   else "the reward terms are not read yet" if term is None
                   else "the recorder does not watch this market")
            for rec in recs:
                rec.update(est_day=0.0, share=0.0, pays=False, why=why)
            return
        tick = self.live.tick.get(slug, 0.01)
        # an order whose price was not read is never scored: a price of 0
        # would put it behind every other order and call that a result
        for rec in recs:
            if leaving(rec, now):
                rec.update(est_day=0.0, share=0.0, pays=False, why=CANCEL_SENT)
            elif not 0 < rec["price"] < 1:
                rec.update(est_day=0.0, share=0.0, pays=False, why=NO_PRICE)
        recs = [rec for rec in recs if 0 < rec["price"] < 1 and not leaving(rec, now)]
        got = own_estimates(self.live.books.bids[slug], self.live.books.asks.get(slug) or {},
                            tick, term, recs)
        for rec, g in zip(recs, got):
            rec.update(est_day=g["est_day"], share=g["share"], pays=g["pays"], why=g["why"], far=g["far"], pool=term.get("side_pool") or 0.0)
            if rec["est_at_place"] is None:
                # placed far behind the best price: its work is to hold the
                # Target Size (recorder/drops.py), and it is never "not earning"
                rec["holds"] = g["far"]
                self._predict(rec, g["est_day"], tick, term)
            if rec.get("holds") and g["far"] and g["held"]:
                size = f"its {count(term['target'])} shares"
                rec.update(pays=True, why=f"the {rec['side']} side has {size} without it now, but other people can leave" if g["spare"]
                           else f"it keeps the {rec['side']} side at {size}")

    def _predict(self, rec: dict, est_now: float, tick: float, term: dict) -> None:
        """PREDICTED (before the fact), written once, at the first sight
        of the order: the book at that moment, and the time-weighted
        average of what this order — its price, its size — would have
        earned over the hour and the six hours BEFORE it was placed. An
        order that was already resting when the server started has no
        "before" on record and gets the book at first sight only."""
        rec["est_at_place"] = est_now
        rec["pred"] = {"now": round(est_now, 4)}
        for e in reversed(self.events):
            if e["id"] == rec["id"] and e["kind"] in ("placed", "found"):
                e["est_day"] = round(est_now, 4)
                break
        if self.past is None or rec.get("found"):
            return
        before = rec["first_ms"] / 1000.0 - MINE_EVERY_S - 1.0      # readings the order cannot be in
        for name, window_s in WINDOWS:
            v = self.past.order(rec["s"], rec["side"], rec["price"], rec["qty"], tick, term,
                                before, window_s)
            if v is not None:
                rec["pred"][name] = round(v["avg"], 4)
                rec["pred"][name + "_min"] = v["min"]
        self._day_of(rec, self.learned(rec["first_ms"] / 1000.0))

    def learned(self, now: float) -> tuple[float, ...]:
        """How far his own orders were from the prediction (spots.learn),
        worked out at most once in five minutes."""
        if self._learned is None or not 0 <= now - self._learned[0] < 300.0:
            got = []
            for r in [*self.orders.values(), *self.done]:
                if (r.get("life_s") or 0.0) >= CALIB_MIN_S and not r.get("holds"):
                    self._day_of(r)
                    d, p = self._graded(r), r.get("pred") or {}
                    if d is not None and "raw" in p:
                        got.append((p["part"], d[0] * p["raw"] / p["day"] if p["day"] > 0 else 0.0, d[1]))
            self._learned = (now, learn(got))
        return self._learned[1]

    def fade(self) -> float:
        """What an order earns in the long run, as a part of its first 24
        hours (spots.long_run)."""
        return long_run([(r["first_day"][1] * r["later"][1] / DAY_S, r["later"][0]) for r in [*self.orders.values(), *self.done]
                         if r.get("later") and r.get("first_day") and not r.get("holds") and (r.get("first_ms") or 0) >= SEEN_MS])

    @staticmethod
    def _graded(rec: dict) -> list | None:
        """[dollars predicted, dollars measured] over the first 24 hours, when they are known."""
        if rec.get("first_day"):
            return rec["first_day"][:2]
        if "day" in (rec.get("pred") or {}) and rec["life_s"] <= DAY_S:
            return [rec["pred"]["day"] * rec["life_s"] / DAY_S, rec.get("earned") or 0.0]
        return None

    def _day_of(self, rec: dict, learned: tuple[float, ...] = (1.0, 1.0, 1.0)) -> None:
        """The number that is predicted for the first 24 hours
        (spots.expected). An order from before it was kept gets it from
        the parts that were written when it was placed."""
        p, pool = rec.get("pred") or {}, rec.get("pool") or (self.terms.by_slug.get(rec["s"]) or {}).get("side_pool") or 0.0
        if p.get("6h") is None or p.get("now") is None or pool <= 0:
            return
        if "part" not in p:
            p["part"] = round(min(min(p["now"], p["6h"]) / pool, 1.0), 4)
            p["raw"] = round(expected(p["now"], p["6h"], pool), 6)      # before the correction: what is learned from
        if "day" not in p:
            p["day"] = round(expected(p["now"], p["6h"], pool, learned), 6)

    def on_book(self, slug: str, now: float) -> None:
        """A book we have an order in changed: add up to now at the old
        rates, then read the new ones."""
        if slug in self.by_market:
            self._accrue(slug, now)
            self._reprice(slug, now)

    def sample(self, now: float, fresh: bool = True) -> None:
        """The regular pass: decides whether the meter may run (the open
        list read in the last five minutes and the feed fresh — the
        owner's 2026-09-11 rule: nothing is billed on orders not verified),
        and adds up every market to now."""
        ok_now = bool(fresh) and now - self.read_at <= GAP_MAX_S
        first = not self.sample_at
        dt = now - self.sample_at if self.sample_at else 0.0
        self.sample_at = now
        # the time up to this pass counts only if the meter ran before it
        # AND still may: a stale stretch is not billed on its last pass
        self.ok = ok_now and (self.ok or first)
        if self.ok and 0 < dt <= GAP_MAX_S:
            hour = str(int(now // 3600 * 3600))
            self.covered[hour] = self.covered.get(hour, 0.0) + dt
            self._quarter(now)[1] += dt
        for slug in list(self.by_market):
            self._accrue(slug, now)
            self._reprice(slug, now)
        self.ok = ok_now
        if ok_now:
            for rec in self.orders.values():
                was = rec.get("lately")
                rec["lately"] = rec["est_day"] if was is None else (
                    was + (rec["est_day"] - was) * (1.0 - math.exp(-min(dt, GAP_MAX_S) / LATELY_S)))
        self._watch(now)

    def calibration(self) -> dict:
        """Each way of predicting, held against what was measured, over
        the orders that rested ten minutes or more: the dollars it
        predicted for the time they rested, and the dollars measured."""
        out = {}
        pool = [r for r in list(self.orders.values()) + list(self.done)
                if (r.get("life_s") or 0.0) >= CALIB_MIN_S]
        for name in ("now", "1h", "6h"):
            rows = [r for r in pool if (r.get("pred") or {}).get(name) is not None]
            pred = sum(r["pred"][name] * r["life_s"] / 86400.0 for r in rows)
            meas = sum(r.get("earned") or 0.0 for r in rows)
            out[name] = {"n": len(rows), "pred": round(pred, 4), "meas": round(meas, 4),
                         "ratio": round(meas / pred, 3) if pred > 0 else None}
        # the number that the page shows, over the first 24 hours of each order, and by how much one order misses it
        got = []
        for r in pool:
            self._day_of(r)
            d = self._graded(r)
            if d is not None:
                got.append(d)
        pred, meas = sum(x[0] for x in got), sum(x[1] for x in got)
        out["day"] = {"n": len(got), "pred": round(pred, 4), "meas": round(meas, 4), "ratio": round(meas / pred, 3) if pred > 0 else None,
                      "miss": round(sum(abs(x[0] - x[1]) for x in got) / meas, 3) if meas > 0 else None}
        return out

    # -- the exchange's payouts ----------------------------------------------
    def take_earnings(self, rows: list[dict], now: float) -> None:
        fresh: dict[str, dict] = {}
        for r in rows:
            if not r["date"] or not r["s"]:
                continue
            key = f"{r['date']}|{r['s']}"
            cur = fresh.setdefault(key, {"usd": 0.0, "status": r["status"]})
            if "SKIP" not in r["status"]:
                cur["usd"] += r["usd"]
            cur["status"] = r["status"]
        self.paid.update(fresh)
        self.paid_at = now

    def days(self, now: float) -> list[dict]:
        """Per reward day, newest first: the estimate, the hours measured,
        and what the exchange paid on the markets the estimate covers."""
        est: dict[str, dict[str, float]] = {}
        for key, usd in self.hours.items():
            slug, hour = key.rsplit("|", 1)
            of_day = est.setdefault(reward_day(float(hour)), {})
            of_day[slug] = of_day.get(slug, 0.0) + usd
        cov: dict[str, float] = {}
        for hour, s in self.covered.items():
            cov[reward_day(float(hour))] = cov.get(reward_day(float(hour)), 0.0) + s
        paid_days = {k.split("|", 1)[0] for k in self.paid}
        out = []
        for day in sorted(set(est) | set(cov) | paid_days, reverse=True)[:DAYS_KEEP]:
            markets = []
            slugs = set(est.get(day, {})) | {k.split("|", 1)[1] for k in self.paid if k.startswith(day + "|")}
            for slug in slugs:
                p = self.paid.get(f"{day}|{slug}")
                markets.append({"s": slug, "est": round(est.get(day, {}).get(slug, 0.0), 6),
                                "paid": None if p is None else round(p["usd"], 4),
                                "status": "" if p is None else p["status"]})
            markets.sort(key=lambda m: -(m["est"] + (m["paid"] or 0.0)))
            posted = [m for m in markets if m["paid"] is not None]
            est_posted = sum(m["est"] for m in posted)
            out.append({"day": day, "est": round(sum(m["est"] for m in markets), 6),
                        "hours": round(cov.get(day, 0.0) / 3600.0, 2),
                        "paid": round(sum(m["paid"] for m in posted), 4) if posted else None,
                        "est_posted": round(est_posted, 6),
                        "ratio": (round(sum(m["paid"] for m in posted) / est_posted, 3)
                                  if posted and est_posted > 0 else None),
                        "open": day == reward_day(now), "markets": markets[:60]})
        return out

    def river(self, now: float) -> dict:
        """The last 24 hours for the picture on his Lock Screen (owner,
        2026-12-22: "I like the river the best", then "Only show the past
        6 hours or so"), in quarters of an hour, oldest first, the one in
        progress last: the dollars an hour, and how many orders earned at
        a time. None: that quarter was not measured. `last` counts the
        quarters since 1970. The picture takes what it needs of it."""
        last = int(now // QUARTER_S)
        out: dict = {"last": last, "usd": [], "n": []}
        for q in range(last - RIVER_N + 1, last + 1):
            usd, s, held = self.quarters.get(str(q * QUARTER_S)) or (0.0, 0.0, 0.0)
            known = s >= RIVER_MIN_S
            out["usd"].append(round(usd * 3600.0 / s, 4) if known else None)
            out["n"].append(round(held / s, 1) if known else None)
        return out

    # -- what dropped (recorder/drops.py says what to do about it) ---------------
    def best_quarter(self, now: float) -> tuple[float, int] | None:
        """The quarter of an hour with the most dollars of the last six
        hours, the widest place of the picture on his Lock Screen: the
        dollars a day, and when it began (s)."""
        last = int(now // QUARTER_S)
        got = [(v[0] * 86400.0 / v[1], q * QUARTER_S) for q in range(last - DROP_N + 1, last + 1)
               if (v := self.quarters.get(str(q * QUARTER_S))) and v[1] >= RIVER_MIN_S]
        return max(got, default=None)

    def earned_at(self, start: int) -> dict[str, tuple[float, float | None]]:
        """Dollars a day of each "slug|side" in the quarter that began at
        `start`, and that side's pool then. A quarter from before the sides
        were kept (2026-12-22) has the dollars of each market by the hour:
        they go to the sides where he had orders then, the pool not known."""
        usd, s, _held = self.quarters.get(str(start)) or (0.0, 0.0, 0.0)
        if s <= 0:
            return {}
        out: dict[str, tuple[float, float | None]] = {
            k: (t[str(start)][0] * 86400.0 / s, t[str(start)][1] or None) for k, t in self.sides.items() if str(start) in t}
        hour = f"|{start // 3600 * 3600}"
        by = {k[:-len(hour)]: v for k, v in self.hours.items() if k.endswith(hour)}
        if sum(r for r, _pool in out.values()) >= 0.9 * usd * 86400.0 / s or sum(by.values()) <= 0:
            return out
        out, scale = {}, usd * 86400.0 / s / sum(by.values())
        for slug, v in by.items():
            there: dict[str, float] = {}
            for o in [*self.by_market.get(slug, ()), *(d for d in self.done if d["s"] == slug and d["left_ms"] >= start * 1000)]:
                if (o.get("first_ms") or 0) <= (start + QUARTER_S) * 1000 and (o.get("earned") or 0.0) > 0:
                    there[o["side"]] = there.get(o["side"], 0.0) + o["earned"]
            for side, x in there.items():
                out[f"{slug}|{side}"] = (v * scale * x / sum(there.values()), None)
        return out

    def left_after(self, slug: str, side: str, ms: int) -> dict | None:
        """The last order of his on this side that left the list after `ms`,
        and `how`: "filled", "cancelled" (his tap on the page), "gone", or
        "" while the trade record can still explain it."""
        for d in reversed(self.done):
            if d["s"] == slug and d["side"] == side and d["left_ms"] >= ms:
                how = ("cancelled" if d.get("cancel_ms") else "filled" if (self.fills.get(d["id"]) or {}).get("all")
                       else "" if d["id"] in self.missing else "gone")
                return {**d, "how": how}
        return None

    # -- what the page is sent -----------------------------------------------
    def paid_sum(self) -> dict:
        """All that the exchange has paid so far, what it has posted and not
        paid yet, and the part of the paid money to set aside for tax.
        Owner, 2026-12-29: "I got paid. Can you show what portion should be
        set aside for taxes?" The rate is the one of his old pay page."""
        paid = sum(p["usd"] for p in self.paid.values() if p.get("status") == "PAID")
        wait = sum(p["usd"] for p in self.paid.values() if p.get("status") == "PENDING")
        return {"paid": round(paid, 2), "pending": round(wait, 2), "tax_rate": TAX_RATE, "tax": round(paid * TAX_RATE, 2)}

    def view(self, now: float) -> dict:
        from .live import label
        orders, has = [], self.has()
        for rec in self.orders.values():
            slug = rec["s"]
            group, name = label(slug)
            row = {**{k: rec[k] for k in ("id", "s", "side", "price", "qty", "intent", "first_ms",
                                         "pays", "why")}, "holds": bool(rec.get("holds") and rec.get("far")),
                   "group": group, "name": name, "share": round(rec["share"], 5),
                   "est_day": round(rec["est_day"], 4),
                   "est_at_place": None if rec["est_at_place"] is None else round(rec["est_at_place"], 4),
                   "earned": round(rec["earned"], 6), "paid_s": round(rec["paid_s"]),
                   "life_s": round(rec.get("life_s") or 0.0), "pred": rec.get("pred") or {},
                   "found": bool(rec.get("found")),
                   "cancel_ms": rec["cancel_ms"] if leaving(rec, now) else 0,
                   "avg_day": (round(rec["earned"] / rec["life_s"] * 86400.0, 4)
                               if (rec.get("life_s") or 0.0) >= 60 else None)}
            term = self.terms.by_slug.get(slug)
            if term is not None and slug in self.live.books.bids:
                other = pair_of(slug)
                have = other is not None and other in self.live.books.bids
                f = if_filled(rec["side"], rec["price"], rec["qty"], self.live.books.bids[slug],
                              self.live.books.asks.get(slug) or {}, self.live.tick.get(slug, 0.01),
                              term, self.live.books.bids.get(other) if have else None,
                              self.live.books.asks.get(other) if have else None)
                row.update(exit_price=f["rest_price"], exit_est_day=round(f["rest_est_day"], 4),
                           exit_pays=f["rest_kind"] == "pays",
                           flat=None if f["flat"] is None else round(f["flat"], 2))
            neg = negrisk.fill(has, slug, rec["side"], rec["price"], rec["qty"]) if rec["price"] > 0 else None
            row["neg"] = neg if neg and negrisk.matters(neg) else None
            orders.append(row)
        orders.sort(key=lambda r: -r["est_day"])
        return {"now_ms": int(now * 1000), "read_at_ms": int(self.read_at * 1000),
                "paid_at_ms": int(self.paid_at * 1000), "error": self.error,
                "orders": orders, "est_day": round(sum(r["est_day"] for r in orders), 4),
                "events": list(self.events)[::-1][:100], "days": self.days(now), "paid_sum": self.paid_sum(),
                "notices": self.notice_rows(),
                "money": negrisk.book(has, [r for r in self.orders.values() if r["price"] > 0 and not leaving(r, now)])
                if self.net_at else None, "free_usd": self.free_usd,
                "own": self.net, "own_at_ms": int(self.net_at * 1000),
                "calibration": self.calibration()}

    # -- the file on the container's disk -------------------------------------
    def _load(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                j = json.load(f)
        except (OSError, ValueError):
            return
        self.take_state(j)

    def empty(self) -> bool:
        """Nothing measured and nothing known: a start on an empty disk."""
        return not (self.orders or self.hours or self.covered or self.paid or self.done)

    def state(self) -> dict:
        """All that is kept from one start to the next: the file on the
        disk, and what a new copy of the server is handed at a deploy
        (recorder/handover.py)."""
        return {"hours": self.hours, "covered": self.covered, "quarters": self.quarters, "sides": self.sides, "paid": self.paid,
                "orders": self.orders, "events": list(self.events), "done": list(self.done),
                "notices": self.notices.rows, "fills": self.fills, "seen": self.seen,
                "fills_from_ms": self.fills_from_ms, "missing": self.missing, "tape": self.tape}

    def take_state(self, j: dict) -> bool:
        """Take a kept state. A state of the wrong shape is refused whole
        and changes nothing."""
        try:
            hours = {str(k): float(v) for k, v in (j.get("hours") or {}).items()}
            covered = {str(k): float(v) for k, v in (j.get("covered") or {}).items()}
            for k in hours:
                float(k.rsplit("|", 1)[1])
            for k in covered:
                float(k)
            quarters = {str(int(k)): [float(v[0]), float(v[1]), float(v[2])] for k, v in (j.get("quarters") or {}).items()}
            if "quarters" not in j:
                quarters = in_quarters(hours, covered, {str(k): float(v) for k, v in (j.get("paying") or {}).items()})
            sides = {str(k): {str(int(q)): [float(v[0]), float(v[1])] for q, v in t.items()}
                     for k, t in (j.get("sides") or {}).items()}
            paid, orders = dict(j.get("paid") or {}), dict(j.get("orders") or {})
            events, done = list(j.get("events") or []), list(j.get("done") or [])
            for rec in orders.values():
                if not (isinstance(rec, dict) and rec.get("id") and rec.get("s")
                        and rec.get("side") in ("bid", "ask")):
                    return False
                float(rec["price"]), float(rec["qty"])
            # what an older copy of the server did not keep starts empty
            fills = {str(k): {"cum": float(v["cum"]), "of": float(v["of"]), "all": bool(v["all"]), "ms": int(v["ms"])}
                     for k, v in (j.get("fills") or {}).items()}
            trades = {str(k): int(v) for k, v in (j.get("seen") or {}).items()}
            since = int(j.get("fills_from_ms") or 0)
            missing = {str(k): {"at": float(v["at"]), "rec": dict(v["rec"])} for k, v in (j.get("missing") or {}).items()
                       if {"s", "side", "price", "qty"} <= set(v["rec"])}
            tape = {str(s): {str(k): [int(f[0]), str(f[1]), float(f[2]), float(f[3])] for k, f in t.items()}
                    for s, t in (j.get("tape") or {}).items()}
        except (AttributeError, TypeError, ValueError, IndexError, KeyError):
            return False
        self.hours, self.covered, self.paid, self.orders = hours, covered, paid, orders
        self.quarters, self.sides = quarters, sides
        self.fills, self.seen, self.fills_from_ms, self.missing = fills, trades, since, missing
        self.tape = tape
        self.notices.take(j.get("notices"))
        self.events.clear()
        self.events.extend(events)
        self.done.clear()
        self.done.extend(done)
        self.first = not self.orders
        self.mark, self._learned = {}, None
        self._index()
        return True

    def save(self, now: float) -> None:
        if not self.path:
            return
        horizon = now - DAYS_KEEP * 86400
        self.hours = {k: v for k, v in self.hours.items() if float(k.rsplit("|", 1)[1]) >= horizon}
        self.covered = {k: v for k, v in self.covered.items() if float(k) >= horizon}
        self.quarters = {k: v for k, v in self.quarters.items() if float(k) >= now - QUARTERS_KEEP_S}
        kept = {k: {q: v for q, v in t.items() if float(q) >= now - SIDES_KEEP_S} for k, t in self.sides.items()}
        self.sides = {k: t for k, t in kept.items() if t}
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state(), f)
            os.replace(tmp, self.path)
            self.saved_at = now
        except OSError as e:
            self.error = f"my orders: the state file did not save: {e}"[:160]
