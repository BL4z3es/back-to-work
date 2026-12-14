"""Small per-session state files on the local machine.

Hooks and the MCP bridge run as separate short processes. They share state
through one JSON file per Claude Code session.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Optional

from .config import state_dir

MAX_DELIVERED = 500
MAX_EDITED = 200
STALE_DAYS = 7

DEFAULTS = {
    "project_dir": None,
    "room": None,
    "all_cursor": None,     # prompt-time reads (all kinds) are done up to here
    "live_cursor": None,    # live deliveries (agent kinds) are checked up to here
    "delivered": [],        # message ids already shown in this session
    "last_live_poll": 0.0,
    "last_delivery_at": 0.0,
    "last_prompt_at": 0.0,
    "last_wake_at": 0.0,
    "watcher_nonce": None,
    "warned_files": [],
    "edited_files": [],
    "commits": [],          # [{"hash", "subject"}] made in this session
    "posted_commits": [],
    "post_times": [],
    "notices": [],          # one-time notices already shown
    "summary_posted": False,
    "started_at": 0.0,
}


def sessions_dir() -> Path:
    return state_dir() / "sessions"


def _safe(session_id: str) -> str:
    return "".join(c for c in session_id if c.isalnum() or c in "-_")[:80] or "unknown"


def session_path(session_id: str) -> Path:
    return sessions_dir() / f"{_safe(session_id)}.json"


def load(session_id: str) -> dict:
    data = dict(DEFAULTS)
    try:
        data.update(json.loads(session_path(session_id).read_text()))
    except (OSError, ValueError):
        pass
    for k in ("delivered", "warned_files", "edited_files", "commits",
              "posted_commits", "post_times", "notices"):
        data[k] = list(data.get(k) or [])
    return data


def save(session_id: str, data: dict) -> None:
    data["delivered"] = data["delivered"][-MAX_DELIVERED:]
    data["edited_files"] = data["edited_files"][-MAX_EDITED:]
    data["warned_files"] = data["warned_files"][-MAX_EDITED:]
    data["post_times"] = [t for t in data["post_times"] if t > time.time() - 3600]
    path = session_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(session_id: str, timeout: float = 3.0):
    """Cross-process lock for one session's state. Fails open after timeout."""
    path = session_path(session_id).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    got = False
    try:
        try:
            import fcntl  # POSIX only
            deadline = time.time() + timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    got = True
                    break
                except OSError:
                    if time.time() > deadline:
                        break
                    time.sleep(0.02)
        except ImportError:
            pass
        yield
    finally:
        if got:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@contextlib.contextmanager
def session(session_id: str):
    """Load, lock, and save the session state."""
    with locked(session_id):
        data = load(session_id)
        yield data
        save(session_id, data)


def latest_for_project(project_dir: str) -> Optional[dict]:
    """State of the most recently updated session for a project directory.

    Used by the MCP bridge when Claude Code does not tell it the session ID.
    """
    best, best_mtime = None, 0.0
    d = sessions_dir()
    if not d.exists():
        return None
    for p in d.glob("*.json"):
        try:
            mtime = p.stat().st_mtime
            if mtime <= best_mtime:
                continue
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if data.get("project_dir") == project_dir:
            best, best_mtime = data, mtime
    return best


def cleanup(max_age_days: int = STALE_DAYS) -> None:
    cutoff = time.time() - max_age_days * 86400
    d = sessions_dir()
    if not d.exists():
        return
    for p in d.iterdir():
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


def checkout_key(root: str) -> str:
    """Stable key for one checkout of a repo on one machine."""
    import hashlib
    import socket
    raw = f"{socket.gethostname()}:{os.path.realpath(root)}"
    return "checkout:" + hashlib.sha256(raw.encode()).hexdigest()[:24]
