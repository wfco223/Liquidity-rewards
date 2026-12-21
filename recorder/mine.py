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
  * the estimate: every MINE_EVERY_S the reward arithmetic
    (recorder/spots.py) on the live book for each order, added up per
    market per hour. Nothing is added across a gap of more than five
    minutes (the owner's 2026-09-11 rule: an estimate is not billed
    across time the orders were not verified);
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

from .spots import if_filled, own_estimates, pair_of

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
DAYS_KEEP = 21


def num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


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
    def __init__(self, live, terms, path: str | None = None):
        self.live, self.terms, self.path = live, terms, path
        self.orders: dict[str, dict] = {}
        self.events: collections.deque = collections.deque(maxlen=EVENTS_KEEP)
        self.hours: dict[str, float] = {}       # "slug|hour start (s)" -> estimated dollars
        self.covered: dict[str, float] = {}     # "hour start (s)" -> seconds measured
        self.paid: dict[str, dict] = {}         # "date|slug" -> {"usd", "status"}
        self.read_at = 0.0
        self.sample_at = 0.0
        self.paid_at = 0.0
        self.saved_at = 0.0
        self.first = True
        self.error = ""
        self._load()

    # -- the open list -------------------------------------------------------
    def take_orders(self, rows: list[dict], now: float) -> None:
        seen = {r["id"] for r in rows}
        ms = int(now * 1000)
        for r in rows:
            rec = self.orders.get(r["id"])
            if rec is None:
                rec = self.orders[r["id"]] = {**r, "first_ms": ms, "est_at_place": None,
                                              "est_day": 0.0, "share": 0.0, "pays": False,
                                              "why": "", "earned": 0.0, "paid_s": 0.0}
                self._event(ms, "found" if self.first else "placed", rec)
            elif abs(rec["price"] - r["price"]) > 1e-9 or abs(rec["qty"] - r["qty"]) > 1e-9:
                was = f"{rec['qty']:g} at {rec['price']:g}"
                rec.update(price=r["price"], qty=r["qty"])
                self._event(ms, "changed", rec, was)
        for oid in [k for k in self.orders if k not in seen]:
            self._event(ms, "left", self.orders.pop(oid))
        self.first = False
        self.read_at = now

    def _event(self, ms: int, kind: str, rec: dict, was: str = "") -> None:
        self.events.append({"ms": ms, "kind": kind, "id": rec["id"], "s": rec["s"],
                            "side": rec["side"], "price": rec["price"], "qty": rec["qty"],
                            "est_day": round(rec.get("est_day") or 0.0, 4),
                            "earned": round(rec.get("earned") or 0.0, 4), "was": was})

    # -- the estimate --------------------------------------------------------
    def sample(self, now: float) -> None:
        """Estimate every order on the live book and add the time since
        the last sample to its market's hour."""
        dt = now - self.sample_at if self.sample_at else 0.0
        if dt > GAP_MAX_S or dt < 0:
            dt = 0.0
        self.sample_at = now
        by_market: dict[str, list[dict]] = {}
        for rec in self.orders.values():
            by_market.setdefault(rec["s"], []).append(rec)
        hour = str(int(now // 3600 * 3600))
        if dt:
            self.covered[hour] = self.covered.get(hour, 0.0) + dt
        for slug, recs in by_market.items():
            term = self.terms.by_slug.get(slug)
            if term is None or slug not in self.live.books.bids:
                why = ("no reward program on this market" if term is None and self.terms.read_at
                       else "the reward terms are not read yet" if term is None
                       else "the recorder does not watch this market")
                for rec in recs:
                    rec.update(est_day=0.0, share=0.0, pays=False, why=why)
                continue
            got = own_estimates(self.live.books.bids[slug], self.live.books.asks.get(slug) or {},
                                self.live.tick.get(slug, 0.01), term, recs)
            for rec, g in zip(recs, got):
                rec.update(est_day=g["est_day"], share=g["share"], pays=g["pays"], why=g["why"])
                if rec["est_at_place"] is None:
                    rec["est_at_place"] = g["est_day"]
                    for e in reversed(self.events):
                        if e["id"] == rec["id"] and e["kind"] in ("placed", "found"):
                            e["est_day"] = round(g["est_day"], 4)
                            break
                if dt and g["est_day"] > 0:
                    usd = g["est_day"] * dt / 86400.0
                    rec["earned"] += usd
                    rec["paid_s"] += dt
                    key = f"{slug}|{hour}"
                    self.hours[key] = self.hours.get(key, 0.0) + usd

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
                markets.append({"s": slug, "est": round(est.get(day, {}).get(slug, 0.0), 4),
                                "paid": None if p is None else round(p["usd"], 4),
                                "status": "" if p is None else p["status"]})
            markets.sort(key=lambda m: -(m["est"] + (m["paid"] or 0.0)))
            posted = [m for m in markets if m["paid"] is not None]
            est_posted = sum(m["est"] for m in posted)
            out.append({"day": day, "est": round(sum(m["est"] for m in markets), 4),
                        "hours": round(cov.get(day, 0.0) / 3600.0, 2),
                        "paid": round(sum(m["paid"] for m in posted), 4) if posted else None,
                        "est_posted": round(est_posted, 4),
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
                   "earned": round(rec["earned"], 4), "paid_s": round(rec["paid_s"])}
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
                "events": list(self.events)[::-1][:100], "days": self.days(now)}

    # -- the file on the container's disk -------------------------------------
    def _load(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                j = json.load(f)
        except (OSError, ValueError):
            return
        self.hours = {k: float(v) for k, v in (j.get("hours") or {}).items()}
        self.covered = {k: float(v) for k, v in (j.get("covered") or {}).items()}
        self.paid = dict(j.get("paid") or {})
        self.orders = dict(j.get("orders") or {})
        self.events.extend(j.get("events") or [])
        self.first = not self.orders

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
                json.dump({"hours": self.hours, "covered": self.covered, "paid": self.paid,
                           "orders": self.orders, "events": list(self.events)}, f)
            os.replace(tmp, self.path)
            self.saved_at = now
        except OSError as e:
            self.error = f"my orders: the state file did not save: {e}"[:160]
