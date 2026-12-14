"""Find the repository, its room, and its branch."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

REPO_CONFIG = ".back-to-work.toml"

DEFAULT_SETTINGS = {
    "room": None,
    "secret_scan": True,
    "env_redaction": True,
    "wake": True,
}


def git(args: list, cwd: str) -> Optional[str]:
    try:
        r = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def normalize_remote(url: str) -> Optional[str]:
    """Turn a git remote URL into a stable room ID.

    SSH and HTTPS forms of the same remote give the same ID:
    git@github.com:Owner/Repo.git -> github.com/Owner/Repo
    Local paths give None, because they are not shared between machines.
    """
    url = (url or "").strip()
    if not url:
        return None
    m = re.match(r"^(?:[^@/\s]+@)?([^:/\s]+):(?!//)(.+)$", url)
    if m and "://" not in url:
        host, path = m.group(1), m.group(2)
    else:
        parts = urlsplit(url)
        if parts.scheme in ("", "file") or not parts.hostname:
            return None
        host, path = parts.hostname, parts.path
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    if not path:
        return None
    return f"{host.lower()}/{path}"


def parse_mini_toml(text: str) -> dict:
    """Parse top-level `key = value` lines (strings, booleans, integers)."""
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("["):
            continue
        if "=" not in line:
            continue
        key, value = (s.strip() for s in line.split("=", 1))
        if value[:1] in ('"', "'"):
            q = value[0]
            end = value.find(q, 1)
            if end == -1:
                continue
            out[key] = value[1:end]
            continue
        value = value.split("#", 1)[0].strip()
        if value in ("true", "false"):
            out[key] = value == "true"
        elif re.fullmatch(r"-?\d+", value):
            out[key] = int(value)
    return out


@dataclass
class RepoContext:
    root: str
    room: Optional[str]
    branch: str
    settings: dict = field(default_factory=dict)

    def rel_path(self, path: str) -> Optional[str]:
        """Path relative to the repo root, or None if outside the repo."""
        try:
            p = Path(path)
            if not p.is_absolute():
                p = Path(self.root) / p
            rel = p.resolve().relative_to(Path(self.root).resolve())
        except (ValueError, OSError):
            return None
        return rel.as_posix()


def current_branch(root: str) -> str:
    name = git(["symbolic-ref", "--short", "-q", "HEAD"], root)
    return name or "detached"


def detect(cwd: str) -> Optional[RepoContext]:
    """Return the repo context for cwd, or None if cwd is not in a git repo."""
    root = git(["rev-parse", "--show-toplevel"], cwd)
    if not root:
        return None
    settings = dict(DEFAULT_SETTINGS)
    try:
        text = (Path(root) / REPO_CONFIG).read_text()
        for k, v in parse_mini_toml(text).items():
            if k in settings:
                settings[k] = v
    except OSError:
        pass
    room = settings.get("room") or normalize_remote(
        git(["config", "--get", "remote.origin.url"], root) or ""
    )
    return RepoContext(root=root, room=room, branch=current_branch(root), settings=settings)
