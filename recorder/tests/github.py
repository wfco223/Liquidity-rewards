"""A stand-in for GitHub, as recorder/private.py meets it: one repository
with files, and a key that may or may not read and write there. It answers
as the real one does in the cases that count: 401 for a wrong key, 404 for a
repository that the key does not cover, 403 for a key that may only read, 409
for a repository with nothing in it and for a file that changed meanwhile, 422
for a file that is there already.

It is used as the `session` of the store. No test reaches the real GitHub."""

import base64
import hashlib
import json as js
from urllib.parse import urlparse


class Answer:
    def __init__(self, code: int, j=None, content: bytes = b"", ends: str = ""):
        self.status_code = code
        self.content = content or (js.dumps(j).encode() if j is not None else b"")
        self.text = self.content.decode("utf-8", "replace")
        self.headers = {"github-authentication-token-expiration": ends} if ends else {}
        self._j = j

    def json(self):
        return js.loads(self.content)


class GitHub:
    def __init__(self, repo="o/data", key="tok", private=True, empty=False, writes=True):
        self.repo, self.key, self.private, self.empty, self.writes = repo, key, private, empty, writes
        self.files: dict[str, bytes] = {}
        self.history: list[tuple[str, bytes]] = []      # every write, in order
        self.calls: list[tuple[str, str]] = []
        self.ends = ""
        self.size = 10
        self.down = 0                                    # this many next calls get no answer
        self.meanwhile = None                            # called once, right before the next write
        self.wrong_place: list[str] = []                 # calls to another address than GitHub's

    @staticmethod
    def sha(data: bytes) -> str:
        return hashlib.sha1(data).hexdigest()

    def session(self):
        """What takes the place of requests.Session()."""
        return self

    def request(self, method, url, headers=None, json=None, timeout=None):
        u = urlparse(url)
        if (u.scheme, u.hostname) != ("https", "api.github.com"):
            self.wrong_place.append(url)
            raise AssertionError(f"another address: {u.hostname}")
        if self.down > 0:
            self.down -= 1
            raise ConnectionError("no answer")
        self.calls.append((method, u.path + (f"?{u.query}" if u.query else "")))
        if headers.get("Authorization") != f"Bearer {self.key}":
            return Answer(401, {"message": "Bad credentials"})
        base = f"/repos/{self.repo}"
        if u.path != base and not u.path.startswith(base + "/") or u.path.endswith("/"):
            return Answer(404, {"message": "Not Found"}, ends=self.ends)
        tail = u.path[len(base):].lstrip("/")
        if not tail:
            return Answer(200, {"private": self.private, "default_branch": "main", "size": self.size}, ends=self.ends)
        if tail == "git/ref/heads/main":
            return Answer(409, {"message": "Git Repository is empty."}) if self.empty else Answer(200, {"object": {"sha": "x"}})
        assert tail == "contents" or tail.startswith("contents/"), tail
        path = tail[len("contents"):].lstrip("/")
        return self._read(path, u.query, headers) if method == "GET" else self._write(path, json)

    def _read(self, path, query, headers):
        assert query == "ref=main", query
        if path in self.files:
            data = self.files[path]
            if headers["Accept"] == "application/vnd.github.raw+json":
                return Answer(200, None, data)
            return Answer(200, {"path": path, "sha": self.sha(data)})
        there = {}
        for p, data in self.files.items():
            if not path or p.startswith(path + "/"):
                rest = p[len(path) + 1:] if path else p
                name = rest.split("/", 1)[0]
                full = f"{path}/{name}" if path else name
                there[full] = {"name": name, "path": full, "type": "dir" if "/" in rest else "file",
                               "sha": self.sha(data), "download_url": f"https://raw.githubusercontent.com/{full}?token=t"}
        return Answer(200, sorted(there.values(), key=lambda x: x["path"])) if there else Answer(404, {"message": "Not Found"})

    def _write(self, path, j):
        if self.meanwhile:
            then, self.meanwhile = self.meanwhile, None
            then()
        if not self.writes:
            return Answer(403, {"message": "Resource not accessible by personal access token"})
        if self.empty and "branch" in j:
            return Answer(404, {"message": "Branch main not found"})
        if path in self.files:
            if "sha" not in j:
                return Answer(422, {"message": "Invalid request.\n\n\"sha\" wasn't supplied."})
            if j["sha"] != self.sha(self.files[path]):
                return Answer(409, {"message": f"{path} does not match {j['sha']}"})
        data = base64.b64decode(j["content"])
        assert "[skip ci]" in j["message"] or path == "README.md"
        assert j["committer"]["email"].endswith(".invalid")
        self.empty = False
        self.files[path] = data
        self.history.append((path, data))
        return Answer(201, {"content": {"path": path, "sha": self.sha(data)}})
