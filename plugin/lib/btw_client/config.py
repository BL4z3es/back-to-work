"""Where the client keeps its settings and state."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Optional


def config_dir() -> Path:
    if os.environ.get("BTW_CONFIG_DIR"):
        return Path(os.environ["BTW_CONFIG_DIR"])
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "back-to-work"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "back-to-work"


def state_dir() -> Path:
    if os.environ.get("BTW_STATE_DIR"):
        return Path(os.environ["BTW_STATE_DIR"])
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", str(Path.home()))
        return Path(base) / "back-to-work" / "state"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "back-to-work"


def config_path() -> Path:
    return config_dir() / "config.json"


class Config:
    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token

    @property
    def is_secure(self) -> bool:
        """True for HTTPS or for a server on this machine."""
        u = self.url.lower()
        if u.startswith("https://"):
            return True
        host = u.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0]
        return host in ("localhost", "127.0.0.1", "[::1]")


def load_config() -> Optional[Config]:
    """Environment variables win over the config file."""
    url = os.environ.get("BTW_URL")
    token = os.environ.get("BTW_TOKEN")
    if url and token:
        return Config(url.rstrip("/"), token)
    try:
        data = json.loads(config_path().read_text())
        return Config(data["url"].rstrip("/"), data["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_config(url: str, token: str) -> Path:
    """Write the config file. Only the owner can read it."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"url": url.rstrip("/"), "token": token}, f, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path
