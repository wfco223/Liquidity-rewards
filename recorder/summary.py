"""The key-free summary for the phone widget.

READ-ONLY arithmetic on what the recorder already holds; it reads
nothing itself.

Owner, 2026-12-21: asked for a Home Screen widget showing "the measured
earnings and any markets that I'm not in that could be profitable". A
widget cannot hold the page key, so this one answer is served WITHOUT
it. Told that anyone with the app's address could then read it, and
offered a summary with no order details, he answered: "I'd be more
comfortable with much more being shown." So it carries his resting
orders (market, side, price, size, what each earns) and the measured and
paid dollars per day. The same day he asked for his fills on it ("if one
of my orders fills that should be what is on the widget until I clear it
out"), so it carries the notices of recorder/notices.py too: the market,
side, price and size of an order that filled, stopped earning or is gone.
And, for the picture on his Lock Screen (2026-12-22: "I like the river the
best"), the dollars an hour and how many orders earned, for each quarter of
an hour of the last 24 hours (Mine.river).
It never carries an order id, a key, a balance or a list of what he owns.
RECORDER_WIDGET=0 turns it off.

"Not in" means no resting order of his and no shares in that market. The
sides are in the order of their EXPECTED VALUE, the same as "Where to rest"
(owner, the same day: "bring the most positive ev to the top"): the
reward less what fills cost (recorder/value.py). A side worth less than
nothing is left out.
"""

from __future__ import annotations

STAKE = 100.0
SPOTS = 8
ORDERS = 12
DAYS = 7
NOTICES = 20
OUT_FRAC = 0.02           # getting out at once costs 2% of the order or less


def spots_not_in(rows: list[dict], mine_markets: set[str]) -> list[dict]:
    """The best sides he has no order in: paying now, stable, cheap to
    get out of, ranked by the expected value: the lower of the
    time-weighted rate (six hours, else what history there is) and the
    book now, less the cost of fills. `rate`, `lo` and `hi` are after
    that cost; `reward` is the time-weighted rate alone."""
    out = []
    for r in rows:
        if r["kind"] != "pays" or not r["stable"] or r["s"] in mine_markets:
            continue
        if r.get("flat") is None or r["flat"] < -OUT_FRAC * r["cost"]:
            continue
        has = r.get("avg_6h") is not None
        rate = r["avg_6h"] if has else r["est_day"]
        risk, sure = r.get("risk_day") or 0.0, min(rate, r["est_day"])
        if sure - risk <= 0:
            continue
        less = lambda x: round(max(x - risk, 0.0), 4)  # noqa: E731
        out.append({"name": r["name"], "group": r["group"], "side": r["side"],
                    "price": r["price"], "qty": r["qty"], "cost": r["cost"],
                    "rate": less(sure), "reward": round(rate, 4), "risk": round(risk, 4), "now": r["est_day"],
                    "lo": less(min(r["lo_6h"], sure) if has else sure),
                    "hi": less(r["hi_6h"] if has else r["est_day"]),
                    "on": r["on_6h"] if has else 1.0,
                    "hist_min": r["min_6h"] if has else 0.0,
                    "exit_est_day": r.get("exit_est_day") or 0.0, "flat": r["flat"]})
    out.sort(key=lambda x: -x["rate"])
    return out


def build(status: dict, rows: list[dict], mine_view: dict | None, mine_markets: set[str],
          now_ms: int, terms_ok: bool, value: dict | None = None, river: dict | None = None) -> dict:
    markets = status.get("markets") or {}
    age = status.get("last_frame_age_s")
    conns = [c for c in (status.get("connections") or {}).values()
             if c.get("state") not in ("idle", "off")]
    live = bool(conns) and all(c.get("state") == "live" for c in conns) and age is not None and age < 60
    best = spots_not_in(rows, mine_markets)
    store = status.get("store") or {}
    out = {"now_ms": now_ms,
           "recorder": {"live": live, "heard": markets.get("heard", 0),
                        "listed": markets.get("listed", 0), "last_frame_age_s": age,
                        # his private store (recorder/private.py): not its name, and not what is wrong
                        "store": "off" if not store.get("on") else "problem" if store.get("note") else "ok",
                        "saved_ms": store.get("saved_ms") or 0},
           "spots": {"stake": STAKE, "terms": bool(terms_ok), "count": len(best),
                     "rows": best[:SPOTS],
                     "model": value},        # where the cost of fills comes from; None = the reward alone
           "notices": [], "mine": None}
    if mine_view is not None:
        out["notices"] = [{k: n.get(k) for k in ("key", "at", "kind", "name", "group", "side", "price", "qty", "of",
                                                 "why", "earned", "exit_price", "exit_est_day") if n.get(k) is not None}
                          for n in (mine_view.get("notices") or [])[:NOTICES]]
        days = mine_view.get("days") or []
        today = next((d for d in days if d.get("open")), None)
        closed = [d for d in days if not d.get("open")]
        slim = lambda d: {k: d.get(k) for k in ("day", "est", "hours", "paid", "est_posted",  # noqa: E731
                                                "ratio", "open")}
        # an order he cancelled from the page can stay on the exchange's list for minutes
        resting = [o for o in mine_view.get("orders") or [] if not o.get("cancel_ms")]
        out["mine"] = {
            "read_at_ms": mine_view.get("read_at_ms") or 0, "error": mine_view.get("error") or "",
            "n_orders": len(resting),
            "rate_now": mine_view.get("est_day") or 0.0,
            "earning": sum(1 for o in resting if o.get("pays")),
            "today": None if today is None else slim(today),
            "yesterday": slim(closed[0]) if closed else None,
            "days": [slim(d) for d in days[:DAYS]],
            "calibration": mine_view.get("calibration") or {},
            "river": river,
            "orders": [{"name": o["name"], "group": o["group"], "side": o["side"],
                        "price": o["price"], "qty": o["qty"], "est_day": o["est_day"],
                        "avg_day": o.get("avg_day"), "earned": o.get("earned") or 0.0,
                        "life_s": o.get("life_s") or 0, "pays": bool(o.get("pays")),
                        "why": o.get("why") or "",
                        "pred_1h": (o.get("pred") or {}).get("1h"),
                        "pred_6h": (o.get("pred") or {}).get("6h")}
                       for o in resting[:ORDERS]]}
    return out
