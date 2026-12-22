"""The measured totals across a deploy: the old copy of the server hands
them to the new one (owner, 2026-12-21: "You can't just write them to
some backup file or something?" ... "Yes").

A deploy starts a new container with an empty disk, so the file the
tracker keeps (recorder/mine.py) is gone. The account's orders are
private and never go to GitHub. But at a deploy the platform starts the
new copy while the old one still serves the page's address, and sends
the address to the new copy only once it answers. So, before the new
copy opens its own port, it asks the page's address for the kept state:
the old copy answers.

    old copy    GET /live/handover.json   answers only a signed request
    new copy    asks once at start, only when its own disk had nothing

The page key itself is never sent. The request carries a time and a
signature made with the key (HMAC-SHA256); the old copy checks both, and
a signature older than two minutes is refused. So an address typed wrong
in the settings gets no key, only a signature that is soon void.

It covers a deploy. It does not cover a crash or a platform restart with
no old copy to ask; then the totals start again, as before. Nothing here
places, changes or cancels anything: one GET between two copies of one
server.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlparse

PATH = "/live/handover.json"
HEADER = "x-handover"
MAX_AGE_S = 120.0
MAX_BYTES = 4 * 1024 * 1024


def sign(password: str, ts: float) -> str:
    stamp = str(int(ts))
    mac = hmac.new(password.encode(), f"handover|{stamp}".encode(), hashlib.sha256).hexdigest()
    return f"{stamp}.{mac}"


def check(password: str, given: str, now: float) -> bool:
    if not password or not given or "." not in given:
        return False
    stamp, _, mac = given.partition(".")
    if not stamp.isdigit() or abs(now - int(stamp)) > MAX_AGE_S:
        return False
    want = sign(password, int(stamp)).partition(".")[2]
    return hmac.compare_digest(mac.encode(), want.encode())


def address(url: str) -> str | None:
    """The page's own address as the owner typed it: https only (plain
    http only for this machine, which the tests use). None when it is
    not usable."""
    u = urlparse((url or "").strip())
    if not u.hostname or u.username or u.password:
        return None
    local = u.hostname in ("127.0.0.1", "localhost")
    if u.scheme != "https" and not (u.scheme == "http" and local):
        return None
    return f"{u.scheme}://{u.netloc}{PATH}"


def fetch(url: str, password: str, now: float | None = None, session=None,
          timeout: float = 8.0) -> tuple[dict | None, str]:
    """Ask the old copy once. Returns (state, note): the state when the
    old copy answered with one, else None and why."""
    target = address(url)
    if target is None:
        return None, "the page address in the settings is not an https address"
    if not password:
        return None, "no page key is set"
    if session is None:
        import requests
        session = requests.Session()
    try:
        r = session.get(target, headers={"X-Handover": sign(password, time.time() if now is None else now),
                                         "Accept": "application/json"},
                        timeout=timeout, allow_redirects=False)
    except Exception as e:  # noqa: BLE001 — no old copy to ask is the usual case after a crash
        return None, f"no answer from the old copy ({type(e).__name__})"
    if r.status_code == 404:
        return None, "the old copy has no handover (an older version, or its orders are off)"
    if r.status_code != 200:
        return None, f"the old copy answered HTTP {r.status_code}"
    if len(r.content) > MAX_BYTES:
        return None, "the answer is larger than expected"
    try:
        j = json.loads(r.content)
    except ValueError:
        return None, "the answer is not a state"
    if not isinstance(j, dict) or not isinstance(j.get("state"), dict):
        return None, "the answer is not a state"
    return j, ""
