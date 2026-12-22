#!/usr/bin/env python3
"""Runs 1.0 and 2.0 side by side in the one container (one $5 app —
owner's decision, no second subscription).

1.0's monitor keeps the public HTTP port and stays the front door; its
/v2/* route forwards to the 2.0 process on localhost. 2.0 runs
read-only — it has no code path to an order endpoint in this phase.

A child that exits is restarted with backoff (5s doubling to 60s,
reset after ten healthy minutes). SIGTERM stops both and exits, so
platform redeploys stay clean. 2.0 is skipped, with a line saying so,
when V2_ENABLED=0 or the exchange keys are missing — 1.0 alone must
keep working no matter what.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HEALTHY_RESET_S = 600.0
BACKOFF_MIN_S, BACKOFF_MAX_S = 5.0, 60.0
# how long a child gets to exit after the stop is passed on before it is
# killed. 3.0 saves its whole state and uploads it on SIGTERM (fix D);
# at 15 s that save never landed — the deploys of 09-22 22:48Z and 09-23
# 21:05Z both booted from an older periodic save (owner, 2026-09-24
# "Yes, ship it": 45 s)
STOP_WAIT_S = 45.0


def children() -> dict[str, list[str]]:
    procs = {}
    if os.environ.get("V1_ENABLED", "0") == "0":
        # RETIRED by default (owner, 2026-08-21: "get the important bits of
        # 1.0 ported over so we can kill it"). 3.0 is the front door now.
        # Set V1_ENABLED=1 to resurrect the old monitor and its /map.
        print("launcher: 1.0 retired — V1_ENABLED=1 resurrects it", flush=True)
    else:
        procs["1.0"] = [sys.executable, "-u",
                        os.path.join(HERE, "live", "monitor.py")]
    if os.environ.get("V2_ENABLED", "0") == "0":
        # RETIRED by default (owner, 2026-08-21: "go ahead and start the
        # ports") — 3.0 carries the payout watcher now. Set V2_ENABLED=1
        # to resurrect the seats engine and its pages.
        print("launcher: 2.0 retired — V2_ENABLED=1 resurrects it", flush=True)
    elif not (os.environ.get("POLYMARKET_KEY_ID") and os.environ.get("POLYMARKET_SECRET_KEY")):
        print("launcher: 2.0 skipped — exchange keys not set", flush=True)
    else:
        procs["2.0"] = [sys.executable, "-u", "-m", "v2.main"]
    if os.environ.get("V3_ENABLED", "1") == "0":
        print("launcher: 3.0 disabled by V3_ENABLED=0", flush=True)
    elif app_choice() == "recorder":
        # the recorder alone (owner, 2026-12-20): no trading app at all;
        # the recorder serves its live page on $PORT (recorder/live.py)
        print("launcher: recorder only — no trading app started", flush=True)
    elif not (os.environ.get("POLYMARKET_KEY_ID") and os.environ.get("POLYMARKET_SECRET_KEY")):
        print("launcher: 3.0 skipped — exchange keys not set", flush=True)
    elif app_choice() == "lite":
        # the simple app in 3.0's place (owner, 2026-10-04: "scale wayyy
        # back"). Exactly one of the two runs: both serve $PORT.
        print("launcher: the simple app (lite) — 3.0 not started", flush=True)
        procs["lite"] = [sys.executable, "-u", "-m", "lite.main"]
    else:
        procs["3.0"] = [sys.executable, "-u", "-m", "v3.main"]
    if recorder_wanted():
        # the market recorder (owner, 2026-12-20): its own process, so a
        # fault in it cannot touch the app. It only reads by itself; an order
        # from its page is a tap of the owner (recorder/orders.py)
        print("launcher: the recorder — market data", flush=True)
        procs["recorder"] = [sys.executable, "-u", "-m", "recorder.main"]
    return procs


def recorder_wanted() -> bool:
    """RECORDER=1|0 in the environment wins; otherwise the recorder runs
    when the marker file recorder/ACTIVE ships in the image. Either way
    it needs the exchange keys (the market feed requires one). Turning
    it off is deleting that one file on main and deploying."""
    want = os.environ.get("RECORDER", "").strip()
    if want == "0":
        return False
    if os.environ.get("APP", "").strip().lower() == "recorder":
        # the recorder is the one program: it starts even with no keys,
        # so its page can answer and say that the keys are missing
        return True
    if not (os.environ.get("POLYMARKET_KEY_ID") and os.environ.get("POLYMARKET_SECRET_KEY")):
        return False
    return want == "1" or os.path.exists(os.path.join(HERE, "recorder", "ACTIVE"))


def app_choice() -> str:
    """Which app serves the page: APP=lite|v3|recorder in the environment
    wins; otherwise the simple app when the marker file lite/ACTIVE ships
    in the image, else 3.0. Switching back is deleting that one file on
    main and deploying. APP=recorder starts neither: the recorder is
    then the one program and serves its own live page."""
    want = os.environ.get("APP", "").strip().lower()
    if want in ("lite", "v3", "recorder"):
        return want
    return "lite" if os.path.exists(os.path.join(HERE, "lite", "ACTIVE")) else "v3"


def main() -> int:
    cmds = children()
    procs: dict[str, subprocess.Popen] = {}
    started: dict[str, float] = {}
    backoff: dict[str, float] = {n: BACKOFF_MIN_S for n in cmds}
    stopping = False

    def stop(signum, frame):  # noqa: ARG001
        nonlocal stopping
        stopping = True
        for p in procs.values():
            if p.poll() is None:
                p.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def start(name: str) -> None:
        print(f"launcher: starting {name}", flush=True)
        procs[name] = subprocess.Popen(cmds[name], cwd=HERE)
        started[name] = time.time()

    for name in cmds:
        start(name)

    while not stopping:
        time.sleep(5)
        for name, p in list(procs.items()):
            if p.poll() is None:
                if time.time() - started[name] > HEALTHY_RESET_S:
                    backoff[name] = BACKOFF_MIN_S
                continue
            print(f"launcher: {name} exited with {p.returncode}; "
                  f"restarting in {backoff[name]:.0f}s", flush=True)
            # how it ended, for the next boot to report (2026-09-08: the
            # app restarted every 12-35 minutes with nobody deploying;
            # -9 is the platform's kill, -15 a stop, 1 a crash)
            try:
                import json
                with open(os.environ.get("V3_EXIT_PATH",
                                         os.path.join(HERE, "v3_last_exit.json")), "w") as f:
                    json.dump({"name": name, "returncode": p.returncode,
                               "at": time.time(),
                               "uptime_s": round(time.time() - started[name], 1)}, f)
            except OSError:
                pass
            time.sleep(backoff[name])
            backoff[name] = min(backoff[name] * 2, BACKOFF_MAX_S)
            if not stopping:
                start(name)

    deadline = time.time() + STOP_WAIT_S
    for p in procs.values():
        try:
            p.wait(timeout=max(deadline - time.time(), 0.1))
        except subprocess.TimeoutExpired:
            p.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
