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

A MOVE (the Recommended tab, 2026-12-22) is a review and a place too: an
order of his, the same shares at another price. The new order goes first,
and the old one is cancelled only when the new one rests, all of it. For
an order that takes shares out it is the other way round: the old one goes
first, because shares that are offered two times can be sold two times.

The orders go through v3/orders.py, this repository's one way to the
order endpoints, so its rails hold: post-only (an order rests or is
refused, it never trades on arrival), good-till-cancelled, the price
sent as text, never through the other side, 0.1c to 99.9c, confirmed on
the open list by the order's id, and never the exchange's change-order
call, which has destroyed orders.

ONE ORDER TRADES AT ONCE: "Sell now" (for a short, "Buy back now") on the
Shares tab (owner, 2026-12-21: "a quick option on its own tab for shares
I own for doing what is best with it"). It is the rail of the sweep that
he approved on 2026-09-14, and no more than that: his tap only, only
shares that he has, never a price worse than the best one of the other
people, and what that best order does not take rests at the same price.
It is refused while an order of his own is in its way (the exchange does
not let him trade with himself).

What this file adds:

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
from dataclasses import dataclass, field, replace

from v3.api import GATEWAY, TRADE_API, Client, to_num
from v3.intents import BUY_LONG, BUY_SHORT, SELL_LONG, SELL_SHORT
from v3.orders import QTY_MAX, OrderDesk, is_vpn_refusal, snap_price
from v3.scoring import Book

from . import negrisk
from .live import label
from .mine import fills_of
from .shares import QTY_EPS, TAKER_FEE, taker_fee
from .spots import pair_of
from .terms import is_econ
from .words import cents, count, shares, usd

EPS = 1e-9
TICKET_S = 180.0              # a review is good for this long
TICKETS_KEEP = 40
HOLD_S = 60.0                 # after a placement with no clear answer
LOOK_S = 10.0                 # how long the open list is looked at for it
DEAL_S = 10.0                 # how long the trade record is looked at for a trade at once
GONE_S = 8.0                  # how long a cancelled order is waited out
LEAVING_S = 600.0             # the list can show a cancelled order for minutes
READ_S, READ_TRIES = 8.0, 2   # a person waits: short reads, tried twice
SEND_S = 15.0                 # the exchange's time to answer an order call
MARKET_S = 600.0              # its record of a market is used again this long
FAR = 0.01                    # more than 1c better than the best price: say so
NUMBER = re.compile(r"^([0-9]{1,9}(\.[0-9]{0,8})?|\.[0-9]{1,8})$")
NOTHING_SENT = " Nothing was sent."


# -- words ---------------------------------------------------------------------

def negative_words(neg: dict) -> str:
    """What the fill takes when only one of the event can win."""
    take = neg["take"]
    return "Negative risk: only one outcome here can win, so a fill " + (
        f"takes about {usd(take)} of your free money, not {usd(neg['alone'])}." if take >= 0.005 else
        f"gives about {usd(-take)} back to you." if take <= -0.005 else "takes none of your free money.")


def title_of(side: str, price: float, qty: float) -> str:
    return f"{'Bid' if side == 'bid' else 'Ask'} {shares(qty)} at {cents(price)}"


def now_title(side: str, price: float, qty: float) -> str:
    return f"{'Buy back' if side == 'bid' else 'Sell'} {shares(qty)} now at {cents(price)}"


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
    fee: float = TAKER_FEE
    other: float = 0.0            # what he has of the other party, in a race of two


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
    price: float = 0.0            # a trade at once: the price and the shares, as they are now
    qty: float = 0.0


class Orders:
    """`near` is the running recorder as a tap may ask it (main.TapSide):
    watched(), book(slug), step(slug), estimate(slug, side, price, qty),
    market_of(order_id), changed_ago(slug), cancel_sent(order_id),
    tapped(slug, side, price, qty, note), paid(slug), changed()."""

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
                   "fee": TAKER_FEE if md.get("feeCoefficient") is None else to_num(md["feeCoefficient"]),
                   "open": not md.get("closed") and status in ("", "MARKET_STATUS_OPEN")}
            self.markets[slug] = got
            return got
        except Exception:  # noqa: BLE001 — the recorder's own reading stands in, or the tap is refused
            step = self.near.step(slug)
            if not step:
                raise
            return {"at": 0.0, "step": step, "least": 0.01, "fee": TAKER_FEE, "open": True}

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
        positions = self.client.positions()

        def net(slug: str | None) -> float:
            p = positions.get(slug) or {}
            return float(to_num(p["netPositionDecimal"] if p.get("netPositionDecimal") is not None
                                else p.get("netPosition")) or 0.0)
        return Look(m["step"], m["least"], m["open"], bids, asks, mine, net(slug), m["fee"], net(pair_of(slug)))

    # -- what the order is -------------------------------------------------------
    @staticmethod
    def _held(slug: str, side: str, look: Look) -> tuple[float, list]:
        """The shares that an order on `side` can take out, and his orders
        that already offer them. Each order there that does not clearly open
        something counts as one: with a doubt, fewer shares are free."""
        bid = side == "bid"
        return (max(-look.net, 0.0) if bid else max(look.net, 0.0),
                [o for o in look.mine if o["market"] == slug and o["side"] == ("BUY" if bid else "SELL")
                 and o["intent"] != (BUY_LONG if bid else BUY_SHORT)])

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
        held, offers = self._held(slug, side, look)
        leaving = [o for o in offers if self._leaving(o["id"])]
        free = held - sum(o["size"] for o in offers)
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

        if plan.kind == BUY_SHORT and look.other < -EPS:
            plan.does += " " + self._locks(slug, price, min(qty, -look.other))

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

    def _locks(self, slug: str, price: float, n: float) -> str:
        """An ask that makes him short both parties of a race: at most one
        of them can win, so the two prices together are his."""
        try:
            paid = self.near.paid(pair_of(slug))
        except Exception:  # noqa: BLE001 — information, never a gate
            paid = None
        text = f"You are short {shares(n)} of the other party too, and at most one party can win"
        if paid is None:
            return text + "."
        keeps = (paid + price - 1.0) * n
        return f"{text}: the two together {'lock in a gain' if keeps >= 0 else 'lock in a loss'} of {usd(abs(keeps))}."

    def _plan_now(self, slug: str, side: str, qty: float, look: Look) -> Plan:
        """He trades shares that he has, at once, with the best order of
        the other people: at its price, and no more than it takes. An ask
        sells what he holds, a bid buys back what he is short."""
        bid = side == "bid"
        do, word = ("buy back", "ask") if bid else ("sell", "bid")
        held, offers = self._held(slug, side, look)
        if not look.open:
            return Plan(stop="The exchange does not have this market open.")
        if held < 0.005:
            return Plan(stop=f"You have no shares here to {do} now.")
        if qty > held - sum(o["size"] for o in offers) + EPS:
            if not offers:
                return Plan(stop=f"You have only {shares(held)} here now. Look at the Shares tab again.")
            o = offers[0]
            return Plan(stop=("Your cancel is not complete: the exchange still lists" if self._leaving(o["id"]) else
                              "These shares are in") + f" your {side} for {shares(o['size'])} at {cents(o['price'])}. "
                             + ("Try again in one minute." if self._leaving(o["id"]) else "Cancel it first."))
        own = [o for o in look.mine if o["market"] == slug and o["side"] == ("SELL" if bid else "BUY")
               and not self._leaving(o["id"])]
        others = [(p, q - sum(o["size"] for o in own if abs(o["price"] - p) < EPS))
                  for p, q in (look.asks if bid else look.bids)]
        others = [x for x in others if x[1] >= 0.01 - EPS]
        if not others:
            return Plan(stop=f"There is no {word} of another person in this market now.")
        price, size = others[0]
        way = [o for o in own if (o["price"] <= price + EPS if bid else o["price"] >= price - EPS)]
        if way:
            return Plan(stop=f"Your own {word} for {shares(way[0]['size'])} at {cents(way[0]['price'])} is in the way: "
                             f"you cannot trade with yourself. Cancel it first.")
        n = min(qty, math.floor(size * 100 + 1e-6) / 100)
        if n < look.least - EPS:
            return Plan(stop=f"The smallest order in this market is {shares(look.least)}.")
        plan = Plan(kind=SELL_SHORT if bid else SELL_LONG, price=price, qty=n)
        amount, fee = price * n, taker_fee(price, n, look.fee)
        plan.does = (f"You pay {usd(amount)} and a fee of about {usd(fee)}." if bid else
                     f"You get about {usd(amount - fee)}: {usd(amount)} less a fee of about {usd(fee)}.")
        if n < qty - EPS:
            plan.notes.append(f"The best {word} takes only {shares(n)} of your {shares(qty)} now.")
        rests = sum(o["size"] for o in look.mine if bid and o["market"] == pair_of(slug) and o["side"] == "SELL"
                    and not self._leaving(o["id"]))
        if rests:
            plan.notes.append(f"Your ask for {shares(rests)} on the other party still rests. Cancel it too, or it "
                              f"makes you short there.")
        return plan

    def _reward(self, slug: str, side: str, price: float, qty: float, off: tuple = ()) -> tuple[str, str]:
        """The reward in one line (the average over time, his choice of
        2026-12-21), and why, when the order would earn nothing now. `off`:
        the order of his (its price, its shares) in whose place it goes."""
        try:
            e = self.near.estimate(slug, side, price, qty, *off)
        except Exception:  # noqa: BLE001 — information, never a gate
            e = None
        if e is None:
            return "", ""
        if not e.get("program"):
            return "This market has no reward program now.", ""
        if e.get("holds"):                            # an order that only fills a side up (recorder/drops.py)
            return (f"It is far behind the best price, so it {'almost never' if e['rare'] else 'seldom'} fills, and it earns almost "
                    f"nothing itself. Its shares count for the {count(e['target'])} that the {side} side must have."), ""
        first = e.get("expect", e["now"])
        if e.get("avg") is not None:
            m = e["min"]
            span = "6 hours" if m >= 330 else f"{m / 60:.1f} hours" if m >= 90 else f"{m:.0f} min"
            line = (f"Reward estimate: ${first:,.4f} a day for the first 24 hours. The book now: ${e['now']:,.4f}. "
                    f"The average of the last {span}: ${e['avg']:,.4f}.")
        else:
            line = f"Reward estimate: ${first:,.4f} a day for the first 24 hours. The book now: ${e['now']:,.4f}."
        return line, "" if e["now"] > 0 or not e.get("why") else f"It earns nothing now: {e['why']}."

    # -- his taps ------------------------------------------------------------------
    def review_now(self, slug, side, qty) -> dict:
        """The review of a trade at once: shares that he has, at the best
        price of the other people."""
        slug, side, q = str(slug or "").strip(), str(side or "").strip().lower(), number(qty)
        if side not in ("bid", "ask") or q is None:
            return no("Choose the shares on the Shares tab.")
        if is_econ(slug) or not self.allowed(slug):
            return no("This page does not place orders in this market.")
        q = math.floor(q * 100 + 1e-6) / 100
        if q > QTY_MAX:
            return no(f"The most for one order is {shares(QTY_MAX)}.")
        try:
            look = self._look(slug)
        except Exception as e:  # noqa: BLE001
            return no(unread(e))
        plan = self._plan_now(slug, side, q, look)
        if plan.stop:
            return no(plan.stop)
        try:
            paid = self.near.paid(slug)
        except Exception:  # noqa: BLE001 — information, never a gate
            paid = None
        lines = [plan.does]
        if paid is not None:
            net = (paid - plan.price if side == "bid" else plan.price - paid) * plan.qty - taker_fee(
                plan.price, plan.qty, look.fee)
            lines.append(f"Against your price of {cents(paid)}: {'−' if net < 0 else '+'}{usd(abs(net))}.")
        return {**self._ticket(slug, side, plan.price, plan.qty, plan.kind, True),
                "title": now_title(side, plan.price, plan.qty), "go": "Buy back now" if side == "bid" else "Sell now",
                "lines": lines, "notes": [*plan.notes, "This order trades at once."]}

    def _ticket(self, slug: str, side: str, price: float, qty: float, kind: str, now: bool, **move) -> dict:
        ticket = secrets.token_urlsafe(16)
        with self.lock:
            for old in [k for k, t in self.tickets.items() if not t.busy]:
                if len(self.tickets) < TICKETS_KEEP:
                    break
                del self.tickets[old]                 # the oldest first
            self.tickets[ticket] = Ticket(self.clock(), {"slug": slug, "side": side, "price": price, "qty": qty,
                                                         "kind": kind, "now": now, **move})
        group, name = label(slug)
        return {"ok": True, "state": "review", "ticket": ticket, "good_s": TICKET_S, "slug": slug,
                "market": f"{name} ({group})", "side": side, "price": price, "qty": qty}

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
        reward, more = self._more(slug, side, price, q, plan)
        return {**self._ticket(slug, side, price, q, plan.kind, False), "title": title_of(side, price, q),
                "go": "Place order", "lines": [x for x in (plan.does, reward) if x], "notes": notes + more}

    def _more(self, slug: str, side: str, price: float, qty: float, plan: Plan, off: tuple = ()) -> tuple[str, list]:
        """The reward line, and what else he must see: his money, a late
        position, and why the order earns nothing."""
        notes = []
        if plan.cost > 0:
            try:
                neg = self.near.negative(slug, side, price, qty)
                if negrisk.matters(neg):
                    plan.does += " " + negative_words(neg)
            except Exception:  # noqa: BLE001 — information, never a gate
                pass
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
        reward, why = self._reward(slug, side, price, qty, off)
        return reward, notes + ([why] if why else [])

    def review_move(self, order_id, price_cents) -> dict:
        """The review of a move: an order of his that rests, the same
        shares at another price."""
        oid, c = str(order_id or "").strip(), number(price_cents)
        if c is None or not 0.0 < c < 100.0:
            return no("The price must be more than 0¢ and less than 100¢.")
        try:
            slug = self._slug_of(oid)
            if slug and (is_econ(slug) or not self.allowed(slug)):
                return no("This page does not place orders in this market.")
            look = self._look(slug) if slug else None
        except Exception as e:  # noqa: BLE001
            return no(unread(e))
        old = next((o for o in look.mine if o["id"] == oid), None) if look else None
        if old is None or self._leaving(oid):
            return no("That order is not on your open list. It filled, or it was cancelled before.")
        side, qty = "bid" if old["side"] == "BUY" else "ask", old["size"]
        price = snap_price(c / 100.0, look.step, old["side"])
        if abs(price - old["price"]) < EPS:
            return no(f"The order is at {cents(price)} already.")
        plan = self._plan(slug, side, price, qty, self._without(look, old))
        if plan.stop:
            return no(plan.stop)
        reward, more = self._more(slug, side, price, qty, plan, (old["price"], qty))
        order = ("The new order goes first. The old one is cancelled when the new one rests." if plan.kind in (BUY_LONG, BUY_SHORT) else
                 "The old order is cancelled first, so that your shares are never offered two times. Then the new one goes.")
        return {**self._ticket(slug, side, price, qty, plan.kind, False, move=oid, was=old["price"]),
                "title": f"Move the {side} for {shares(qty)} from {cents(old['price'])} to {cents(price)}",
                "go": "Move order", "lines": [x for x in (reward, plan.does, order) if x], "notes": plan.notes + more}

    @staticmethod
    def _without(look: Look, old: dict) -> Look:
        """What was read, as it is without this order of his."""
        key = "bids" if old["side"] == "BUY" else "asks"
        left = [(p, q - (old["size"] if abs(p - old["price"]) < EPS else 0.0)) for p, q in getattr(look, key)]
        return replace(look, mine=[o for o in look.mine if o["id"] != old["id"]], **{key: [x for x in left if x[1] >= QTY_EPS]})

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
        title = (now_title if o["now"] else title_of)(o["side"], o["price"], o["qty"])
        self.say(f"order tap: {'move to ' if o.get('move') else ''}{title} in {o['slug']}: {answer['state']}")
        # one that rests shows itself in his list, and a trade at once in the trade record
        self._tell(lambda: self.near.tapped(o["slug"], o["side"], o["price"], o["qty"], answer["note"])
                   if not (answer["state"] in ("placed", "moved") or o["now"] and answer["ok"]) else None)
        self._tell(self.near.changed)
        return answer

    def _slug_of(self, oid: str) -> str:
        """The market of an order of his; "" when it is not on the open list."""
        try:
            slug = self.near.market_of(oid) if oid else ""
        except Exception:  # noqa: BLE001 — the open list knows it too
            slug = ""
        return slug or (next((o["market"] for o in self.client.open_orders() if o["id"] == oid), "") if oid else "")

    def cancel(self, order_id) -> dict:
        oid = str(order_id or "").strip()
        try:
            slug = self._slug_of(oid)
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
        if op == "review" and body.get("now") is True:
            return self.review_now(body.get("slug"), body.get("side"), body.get("qty"))
        if op == "review" and body.get("move"):
            return self.review_move(body.get("move"), body.get("price"))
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
        held_ago = self.clock() - self.holds.get((slug, side), -HOLD_S)
        if held_ago < HOLD_S:
            return no(f"The last order on this side got no clear answer {held_ago:.0f} seconds ago. Wait one minute, "
                      f"then look at My orders.{NOTHING_SENT}")
        try:
            look = self._look(slug)
        except Exception as e:  # noqa: BLE001
            return no(unread(e))
        if o["now"]:
            return self._send_now(o, look)
        if o.get("move"):
            return self._send_move(o, look)
        plan = self._plan(slug, side, price, qty, look)
        if plan.stop:
            return no(plan.stop + NOTHING_SENT)
        if plan.kind != o["kind"]:
            return no("Your position or your orders changed after the review." + NOTHING_SENT + " Review the order again.")
        return self._rest(slug, side, price, qty, plan.kind, look, " Nothing rests.")

    def _rest(self, slug: str, side: str, price: float, qty: float, kind: str, look: Look, none: str) -> dict:
        """Place one order that rests, and find out what became of it.
        `none`: what a refusal says at its end."""
        key, buy = (slug, side), side == "bid"
        before = {x["id"] for x in look.mine}
        last = self.client.last
        last.sent, last.error = False, None
        self.at_hand[slug] = Book(tuple(look.bids), tuple(look.asks), look.step, self.clock())
        r = None
        try:
            r = self.desk.place_resting(slug, "BUY" if buy else "SELL", price, qty, intent=kind,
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
            return no(refusal(last.error, "the order") + none)
        landed = self._landed(slug, buy, price, before)
        if landed is not None:
            return {"ok": True, "state": "placed", "id": landed["id"],
                    "note": f"The exchange gave no clear answer, but the order rests: "
                            f"{title_of(side, landed['price'], landed['size'])}."}
        self.holds[key] = self.clock()
        return {"ok": False, "state": "unknown", "id": "", "note": self._unclear()}

    def _send_move(self, o: dict, look: Look) -> dict:
        """The same shares at another price, and never the exchange's own
        change-order call. First what he read must still be so."""
        slug, side, price, qty, oid = o["slug"], o["side"], o["price"], o["qty"], o["move"]
        old = next((x for x in look.mine if x["id"] == oid), None)
        if old is None or self._leaving(oid):
            return no(f"The old order is not on your open list any more: it filled, or it was cancelled.{NOTHING_SENT}")
        if abs(old["size"] - qty) >= QTY_EPS or abs(old["price"] - o["was"]) > EPS:
            return no(f"A part of the old order filled after the review.{NOTHING_SENT} Look at it again.")
        rest = self._without(look, old)
        plan = self._plan(slug, side, price, qty, rest)
        if plan.stop:
            return no(plan.stop + NOTHING_SENT)
        if plan.kind != o["kind"]:
            return no(f"Your position or your orders changed after the review.{NOTHING_SENT} Look at it again.")
        if plan.kind in (SELL_LONG, SELL_SHORT):
            return self._move_shares(o)
        got = self._rest(slug, side, price, qty, plan.kind, look, " The old order still rests.")
        if got["state"] == "part" and not got.get("filled"):
            # cut to his money: not the order that he read, so it comes off and the old one stays
            back, cut = self.cancel(got["id"]), f"The exchange cut the new order to {shares(got['rests'])}, usually to the money that you have."
            if back["ok"]:
                return no(f"{cut} It is cancelled again, and the old order still rests.")
            return {"ok": False, "state": "unknown", "id": got["id"],
                    "note": f"{cut} It could not be cancelled again, so both orders can rest now. Look at My orders."}
        if not got["ok"]:
            return got if got["state"] == "refused" else {**got, "note": got["note"] + " The old order was not cancelled."}
        return self._moved(got, self.cancel(oid), title_of(side, price, qty))

    @staticmethod
    def _moved(got: dict, off: dict, title: str) -> dict:
        """The new order is in: what became of the old one."""
        new = f"The new order is in: {title}." if got["state"] == "placed" else got["note"]
        if off["state"] == "cancelled":
            return {"ok": True, "state": "moved", "id": got["id"],
                    "note": f"Moved: {title}. The old order is cancelled." if got["state"] == "placed" else f"{new} The old order is cancelled."}
        if off["state"] == "gone":
            return {"ok": True, "state": "part", "id": got["id"],
                    "note": f"{new} The old order was not on the list any more: it can have filled. Look at the Shares tab."}
        if off["state"] == "cancel_sent":
            return {"ok": True, "state": "cancel_sent", "id": got["id"],
                    "note": f"{new} The exchange took the cancel of the old one, but it still lists it. Look again in one minute."}
        return {"ok": False, "state": "unknown", "id": got["id"],
                "note": f"{new} But the old order was not cancelled, so both can rest now. Cancel the old one on My orders."}

    def _move_shares(self, o: dict) -> dict:
        """The move of an order that takes shares out: the old one goes
        first. When a part of it filled on the way, nothing more is sent."""
        slug, side, price, qty, oid = o["slug"], o["side"], o["price"], o["qty"], o["move"]
        see, sent = " Look at the Shares tab.", " The new order was not sent."
        had = self._filled(oid)
        off = self.cancel(oid)
        if off["state"] == "cancel_sent":
            return {"ok": True, "state": "cancel_sent", "note": "The exchange took the cancel of the old order, but it still lists it."
                                                               f"{sent} Rest it from the Shares tab in one minute."}
        if not off["ok"]:
            return {**off, "note": off["note"] + sent}
        has = self._filled(oid)
        if off["state"] == "gone" or had is None or has is None or has >= had + QTY_EPS:
            return no(f"The old order is off your list, and a part of it can have filled.{sent}{see}")
        bare = " The old order is cancelled, so these shares have no order now." + see
        try:
            look = self._look(slug)
        except Exception:  # noqa: BLE001
            return no("The exchange could not be read again." + sent + bare)
        plan = self._plan(slug, side, price, qty, look)
        if plan.stop or plan.kind != o["kind"]:
            return no((plan.stop or "Your position changed.") + sent + bare)
        got = self._rest(slug, side, price, qty, plan.kind, look, "")
        return self._moved(got, off, title_of(side, price, qty)) if got["ok"] else {**got, "note": got["note"] + bare}

    def _send_now(self, o: dict, look: Look) -> dict:
        """The trade at once. He gets the price that he read or a better
        one, for all the shares that he read, or nothing is sent."""
        slug, side, price, qty = o["slug"], o["side"], o["price"], o["qty"]
        key, buy = (slug, side), side == "bid"
        word = "ask" if buy else "bid"
        plan = self._plan_now(slug, side, qty, look)
        if plan.stop:
            return no(plan.stop + NOTHING_SENT)
        if plan.price > price + EPS if buy else plan.price < price - EPS:
            return no(f"The best {word} is {cents(plan.price)} now, which is worse than you read.{NOTHING_SENT} "
                      f"Look at it again.")
        if plan.qty < qty - EPS:
            return no(f"The best {word} takes only {shares(plan.qty)} now.{NOTHING_SENT} Look at it again.")
        price = plan.price
        before, sent_ms = {x["id"] for x in look.mine}, int(self.clock() * 1000)
        last = self.client.last
        last.sent, last.error = False, None
        self.at_hand[slug] = Book(tuple(look.bids), tuple(look.asks), look.step, self.clock())
        r = None
        try:
            r = self.desk.place_resting(slug, "BUY" if buy else "SELL", price, qty, intent=plan.kind,
                                        initiator="owner", verify=False, taker="sweep")
        except Exception as e:  # noqa: BLE001 — an answer that cannot be read is not a refusal
            last.error = e
        finally:
            self.at_hand.pop(slug, None)
        if not last.sent:
            return no(f"{r.note if r is not None else 'The order was not sent'}.{NOTHING_SENT}")
        status = getattr(last.error, "status", None)
        if status is not None and 400 <= status < 500 and status != 408:
            return no(refusal(last.error, "the order") + " Nothing was traded.")
        oid = r.order_id if r is not None and r.ok else ""
        return self._dealt(key, oid, price, qty, before, sent_ms, r.filled if oid else None)

    def _dealt(self, key: tuple, oid: str, price: float, qty: float, before: set, sent_ms: int,
               said: float | None) -> dict:
        """What a trade at once did: the exchange's own answer, its trade
        record, and the open list for the part that rests. With no order
        id (a lost answer) it is found by the market, the side and the time."""
        (slug, side), buy = key, key[1] == "bid"
        did = "Bought back" if buy else "Sold"
        got, rests, state = said or 0.0, 0.0, ""
        end, wait = self.clock() + DEAL_S, 0.5
        while got < qty - 0.005 and got + rests < qty - 0.005:
            try:
                rows = fills_of(self.client.recent_trades(limit=50), {oid} if oid else ())
                got = max(got, sum(f["qty"] for f in rows if f["s"] == slug and f["side"] == side and (
                    f["id"] == oid if oid else f["taker"] and f["ms"] >= sent_ms - 5000)))
                rests = sum(x["size"] for x in self.client.open_orders()
                            if (x["id"] == oid if oid else x["id"] not in before and x["market"] == slug
                                and x["side"] == ("BUY" if buy else "SELL") and abs(x["price"] - price) < EPS))
            except Exception:  # noqa: BLE001 — read again until the time is up
                pass
            if got + rests >= qty - 0.005 or self.clock() >= end:
                break
            self.sleep(wait)
            wait = min(wait * 2, 3.0)
        got = round(got, 2)
        if got >= qty - 0.005:
            return {"ok": True, "state": "filled", "id": oid, "note": f"{did} {shares(qty)} at {cents(price)}."}
        if rests > EPS:
            return {"ok": True, "state": "part", "id": oid,
                    "note": (f"{did} {count(got)} of {shares(qty)} at {cents(price)}. " if got else
                             f"The best {'ask' if buy else 'bid'} was gone, so nothing traded at once. ")
                            + f"{shares(rests)} rest as {'a bid' if buy else 'an ask'} at {cents(price)}."}
        if got:
            return {"ok": True, "state": "part", "id": oid,
                    "note": f"{did} {count(got)} of {shares(qty)} at {cents(price)}. The exchange does not show the "
                            f"other part. Look at the Shares tab in one minute."}
        if oid:
            try:
                state = self.client.order_state(oid)
            except Exception:  # noqa: BLE001
                state = ""
        if state.endswith(("REJECTED", "CANCELED", "CANCELLED", "EXPIRED")):
            return {**no("The exchange took the order and then removed it. Nothing was traded."), "id": oid}
        self.holds[key] = self.clock()
        return {"ok": False, "state": "unknown", "id": oid,
                "note": "The exchange gave no clear answer. The trade can still show. Look at the Shares tab in one "
                        "minute, before you try again."}

    def _settle(self, key: tuple, oid: str, qty: float, resting: float) -> dict:
        """The exchange took the order, but the open list does not show all
        of it: cut to the money, filled already, or thrown out."""
        filled = self._filled(oid)
        if resting > EPS:
            why = (f"{shares(filled)} filled." if filled else
                   "The exchange cut it, usually to the money that you have." if filled is not None else
                   "The exchange cut it, or a part of it filled.")
            return {"ok": True, "state": "part", "id": oid, "rests": resting, "filled": filled,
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
