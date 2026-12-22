"""Orders from the page (owner, 2026-12-21: "Now make it so that I can
place orders from the website").

Everything else in the recorder only reads. This file is the one part
that can place or cancel an order. Each order call needs the page key
(recorder/live.py checks it), and the page key is enough: the owner chose
no second code (2026-12-21: "orders don't need a second code").
RECORDER_ORDERS=0 in the server's settings turns it off.

NOTHING HERE ACTS ON ITS OWN. No loop and no timer calls this file; only
the page's order calls do, each from one tap of his:

    review   reads the market, the book, his orders, his position and his
             buying power, and answers with the exact order in words and
             a ticket. It sends nothing.
    place    takes the ticket and nothing else, so the order that is sent
             is the order he read. A ticket is good for ONE order and for
             three minutes. The same ticket again (a double tap, a lost
             answer, a request repeated on the way) gets the same answer
             and never a second order.
    cancel   takes one order of his off.

The orders go through v3/orders.py, this repository's one way to the
order endpoints, so its rails hold: post-only (an order rests or is
refused, it never trades on arrival), good-till-cancelled, the price
sent as text, never through the other side, 0.1c to 99.9c, confirmed on
the open list by the order's id, and never the exchange's change-order
call, which has destroyed orders. What this file adds:

  * only the markets the recorder watches, and never econ;
  * the price step, the smallest size and whether the market is open come
    from the exchange's own record of the market;
  * what an order does (opens a long, sells what he holds ...) comes from
    his resting orders and his position, read for this tap. A failed read
    refuses the tap, and shares his other asks already offer are not
    offered twice;
  * everything is read again at the second tap. If the order would now do
    something else than he read, nothing is sent;
  * a placement with no clear answer is looked for on the open list and
    never sent again, and that side of that market takes no new order for
    a minute.
"""

from __future__ import annotations

import math
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from v3.api import GATEWAY, TRADE_API, Client, to_num
from v3.intents import BUY_LONG, BUY_SHORT, SELL_LONG, SELL_SHORT
from v3.orders import QTY_MAX, OrderDesk, is_vpn_refusal, snap_price
from v3.scoring import Book

from .live import label
from .terms import is_econ

EPS = 1e-9
TICKET_S = 180.0              # a review is good for this long
TICKETS_KEEP = 40
HOLD_S = 60.0                 # after a placement with no clear answer
LOOK_S = 10.0                 # how long the open list is looked at for it
GONE_S = 8.0                  # how long a cancelled order is waited out
LEAVING_S = 600.0             # the list can show a cancelled order for minutes
READ_S, READ_TRIES = 8.0, 2   # a person waits: short reads, tried twice
SEND_S = 15.0                 # the exchange's time to answer an order call
MARKET_S = 600.0              # its record of a market is used again this long
FAR = 0.01                    # more than 1c better than the best price: say so
NUMBER = re.compile(r"^([0-9]{1,9}(\.[0-9]{0,8})?|\.[0-9]{1,8})$")
NOTHING_SENT = " Nothing was sent."


# -- words ---------------------------------------------------------------------

def cents(p: float) -> str:
    return f"{p * 100:.1f}".removesuffix(".0") + "¢"


def usd(x: float) -> str:
    return f"${x:,.2f}"


def count(q: float) -> str:
    text = f"{q:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def shares(q: float) -> str:
    return count(q) + (" share" if abs(q - 1.0) < EPS else " shares")


def title_of(side: str, price: float, qty: float) -> str:
    return f"{'Bid' if side == 'bid' else 'Ask'} {shares(qty)} at {cents(price)}"


def no(note: str) -> dict:
    return {"ok": False, "state": "refused", "note": note}


def refusal(e, what: str) -> str:
    """The exchange's refusal of an order call, in plain words."""
    if is_vpn_refusal(e):
        return (f"The exchange refused {what} because it takes the address of this server for a VPN. "
                "Deploy the app again in DigitalOcean to get a new address.")
    status = getattr(e, "status", None)
    said = re.search(r'"message"\s*:\s*"([^"]{1,160})"', str(e))
    words = said.group(1).strip().rstrip(".") if said else ""
    if not words or "unable to process" in words:
        return f"The exchange refused {what} (HTTP {status}) and gave no reason."
    return f"The exchange refused {what} (HTTP {status}): {words}."


def unread(e) -> str:
    status = getattr(e, "status", None)
    return (f"The exchange could not be read ({f'HTTP {status}' if status else 'no clear answer'}).{NOTHING_SENT} "
            f"Try again.")


def number(v) -> float | None:
    """A number as he types it: digits and one point, nothing else."""
    text = str("" if v is None else v).strip()
    return float(text) if NUMBER.match(text) else None


# -- the exchange client, for a person who waits ---------------------------------

class TapClient(Client):
    """v3's client with short reads, and a memory (one a thread) of
    whether an order call left this server and what it was answered: a
    refusal and a lost answer must never be taken for one another."""

    def __init__(self, key_id: str, secret_key: str, trade_api: str = "", gateway: str = "", **kw):
        super().__init__(key_id, secret_key, timeout=SEND_S, **kw)
        self.hosts = ((TRADE_API, trade_api.rstrip("/")), (GATEWAY, gateway.rstrip("/")))
        self.last = threading.local()

    def _request(self, method, url, *, path=None, timeout=None, tries=4, **kw):
        for real, stand_in in self.hosts:
            if stand_in and url.startswith(real):
                url = stand_in + url[len(real):]
        if method == "GET":
            timeout, tries = min(timeout or READ_S, READ_S), min(tries, READ_TRIES)
        return super()._request(method, url, path=path, timeout=timeout, tries=tries, **kw)

    def post(self, url, json_body, **kw):
        self.last.sent, self.last.error = True, None
        try:
            return super().post(url, json_body, **kw)
        except Exception as e:
            self.last.error = e
            raise


@dataclass
class Look:
    """What one tap read."""
    step: float
    least: float
    open: bool
    bids: list
    asks: list
    mine: list
    net: float


@dataclass
class Ticket:
    at: float
    order: dict
    answer: dict | None = None
    busy: bool = False


@dataclass
class Plan:
    """What an order is, on what was just read. `stop` is a refusal."""
    kind: str = ""
    cost: float = 0.0
    does: str = ""
    notes: list = field(default_factory=list)
    stop: str = ""


class Orders:
    """`near` is the running recorder as a tap may ask it (main.TapSide):
    watched(), book(slug), step(slug), estimate(slug, side, price, qty),
    market_of(order_id), changed_ago(slug), cancel_sent(order_id),
    tapped(slug, side, price, qty, note), changed()."""

    def __init__(self, client, near, clock=None, sleep=None, say=None):
        self.client, self.near = client, near
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.say = say or (lambda text: None)
        self.tickets: dict[str, Ticket] = {}
        self.holds: dict[tuple, float] = {}
        self.markets: dict[str, dict] = {}
        self.lock = threading.Lock()          # the tickets
        self.sending = False                  # one placement at a time
        self.at_hand: dict[str, Book] = {}    # the book read for the placement under way
        self.desk = OrderDesk(client, whitelist=self.allowed,
                              switch_on=lambda: False,        # nothing but his tap ever places
                              fresh_book=self.at_hand.get,
                              tick_for=lambda s: self.at_hand[s].tick if s in self.at_hand else None,
                              log=lambda row: None, clock=self.clock, sleep=self.sleep)

    def allowed(self, slug: str) -> bool:
        return bool(slug) and slug in self.near.watched() and not is_econ(slug)

    def _leaving(self, oid: str) -> bool:
        """He cancelled it from this page not long ago, and the list still shows it."""
        at = self.desk.cancelled_at(oid)
        return at is not None and self.clock() - at < LEAVING_S

    # -- reading for a tap -----------------------------------------------------
    def _market(self, slug: str) -> dict:
        """The exchange's own record of the market. When it cannot be read
        the price step is the one the recorder has seen in the prices."""
        got = self.markets.get(slug)
        if got and self.clock() - got["at"] < MARKET_S:
            return got
        try:
            md = self.client.market_details(slug)
            step = to_num(md.get("orderPriceMinTickSize"))
            if step <= 0 or abs(step * 1000 - round(step * 1000)) > 1e-6:
                raise ValueError("no price step in the market's record")
            status = str(md.get("status") or "")
            got = {"at": self.clock(), "step": step,
                   "least": to_num(md.get("minimumTradeQty")) or 0.01,
                   "open": not md.get("closed") and status in ("", "MARKET_STATUS_OPEN")}
            self.markets[slug] = got
            return got
        except Exception:  # noqa: BLE001 — the recorder's own reading stands in, or the tap is refused
            step = self.near.step(slug)
            if not step:
                raise
            return {"at": 0.0, "step": step, "least": 0.01, "open": True}

    def _levels(self, slug: str) -> tuple[list, list]:
        """The recorder's live book; the public one when the feed is not sure."""
        try:
            got = self.near.book(slug)
        except Exception:  # noqa: BLE001 — the recorder is busy: the public book stands in
            got = None
        if got is None:
            b = self.client.book(slug, priority=True)
            got = (list(b.bids), list(b.asks))
        return got

    def _look(self, slug: str) -> Look:
        """All that decides what an order does, read now. His orders BEFORE
        his position: a fill between the two reads then counts against
        him, never as shares he could sell twice."""
        m = self._market(slug)
        bids, asks = self._levels(slug)
        mine = self.client.open_orders()
        p = self.client.positions().get(slug) or {}
        net = to_num(p["netPositionDecimal"] if p.get("netPositionDecimal") is not None
                     else p.get("netPosition"))
        return Look(m["step"], m["least"], m["open"], bids, asks, mine, float(net or 0.0))

    # -- what the order is -------------------------------------------------------
    def _plan(self, slug: str, side: str, price: float, qty: float, look: Look) -> Plan:
        bid = side == "bid"
        own, other = (look.bids, look.asks) if bid else (look.asks, look.bids)
        if not look.open:
            return Plan(stop="The exchange does not have this market open.")
        if price < look.step - EPS or price > 1.0 - look.step + EPS:
            return Plan(stop=f"The price must be {cents(look.step)} to {cents(1.0 - look.step)} in this market.")
        if qty < look.least - EPS:
            return Plan(stop=f"The smallest order in this market is {shares(look.least)}.")
        if other and (price >= other[0][0] - EPS if bid else price <= other[0][0] + EPS):
            word = "ask" if bid else "bid"
            return Plan(stop=f"{'A bid' if bid else 'An ask'} at {cents(price)} would trade at once, because the "
                             f"best {word} is {cents(other[0][0])}. This page only places orders that rest.")

        # what it does: closes what he holds, when that much is free, else opens
        plan = Plan()
        opening, closing = (BUY_LONG, SELL_SHORT) if bid else (BUY_SHORT, SELL_LONG)
        held = max(-look.net, 0.0) if bid else max(look.net, 0.0)
        # each order on this side that does not clearly open something counts
        # as offering what he holds: with a doubt, fewer shares are free
        offers = [o for o in look.mine if o["market"] == slug and o["side"] == ("BUY" if bid else "SELL")
                  and o["intent"] != opening]
        offered = sum(o["size"] for o in offers)
        leaving = [o for o in offers if self._leaving(o["id"])]
        free = held - offered
        if held > EPS and qty <= free + EPS:
            plan.kind = closing
        elif held > EPS and leaving and qty <= free + sum(o["size"] for o in leaving) + EPS:
            o = leaving[0]
            return Plan(stop=f"Your cancel is not complete: the exchange still lists your order for "
                             f"{shares(o['size'])} at {cents(o['price'])}. Try again in one minute.")
        else:
            plan.kind = opening
            plan.cost = (price if bid else 1.0 - price) * qty
        n, amount = shares(qty), usd(price * qty)
        plan.does = {
            BUY_LONG: f"If all of it fills, you buy {n} for {amount}.",
            BUY_SHORT: f"If all of it fills, you sell {n} that you do not hold (a short). "
                       f"It takes up to {usd(plan.cost)} of your money.",
            SELL_LONG: f"If all of it fills, you sell {count(qty)} of your {shares(held)} for {amount}.",
            SELL_SHORT: f"If all of it fills, you buy back {count(qty)} of the {shares(held)} that you are "
                        f"short, for {amount}."}[plan.kind]

        # what he must see before he taps
        if held > EPS and plan.kind != closing:
            have = f"You are short {shares(held)} here" if bid else f"You hold {shares(held)} here"
            plan.notes.append(f"{have}. To {'buy back' if bid else 'sell'} only these, use {shares(free)} or less."
                              if free > EPS else
                              f"{have}, and your other {'bids' if bid else 'asks'} already cover all of them.")
        empty = [word for word, levels in (("bids", look.bids), ("asks", look.asks)) if not levels]
        if empty:
            plan.notes.append(f"There are no {' and no '.join(empty)} in this market now. Check your price.")
        else:
            better = price - own[0][0] if bid else own[0][0] - price
            if better > FAR + EPS:
                plan.notes.append(f"Check your price: it is {cents(better)} better than the best {side} "
                                  f"({cents(own[0][0])}).")
        same = sum(o["size"] for o in look.mine
                   if o["market"] == slug and o["side"] == ("BUY" if bid else "SELL")
                   and abs(o["price"] - price) < EPS and not self._leaving(o["id"]))
        if same > EPS:
            plan.notes.append(f"You already have {'a bid' if bid else 'an ask'} for {shares(same)} at this price.")
        return plan

    def _reward(self, slug: str, side: str, price: float, qty: float) -> tuple[str, str]:
        """The reward in one line (the average over time, his choice of
        2026-12-21), and why, when the order would earn nothing now."""
        try:
            e = self.near.estimate(slug, side, price, qty)
        except Exception:  # noqa: BLE001 — information, never a gate
            e = None
        if e is None:
            return "", ""
        if not e.get("program"):
            return "This market has no reward program now.", ""
        if e.get("avg") is not None:
            m = e["min"]
            span = "6 hours" if m >= 330 else f"{m / 60:.1f} hours" if m >= 90 else f"{m:.0f} min"
            line = f"Reward estimate: ${e['avg']:,.4f} a day, the average of the last {span}."
        else:
            line = f"Reward estimate: ${e['now']:,.4f} a day on the book now."
        return line, "" if e["now"] > 0 or not e.get("why") else f"It earns nothing now: {e['why']}."

    # -- his taps ------------------------------------------------------------------
    def review(self, slug, side, price_cents, qty) -> dict:
        slug, side = str(slug or "").strip(), str(side or "").strip().lower()
        c, q = number(price_cents), number(qty)
        if side not in ("bid", "ask"):
            return no("Choose bid or ask.")
        if c is None:
            return no("Type the price in cents, with digits and a point only.")
        if q is None:
            return no("Type the number of shares, with digits and a point only.")
        if is_econ(slug) or not self.allowed(slug):
            return no("This page does not place orders in this market.")
        if not 0.0 < c < 100.0:
            return no("The price must be more than 0¢ and less than 100¢.")
        q = math.floor(q * 100 + 1e-6) / 100          # never more than he typed
        if q > QTY_MAX:
            return no(f"The most for one order is {shares(QTY_MAX)}.")
        try:
            look = self._look(slug)
        except Exception as e:  # noqa: BLE001 — nothing is guessed: he tries again
            return no(unread(e))
        price = snap_price(c / 100.0, look.step, "BUY" if side == "bid" else "SELL")
        plan = self._plan(slug, side, price, q, look)
        if plan.stop:
            return no(plan.stop)
        notes = list(plan.notes)
        if abs(price - c / 100.0) > EPS:
            notes.insert(0, f"The price step of this market is {cents(look.step)}, so the price is now {cents(price)}.")
        if plan.cost > 0:
            try:
                power = self.client.buying_power()
            except Exception:  # noqa: BLE001 — information, never a gate
                power = None
            if power is not None and plan.cost > power + 0.005:
                notes.append(f"It takes more than your buying power ({usd(power)}). The exchange can cut the "
                             f"order or refuse it.")
        try:
            ago = self.near.changed_ago(slug)
        except Exception:  # noqa: BLE001
            ago = None
        if ago is not None:
            notes.append(f"An order of yours here filled or left {ago:.0f} seconds ago. The exchange can be late "
                         f"with your position.")
        reward, why = self._reward(slug, side, price, q)
        if why:
            notes.append(why)
        ticket = secrets.token_urlsafe(16)
        with self.lock:
            for old in [k for k, t in self.tickets.items() if not t.busy]:
                if len(self.tickets) < TICKETS_KEEP:
                    break
                del self.tickets[old]                 # the oldest first
            self.tickets[ticket] = Ticket(self.clock(), {"slug": slug, "side": side, "price": price,
                                                         "qty": q, "kind": plan.kind})
        group, name = label(slug)
        return {"ok": True, "state": "review", "ticket": ticket, "good_s": TICKET_S, "slug": slug,
                "market": f"{name} ({group})", "side": side, "price": price, "qty": q,
                "title": title_of(side, price, q),
                "lines": [x for x in (plan.does, reward) if x], "notes": notes}

    def place(self, ticket) -> dict:
        with self.lock:
            t = self.tickets.get(str(ticket or ""))
            if t is None:
                # the server started again since the review. Another copy of
                # it can have taken this very tap, so nothing is claimed here
                return {"ok": False, "state": "no_ticket",
                        "note": "The server does not have this review any more. Look at My orders, then review "
                                "the order again."}
            if t.answer is not None:
                return t.answer                       # the same tap again: the same answer
            if t.busy:
                return {"ok": False, "state": "sending", "note": "The order is on its way to the exchange."}
            if self.clock() - t.at > TICKET_S:
                return {**no("The review is more than 3 minutes old." + NOTHING_SENT + " Review the order again."),
                        "final": True}
            if self.sending:
                return {"ok": False, "state": "wait", "note": "Another order is on its way. Wait for its answer." + NOTHING_SENT}
            t.busy = self.sending = True
        o = t.order
        answer = {"ok": False, "state": "unknown", "id": "", "note": self._unclear()}
        try:
            answer = self._send(o)
        except Exception as e:  # noqa: BLE001 — after a fault nobody knows: the side is held, and he is told
            self.holds[(o["slug"], o["side"])] = self.clock()
            self.say(f"order tap: fault {type(e).__name__}")
        finally:
            # "final": this answer is about this ticket, for certain. Any
            # other answer to a repeated tap says nothing about the first
            answer = {**answer, "final": True}
            with self.lock:
                t.answer, t.busy, self.sending = answer, False, False
        self.say(f"order tap: {title_of(o['side'], o['price'], o['qty'])} in {o['slug']}: {answer['state']}")
        self._tell(lambda: self.near.tapped(o["slug"], o["side"], o["price"], o["qty"], answer["note"])
                   if answer["state"] != "placed" else None)
        self._tell(self.near.changed)
        return answer

    def cancel(self, order_id) -> dict:
        oid = str(order_id or "").strip()
        slug = ""
        try:
            slug = self.near.market_of(oid) if oid else ""
        except Exception:  # noqa: BLE001 — the open list knows it too
            pass
        if oid and not slug:
            try:
                slug = next((o["market"] for o in self.client.open_orders() if o["id"] == oid), "")
            except Exception as e:  # noqa: BLE001
                return no(unread(e))
        if not slug:
            return no("That order is not on your open list. It filled, or it was cancelled before.")
        self.client.last.sent, self.client.last.error = False, None
        r = self.desk.cancel(oid, slug, initiator="owner")
        if r.ok:
            self._tell(lambda: self.near.cancel_sent(oid))
        gone = self._gone(oid)
        self._tell(self.near.changed)
        self.say(f"order tap: cancel in {slug}: {'taken' if r.ok else 'not taken'}, {'off the list' if gone else 'still listed'}")
        if r.ok:
            return {"ok": True, "state": "cancelled" if gone else "cancel_sent",
                    "note": "Cancelled." if gone else "The exchange took the cancel, but it still lists the order. "
                                                      "Look again in one minute."}
        err = self.client.last.error
        if gone:
            return {"ok": True, "state": "gone", "note": "The order is not on your open list any more."}
        if getattr(err, "status", None):
            return no(refusal(err, "the cancel") + " The order still rests.")
        return {"ok": False, "state": "unknown", "note": "The exchange gave no clear answer to the cancel, and it still "
                                                         "lists the order. Look again in one minute."}

    def handle(self, op: str, body: dict) -> dict:
        """One order call of the page (recorder/live.py checked who asks)."""
        if op == "review":
            return self.review(body.get("slug"), body.get("side"), body.get("price"), body.get("qty"))
        if op == "place":
            return self.place(body.get("ticket"))
        if op == "cancel":
            return self.cancel(body.get("id"))
        return no("There is no such action.")

    # -- sending -------------------------------------------------------------------
    @staticmethod
    def _tell(fn) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 — the page's own records never change an answer
            pass

    @staticmethod
    def _unclear() -> str:
        return ("The exchange gave no clear answer. The order can still appear. Look at My orders in one minute, "
                "before you place it again.")

    def _send(self, o: dict) -> dict:
        slug, side, price, qty = o["slug"], o["side"], o["price"], o["qty"]
        key, buy = (slug, side), side == "bid"
        held_ago = self.clock() - self.holds.get(key, -HOLD_S)
        if held_ago < HOLD_S:
            return no(f"The last order on this side got no clear answer {held_ago:.0f} seconds ago. Wait one minute, "
                      f"then look at My orders.{NOTHING_SENT}")
        try:
            look = self._look(slug)
        except Exception as e:  # noqa: BLE001
            return no(unread(e))
        plan = self._plan(slug, side, price, qty, look)
        if plan.stop:
            return no(plan.stop + NOTHING_SENT)
        if plan.kind != o["kind"]:
            return no("Your position or your orders changed after the review." + NOTHING_SENT + " Review the order again.")
        before = {x["id"] for x in look.mine}
        last = self.client.last
        last.sent, last.error = False, None
        self.at_hand[slug] = Book(tuple(look.bids), tuple(look.asks), look.step, self.clock())
        r = None
        try:
            r = self.desk.place_resting(slug, "BUY" if buy else "SELL", price, qty, intent=plan.kind,
                                        initiator="owner")
        except Exception as e:  # noqa: BLE001 — an answer that cannot be read is not a refusal
            last.error = e
        finally:
            self.at_hand.pop(slug, None)
        title = title_of(side, price, qty)
        if r is not None and r.ok:
            return {"ok": True, "state": "placed", "id": r.order_id, "note": f"Placed: {title}. It rests in the book."}
        if not last.sent:
            return no(f"{r.note if r is not None else 'The order was not sent'}.{NOTHING_SENT}")
        if r is not None and r.order_id:
            return self._settle(key, r.order_id, qty, float(r.resting_qty or 0.0))
        status = getattr(last.error, "status", None)
        if status is not None and 400 <= status < 500 and status != 408:
            return no(refusal(last.error, "the order") + " Nothing rests.")
        landed = self._landed(slug, buy, price, before)
        if landed is not None:
            return {"ok": True, "state": "placed", "id": landed["id"],
                    "note": f"The exchange gave no clear answer, but the order rests: "
                            f"{title_of(side, landed['price'], landed['size'])}."}
        self.holds[key] = self.clock()
        return {"ok": False, "state": "unknown", "id": "", "note": self._unclear()}

    def _settle(self, key: tuple, oid: str, qty: float, resting: float) -> dict:
        """The exchange took the order, but the open list does not show all
        of it: cut to the money, filled already, or thrown out."""
        filled = self._filled(oid)
        if resting > EPS:
            why = (f"{shares(filled)} filled." if filled else
                   "The exchange cut it, usually to the money that you have." if filled is not None else
                   "The exchange cut it, or a part of it filled.")
            return {"ok": True, "state": "part", "id": oid,
                    "note": f"Placed, but only {count(resting)} of {shares(qty)} rest. {why}"}
        if filled:
            return {"ok": True, "state": "filled", "id": oid,
                    "note": f"Placed, and {'all of it' if filled >= qty - 0.005 else shares(filled)} filled already."}
        try:
            state = self.client.order_state(oid)
        except Exception:  # noqa: BLE001
            state = ""
        if state.endswith(("REJECTED", "CANCELED", "CANCELLED", "EXPIRED")):
            return {**no("The exchange took the order and then removed it. The usual causes: the order would trade "
                         "at once, or there is not enough money for it. Nothing rests."), "id": oid}
        self.holds[key] = self.clock()
        return {"ok": False, "state": "unknown", "id": oid, "note": self._unclear()}

    def _landed(self, slug: str, buy: bool, price: float, before: set) -> dict | None:
        """After a lost answer: an order of his at this price, on this
        side, that was not there before. The list shows a new order some
        seconds late, so it is read for LOOK_S."""
        end, wait = self.clock() + LOOK_S, 1.0
        while True:
            try:
                for o in self.client.open_orders():
                    if (o["market"] == slug and o["side"] == ("BUY" if buy else "SELL")
                            and abs(o["price"] - price) < EPS and o["id"] not in before):
                        return o
            except Exception:  # noqa: BLE001 — read again until the time is up
                pass
            if self.clock() >= end:
                return None
            self.sleep(wait)
            wait = min(wait * 2, 4.0)

    def _gone(self, oid: str) -> bool:
        """The order is off the open list, read for up to GONE_S."""
        end, wait = self.clock() + GONE_S, 0.5
        while True:
            try:
                if all(o["id"] != oid for o in self.client.open_orders()):
                    return True
            except Exception:  # noqa: BLE001
                pass
            if self.clock() >= end:
                return False
            self.sleep(wait)
            wait = min(wait * 2, 4.0)

    def _filled(self, oid: str) -> float | None:
        """Shares of this order on the exchange's own trade record; None
        when the record could not be read (lite/app.py reads it so)."""
        try:
            rows = self.client.recent_trades(limit=50)
        except Exception:  # noqa: BLE001
            return None
        got = 0.0
        for a in rows:
            for k in ("passiveExecution", "aggressorExecution"):
                ex = (a.get("trade") or {}).get(k) or {}
                if str((ex.get("order") or {}).get("id") or "") == oid:
                    got += to_num(ex.get("lastShares"))
        return round(got, 2)
