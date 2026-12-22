"""The account's own resting orders: what each earns, and the estimate
held against what the exchange pays.

READ-ONLY, and the one part of the recorder that reads the ACCOUNT
(owner, 2026-12-21: "Can you code the recorder to keep track of the
bids / asks I place"; "each time I place one, the recorder should
estimate the rewards rate that it then validates against the official
api when that info comes out"). Two signed GETs and nothing else:

    GET https://api.polymarket.us/v1/orders/open
    GET .../v1/incentives/earnings?startDate=YYYY-MM-DD

It places nothing, moves nothing and cancels nothing: there is no such
call in this file, and a test holds it to these two GETs.

What it keeps:
  * each resting order, from the read that first shows it to the read
    that no longer does (the open list does not say whether an order
    that left was filled or cancelled);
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

A day is 00:00 to 24:00 UTC, the hour the programs' own `start` names.
That boundary is an assumption until a paid day confirms it.

Nothing here goes to GitHub: the repository is public. The state is one
file on the container's disk; a new deployment starts it again.
"""

from __future__ import annotations

import collections
import json
import os
import time

from .spots import WINDOWS, if_filled, own_estimates, pair_of

TRADE_API = "https://api.polymarket.us"
ORDERS_PATH = "/v1/orders/open"
EARNINGS_PATH = "/v1/incentives/earnings"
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
GAP_MAX_S = 300.0
EVENTS_KEEP = 300
DONE_KEEP = 300
CALIB_MIN_S = 600.0
DAYS_KEEP = 21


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


def leaving(rec: dict, now: float) -> bool:
    """His cancel of this order was taken by the exchange not long ago."""
    return now - (rec.get("cancel_ms") or 0) / 1000.0 < CANCEL_LAG_S


class Account:
    """The two signed reads. `sign(method, path)` returns the headers."""

    def __init__(self, sign, get=None, trade_api: str = TRADE_API, earnings_hosts=EARNINGS_HOSTS):
        self.sign = sign
        self._get = get or self._http_get
        self.trade_api = trade_api
        self.earnings_hosts = tuple(earnings_hosts)

    def _http_get(self, host: str, path: str, params: dict | None) -> dict:
        import requests
        r = requests.get(host + path, headers=self.sign("GET", path), params=params, timeout=20)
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


def utc_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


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
        self.paid: dict[str, dict] = {}         # "date|slug" -> {"usd", "status"}
        self.read_at = 0.0
        self.sample_at = 0.0
        self.paid_at = 0.0
        self.saved_at = 0.0
        self.first = True
        self.ok = False                         # orders verified lately and the feed fresh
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
                rec = self.orders[r["id"]] = {**r, "first_ms": ms, "est_at_place": None, "pred": {},
                                              "est_day": 0.0, "share": 0.0, "pays": False,
                                              "why": "", "earned": 0.0, "paid_s": 0.0, "life_s": 0.0}
                self._event(ms, "found" if self.first else "placed", rec)
                rec["found"] = self.first
                touched.add(r["s"])
            elif abs(rec["price"] - r["price"]) > 1e-9 or abs(rec["qty"] - r["qty"]) > 1e-9:
                was = f"{rec['qty']:g} at {rec['price']:g}"
                rec.update(price=r["price"], qty=r["qty"])
                self._event(ms, "changed", rec, was)
                touched.add(r["s"])
        for oid in [k for k in self.orders if k not in seen]:
            rec = self.orders.pop(oid)
            self._event(ms, "cancelled" if leaving(rec, now) else "left", rec)
            self.done.append({k: rec.get(k) for k in ("id", "s", "side", "price", "qty", "first_ms",
                                                      "earned", "life_s", "pred", "found")}
                             | {"left_ms": ms})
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
        """Seconds since an order of his in this market last left the list
        or changed its size, when that is under two minutes and was not
        his own cancel: the exchange's position can be behind that."""
        for e in reversed(self.events):
            ago = now - e["ms"] / 1000.0
            if ago > CHANGED_LATELY_S:
                return None
            if e["s"] == slug and e["kind"] in ("left", "changed"):
                return max(ago, 0.0)
        return None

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
            rec["life_s"] = rec.get("life_s", 0.0) + dt
            if rec["est_day"] > 0:
                usd = rec["est_day"] * dt / 86400.0
                rec["earned"] += usd
                rec["paid_s"] += dt
                key = f"{slug}|{hour}"
                self.hours[key] = self.hours.get(key, 0.0) + usd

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
            rec.update(est_day=g["est_day"], share=g["share"], pays=g["pays"], why=g["why"])
            if rec["est_at_place"] is None:
                self._predict(rec, g["est_day"], tick, term)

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
        for slug in list(self.by_market):
            self._accrue(slug, now)
            self._reprice(slug, now)
        self.ok = ok_now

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
        """Per UTC day, newest first: the estimate, the hours measured,
        and what the exchange paid on the markets the estimate covers."""
        est: dict[str, dict[str, float]] = {}
        for key, usd in self.hours.items():
            slug, hour = key.rsplit("|", 1)
            est.setdefault(utc_day(float(hour)), {})
            est[utc_day(float(hour))][slug] = est[utc_day(float(hour))].get(slug, 0.0) + usd
        cov: dict[str, float] = {}
        for hour, s in self.covered.items():
            cov[utc_day(float(hour))] = cov.get(utc_day(float(hour)), 0.0) + s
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
                        "open": day == utc_day(now), "markets": markets[:60]})
        return out

    # -- what the page is sent -----------------------------------------------
    def view(self, now: float) -> dict:
        from .live import label
        orders = []
        for rec in self.orders.values():
            slug = rec["s"]
            group, name = label(slug)
            row = {**{k: rec[k] for k in ("id", "s", "side", "price", "qty", "intent", "first_ms",
                                         "pays", "why")},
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
            orders.append(row)
        orders.sort(key=lambda r: -r["est_day"])
        return {"now_ms": int(now * 1000), "read_at_ms": int(self.read_at * 1000),
                "paid_at_ms": int(self.paid_at * 1000), "error": self.error,
                "orders": orders, "est_day": round(sum(r["est_day"] for r in orders), 4),
                "events": list(self.events)[::-1][:100], "days": self.days(now),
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
        return {"hours": self.hours, "covered": self.covered, "paid": self.paid,
                "orders": self.orders, "events": list(self.events), "done": list(self.done)}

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
            paid, orders = dict(j.get("paid") or {}), dict(j.get("orders") or {})
            events, done = list(j.get("events") or []), list(j.get("done") or [])
            for rec in orders.values():
                if not (isinstance(rec, dict) and rec.get("id") and rec.get("s")
                        and rec.get("side") in ("bid", "ask")):
                    return False
                float(rec["price"]), float(rec["qty"])
        except (AttributeError, TypeError, ValueError, IndexError, KeyError):
            return False
        self.hours, self.covered, self.paid, self.orders = hours, covered, paid, orders
        self.events.clear()
        self.events.extend(events)
        self.done.clear()
        self.done.extend(done)
        self.first = not self.orders
        self.mark = {}
        self._index()
        return True

    def save(self, now: float) -> None:
        if not self.path:
            return
        horizon = now - DAYS_KEEP * 86400
        self.hours = {k: v for k, v in self.hours.items() if float(k.rsplit("|", 1)[1]) >= horizon}
        self.covered = {k: v for k, v in self.covered.items() if float(k) >= horizon}
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state(), f)
            os.replace(tmp, self.path)
            self.saved_at = now
        except OSError as e:
            self.error = f"my orders: the state file did not save: {e}"[:160]
