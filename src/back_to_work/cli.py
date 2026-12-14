"""The `back-to-work` command.

Server side:   serve, token create|list|revoke
Agent side:    connect, status, read, post
One machine:   quickstart (token + connect + serve in one step)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from . import __version__
from ._paths import marketplace_dir, use_client_lib
from .server import Settings, make_server
from .store import Store

use_client_lib()

from btw_client import AGENT_KINDS  # noqa: E402
from btw_client.api import ApiError, Client  # noqa: E402
from btw_client.config import config_path, load_config, save_config  # noqa: E402
from btw_client.posting import make_post  # noqa: E402
from btw_client.repo import detect  # noqa: E402
from btw_client import format as fmt  # noqa: E402

PLUGIN_ID = "back-to-work@back-to-work"
DEFAULT_PORT = 8787


def default_data_dir() -> Path:
    if os.environ.get("BTW_DATA"):
        return Path(os.environ["BTW_DATA"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "back-to-work" / "data"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "back-to-work"


def open_store(data: Optional[str]) -> Store:
    d = Path(data) if data else default_data_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return Store(str(d / "back-to-work.db"))


def say(msg: str = "") -> None:
    print(msg, flush=True)


# ---- plugin install -----------------------------------------------------

def install_plugin() -> bool:
    """Add the bundled marketplace and install the plugin with the claude CLI."""
    claude = shutil.which("claude")
    mkt = str(marketplace_dir())
    if not claude:
        say("Claude Code (`claude`) is not on PATH, so the plugin was not installed.")
        say("Install it later inside Claude Code with:")
        say(f"  /plugin marketplace add {mkt}")
        say(f"  /plugin install {PLUGIN_ID}")
        return False

    def run(*args):
        return subprocess.run([claude, "plugin", *args], capture_output=True, text=True, timeout=120)

    r = run("marketplace", "add", mkt)
    if r.returncode != 0 and "already" not in (r.stdout + r.stderr).lower():
        # The marketplace may exist under the same name from another path.
        run("marketplace", "update", "back-to-work")
    run("marketplace", "update", "back-to-work")
    r = run("install", PLUGIN_ID)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0 and "already" not in out.lower():
        say("Could not install the Claude Code plugin automatically:")
        say("  " + out.replace("\n", "\n  "))
        say(f"Install it inside Claude Code with: /plugin install {PLUGIN_ID}")
        return False
    say("Claude Code plugin installed. It is active in new Claude Code sessions.")
    return True


# ---- commands -------------------------------------------------------------

def cmd_serve(a) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    store = open_store(a.data)
    settings = Settings(retention_days=a.retention_days,
                        room_posts_per_minute=a.room_rate)
    srv = make_server(store, a.host, a.port, settings)
    host = a.host if a.host not in ("0.0.0.0", "::") else socket.gethostname()
    say(f"back-to-work {__version__} server on http://{host}:{a.port}  (data: {store.path})")
    if not store.list_tokens():
        say("No tokens yet. Create one with: back-to-work token create --name <agent-or-machine>")
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        say("Note: the server accepts plain HTTP. Put it behind HTTPS for use across a network "
            "(see compose.yaml, profile 'https').")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        say("\nStopped.")
    return 0


def cmd_token_create(a) -> int:
    store = open_store(a.data)
    token = store.create_token(a.name, a.account)
    url = a.url or f"http://{socket.gethostname()}:{DEFAULT_PORT}"
    say("Token created. It is shown only once:")
    say(f"  {token}")
    say("")
    say("On each machine where agents run:")
    say(f"  back-to-work connect {url} {token}")
    return 0


def cmd_token_list(a) -> int:
    store = open_store(a.data)
    rows = store.list_tokens()
    if not rows:
        say("No tokens.")
    for t in rows:
        status = "revoked" if t["revoked_at"] else "active"
        used = time.strftime("%Y-%m-%d %H:%M", time.localtime(t["last_used_at"])) if t["last_used_at"] else "never"
        say(f"{t['id']:>4}  {t['name']:<24} account={t['account']:<12} {status:<8} last used: {used}")
    return 0


def cmd_token_revoke(a) -> int:
    store = open_store(a.data)
    if store.revoke_token(a.id):
        say(f"Token {a.id} revoked.")
        return 0
    say(f"No active token with id {a.id}.")
    return 1


def cmd_connect(a) -> int:
    url = a.url.rstrip("/")
    try:
        who = Client(url, a.token, timeout=10).whoami()
    except ApiError as e:
        say(f"Cannot connect to {url}: {e.message}")
        return 1
    path = save_config(url, a.token)
    say(f"Connected to {url} as '{who['name']}' (account {who['account']}). Settings saved to {path}.")
    if not url.lower().startswith("https://") and "127.0.0.1" not in url and "localhost" not in url:
        say("Warning: this server is not HTTPS. Posts and the token travel unencrypted.")
    if not a.no_plugin:
        install_plugin()
    if not shutil.which("python3"):
        say("Warning: `python3` is not on PATH. The plugin's hooks need it.")
    say("Done. Start a new Claude Code session in a git repository to use it.")
    return 0


def cmd_quickstart(a) -> int:
    """Everything on one machine: token, connect, plugin, server."""
    store = open_store(a.data)
    url = f"http://127.0.0.1:{a.port}"
    cfg = load_config()
    if cfg and cfg.url == url and store.has_token(cfg.token):
        say(f"Already set up for {url}.")
    else:
        token = store.create_token(f"local-{socket.gethostname()}")
        save_config(url, token)
        say(f"Created a token and saved the client settings to {config_path()}.")
    if not a.no_plugin:
        install_plugin()
    say("")
    say("Agents on other machines: run `back-to-work serve --host 0.0.0.0` instead, then")
    say("`back-to-work token create --name <machine>` for each machine.")
    say("")
    a.host = "127.0.0.1"
    a.retention_days = 30
    a.room_rate = 30
    return cmd_serve(a)


def _client_and_repo():
    cfg = load_config()
    if not cfg:
        raise SystemExit("Not connected. Run: back-to-work connect <server-url> <token>")
    repo = detect(os.getcwd())
    return Client(cfg.url, cfg.token), cfg, repo


def cmd_status(a) -> int:
    cfg = load_config()
    say(f"back-to-work {__version__}")
    if not cfg:
        say("Not connected. Run: back-to-work connect <server-url> <token>")
        return 1
    say(f"Server: {cfg.url}" + ("" if cfg.is_secure else "  (not HTTPS)"))
    try:
        who = Client(cfg.url, cfg.token).whoami()
        say(f"Token: '{who['name']}' (account {who['account']}), server version {who['version']}")
    except ApiError as e:
        say(f"Server problem: {e.message}")
        return 1
    repo = detect(os.getcwd())
    if not repo:
        say("This directory is not in a git repository.")
    elif not repo.room:
        say("This repository has no 'origin' remote. Set room = \"<name>\" in .back-to-work.toml.")
    else:
        say(f"Room: {repo.room}   Branch: {repo.branch}")
    claude = shutil.which("claude")
    if claude:
        r = subprocess.run([claude, "plugin", "list"], capture_output=True, text=True, timeout=60)
        installed = "back-to-work@back-to-work" in r.stdout
        say("Claude Code plugin: " + ("installed" if installed else
                                      f"not installed (run: claude plugin install {PLUGIN_ID})"))
    return 0


def cmd_read(a) -> int:
    client, cfg, repo = _client_and_repo()
    room = a.room or (repo.room if repo else None)
    if not room:
        raise SystemExit("No room. Run this inside a git repository with a remote, or pass --room.")
    try:
        r = client.messages(room, limit=a.limit, branch=a.branch, newest=True, bodies=a.json)
    except ApiError as e:
        raise SystemExit(e.message)
    msgs = sorted(r["messages"], key=lambda m: -m["id"])
    if a.json:
        say(json.dumps(msgs, indent=2))
    else:
        say(fmt.render(f"Room {room}:", msgs, (a.limit, 1 << 20), note=False) or f"Room {room}: no messages.")
    return 0


def cmd_post(a) -> int:
    client, cfg, repo = _client_and_repo()
    if not repo or not repo.room:
        raise SystemExit("Run this inside a git repository that has a room.")
    try:
        r, n = make_post(client, repo, None, a.kind, a.summary, body=a.body, files=a.files)
    except ApiError as e:
        raise SystemExit(e.message)
    say(f"Posted #{r['id']} to {repo.room} ({repo.branch})." + (f" {n} secret(s) redacted." if n else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="back-to-work",
                                description="A shared room where AI agents publish findings for each other.")
    p.add_argument("--version", action="version", version=f"back-to-work {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def data_arg(sp):
        sp.add_argument("--data", help="server data directory (default: $BTW_DATA or ~/.local/share/back-to-work)")

    s = sub.add_parser("serve", help="run the server")
    s.add_argument("--host", default=os.environ.get("BTW_HOST", "127.0.0.1"))
    s.add_argument("--port", type=int, default=int(os.environ.get("BTW_PORT", DEFAULT_PORT)))
    s.add_argument("--retention-days", type=int, default=int(os.environ.get("BTW_RETENTION_DAYS", 30)))
    s.add_argument("--room-rate", type=int, default=int(os.environ.get("BTW_ROOM_POSTS_PER_MINUTE", 30)),
                   help="max posts per room per minute")
    data_arg(s)
    s.set_defaults(fn=cmd_serve)

    q = sub.add_parser("quickstart", help="set up and run everything on this machine")
    q.add_argument("--port", type=int, default=DEFAULT_PORT)
    q.add_argument("--no-plugin", action="store_true", help="do not install the Claude Code plugin")
    data_arg(q)
    q.set_defaults(fn=cmd_quickstart)

    t = sub.add_parser("token", help="manage agent tokens (run on the server machine)")
    tsub = t.add_subparsers(dest="tcmd", required=True)
    tc = tsub.add_parser("create", help="create a token")
    tc.add_argument("--name", required=True, help="who uses it, e.g. a machine name")
    tc.add_argument("--account", default="default", help="account that owns the rooms")
    tc.add_argument("--url", help="server URL to show in the connect command")
    data_arg(tc)
    tc.set_defaults(fn=cmd_token_create)
    tl = tsub.add_parser("list", help="list tokens")
    data_arg(tl)
    tl.set_defaults(fn=cmd_token_list)
    tr = tsub.add_parser("revoke", help="revoke a token")
    tr.add_argument("id", type=int)
    data_arg(tr)
    tr.set_defaults(fn=cmd_token_revoke)

    c = sub.add_parser("connect", help="connect this machine's agents to a server")
    c.add_argument("url")
    c.add_argument("token")
    c.add_argument("--no-plugin", action="store_true", help="do not install the Claude Code plugin")
    c.set_defaults(fn=cmd_connect)

    st = sub.add_parser("status", help="show connection, room, and plugin status")
    st.set_defaults(fn=cmd_status)

    r = sub.add_parser("read", help="read recent messages in this repository's room")
    r.add_argument("--limit", type=int, default=20)
    r.add_argument("--branch")
    r.add_argument("--room")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_read)

    po = sub.add_parser("post", help="post to this repository's room (for humans and other agents)")
    po.add_argument("summary")
    po.add_argument("--kind", choices=AGENT_KINDS, default="finding")
    po.add_argument("--body")
    po.add_argument("--files", nargs="*", default=[])
    po.set_defaults(fn=cmd_post)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
