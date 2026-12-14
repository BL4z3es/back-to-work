import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "plugin" / "lib"))

from back_to_work.server import Settings, make_server  # noqa: E402
from back_to_work.store import Store  # noqa: E402


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "db.sqlite"))
    yield s
    s.close()


@pytest.fixture
def server(store):
    srv = make_server(store, "127.0.0.1", 0, Settings(room_posts_per_minute=1000,
                                                      token_posts_per_minute=1000))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    srv.url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def token(store):
    return store.create_token("tester")


@pytest.fixture
def client_env(tmp_path, monkeypatch, server, token):
    """Isolated client config and state, connected to the test server."""
    monkeypatch.setenv("BTW_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("BTW_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BTW_URL", raising=False)
    monkeypatch.delenv("BTW_TOKEN", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("BTW_WAKE_FORCE", "1")
    from btw_client.config import save_config
    save_config(server.url, token)
    return server


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "repo"
    d.mkdir()
    git(d, "init", "-q", "-b", "main")
    git(d, "remote", "add", "origin", "git@github.com:Acme/Widget.git")
    (d / "README.md").write_text("hi\n")
    git(d, "add", ".")
    git(d, "commit", "-q", "-m", "initial")
    return d


ROOM = "github.com/Acme/Widget"
