"""A stand-in for the exchange's order calls, over real HTTP.

It checks each signature, answers in the exchange's own shapes (copied
from its recorded answers: data/diag_order.txt, data/test_one_ask.txt,
data/probe_positions.json, data/probe_activities.json) and can go wrong
in the ways the real one has: a list that shows a new order seconds late
and a cancelled one for minutes, an order cut to the money, a refusal, a
VPN refusal, an answer that never comes with the order placed or not.
An order that may trade at once meets the book, and what is left rests;
as on 2026-09-14 its answer carries no list of executions.

No test ever reaches the real exchange: recorder/orders.TapClient is
given this server's address for both hosts."""

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SIDE = {"ORDER_INTENT_BUY_LONG": "BUY", "ORDER_INTENT_SELL_SHORT": "BUY",
        "ORDER_INTENT_BUY_SHORT": "SELL", "ORDER_INTENT_SELL_LONG": "SELL"}
GENERIC = {"code": 3, "message": "The server was unable to process your request.", "details": []}
VPN = {"code": 7, "message": "Your connection looks like a VPN", "details": []}


def usd(v) -> dict:
    return {"value": str(v), "currency": "USD"}


class Exchange:
    def __init__(self, public_key=None, clock=None):
        self.public_key, self.clock = public_key, clock or time.time
        self.books = {}            # slug -> ({price text: size text}, {price text: size text})
        self.record = {}           # slug -> changes to the market's record
        self.positions = {}        # slug -> net shares
        self.power = 1000.0
        self.rows = []             # every order, with "from" and "to": when the list shows it
        self.trades = []
        self.new_lag, self.gone_lag, self.trade_lag = 0.0, 0.0, 0.0
        self.mode = "ok"           # what the next placements meet (see _place)
        self.cancel_mode = "ok"
        self.fail = {}             # path -> HTTP status, for reads
        self.calls = []            # (method, path, body)
        self.unsigned = 0
        self.n = 0
        self.lock = threading.RLock()
        self.on_change = None      # called (slug) when a book changed because of his order
        self.srv = None

    # -- what a test sets up ------------------------------------------------------
    def market(self, slug, bids, asks, step=0.001, **record):
        self.books[slug] = ({p: str(q) for p, q in bids}, {p: str(q) for p, q in asks})
        self.record[slug] = {"orderPriceMinTickSize": step, **record}

    def rest(self, slug, intent, price, qty, oid=None) -> str:
        """An order of his that was there before."""
        with self.lock:
            oid = oid or self._id()
            self.rows.append({"id": oid, "slug": slug, "intent": intent, "price": str(price), "qty": qty,
                              "left": qty, "state": "ORDER_STATE_NEW", "from": 0.0, "to": 9e18})
            return oid

    def placed(self):
        return [b for m, p, b in self.calls if m == "POST" and p == "/v1/orders"]

    def cancels(self):
        return [p for m, p, _b in self.calls if m == "POST" and p.endswith("/cancel")]

    def _id(self) -> str:
        self.n += 1
        return f"DN{self.n:06d}JDK{self.n % 10}"

    # -- the exchange's side ---------------------------------------------------------
    def order_row(self, o) -> dict:
        return {"id": o["id"], "marketSlug": o["slug"], "side": "ORDER_SIDE_" + SIDE[o["intent"]],
                "type": "ORDER_TYPE_LIMIT", "price": usd(o["price"]), "quantity": o["qty"],
                "cumQuantity": round(o["qty"] - o["left"], 2), "leavesQuantity": o["left"],
                "tif": "TIME_IN_FORCE_GOOD_TILL_CANCEL", "goodTillTime": None,
                "intent": o.get("intent_shown") or o["intent"],
                "marketMetadata": {"slug": o["slug"], "title": "A market", "outcome": "Yes"},
                "state": o["state"], "avgPx": usd("0.0000"),
                "createTime": "2026-12-21T23:00:00.000000000Z"}

    def _book(self, slug, side, price, qty):
        levels = self.books[slug][0 if side == "BUY" else 1]
        key = next((p for p in levels if abs(float(p) - float(price)) < 1e-9), str(price))
        size = float(levels.get(key, 0)) + qty
        if size > 1e-9:
            levels[key] = f"{size:g}"
        else:
            levels.pop(key, None)
        if self.on_change:
            self.on_change(slug)

    def _place(self, body):
        """(status, answer) — status 0: the connection closes with no answer."""
        mode = self.mode
        side = SIDE.get(body.get("intent"))
        price = (body.get("price") or {}).get("value")
        slug = body.get("marketSlug")
        ok = (side and isinstance(price, str) and slug in self.books
              and body.get("type") == "ORDER_TYPE_LIMIT" and body.get("tif") == "TIME_IN_FORCE_GOOD_TILL_CANCEL"
              and isinstance(body.get("quantity"), (int, float)) and body["quantity"] > 0)
        if not ok or mode == "refuse":
            return 400, GENERIC
        if mode == "vpn":
            return 403, VPN
        if mode == "busy":
            return 503, {"message": "try again"}
        if mode == "lost":
            return 0, None                               # never arrived
        now, qty = self.clock(), float(body["quantity"])
        other = self.books[slug][1 if side == "BUY" else 0]
        best = (min if side == "BUY" else max)((float(p) for p in other), default=None)
        crosses = best is not None and (float(price) >= best if side == "BUY" else float(price) <= best)
        oid = self._id()
        o = {"id": oid, "slug": slug, "intent": body["intent"], "price": price, "qty": qty, "left": qty,
             "state": "ORDER_STATE_NEW", "from": now + self.new_lag, "to": 9e18}
        answer = {"id": oid, "executions": []}
        if mode == "reject" or (crosses and body.get("participateDontInitiate")):
            o.update(state="ORDER_STATE_REJECTED", left=0)
        elif crosses:
            self._take(o, side)
            answer = {"id": oid}
            if mode == "told":
                answer["executions"] = [{"quantity": f"{qty - o['left']:.4f}", "price": usd(price)}]
        elif mode == "fill":
            o.update(state="ORDER_STATE_FILLED", left=0, to=now)
            self._trade(o, qty)
        elif mode == "hidden":
            o["from"] = 9e18                             # taken, and not on the list
        else:
            if mode == "cut":
                o["left"] = o["qty"] = round(qty / 2, 2)
            elif mode == "part":
                o["left"], o["state"] = round(qty * 0.75, 2), "ORDER_STATE_PARTIALLY_FILLED"
                self._trade(o, round(qty - o["left"], 2))
            self._book(slug, side, price, o["left"])
        self.rows.append(o)
        if mode == "silent":
            return 0, None                               # placed, and no answer
        if mode == "garbled":
            return 200, None                             # placed, and an answer that is not JSON
        return 200, answer

    def _take(self, o, side):
        """His order trades with the orders on the other side, best price
        first. It never trades with an order of his own: then the rest of
        it is thrown out."""
        limit, slug = float(o["price"]), o["slug"]
        levels = self.books[slug][1 if side == "BUY" else 0]
        for key in sorted(levels, key=float, reverse=side != "BUY"):
            if o["left"] <= 0 or (float(key) > limit + 1e-9 if side == "BUY" else float(key) < limit - 1e-9):
                break
            if any(x["slug"] == slug and SIDE[x["intent"]] != side and x["left"] > 0 and self.clock() < x["to"]
                   and abs(float(x["price"]) - float(key)) < 1e-9 for x in self.rows):
                o.update(state="ORDER_STATE_CANCELED", left=0, to=self.clock())
                return
            n = min(o["left"], float(levels[key]))
            o["left"] = round(o["left"] - n, 2)
            self._book(slug, "SELL" if side == "BUY" else "BUY", key, -n)
            self._trade(o, n, key)
        if o["left"] > 0:
            o["state"] = "ORDER_STATE_NEW" if o["left"] == o["qty"] else "ORDER_STATE_PARTIALLY_FILLED"
            self._book(slug, side, o["price"], o["left"])
        else:
            o.update(state="ORDER_STATE_FILLED", to=self.clock())

    def fill(self, oid, qty):
        """Somebody trades `qty` shares against an order of his that rests."""
        with self.lock:
            o = next(x for x in self.rows if x["id"] == oid)
            o["left"] = round(o["left"] - qty, 2)
            o["state"] = "ORDER_STATE_PARTIALLY_FILLED" if o["left"] > 0 else "ORDER_STATE_FILLED"
            if o["left"] <= 0:
                o["to"] = self.clock()
            self._book(o["slug"], SIDE[o["intent"]], o["price"], -qty)
            self._trade(o, qty)

    def _trade(self, o, qty, took=None):
        """`took`: the price of the order that his own one traded with, when
        his came second."""
        long = SIDE[o["intent"]] == "BUY"
        self.positions[o["slug"]] = round(self.positions.get(o["slug"], 0) + (qty if long else -qty), 2)
        now = self.clock()
        at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now % 1 * 1e9):09d}Z"
        ex = {"order": self.order_row(o), "lastShares": f"{qty:.4f}", "lastPx": usd(took or o["price"]),
              "type": "EXECUTION_TYPE_FILL", "transactTime": at, "aggressor": took is not None}
        them = {"order": {"id": "SOMEBODY", "intent": "ORDER_INTENT_UNDEFINED"},
                "lastShares": f"{qty:.4f}", "transactTime": at}
        self.trades.insert(0, {"type": "ACTIVITY_TYPE_TRADE", "_from": now + (self.trade_lag if took else 0.0),
                               "trade": {"id": f"T{len(self.trades)}{o['id']}", "marketSlug": o["slug"],
                                         "passiveExecution": them if took else ex, "createTime": at,
                                         "isAggressor": took is not None,
                                         "aggressorExecution": ex if took else them}})

    def _cancel(self, oid, body):
        o = next((x for x in self.rows if x["id"] == oid), None)
        if o is None or body.get("marketSlug") != o["slug"] or o["to"] < 9e18 or self.cancel_mode == "refuse":
            return 400, GENERIC
        if self.cancel_mode == "lost":
            return 0, None
        o["to"] = self.clock() + self.gone_lag
        if o["left"] > 0 and o["state"] != "ORDER_STATE_REJECTED":
            self._book(o["slug"], SIDE[o["intent"]], o["price"], -o["left"])
        return (0, None) if self.cancel_mode == "silent" else (200, {})

    def answer(self, method, path, body):
        with self.lock:
            self.calls.append((method, path, body))
            if method == "GET" and path in self.fail:
                return self.fail[path], {"message": "not now"}
            if method == "POST" and path == "/v1/orders":
                return self._place(body)
            if method == "POST" and path.startswith("/v1/order/") and path.endswith("/cancel"):
                return self._cancel(path.split("/")[3], body)
            if path == "/v1/orders/open":
                now = self.clock()
                return 200, {"orders": [self.order_row(o) for o in self.rows if o["from"] <= now < o["to"]]}
            if path == "/v1/portfolio/positions":
                return 200, {"positions": {s: {"netPosition": str(int(n)), "netPositionDecimal": str(n),
                                               "cost": usd("1.0000"), "expired": False}
                                           for s, n in self.positions.items()}, "eof": True}
            if path == "/v1/account/balances":
                return 200, {"balances": [{"currency": "USD", "buyingPower": self.power}]}
            if path == "/v1/portfolio/activities":
                return 200, {"activities": [{k: v for k, v in t.items() if k != "_from"} for t in self.trades
                                            if t["_from"] <= self.clock()][:50], "eof": True}
            if path == "/v1/incentives/earnings":
                return 200, {"rewards": [], "eof": True}
            parts = path.strip("/").split("/")
            if path.startswith("/v1/market/slug/") and parts[-1] in self.books:
                return 200, {"market": {"slug": parts[-1], "active": True, "closed": False,
                                        "status": "MARKET_STATUS_OPEN", "minimumTradeQty": 0.01,
                                        **self.record[parts[-1]]}}
            if path.startswith("/v1/markets/") and parts[-1] == "book" and parts[-2] in self.books:
                bids, asks = self.books[parts[-2]]
                return 200, {"book": {"bids": [{"px": usd(p), "qty": q} for p, q in bids.items()],
                                      "offers": [{"px": usd(p), "qty": q} for p, q in asks.items()]}}
            return 404, {"code": 5, "message": "The server was unable to process your request.", "details": []}

    # -- the wire ------------------------------------------------------------------------
    PUBLIC = ("/v1/market/slug/", "/v1/markets/")

    def start(self) -> str:
        ex = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _do(self, method):
                path = self.path.split("?")[0]
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                if ex.public_key is not None and not path.startswith(ex.PUBLIC):
                    try:
                        ex.public_key.verify(base64.b64decode(self.headers["X-PM-Signature"]),
                                             f"{self.headers['X-PM-Timestamp']}{method}{path}".encode())
                    except Exception:  # noqa: BLE001
                        ex.unsigned += 1
                        self._say(401, {"message": "bad signature"})
                        return
                status, got = ex.answer(method, path, body)
                if status == 0:
                    self.close_connection = True         # no answer at all
                    self.connection.close()
                    return
                self._say(status, got)

            def _say(self, status, got):
                raw = b"<html>not json" if got is None else json.dumps(got).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._do("GET")

            def do_POST(self):
                self._do("POST")

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        self.srv = Quiet(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
