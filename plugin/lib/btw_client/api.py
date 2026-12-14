"""HTTP client for the back-to-work server."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterable, Optional

from . import VERSION


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


class Client:
    def __init__(self, url: str, token: str, timeout: float = 5.0):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _req(self, method: str, path: str, params: Optional[dict] = None,
             body: Optional[dict] = None, timeout: Optional[float] = None):
        url = self.url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            url += "?" + urllib.parse.urlencode(clean, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("User-Agent", f"back-to-work/{VERSION}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error", e.reason)
            except ValueError:
                msg = str(e.reason)
            raise ApiError(e.code, msg) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise ApiError(0, f"cannot reach server: {e}") from None

    def health(self):
        return self._req("GET", "/v1/health")

    def whoami(self):
        return self._req("GET", "/v1/whoami")

    def post_message(self, **fields):
        return self._req("POST", "/v1/messages", body=fields)

    def messages(self, room: str, after: Optional[int] = None, limit: int = 20,
                 branch: Optional[str] = None, exclude_session: Optional[str] = None,
                 live: bool = False, newest: bool = True, bodies: bool = False):
        return self._req("GET", "/v1/messages", params={
            "room": room, "after": after, "limit": limit, "branch": branch,
            "exclude_session": exclude_session, "live": int(live),
            "newest": int(newest), "bodies": int(bodies),
        })

    def message(self, message_id: int):
        return self._req("GET", f"/v1/messages/{int(message_id)}")

    def wait(self, room: str, after: int, exclude_session: Optional[str] = None,
             live: bool = True, timeout: int = 20):
        return self._req("GET", "/v1/wait", params={
            "room": room, "after": after, "exclude_session": exclude_session,
            "live": int(live), "timeout": timeout,
        }, timeout=timeout + 10)

    def rooms(self):
        return self._req("GET", "/v1/rooms")

    def hot_files(self, room: str, paths: Iterable[str], since: int = 86400,
                  exclude_session: Optional[str] = None):
        return self._req("GET", "/v1/hot-files", params={
            "room": room, "path": list(paths), "since": since,
            "exclude_session": exclude_session,
        })

    def get_cursor(self, room: str, key: str) -> Optional[int]:
        return self._req("GET", "/v1/cursors", params={"room": room, "key": key}).get("last_id")

    def put_cursor(self, room: str, key: str, last_id: int):
        return self._req("PUT", "/v1/cursors", body={"room": room, "key": key, "last_id": int(last_id)})
