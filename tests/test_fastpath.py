import io
import json
import subprocess
import sys
import time

from btw_client import fastpath, hooks, state

from conftest import ROOT


def test_constants_match_hooks():
    assert fastpath.LIVE_POLL_SECONDS == hooks.LIVE_POLL_SECONDS
    assert fastpath.EDIT_TOOLS == hooks.EDIT_TOOLS


def test_noop_decisions(client_env, repo):
    inp = {"session_id": "fp", "cwd": str(repo), "tool_name": "Read", "tool_input": {}}
    assert fastpath.post_tool_is_noop(inp) is False  # check is due
    with state.session("fp") as st:
        st["last_live_poll"] = time.time()
    assert fastpath.post_tool_is_noop(inp) is True  # throttled, nothing to record
    assert fastpath.post_tool_is_noop({**inp, "tool_name": "Edit"}) is False
    git = {**inp, "tool_name": "Bash", "tool_input": {"command": "git commit -m x"}}
    assert fastpath.post_tool_is_noop(git) is False
    ls = {**inp, "tool_name": "Bash", "tool_input": {"command": "ls"}}
    assert fastpath.post_tool_is_noop(ls) is True


def test_not_connected_is_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("BTW_CONFIG_DIR", str(tmp_path / "none"))
    assert fastpath.post_tool_is_noop({"tool_name": "Read"}) is True


def test_run_dispatches_and_survives_bad_input(client_env, repo, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("{bad"))
    assert fastpath.run(["post-tool"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "x", "cwd": str(repo)})))
    assert fastpath.run(["session-start"]) == 0


def test_entry_script_runs(client_env, repo):
    p = subprocess.run([sys.executable, str(ROOT / "plugin/scripts/btw_hook.py"), "session-start"],
                       input=json.dumps({"session_id": "e", "cwd": str(repo)}),
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 0
    assert "connected" in json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]
