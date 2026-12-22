"""SQLite storage for tokens, messages, and read cursors."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable, List, Optional

AGENT_KINDS = ("finding", "decision", "blocker")
AUTO_KINDS = ("commit", "session_summary")
ALL_KINDS = AGENT_KINDS + AUTO_KINDS

LIMITS = {
    "summary": 280,
    "body": 4096,
    "files": 50,
    "file_path": 300,
    "room": 200,
    "branch": 200,
    "session": 100,
    "key": 100,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    account TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_used_at REAL,
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    room TEXT NOT NULL,
    branch TEXT NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    body TEXT,
    files TEXT NOT NULL DEFAULT '[]',
    session TEXT,
    token_id INTEGER NOT NULL,
    caused_by_push INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_room ON messages (account, room, id);
CREATE TABLE IF NOT EXISTS message_files (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    account TEXT NOT NULL,
    room TEXT NOT NULL,
    path TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS message_files_path ON message_files (account, room, path, created_at);
CREATE TABLE IF NOT EXISTS cursors (
    account TEXT NOT NULL,
    token_id INTEGER NOT NULL,
    room TEXT NOT NULL,
    key TEXT NOT NULL,
    last_id INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (account, token_id, room, key)
);
CREATE TABLE IF NOT EXISTS oauth_clients (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    redirect_uris TEXT NOT NULL,
    secret_hash TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
    hash TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    client_id TEXT NOT NULL,
    grant_id TEXT NOT NULL,
    resource TEXT NOT NULL,
    token_id INTEGER NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL
);
"""


class ValidationError(ValueError):
    pass


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return "btw_" + secrets.token_urlsafe(32)


def _row_to_message(row: sqlite3.Row, bodies: bool) -> dict:
    m = {
        "id": row["id"],
        "room": row["room"],
        "branch": row["branch"],
        "kind": row["kind"],
        "summary": row["summary"],
        "files": json.loads(row["files"] or "[]"),
        "session": row["session"],
        "caused_by_push": bool(row["caused_by_push"]),
        "created_at": row["created_at"],
        "has_body": bool(row["body"]),
    }
    if bodies:
        m["body"] = row["body"]
    return m


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self._lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript(SCHEMA)
            self.db.commit()
        # Wakes long-poll waiters when a message is added.
        self.new_message = threading.Condition()

    def close(self):
        with self._lock:
            self.db.close()

    # ---- tokens -------------------------------------------------------

    def create_token(self, name: str, account: str = "default") -> str:
        name = (name or "").strip()[:100] or "agent"
        account = (account or "").strip()[:100] or "default"
        token = new_token()
        with self._lock:
            self.db.execute(
                "INSERT INTO tokens (name, account, token_hash, created_at) VALUES (?,?,?,?)",
                (name, account, hash_token(token), time.time()),
            )
            self.db.commit()
        return token

    def authenticate(self, token: str) -> Optional[dict]:
        if not token:
            return None
        with self._lock:
            row = self.db.execute(
                "SELECT id, name, account FROM tokens WHERE token_hash=? AND revoked_at IS NULL",
                (hash_token(token),),
            ).fetchone()
            if not row:
                return None
            self.db.execute("UPDATE tokens SET last_used_at=? WHERE id=?", (time.time(), row["id"]))
            self.db.commit()
        return {"id": row["id"], "name": row["name"], "account": row["account"]}

    def has_token(self, token: str) -> bool:
        with self._lock:
            return self.db.execute(
                "SELECT 1 FROM tokens WHERE token_hash=? AND revoked_at IS NULL", (hash_token(token),)
            ).fetchone() is not None

    def list_tokens(self) -> List[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, name, account, created_at, last_used_at, revoked_at FROM tokens ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def revoke_token(self, token_id: int) -> bool:
        with self._lock:
            cur = self.db.execute(
                "UPDATE tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (time.time(), token_id)
            )
            self.db.commit()
            return cur.rowcount > 0

    def touch_token(self, token_id: int) -> None:
        with self._lock:
            self.db.execute("UPDATE tokens SET last_used_at=? WHERE id=?", (time.time(), token_id))
            self.db.commit()

    # ---- OAuth (oauth.py) ---------------------------------------------

    def oauth_client(self, client_id: str) -> Optional[dict]:
        with self._lock:
            row = self.db.execute("SELECT * FROM oauth_clients WHERE id=?", (client_id,)).fetchone()
        return {**dict(row), "redirect_uris": json.loads(row["redirect_uris"])} if row else None

    def oauth_add_client(self, client_id: str, name: str, redirect_uris: List[str],
                         secret_hash: Optional[str], max_clients: int, grace: float) -> bool:
        """Add a client. When the table is full, drop the oldest one that never
        signed in, unless it is newer than `grace` seconds."""
        now = time.time()
        with self._lock:
            n = self.db.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0]
            if n >= max_clients:
                cur = self.db.execute(
                    "DELETE FROM oauth_clients WHERE id = (SELECT id FROM oauth_clients"
                    " WHERE created_at < ? AND id NOT IN (SELECT client_id FROM oauth_tokens)"
                    " ORDER BY created_at LIMIT 1)", (now - grace,))
                if not cur.rowcount:
                    return False
            self.db.execute("INSERT INTO oauth_clients VALUES (?,?,?,?,?)",
                            (client_id, name, json.dumps(redirect_uris), secret_hash, now))
            self.db.commit()
            return True

    def oauth_add_tokens(self, client_id: str, grant_id: str, resource: str, token_id: int,
                         rows: Iterable[tuple]) -> None:
        with self._lock:
            self.db.executemany(
                "INSERT INTO oauth_tokens (hash, kind, client_id, grant_id, resource, token_id,"
                " expires_at) VALUES (?,?,?,?,?,?,?)",
                [(h, kind, client_id, grant_id, resource, token_id, exp) for h, kind, exp in rows])
            self.db.commit()

    def oauth_token(self, token_hash: str, kind: str) -> Optional[dict]:
        """A live OAuth token, with the back-to-work token it acts as."""
        with self._lock:
            row = self.db.execute(
                "SELECT o.*, t.name, t.account FROM oauth_tokens o JOIN tokens t ON t.id = o.token_id"
                " WHERE o.hash=? AND o.kind=? AND o.expires_at > ? AND t.revoked_at IS NULL",
                (token_hash, kind, time.time())).fetchone()
        return dict(row) if row else None

    def oauth_use(self, token_hash: str) -> None:
        with self._lock:
            self.db.execute("UPDATE oauth_tokens SET used_at=? WHERE hash=?", (time.time(), token_hash))
            self.db.commit()

    def oauth_end_grant(self, grant_id: str) -> None:
        with self._lock:
            self.db.execute("DELETE FROM oauth_tokens WHERE grant_id=?", (grant_id,))
            self.db.commit()

    def oauth_prune(self, now: float, abandoned_after: float) -> None:
        with self._lock:
            self.db.execute("DELETE FROM oauth_tokens WHERE expires_at < ? OR token_id IN"
                            " (SELECT id FROM tokens WHERE revoked_at IS NOT NULL)", (now,))
            self.db.execute("DELETE FROM oauth_clients WHERE created_at < ? AND id NOT IN"
                            " (SELECT client_id FROM oauth_tokens)", (now - abandoned_after,))
            self.db.commit()

    # ---- messages -----------------------------------------------------

    @staticmethod
    def validate(fields: dict) -> dict:
        def text(name, required=True):
            v = fields.get(name)
            if v is None or (isinstance(v, str) and not v.strip()):
                if required:
                    raise ValidationError(f"'{name}' is required")
                return None
            if not isinstance(v, str):
                raise ValidationError(f"'{name}' must be a string")
            v = v.strip()
            if len(v) > LIMITS[name]:
                raise ValidationError(f"'{name}' is longer than {LIMITS[name]} characters")
            return v

        out = {
            "room": text("room"),
            "branch": text("branch", required=False) or "unknown",
            "summary": text("summary"),
            "body": text("body", required=False),
            "session": text("session", required=False),
        }
        if len(out["branch"]) > LIMITS["branch"]:
            raise ValidationError("'branch' is too long")
        kind = fields.get("kind")
        if kind not in ALL_KINDS:
            raise ValidationError(f"'kind' must be one of: {', '.join(ALL_KINDS)}")
        out["kind"] = kind
        files = fields.get("files") or []
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            raise ValidationError("'files' must be a list of strings")
        if len(files) > LIMITS["files"]:
            raise ValidationError(f"'files' has more than {LIMITS['files']} entries")
        clean = []
        for f in files:
            f = f.strip()
            while f.startswith("./"):
                f = f[2:]
            if not f or len(f) > LIMITS["file_path"]:
                raise ValidationError("a file path is empty or too long")
            if f not in clean:
                clean.append(f)
        out["files"] = clean
        cbp = fields.get("caused_by_push", False)
        if not isinstance(cbp, bool):
            raise ValidationError("'caused_by_push' must be true or false")
        out["caused_by_push"] = cbp
        return out

    def add_message(self, account: str, token_id: int, fields: dict) -> dict:
        f = self.validate(fields)
        now = time.time()
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO messages (account, room, branch, kind, summary, body, files, session,"
                " token_id, caused_by_push, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (account, f["room"], f["branch"], f["kind"], f["summary"], f["body"],
                 json.dumps(f["files"]), f["session"], token_id, int(f["caused_by_push"]), now),
            )
            mid = cur.lastrowid
            self.db.executemany(
                "INSERT INTO message_files (message_id, account, room, path, created_at) VALUES (?,?,?,?,?)",
                [(mid, account, f["room"], p, now) for p in f["files"]],
            )
            self.db.commit()
        with self.new_message:
            self.new_message.notify_all()
        return {"id": mid, "created_at": now}

    def last_id(self, account: str, room: str) -> int:
        with self._lock:
            row = self.db.execute(
                "SELECT MAX(id) AS m FROM messages WHERE account=? AND room=?", (account, room)
            ).fetchone()
        return row["m"] or 0

    def query(self, account: str, room: str, after: Optional[int] = None, limit: int = 20,
              branch: Optional[str] = None, exclude_session: Optional[str] = None,
              live: bool = False, newest: bool = True, bodies: bool = False) -> List[dict]:
        """Messages in a room, returned oldest first.

        newest=True returns the newest `limit` messages after `after`.
        newest=False returns the oldest `limit` messages after `after`.
        live=True keeps only messages that may be pushed to running agents:
        agent kinds that were not caused by a push (SPEC.md section 6).
        """
        limit = max(1, min(int(limit), 200))
        sql = ["SELECT * FROM messages WHERE account=? AND room=?"]
        args: list = [account, room]
        if after:
            sql.append("AND id > ?")
            args.append(int(after))
        if branch:
            sql.append("AND branch = ?")
            args.append(branch)
        if exclude_session:
            sql.append("AND (session IS NULL OR session != ?)")
            args.append(exclude_session)
        if live:
            sql.append("AND caused_by_push = 0 AND kind IN (%s)" % ",".join("?" * len(AGENT_KINDS)))
            args.extend(AGENT_KINDS)
        sql.append("ORDER BY id %s LIMIT ?" % ("DESC" if newest else "ASC"))
        args.append(limit)
        with self._lock:
            rows = self.db.execute(" ".join(sql), args).fetchall()
        out = [_row_to_message(r, bodies) for r in rows]
        out.sort(key=lambda m: m["id"])
        return out

    def get_message(self, account: str, message_id: int) -> Optional[dict]:
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM messages WHERE account=? AND id=?", (account, message_id)
            ).fetchone()
        return _row_to_message(row, bodies=True) if row else None

    def rooms(self, account: str) -> List[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT room, COUNT(*) AS messages, MAX(id) AS last_id, MAX(created_at) AS last_at"
                " FROM messages WHERE account=? GROUP BY room ORDER BY last_at DESC",
                (account,),
            ).fetchall()
            out = []
            for r in rows:
                branches = self.db.execute(
                    "SELECT branch, COUNT(*) AS n FROM messages WHERE account=? AND room=?"
                    " GROUP BY branch ORDER BY MAX(id) DESC LIMIT 20",
                    (account, r["room"]),
                ).fetchall()
                d = dict(r)
                d["branches"] = [{"branch": b["branch"], "messages": b["n"]} for b in branches]
                out.append(d)
        return out

    def hot_files(self, account: str, room: str, paths: Iterable[str], since_seconds: int,
                  exclude_session: Optional[str] = None, per_file: int = 3) -> dict:
        cutoff = time.time() - max(0, int(since_seconds))
        out = {}
        with self._lock:
            for p in list(paths)[:50]:
                sql = ("SELECT m.* FROM message_files f JOIN messages m ON m.id = f.message_id"
                       " WHERE f.account=? AND f.room=? AND f.path=? AND f.created_at >= ?")
                args = [account, room, p, cutoff]
                if exclude_session:
                    sql += " AND (m.session IS NULL OR m.session != ?)"
                    args.append(exclude_session)
                sql += " ORDER BY m.id DESC LIMIT ?"
                args.append(per_file)
                rows = self.db.execute(sql, args).fetchall()
                if rows:
                    out[p] = [_row_to_message(r, bodies=False) for r in rows]
        return out

    def purge(self, retention_days: int) -> int:
        cutoff = time.time() - retention_days * 86400
        with self._lock:
            cur = self.db.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
            self.db.commit()
            return cur.rowcount

    # ---- cursors ------------------------------------------------------

    def get_cursor(self, account: str, token_id: int, room: str, key: str) -> Optional[int]:
        with self._lock:
            row = self.db.execute(
                "SELECT last_id FROM cursors WHERE account=? AND token_id=? AND room=? AND key=?",
                (account, token_id, room, key),
            ).fetchone()
        return row["last_id"] if row else None

    def put_cursor(self, account: str, token_id: int, room: str, key: str, last_id: int) -> int:
        """Move a cursor forward. It never moves back."""
        if not room or len(room) > LIMITS["room"] or not key or len(key) > LIMITS["key"]:
            raise ValidationError("bad room or key")
        with self._lock:
            self.db.execute(
                "INSERT INTO cursors (account, token_id, room, key, last_id, updated_at)"
                " VALUES (?,?,?,?,?,?) ON CONFLICT (account, token_id, room, key) DO UPDATE"
                " SET last_id = MAX(last_id, excluded.last_id), updated_at = excluded.updated_at",
                (account, token_id, room, key, int(last_id), time.time()),
            )
            self.db.commit()
        return self.get_cursor(account, token_id, room, key)
