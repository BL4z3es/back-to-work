"""Claude Code hook handlers.

Each handler reads the hook input (JSON from stdin) and returns
(exit code, stdout, stderr). Hooks must never break the agent's work:
any error ends in exit code 0 with no output.

Events (see SPEC.md section 5):
  session-start   R1 digest
  prompt          R3 new messages before each prompt; stops the watcher
  pre-edit        R4 hot-file warning
  post-tool       P3 commit posts, R5 mid-turn delivery, edit tracking
  watch           R5 wake an idle session (asyncRewake hook on Stop)
  session-end     P4 session summary (sent by a detached process)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import uuid
from typing import Optional, Tuple

from . import format as fmt
from . import state
from .api import ApiError, Client
from .config import Config, load_config, state_dir
from .posting import make_post
from .repo import RepoContext, detect, git

Result = Tuple[int, Optional[str], Optional[str]]

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
GIT_COMMIT = re.compile(r"\bgit\b[^|;&\n]*\bcommit\b")
GIT_PUSH = re.compile(r"\bgit\b[^|;&\n]*\bpush\b")

LIVE_POLL_SECONDS = 60      # mid-turn check at most once a minute per session
WAKE_MIN_INTERVAL = 60      # at most one wake-up per minute per session
WAKE_MAX_PER_HOUR = 20
WATCH_MAX_SECONDS = 21000   # below the hook timeout in hooks.json (21600)
WAIT_SECONDS = 20
HOT_FILE_WINDOW = 86400
HOT_FILE_RECHECK = 300
REACTION_WINDOW = 120       # posts this soon after a delivery are reactions

# asyncRewake is tested on this version. On older or unknown versions the
# watcher exits at once, so it can never block a session.
MIN_WAKE_VERSION = (2, 1, 346)

NOT_CONNECTED = ("back-to-work is installed but not connected. In a terminal, run: "
                 "back-to-work connect <server-url> <token>")


class Ctx:
    def __init__(self, inp: dict):
        self.inp = inp
        self.session = (inp.get("session_id") or os.environ.get("CLAUDE_CODE_SESSION_ID")
                        or "unknown")
        self.cwd = inp.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
        self.cfg: Optional[Config] = load_config()
        self.client = Client(self.cfg.url, self.cfg.token, timeout=4) if self.cfg else None
        self._repo: Optional[RepoContext] = None
        self._repo_done = False

    @property
    def repo(self) -> Optional[RepoContext]:
        # Found on first use: it runs git, which is the slow part of a hook.
        if not self._repo_done:
            self._repo = detect(self.cwd)
            self._repo_done = True
        return self._repo

    @property
    def ready(self) -> bool:
        return bool(self.cfg and self.repo and self.repo.room)


def _json(event: str, context: Optional[str] = None, system: Optional[str] = None) -> Optional[str]:
    out: dict = {}
    if context:
        out["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    if system:
        out["systemMessage"] = system
    return json.dumps(out) if out else None


def _adv(st: dict, key: str, value: int) -> None:
    """Move a cursor forward. None means the cursor is not set yet."""
    st[key] = value if st.get(key) is None else max(st[key], value)


def _notice_once(st: dict, key: str) -> bool:
    if key in st["notices"]:
        return False
    st["notices"].append(key)
    return True


# ---- R1: session start ------------------------------------------------------

def session_start(inp: dict) -> Result:
    state.cleanup()
    ctx = Ctx(inp)
    if not ctx.cfg:
        return 0, _json("SessionStart", system=NOT_CONNECTED), None
    if not ctx.repo:
        return 0, None, None
    repo = ctx.repo
    if not repo.room:
        return 0, _json("SessionStart", context=(
            "back-to-work: this repo has no 'origin' remote, so it has no room and "
            "nothing is shared. To share, add a line room = \"<name>\" to "
            ".back-to-work.toml in the repo root.")), None
    system = []
    with state.session(ctx.session) as st:
        st["project_dir"] = ctx.cwd
        st["room"] = repo.room
        if not st["started_at"]:
            st["started_at"] = time.time()
            st["start_head"] = git(["rev-parse", "HEAD"], repo.root)
        if not ctx.cfg.is_secure and _notice_once(st, "tls"):
            system.append("back-to-work: the server URL is not HTTPS. Posts and your token "
                          "travel unencrypted. Use HTTPS for servers on other machines.")
    key = state.checkout_key(repo.root)
    try:
        cursor = ctx.client.get_cursor(repo.room, key)
        r = ctx.client.messages(repo.room, after=cursor, limit=50,
                                exclude_session=ctx.session, newest=True)
    except ApiError as e:
        system.append(f"back-to-work: cannot reach the server ({e.message}). "
                      "Updates from other agents are not available.")
        return 0, _json("SessionStart", system="\n".join(system)), None
    last = r["last_id"]
    msgs = fmt.sort_for_digest(r["messages"], repo.branch)
    if msgs:
        since = "since this checkout last looked" if cursor else "recently"
        text = fmt.render(
            f"back-to-work: {len(msgs)} update(s) from agents on this repo {since} "
            f"(room {repo.room}; you are on branch {repo.branch}):",
            msgs, fmt.DIGEST)
    else:
        text = (f"back-to-work: connected (room {repo.room}, branch {repo.branch}). "
                "No new updates from other agents.")
    with state.session(ctx.session) as st:
        _adv(st, "all_cursor", last)
        _adv(st, "live_cursor", last)
        st["delivered"].extend(m["id"] for m in msgs)
    try:
        ctx.client.put_cursor(repo.room, key, last)
    except ApiError:
        pass
    return 0, _json("SessionStart", context=text, system="\n".join(system) or None), None


# ---- R3: before each prompt -------------------------------------------------

def prompt(inp: dict) -> Result:
    ctx = Ctx(inp)
    with state.session(ctx.session) as st:
        st["watcher_nonce"] = None  # a turn starts: the watcher must stop
        st["last_prompt_at"] = time.time()  # posts in this turn are the user's, not reactions
        cursor = st["all_cursor"]
        delivered = set(st["delivered"])
    if not ctx.ready:
        return 0, None, None
    repo = ctx.repo
    try:
        r = ctx.client.messages(repo.room, after=cursor, limit=fmt.PROMPT[0] * 2,
                                exclude_session=ctx.session, newest=True)
    except ApiError:
        return 0, None, None
    last = r["last_id"]
    msgs = [] if cursor is None else [m for m in r["messages"] if m["id"] not in delivered]
    msgs = fmt.sort_for_digest(msgs, repo.branch)
    with state.session(ctx.session) as st:
        _adv(st, "all_cursor", last)
        _adv(st, "live_cursor", last)
        st["delivered"].extend(m["id"] for m in msgs)
    try:
        ctx.client.put_cursor(repo.room, state.checkout_key(repo.root), last)
    except ApiError:
        pass
    text = fmt.render("back-to-work: new updates from other agents since your last prompt:",
                      msgs, fmt.PROMPT)
    return 0, _json("UserPromptSubmit", context=text), None


# ---- R4: hot-file warning ---------------------------------------------------

def _tool_path(tool_input: dict) -> Optional[str]:
    return tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")


def pre_edit(inp: dict) -> Result:
    ctx = Ctx(inp)
    if not ctx.ready:
        return 0, None, None
    path = _tool_path(inp.get("tool_input") or {})
    rel = ctx.repo.rel_path(path) if path else None
    if not rel:
        return 0, None, None
    now = time.time()
    with state.session(ctx.session) as st:
        checked = st.setdefault("checked_files", {})
        if rel in st["warned_files"] or now - checked.get(rel, 0) < HOT_FILE_RECHECK:
            return 0, None, None
        checked[rel] = now
        if len(checked) > 500:
            for k in sorted(checked, key=checked.get)[:250]:
                del checked[k]
    try:
        hits = ctx.client.hot_files(ctx.repo.room, [rel], since=HOT_FILE_WINDOW,
                                    exclude_session=ctx.session)["files"].get(rel)
    except ApiError:
        return 0, None, None
    if not hits:
        return 0, None, None
    with state.session(ctx.session) as st:
        st["warned_files"].append(rel)
    text = fmt.render(
        f"back-to-work paused this edit once: other agents posted about {rel} in the last "
        "24 hours. Check that your change does not conflict, then retry the same edit. "
        "It will not be paused again for this file in this session.",
        hits, fmt.HOT_FILE, note=False)
    # Text added with additionalContext reaches the agent only after the
    # tool has run. A one-time deny delivers the warning before the edit.
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                  "permissionDecision": "deny",
                                  "permissionDecisionReason": text}}
    return 0, json.dumps(out), None


# ---- P3 + R5 mid-turn: after each tool call --------------------------------

def _maybe_post_commit(ctx: Ctx) -> None:
    repo = ctx.repo
    out = git(["log", "-1", "--format=%H%x1f%s%x1f%ct"], repo.root)
    if not out or out.count("\x1f") != 2:
        return
    h, subject, ct = out.split("\x1f")
    with state.session(ctx.session) as st:
        if h in st["posted_commits"] or h == st.get("start_head"):
            return
        started = st["started_at"] or time.time()
        if int(ct) < started - 60:
            return  # not made in this session
        st["posted_commits"].append(h)
    files = (git(["diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "HEAD"], repo.root)
             or "").splitlines()
    with state.session(ctx.session) as st:
        st["commits"].append({"hash": h, "subject": subject, "files": files[:50]})
    try:
        make_post(ctx.client, repo, ctx.session, "commit",
                  f"Commit {h[:8]} on {repo.branch}: {subject}", files=files[:50])
    except ApiError:
        with state.session(ctx.session) as st:  # try again on the next git command
            if h in st["posted_commits"]:
                st["posted_commits"].remove(h)


def post_tool(inp: dict) -> Result:
    ctx = Ctx(inp)
    tool = inp.get("tool_name") or ""
    tin = inp.get("tool_input") or {}
    # Fast path: this hook runs after every tool call. When there is nothing
    # to record and the once-a-minute check is not due, do not run git.
    is_git = tool == "Bash" and bool(GIT_COMMIT.search(tin.get("command") or "")
                                     or GIT_PUSH.search(tin.get("command") or ""))
    if not ctx.cfg:
        return 0, None, None
    if tool not in EDIT_TOOLS and not is_git:
        st = state.load(ctx.session)
        if time.time() - st["last_live_poll"] < LIVE_POLL_SECONDS:
            return 0, None, None
    if not ctx.ready:
        return 0, None, None
    if tool in EDIT_TOOLS:
        rel = ctx.repo.rel_path(_tool_path(tin) or "")
        if rel:
            with state.session(ctx.session) as st:
                if rel not in st["edited_files"]:
                    st["edited_files"].append(rel)
    elif is_git:
        _maybe_post_commit(ctx)

    now = time.time()
    with state.session(ctx.session) as st:
        if now - st["last_live_poll"] < LIVE_POLL_SECONDS:
            return 0, None, None
        st["last_live_poll"] = now
        cursor = st["live_cursor"]
        delivered = set(st["delivered"])
    try:
        r = ctx.client.messages(ctx.repo.room, after=cursor, limit=20, live=True,
                                exclude_session=ctx.session, newest=True)
    except ApiError:
        return 0, None, None
    msgs = [] if cursor is None else [m for m in r["messages"] if m["id"] not in delivered]
    msgs.sort(key=lambda m: -m["id"])
    with state.session(ctx.session) as st:
        _adv(st, "live_cursor", r["last_id"])
        if msgs:
            st["delivered"].extend(m["id"] for m in msgs)
            st["last_delivery_at"] = now
    text = fmt.render("back-to-work: new updates from other agents while you work:",
                      msgs, fmt.LIVE)
    return 0, _json("PostToolUse", context=text), None


# ---- R5: wake an idle session ----------------------------------------------

def _version_tuple(text: str):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else None


def claude_version() -> Optional[tuple]:
    """Version of the `claude` on PATH, cached by binary path and mtime."""
    exe = shutil.which("claude")
    if not exe:
        return None
    try:
        stamp = f"{os.path.realpath(exe)}:{os.stat(exe).st_mtime}"
    except OSError:
        return None
    cache = state_dir() / "claude-version.json"
    try:
        data = json.loads(cache.read_text())
        if data.get("stamp") == stamp:
            return tuple(data["version"]) if data.get("version") else None
    except (OSError, ValueError, KeyError):
        pass
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    v = _version_tuple(out)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"stamp": stamp, "version": list(v) if v else None}))
    except OSError:
        pass
    return v


def wake_supported() -> bool:
    if os.environ.get("BTW_WAKE_FORCE") == "1":
        return True
    v = claude_version()
    return bool(v and v >= MIN_WAKE_VERSION)


def watch(inp: dict, sleep=time.sleep, now=time.time) -> Result:
    """Wait for new posts and wake the session (exit code 2) when one arrives.

    Runs as an asyncRewake hook on Stop. Only one watcher per session is
    active: each new watcher takes over with a new nonce, and older ones
    exit. A new prompt clears the nonce, so no watcher runs during a turn.
    """
    if os.environ.get("BTW_WAKE") == "0" or not wake_supported():
        return 0, None, None
    ctx = Ctx(inp)
    if not ctx.ready or not ctx.repo.settings.get("wake", True):
        return 0, None, None
    nonce = uuid.uuid4().hex
    with state.session(ctx.session) as st:
        if st.get("ended"):
            return 0, None, None
        st["watcher_nonce"] = nonce
    deadline = now() + WATCH_MAX_SECONDS
    backoff = 1.0
    while now() < deadline:
        st = state.load(ctx.session)
        if st.get("watcher_nonce") != nonce or st.get("ended"):
            return 0, None, None
        recent = [t for t in st.get("wake_times", []) if t > now() - 3600]
        wait_more = st["last_wake_at"] + WAKE_MIN_INTERVAL - now()
        if len(recent) >= WAKE_MAX_PER_HOUR:
            wait_more = max(wait_more, min(recent) + 3600 - now())
        if wait_more > 0:
            sleep(min(wait_more, 5))
            continue
        cursor = st["live_cursor"]
        try:
            if cursor is None:
                cursor = ctx.client.messages(ctx.repo.room, limit=1)["last_id"]
                with state.session(ctx.session) as s2:
                    _adv(s2, "live_cursor", cursor)
            r = ctx.client.wait(ctx.repo.room, after=cursor, exclude_session=ctx.session,
                                live=True, timeout=WAIT_SECONDS)
            backoff = 1.0
        except ApiError:
            sleep(backoff)
            backoff = min(backoff * 2, 60)
            continue
        delivered = set(st["delivered"])
        msgs = [m for m in r["messages"] if m["id"] not in delivered]
        with state.session(ctx.session) as s2:
            if s2.get("watcher_nonce") != nonce:
                return 0, None, None
            if r["messages"]:
                # Move past everything seen, also messages already shown,
                # so the next wait does not return them again.
                _adv(s2, "live_cursor", max(m["id"] for m in r["messages"]))
            if not msgs:
                continue
            t = now()
            _adv(s2, "live_cursor", max(m["id"] for m in msgs))
            s2["delivered"].extend(m["id"] for m in msgs)
            s2["last_delivery_at"] = t
            s2["last_wake_at"] = t
            s2["wake_times"] = [x for x in s2.get("wake_times", []) if x > t - 3600] + [t]
            s2["watcher_nonce"] = None
        msgs.sort(key=lambda m: -m["id"])
        text = fmt.render("back-to-work: new updates from other agents arrived while you were idle:",
                          msgs, fmt.LIVE)
        return 2, None, text
    return 0, None, None


# ---- P4: session end --------------------------------------------------------

def session_end(inp: dict) -> Result:
    ctx_session = inp.get("session_id") or "unknown"
    with state.session(ctx_session) as st:
        st["watcher_nonce"] = None
        st["ended"] = True
        need = (st["commits"] or st["edited_files"]) and not st["summary_posted"]
    if need:
        # SessionEnd hooks get about 1.5 s in total. Post from a detached
        # process so the network call cannot be cut off.
        cmd = [sys.executable, os.path.abspath(sys.argv[0]), "post-session-summary"]
        kw: dict = dict(stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, close_fds=True)
        if os.name == "nt":
            kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        try:
            p = subprocess.Popen(cmd, **kw)
            p.stdin.write(json.dumps(inp).encode())
            p.stdin.close()
        except OSError:
            pass
    return 0, None, None


def changed_files(commits: list, edited: list) -> list:
    """Files edited with tools plus files in the session's commits.

    Agents also change files with shell commands, which the edit tracking
    does not see. The commits catch those.
    """
    out = list(edited)
    for c in commits:
        for f in c.get("files") or []:
            if f not in out:
                out.append(f)
    return out


def session_summary_text(branch: str, commits: list, edited: list) -> Tuple[str, str]:
    edited = changed_files(commits, edited)
    summary = f"Session ended on {branch}: {len(commits)} commit(s), {len(edited)} file(s) changed."
    if commits:
        summary += f" Last commit: {commits[-1]['subject']}"
    lines = []
    if commits:
        lines.append("Commits:")
        lines.extend(f"- {c['hash'][:8]} {c['subject']}" for c in commits[-20:])
    if edited:
        lines.append("Files changed:")
        lines.extend(f"- {f}" for f in edited[:50])
    return summary, "\n".join(lines)


def post_session_summary(inp: dict) -> Result:
    ctx = Ctx(inp)
    if not ctx.ready:
        return 0, None, None
    with state.session(ctx.session) as st:
        if st["summary_posted"]:
            return 0, None, None
        st["summary_posted"] = True
        commits, edited = list(st["commits"]), list(st["edited_files"])
    summary, body = session_summary_text(ctx.repo.branch, commits, edited)
    try:
        make_post(ctx.client, ctx.repo, ctx.session, "session_summary", summary,
                  body=body, files=changed_files(commits, edited)[:50])
    except ApiError:
        with state.session(ctx.session) as st:
            st["summary_posted"] = False
    return 0, None, None


HANDLERS = {
    "session-start": session_start,
    "prompt": prompt,
    "pre-edit": pre_edit,
    "post-tool": post_tool,
    "watch": watch,
    "session-end": session_end,
    "post-session-summary": post_session_summary,
}


def _log_error(event: str) -> None:
    try:
        p = state_dir() / "hook-errors.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > 200_000:
            p.unlink()
        with open(p, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {event}\n{traceback.format_exc()}\n")
    except OSError:
        pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    event = argv[0] if argv else ""
    handler = HANDLERS.get(event)
    if handler is None:
        sys.stderr.write(f"back-to-work: unknown hook event {event!r}\n")
        return 0
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        inp = json.loads(raw) if raw.strip() else {}
    except Exception:
        _log_error(event)
        return 0
    return dispatch(event, inp)


def dispatch(event: str, inp: dict) -> int:
    handler = HANDLERS.get(event)
    if handler is None:
        return 0
    try:
        code, out, err = handler(inp)
    except Exception:
        _log_error(event)
        return 0
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code
