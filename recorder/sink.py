"""Where the record goes: lines into files, files into a store.

The container's disk is wiped on every deploy and restart, so a file is
only safe once it has left the machine. The store is the owner's private
repository when the settings name one (recorder/private.py), else a branch
of the GitHub repository (the token the app already holds), kept apart from
main so the record never mixes with code and never moves the `deploy`
branch. A file that cannot be uploaded waits in memory and is tried
again at the next cut; if the wait grows past SPOOL_MAX_BYTES the oldest
file is dropped and the loss is written into the status file — a hole
that is known about, never a silent one.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import time

from .core import FORMAT_VERSION, encode

GH_API = "https://api.github.com"
SPOOL_MAX_BYTES = 40 * 1024 * 1024
README = ("# Recorder data\n\nBook changes and trades written by recorder/ "
          "(see recorder/README.md on main). One gzip file per period under "
          "rec/<date>/; status.json is the recorder's last report.\n")


def stamp(ts: float) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ts))


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class Chunk:
    """One file being written. Opens with a header line, then whatever is
    added; `cut` closes it with a trailer and returns (path, gzip bytes)."""

    def __init__(self, boot: str, seq: int, start: float, markets: int):
        self.boot, self.seq, self.start = boot, seq, start
        self.parts: list[bytes] = [encode({
            "t": "h", "v": FORMAT_VERSION, "boot": boot, "seq": seq,
            "start": iso(start), "markets": markets})]
        self.lines = 0
        self.raw_bytes = len(self.parts[0])

    def add(self, lines) -> None:
        for line in lines:
            data = encode(line)
            self.parts.append(data)
            self.lines += 1
            self.raw_bytes += len(data)

    def path(self) -> str:
        day = time.strftime("%Y-%m-%d", time.gmtime(self.start))
        return f"rec/{day}/{stamp(self.start)}-{self.boot}-{self.seq:05d}.jsonl.gz"

    def cut(self, end: float, counts: dict) -> tuple[str, bytes]:
        self.parts.append(encode({"t": "z", "end": iso(end), "lines": self.lines,
                                  "counts": counts}))
        return self.path(), gzip.compress(b"".join(self.parts), compresslevel=6, mtime=0)


class LocalStore:
    """Files in a folder — for tests and for running with no token. With
    `keep_s`, files older than that are taken off the disk again: nobody
    reads them there, and the disk of a small server is not large."""

    def __init__(self, root: str, keep_s: float = 0.0):
        self.root, self.keep_s = root, keep_s
        self.note = f"local folder {root}"

    def put(self, path: str, data: bytes) -> None:
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        tmp = full + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, full)
        if self.keep_s:
            self._tidy(time.time() - self.keep_s)

    def _tidy(self, before: float) -> None:
        for folder, _dirs, names in os.walk(os.path.join(self.root, "rec"), topdown=False):
            for name in names:
                full = os.path.join(folder, name)
                try:
                    if os.path.getmtime(full) < before:
                        os.remove(full)
                except OSError:
                    continue
            if folder != os.path.join(self.root, "rec"):
                try:
                    os.rmdir(folder)          # only an empty one goes
                except OSError:
                    continue

    def put_status(self, status: dict) -> None:
        self.put("status.json", json.dumps(status, indent=1).encode())


class GitHubStore:
    """Files on one branch through the contents API."""

    def __init__(self, repo: str, token: str, branch: str, session=None):
        import requests
        self.repo, self.token, self.branch = repo, token, branch
        self.s = session or requests.Session()
        self.note = f"{repo} branch {branch}"
        self._branch_ok = False
        self._status_sha: str | None = None

    def _hdr(self) -> dict:
        return {"Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"}

    def _url(self, tail: str) -> str:
        return f"{GH_API}/repos/{self.repo}/{tail}"

    def _call(self, method: str, tail: str, body: dict | None = None, timeout: float = 60):
        return self.s.request(method, self._url(tail), headers=self._hdr(),
                              json=body, timeout=timeout)

    def ensure_branch(self) -> None:
        """The data branch, made once if it is not there: a branch with
        its own empty history, so it carries no code; if the token may
        not build one that way, a branch from main's head instead."""
        if self._branch_ok:
            return
        r = self._call("GET", f"git/ref/heads/{self.branch}")
        if r.status_code == 200:
            self._branch_ok = True
            return
        if r.status_code != 404:
            raise RuntimeError(f"branch check: HTTP {r.status_code} {(r.text or '')[:120]}")
        sha = None
        try:
            blob = self._call("POST", "git/blobs", {"content": README, "encoding": "utf-8"})
            tree = self._call("POST", "git/trees", {"tree": [{
                "path": "README.md", "mode": "100644", "type": "blob",
                "sha": blob.json()["sha"]}]})
            commit = self._call("POST", "git/commits", {
                "message": "Recorder data branch", "tree": tree.json()["sha"],
                "parents": []})
            sha = commit.json()["sha"]
        except (KeyError, ValueError):
            sha = None
        if not sha:
            head = self._call("GET", "git/ref/heads/main")
            if head.status_code != 200:
                raise RuntimeError(f"cannot make branch {self.branch}: main unreadable "
                                   f"(HTTP {head.status_code})")
            sha = head.json()["object"]["sha"]
        made = self._call("POST", "git/refs", {"ref": f"refs/heads/{self.branch}", "sha": sha})
        if made.status_code not in (201, 422):       # 422: someone made it meanwhile
            raise RuntimeError(f"cannot make branch {self.branch}: HTTP {made.status_code} "
                               f"{(made.text or '')[:120]}")
        self._branch_ok = True

    def put(self, path: str, data: bytes) -> None:
        self.ensure_branch()
        body = {"message": f"rec {path.rsplit('/', 1)[-1]} [skip ci]",
                "content": base64.b64encode(data).decode(), "branch": self.branch}
        r = self._call("PUT", f"contents/{path}", body, timeout=120)
        if r.status_code == 422 and "sha" in (r.text or ""):
            return                                    # already there: a retry of a success
        if r.status_code >= 300:
            raise RuntimeError(f"upload {path}: HTTP {r.status_code} {(r.text or '')[:120]}")

    def put_status(self, status: dict) -> None:
        self.ensure_branch()
        for attempt in (0, 1):
            if self._status_sha is None:
                r = self._call("GET", f"contents/status.json?ref={self.branch}")
                if r.status_code == 200:
                    self._status_sha = r.json().get("sha")
            body = {"message": "recorder status [skip ci]", "branch": self.branch,
                    "content": base64.b64encode(
                        json.dumps(status, indent=1).encode()).decode()}
            if self._status_sha:
                body["sha"] = self._status_sha
            r = self._call("PUT", "contents/status.json", body)
            if r.status_code < 300:
                self._status_sha = (r.json().get("content") or {}).get("sha")
                return
            self._status_sha = None                   # stale sha: read it again once
            if attempt:
                raise RuntimeError(f"status: HTTP {r.status_code} {(r.text or '')[:120]}")


class Spool:
    """Files waiting for the store, oldest first."""

    def __init__(self, store, max_bytes: int = SPOOL_MAX_BYTES):
        self.store = store
        self.max_bytes = max_bytes
        self.waiting: list[tuple[str, bytes]] = []
        self.uploaded = 0
        self.uploaded_bytes = 0
        self.lost: list[str] = []
        self.last_ok = ""
        self.last_ok_at = 0.0
        self.last_error = ""

    def add(self, path: str, data: bytes) -> None:
        self.waiting.append((path, data))
        while sum(len(d) for _p, d in self.waiting) > self.max_bytes and len(self.waiting) > 1:
            gone, _data = self.waiting.pop(0)
            self.lost.append(gone)
            del self.lost[:-50]

    def drain(self) -> int:
        """Upload what waits, in order; stop at the first failure so the
        order of the record is kept. Returns how many went."""
        sent = 0
        while self.waiting:
            path, data = self.waiting[0]
            try:
                self.store.put(path, data)
            except Exception as e:  # noqa: BLE001 — kept and tried again
                self.last_error = f"{type(e).__name__}: {e}"[:200]
                break
            self.waiting.pop(0)
            self.uploaded += 1
            self.uploaded_bytes += len(data)
            self.last_ok, self.last_ok_at = path, time.time()
            sent += 1
        return sent

    def report(self) -> dict:
        return {"store": getattr(self.store, "note", ""),
                "files_uploaded": self.uploaded,
                "bytes_uploaded": self.uploaded_bytes,
                "files_waiting": len(self.waiting),
                "bytes_waiting": sum(len(d) for _p, d in self.waiting),
                "files_lost": len(self.lost), "lost_sample": self.lost[-5:],
                "last_file": self.last_ok, "last_file_ms": int(self.last_ok_at * 1000), "last_error": self.last_error}
