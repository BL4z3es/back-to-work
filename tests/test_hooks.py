import json

import pytest

from btw_client import format as fmt
from btw_client import hooks, state
from btw_client.api import Client

from conftest import ROOM, git


def other(server, token, summary, kind="finding", files=None, session="other-session", branch="main", **kw):
    return Client(server.url, token).post_message(
        room=ROOM, branch=branch, kind=kind, summary=summary, files=files or [], session=session, **kw)


def ctx_of(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else None


def run(fn, repo, session="me", **extra):
    return fn({"session_id": session, "cwd": str(repo), **extra})


def test_not_connected(tmp_path, monkeypatch, repo):
    monkeypatch.setenv("BTW_CONFIG_DIR", str(tmp_path / "empty"))
    monkeypatch.setenv("BTW_STATE_DIR", str(tmp_path / "st"))
    code, out, _ = run(hooks.session_start, repo)
    assert code == 0 and "not connected" in json.loads(out)["systemMessage"]
    assert run(hooks.prompt, repo) == (0, None, None)


def test_outside_a_repo_is_silent(client_env, tmp_path):
    assert hooks.session_start({"session_id": "me", "cwd": str(tmp_path)}) == (0, None, None)


def test_repo_without_remote_explains_override(client_env, repo):
    git(repo, "remote", "remove", "origin")
    _, out, _ = run(hooks.session_start, repo)
    assert ".back-to-work.toml" in ctx_of(out)


def test_session_start_digest(client_env, repo, token):
    other(client_env, token, "dev thing", branch="dev")
    other(client_env, token, "main thing")
    other(client_env, token, "my own", session="me")
    code, out, _ = run(hooks.session_start, repo)
    text = ctx_of(out)
    assert code == 0
    assert text.index("main thing") < text.index("dev thing")  # current branch first
    assert "my own" not in text
    assert len(text.encode()) <= fmt.DIGEST[1]
    # A second session in the same checkout sees nothing old.
    _, out2, _ = run(hooks.session_start, repo, session="me2")
    assert "No new updates" in ctx_of(out2)


def test_digest_budget_with_many_posts(client_env, repo, token):
    for i in range(40):
        other(client_env, token, f"post {i} " + "x" * 250)
    _, out, _ = run(hooks.session_start, repo)
    text = ctx_of(out)
    assert len(text.encode()) <= fmt.DIGEST[1] and "more not shown" in text


def test_http_warning_shown_once_for_remote_http(client_env, repo, monkeypatch, token):
    monkeypatch.setenv("BTW_URL", client_env.url.replace("127.0.0.1", "localhost.localdomain"))
    monkeypatch.setenv("BTW_TOKEN", token)
    # Resolution fails for this host name, but the warning comes first.
    _, out, _ = run(hooks.session_start, repo)
    assert "not HTTPS" in json.loads(out)["systemMessage"]
    _, out, _ = run(hooks.session_start, repo)
    assert "not HTTPS" not in (json.loads(out).get("systemMessage") or "")


def test_server_down_is_reported_not_raised(client_env, repo, monkeypatch, token):
    monkeypatch.setenv("BTW_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("BTW_TOKEN", token)
    code, out, _ = run(hooks.session_start, repo)
    assert code == 0 and "cannot reach" in json.loads(out)["systemMessage"]
    assert run(hooks.prompt, repo)[0] == 0
    assert run(hooks.post_tool, repo, tool_name="Read", tool_input={})[0] == 0


def test_prompt_delivers_new_messages_once(client_env, repo, token):
    run(hooks.session_start, repo)
    assert run(hooks.prompt, repo)[1] is None
    other(client_env, token, "new decision", kind="decision")
    other(client_env, token, "a commit", kind="commit")
    text = ctx_of(run(hooks.prompt, repo)[1])
    assert "new decision" in text and "a commit" in text
    assert len(text.encode()) <= fmt.PROMPT[1]
    assert run(hooks.prompt, repo)[1] is None


def test_prompt_stops_the_watcher(client_env, repo):
    with state.session("me") as st:
        st["watcher_nonce"] = "abc"
    run(hooks.prompt, repo)
    assert state.load("me")["watcher_nonce"] is None


def test_hot_file_warning_once(client_env, repo, token):
    other(client_env, token, "auth is fragile", files=["src/auth.py"])
    run(hooks.session_start, repo)
    inp = dict(tool_name="Edit", tool_input={"file_path": str(repo / "src" / "auth.py")})
    out = json.loads(run(hooks.pre_edit, repo, **inp)[1])["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"  # paused once, before the edit
    text = out["permissionDecisionReason"]
    assert "src/auth.py" in text and "auth is fragile" in text and "retry" in text
    assert len(text.encode()) <= fmt.HOT_FILE[1]
    assert run(hooks.pre_edit, repo, **inp)[1] is None
    cold = dict(tool_name="Write", tool_input={"file_path": str(repo / "other.py")})
    assert run(hooks.pre_edit, repo, **cold)[1] is None


def test_own_posts_do_not_warn(client_env, repo, token):
    other(client_env, token, "mine", files=["a.py"], session="me")
    assert run(hooks.pre_edit, repo, tool_name="Edit", tool_input={"file_path": str(repo / "a.py")})[1] is None


def test_commit_is_posted_with_redaction(client_env, repo, token):
    run(hooks.session_start, repo)
    secret = "ghp_" + "z" * 36
    (repo / "app.py").write_text("x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", f"Add app with {secret}")
    bash = dict(tool_name="Bash", tool_input={"command": "git add . && git commit -m 'Add app'"})
    run(hooks.post_tool, repo, **bash)
    run(hooks.post_tool, repo, **bash)  # no duplicate
    msgs = Client(client_env.url, token).messages(ROOM, bodies=True)["messages"]
    commits = [m for m in msgs if m["kind"] == "commit"]
    assert len(commits) == 1
    assert commits[0]["files"] == ["app.py"] and secret not in commits[0]["summary"]
    assert "[REDACTED]" in commits[0]["summary"]


def test_old_commit_is_not_posted(client_env, repo, token):
    run(hooks.session_start, repo)  # HEAD is the initial commit from before the session
    run(hooks.post_tool, repo, tool_name="Bash", tool_input={"command": "git push"})
    assert Client(client_env.url, token).messages(ROOM)["messages"] == []


def test_mid_turn_delivery_is_throttled_and_live_only(client_env, repo, token, monkeypatch):
    run(hooks.session_start, repo)
    other(client_env, token, "blocker!", kind="blocker")
    other(client_env, token, "commit", kind="commit")
    text = ctx_of(run(hooks.post_tool, repo, tool_name="Read", tool_input={})[1])
    assert "blocker!" in text and "commit" not in text.split("\n", 1)[1]
    assert len(text.encode()) <= fmt.LIVE[1]
    other(client_env, token, "second blocker", kind="blocker")
    assert run(hooks.post_tool, repo, tool_name="Read", tool_input={})[1] is None  # throttled
    with state.session("me") as st:
        st["last_live_poll"] = 0
    assert "second blocker" in ctx_of(run(hooks.post_tool, repo, tool_name="Read", tool_input={})[1])
    # The prompt hook does not repeat what was delivered, but shows the commit.
    text = ctx_of(run(hooks.prompt, repo)[1])
    assert "blocker!" not in text and "commit" in text


def test_edits_are_tracked(client_env, repo):
    run(hooks.session_start, repo)
    run(hooks.post_tool, repo, tool_name="Write", tool_input={"file_path": str(repo / "n.py")})
    assert state.load("me")["edited_files"] == ["n.py"]


def test_watch_wakes_on_new_post(client_env, repo, token, monkeypatch):
    import threading
    run(hooks.session_start, repo)
    monkeypatch.setattr(hooks, "WAIT_SECONDS", 1)
    monkeypatch.setattr(hooks, "WATCH_MAX_SECONDS", 30)
    # A commit arrives first (must not wake), then a finding (must wake).
    threading.Timer(0.3, lambda: other(client_env, token, "commit only", kind="commit")).start()
    threading.Timer(1.5, lambda: other(client_env, token, "wake up finding")).start()
    code, out, err = run(hooks.watch, repo)
    assert code == 2 and "wake up finding" in err and "commit only" not in err
    assert len(err.encode()) <= fmt.LIVE[1]
    st = state.load("me")
    assert st["watcher_nonce"] is None and st["last_wake_at"] > 0


def test_watch_respects_min_interval(client_env, repo, token):
    run(hooks.session_start, repo)
    other(client_env, token, "f1")
    t = {"v": 5000.0}
    slept = []

    def sleep(s):
        slept.append(s)
        t["v"] += s

    with state.session("me") as st:
        st["last_wake_at"] = 4990.0  # woke 10 s ago
    code, _, err = hooks.watch({"session_id": "me", "cwd": str(repo)}, sleep=sleep, now=lambda: t["v"])
    assert code == 2 and "f1" in err
    assert sum(slept) >= 50  # waited out the 60 s interval


def test_watch_exits_when_replaced(client_env, repo, token):
    run(hooks.session_start, repo)
    t = {"v": 1000.0}

    def sleep(s):
        t["v"] += s
        with state.session("me") as st:
            st["watcher_nonce"] = "someone-else"

    with state.session("me") as st:
        st["last_wake_at"] = 999.0  # forces a sleep first
    other(client_env, token, "f1")
    code, _, _ = hooks.watch({"session_id": "me", "cwd": str(repo)}, sleep=sleep, now=lambda: t["v"])
    assert code == 0


def test_watch_off_when_disabled(client_env, repo, monkeypatch):
    (repo / ".back-to-work.toml").write_text("wake = false\n")
    assert run(hooks.watch, repo)[0] == 0
    (repo / ".back-to-work.toml").unlink()
    monkeypatch.setenv("BTW_WAKE", "0")
    assert run(hooks.watch, repo)[0] == 0


def test_watch_off_on_untested_claude_version(client_env, repo, monkeypatch):
    monkeypatch.delenv("BTW_WAKE_FORCE")
    monkeypatch.setattr(hooks, "claude_version", lambda: (2, 0, 1))
    assert run(hooks.watch, repo) == (0, None, None)
    monkeypatch.setattr(hooks, "claude_version", lambda: None)
    assert run(hooks.watch, repo) == (0, None, None)


def test_session_summary(client_env, repo, token):
    run(hooks.session_start, repo)
    run(hooks.post_tool, repo, tool_name="Edit", tool_input={"file_path": str(repo / "a.py")})
    run(hooks.post_session_summary, repo)
    run(hooks.post_session_summary, repo)  # only once
    msgs = Client(client_env.url, token).messages(ROOM, bodies=True)["messages"]
    assert len(msgs) == 1 and msgs[0]["kind"] == "session_summary"
    assert "1 file(s) changed" in msgs[0]["summary"] and "a.py" in msgs[0]["body"]


def test_session_summary_counts_files_from_commits(client_env, repo, token):
    """Files changed with shell commands show up through the commits."""
    run(hooks.session_start, repo)
    (repo / "b.txt").write_text("hello\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "Add b")
    run(hooks.post_tool, repo, tool_name="Bash", tool_input={"command": "git commit -m 'Add b'"})
    run(hooks.post_session_summary, repo)
    m = [m for m in Client(client_env.url, token).messages(ROOM, bodies=True)["messages"]
         if m["kind"] == "session_summary"][0]
    assert "1 commit(s), 1 file(s) changed" in m["summary"] and m["files"] == ["b.txt"]


def test_no_summary_for_read_only_session(client_env, repo, token):
    run(hooks.session_start, repo)
    code, _, _ = run(hooks.session_end, repo)
    assert code == 0 and state.load("me")["ended"]
    assert Client(client_env.url, token).messages(ROOM)["messages"] == []


def test_main_never_fails(monkeypatch, capsys):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO("{not json"))
    assert hooks.main(["prompt"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert hooks.main(["no-such-event"]) == 0
