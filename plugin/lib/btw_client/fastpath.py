"""Hook entry with a fast path.

PostToolUse runs after every tool call. Most calls need no work: no edit to
record, no git command, and the once-a-minute check is not due. This module
decides that with only json, os, re, and time loaded, and loads the full hook
code only when there is work to do.
"""

from __future__ import annotations

import json
import re
import sys
import time

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
GIT = re.compile(r"\bgit\b[^|;&\n]*\b(?:commit|push)\b")
LIVE_POLL_SECONDS = 60  # same as hooks.LIVE_POLL_SECONDS (a test checks this)


def post_tool_is_noop(inp: dict) -> bool:
    tool = inp.get("tool_name") or ""
    if tool in EDIT_TOOLS:
        return False
    if tool == "Bash" and GIT.search((inp.get("tool_input") or {}).get("command") or ""):
        return False
    from .config import load_config
    if load_config() is None:
        return True
    from . import state
    st = state.load(inp.get("session_id") or "unknown")
    return time.time() - (st.get("last_live_poll") or 0) < LIVE_POLL_SECONDS


def run(argv) -> int:
    event = argv[0] if argv else ""
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        inp = json.loads(raw) if raw.strip() else {}
    except Exception:
        return 0
    if event == "post-tool":
        try:
            if post_tool_is_noop(inp):
                return 0
        except Exception:
            pass
    from .hooks import dispatch
    return dispatch(event, inp)
