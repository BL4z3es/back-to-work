"""HTTP API server. Standard library only.

The API is the agent-neutral core. Any agent or tool that can send HTTP
requests can use it. See docs/api.md.
"""

from __future__ import annotations

import collections
import json
import logging
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from . import __version__, oauth
from .mcp_http import PROTOCOLS, RemoteMcp
from .store import Store, ValidationError

log = logging.getLogger("back_to_work")

MAX_BODY_BYTES = 64 * 1024
MAX_WAIT_SECONDS = 30
MCP_ORIGINS = ("https://claude.ai", "https://claude.com")


class RateLimiter:
    """Sliding one-minute window per key."""

    def __init__(self):
        self._hits = collections.defaultdict(collections.deque)
        self._lock = threading.Lock()

    def allow(self, key, limit: int, window: float = 60.0) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True


class Settings:
    def __init__(self, room_posts_per_minute: int = 30, token_posts_per_minute: int = 60,
                 retention_days: int = 30):
        self.room_posts_per_minute = room_posts_per_minute
        self.token_posts_per_minute = token_posts_per_minute
        self.retention_days = retention_days


class App:
    def __init__(self, store: Store, settings: Optional[Settings] = None):
        self.store = store
        self.settings = settings or Settings()
        self.limiter = RateLimiter()
        self.oauth = oauth.OAuth(store)
        self.mcp = RemoteMcp(self)

    def post_limited(self, who: dict, room: str) -> Optional[str]:
        """Count one post. Return an error text if a limit is reached."""
        s = self.settings
        if not self.limiter.allow(("token", who["id"]), s.token_posts_per_minute):
            return "too many posts from this token; wait a minute"
        if not self.limiter.allow(("room", who["account"], room), s.room_posts_per_minute):
            return "too many posts in this room; wait a minute"
        return None


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _int(q: dict, name: str, default=None, lo=None, hi=None):
    v = q.get(name, [None])[0]
    if v in (None, ""):
        return default
    try:
        n = int(v)
    except ValueError:
        raise HttpError(400, f"'{name}' must be an integer")
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _str(q: dict, name: str, required=False):
    v = q.get(name, [None])[0]
    if required and not v:
        raise HttpError(400, f"'{name}' is required")
    return v or None


class Handler(BaseHTTPRequestHandler):
    server_version = f"back-to-work/{__version__}"
    protocol_version = "HTTP/1.1"
    app: App  # set by make_server

    # ---- plumbing ------------------------------------------------------

    def log_message(self, fmt, *args):
        # Never log headers or bodies: they may hold tokens or content.
        log.info("%s %s", self.address_string(), fmt % args)

    def _send(self, status: int, payload: dict):
        self._send_raw(status, {"Content-Type": "application/json", "Cache-Control": "no-store"},
                       json.dumps(payload).encode())

    def _send_raw(self, status: int, headers: dict, data: bytes = b""):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        if not self._body_done:
            # An unread body would be taken for the next request on this
            # connection. Behind a proxy that can be another client's.
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _raw_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise HttpError(411, "send Content-Length")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:
            raise HttpError(400, "bad Content-Length")
        if n > MAX_BODY_BYTES:
            raise HttpError(413, "request body too large")
        raw = self.rfile.read(n) if n else b""
        self._body_done = True
        return raw

    def _body(self) -> dict:
        raw = self._raw_body()
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise HttpError(400, "body must be JSON")
        if not isinstance(data, dict):
            raise HttpError(400, "body must be a JSON object")
        return data

    def _bearer(self) -> str:
        h = self.headers.get("Authorization", "")
        return h[7:].strip() if h.lower().startswith("bearer ") else ""

    def _auth(self) -> dict:
        who = self.app.store.authenticate(self._bearer())
        if not who:
            raise HttpError(401, "missing or invalid token")
        return who

    def _dispatch(self, method: str):
        self._body_done = (not self.headers.get("Transfer-Encoding")
                           and self.headers.get("Content-Length", "0") == "0")
        try:
            parts = urlsplit(self.path)
            if parts.path in oauth.PATHS:
                # The consent page posts from a browser. No cookie or other
                # stored login is used, so any origin is safe here.
                return self._send_raw(*self.app.oauth.handle(
                    method, parts.path, parts.query, self.headers, self._raw_body()))
            if parts.path == "/mcp":
                return self._mcp(method)
            if self.headers.get("Origin"):
                # Browsers are not clients of this API. This blocks
                # cross-site requests to a server on localhost.
                raise HttpError(403, "browser requests are not allowed")
            q = parse_qs(parts.query)
            route = ROUTES.get((method, parts.path))
            if route is None:
                m = re.fullmatch(r"/v1/messages/(\d+)", parts.path)
                if m and method == "GET":
                    return self._send(200, self.get_message(int(m.group(1))))
                raise HttpError(404, "not found")
            return self._send(200, route(self, q))
        except HttpError as e:
            self._send(e.status, {"error": e.message})
        except ValidationError as e:
            self._send(400, {"error": str(e)})
        except Exception:  # pragma: no cover
            log.exception("internal error")
            self._send(500, {"error": "internal error"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _mcp(self, method: str):
        """Remote MCP (mcp_http.py). Takes a back-to-work token or an OAuth one."""
        raw = self._raw_body()
        origin = self.headers.get("Origin")
        if origin and origin not in MCP_ORIGINS:
            raise HttpError(403, "browser requests are not allowed")
        token = self._bearer()
        who = self.app.oauth.access(token, self.headers)
        if not who:
            who = self.app.store.authenticate(token)
            if who:
                who["session"] = f"mcp-token-{who['id']}"
        head = {"Content-Type": "application/json", "Cache-Control": "no-store"}
        if not who:
            return self._send_raw(401, {**head, "WWW-Authenticate": oauth.challenge(self.headers)},
                                  b'{"error": "missing or invalid token"}')
        if method != "POST":
            # No event stream and no sessions: this endpoint only answers calls.
            return self._send_raw(405, {**head, "Allow": "POST"}, b'{"error": "use POST"}')
        version = self.headers.get("MCP-Protocol-Version")
        if version and version not in PROTOCOLS:
            raise HttpError(400, "unsupported MCP-Protocol-Version")
        status, reply = self.app.mcp.handle(who, raw)
        if reply is None:
            return self._send_raw(status, {"Cache-Control": "no-store"})
        self._send(status, reply)

    # ---- endpoints -----------------------------------------------------

    def health(self, q):
        return {"ok": True, "version": __version__}

    def whoami(self, q):
        who = self._auth()
        return {"name": who["name"], "account": who["account"], "version": __version__}

    def post_message(self, q):
        who = self._auth()
        body = self._body()
        fields = Store.validate(body)
        limited = self.app.post_limited(who, fields["room"])
        if limited:
            raise HttpError(429, limited)
        return self.app.store.add_message(who["account"], who["id"], body)

    def list_messages(self, q):
        who = self._auth()
        room = _str(q, "room", required=True)
        msgs = self.app.store.query(
            who["account"], room,
            after=_int(q, "after"),
            limit=_int(q, "limit", 20, 1, 200),
            branch=_str(q, "branch"),
            exclude_session=_str(q, "exclude_session"),
            live=bool(_int(q, "live", 0)),
            newest=bool(_int(q, "newest", 1)),
            bodies=bool(_int(q, "bodies", 0)),
        )
        return {"messages": msgs, "last_id": self.app.store.last_id(who["account"], room)}

    def get_message(self, message_id: int):
        who = self._auth()
        m = self.app.store.get_message(who["account"], message_id)
        if not m:
            raise HttpError(404, "message not found")
        return m

    def wait(self, q):
        """Long poll: return when matching messages exist, or at timeout."""
        who = self._auth()
        room = _str(q, "room", required=True)
        after = _int(q, "after", 0, 0)
        timeout = _int(q, "timeout", 20, 0, MAX_WAIT_SECONDS)
        exclude = _str(q, "exclude_session")
        live = bool(_int(q, "live", 1))
        deadline = time.monotonic() + timeout
        store = self.app.store
        while True:
            msgs = store.query(who["account"], room, after=after, limit=20,
                               exclude_session=exclude, live=live, newest=False)
            last = store.last_id(who["account"], room)
            if msgs or time.monotonic() >= deadline:
                return {"messages": msgs, "last_id": last}
            with store.new_message:
                store.new_message.wait(min(5.0, max(0.0, deadline - time.monotonic())))

    def rooms(self, q):
        who = self._auth()
        return {"rooms": self.app.store.rooms(who["account"])}

    def hot_files(self, q):
        who = self._auth()
        room = _str(q, "room", required=True)
        paths = q.get("path", [])
        return {"files": self.app.store.hot_files(
            who["account"], room, paths, since_seconds=_int(q, "since", 86400, 0, 30 * 86400),
            exclude_session=_str(q, "exclude_session"),
        )}

    def get_cursor(self, q):
        who = self._auth()
        return {"last_id": self.app.store.get_cursor(
            who["account"], who["id"], _str(q, "room", True), _str(q, "key", True))}

    def put_cursor(self, q):
        who = self._auth()
        b = self._body()
        try:
            last_id = int(b.get("last_id"))
        except (TypeError, ValueError):
            raise HttpError(400, "'last_id' must be an integer")
        return {"last_id": self.app.store.put_cursor(
            who["account"], who["id"], b.get("room") or "", b.get("key") or "", last_id)}


ROUTES = {
    ("GET", "/v1/health"): Handler.health,
    ("GET", "/v1/whoami"): Handler.whoami,
    ("POST", "/v1/messages"): Handler.post_message,
    ("GET", "/v1/messages"): Handler.list_messages,
    ("GET", "/v1/wait"): Handler.wait,
    ("GET", "/v1/rooms"): Handler.rooms,
    ("GET", "/v1/hot-files"): Handler.hot_files,
    ("GET", "/v1/cursors"): Handler.get_cursor,
    ("PUT", "/v1/cursors"): Handler.put_cursor,
}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(store: Store, host: str = "127.0.0.1", port: int = 8787,
                settings: Optional[Settings] = None) -> Server:
    app = App(store, settings)
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = Server((host, port), handler)
    srv.app = app

    def purge_loop():
        while True:
            try:
                n = store.purge(app.settings.retention_days)
                if n:
                    log.info("purged %d old messages", n)
                store.oauth_prune(time.time(), oauth.ABANDONED_AFTER)
            except Exception:  # pragma: no cover
                log.exception("purge failed")
            time.sleep(3600)

    threading.Thread(target=purge_loop, daemon=True).start()
    return srv
