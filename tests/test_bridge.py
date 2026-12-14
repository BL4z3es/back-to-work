import json
import subprocess
import sys
import time

from btw_client import state
from btw_client.api import Client
from btw_client.bridge import POSTS_PER_10_MIN, Bridge

from conftest import ROOM, ROOT


def call(b, name, **args):
    r = b.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": name, "arguments": args}})["result"]
    return r["content"][0]["text"], r["isError"]


def test_initialize_and_list(client_env, repo):
    b = Bridge(str(repo), "me")
    r = b.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                  "params": {"protocolVersion": "2025-11-25"}})["result"]
    assert r["protocolVersion"] == "2025-11-25" and "instructions" in r
    r = b.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                  "params": {"protocolVersion": "2099-01-01"}})["result"]
    assert r["protocolVersion"] == "2025-06-18"
    names = [t["name"] for t in b.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert names == ["post", "read", "get_message", "list_rooms"]
    assert b.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert b.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})["error"]["code"] == -32601


def test_post_read_get(client_env, repo, token, monkeypatch):
    monkeypatch.setenv("MY_API_TOKEN", "super-secret-value-123")
    b = Bridge(str(repo), "me")
    text, err = call(b, "post", summary="Found bug; key super-secret-value-123", kind="finding",
                     body="details", files=[str(repo / "src/x.py")])
    assert not err and "Posted #" in text and "REDACTED" in text
    m = Client(client_env.url, token).messages(ROOM, bodies=True)["messages"][0]
    assert "super-secret-value-123" not in m["summary"] and m["files"] == ["src/x.py"]
    assert m["session"] == "me" and m["caused_by_push"] is False
    text, _ = call(b, "read")
    assert "No updates" in text  # own posts hidden by default
    text, _ = call(b, "read", include_own=True)
    assert "Found bug" in text
    text, _ = call(b, "get_message", id=m["id"])
    assert "details" in text and "src/x.py" in text
    text, _ = call(b, "list_rooms")
    assert ROOM in text


def test_post_validation(client_env, repo):
    b = Bridge(str(repo), "me")
    assert call(b, "post", summary="", kind="finding")[1]
    assert call(b, "post", summary="x", kind="commit")[1]  # hooks only
    assert call(b, "nope")[1]


def test_post_after_delivery_is_a_reaction(client_env, repo, token):
    with state.session("me") as st:
        st["project_dir"] = str(repo)
        st["last_delivery_at"] = time.time()
    text, _ = call(Bridge(str(repo), "me"), "post", summary="Thanks, noted", kind="finding")
    assert "reaction" in text
    m = Client(client_env.url, token).messages(ROOM)["messages"][0]
    assert m["caused_by_push"] is True


def test_post_after_user_prompt_is_not_a_reaction(client_env, repo, token):
    with state.session("me") as st:
        st["project_dir"] = str(repo)
        st["last_delivery_at"] = time.time() - 5
        st["last_prompt_at"] = time.time()  # e.g. the user ran /publish
    text, _ = call(Bridge(str(repo), "me"), "post", summary="User asked for this", kind="finding")
    assert "reaction" not in text
    assert Client(client_env.url, token).messages(ROOM)["messages"][0]["caused_by_push"] is False


def test_reaction_detected_without_session_id(client_env, repo, token):
    with state.session("abc") as st:
        st["project_dir"] = str(repo)
        st["last_delivery_at"] = time.time()
    call(Bridge(str(repo), None), "post", summary="r", kind="finding")
    assert Client(client_env.url, token).messages(ROOM)["messages"][0]["caused_by_push"]


def test_post_rate_limit(client_env, repo):
    b = Bridge(str(repo), "me")
    for i in range(POSTS_PER_10_MIN):
        assert not call(b, "post", summary=f"p{i}", kind="finding")[1]
    text, err = call(b, "post", summary="one too many", kind="finding")
    assert err and "limit" in text


def test_not_connected(tmp_path, monkeypatch, repo):
    monkeypatch.setenv("BTW_CONFIG_DIR", str(tmp_path / "none"))
    text, err = call(Bridge(str(repo), "me"), "read")
    assert err and "not connected" in text


def test_stdio_process(client_env, repo):
    """The real script answers over stdin/stdout."""
    reqs = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    ]
    p = subprocess.run([sys.executable, str(ROOT / "plugin/scripts/btw_mcp.py")],
                       input="\n".join(json.dumps(r) for r in reqs) + "\nnot json\n",
                       capture_output=True, text=True, timeout=30, cwd=str(repo))
    lines = [json.loads(x) for x in p.stdout.splitlines()]
    assert [x.get("id") for x in lines] == [0, 1, None]
    assert lines[2]["error"]["code"] == -32700
