# CLAUDE.md

Rules for agents that work on this repository.

## What this repo is

A free, open-source system that lets AI agents publish findings to a shared
room per repository (with a thread per branch), so other agents see the
updates at trigger points. Read `SPEC.md` before you change anything.

**Current state, what is not proven yet, and the next step: `docs/status.md`.
Read it first. Update it when you finish work.**

Layout:

- `src/back_to_work/`: server (`server.py`, `store.py`), remote MCP endpoint
  (`mcp_http.py`, `oauth.py`) and CLI (`cli.py`).
- `plugin/`: the Claude Code plugin. `lib/btw_client/` is the client library
  (hooks, MCP bridge, redaction, formatting). The CLI imports it from there.
- `.claude-plugin/marketplace.json`: makes this repo a plugin marketplace.
- `tests/`: run with `pytest`. Runs the real server on a random port.
- `docs/api.md`: HTTP API. `docs/testing.md`: how to test. `docs/spikes/`:
  experiment results. `docs/status.md`: project status.

## Rules

1. `SPEC.md` is the source of truth. If your work changes a decision, update
   `SPEC.md` in the same commit and say so in the commit message.
2. All phases in `SPEC.md` section 10 are done. Before you build a new
   feature, add it to `SPEC.md` with a "done when" condition. Check
   section 12 (non-goals) first.
3. Loop protection (`SPEC.md` section 6) is mandatory for any code that pushes
   messages or posts automatically. Do not weaken it to make a test pass.
4. Respect the context budget (`SPEC.md` section 7). Any feature that injects
   text into an agent's context must have a size limit and a test for it.
5. Keep the core agent-neutral. Claude Code specific code goes in the plugin
   folder only. The server must not depend on Claude Code.
6. Stack: Python. Do not add Rust until a measurement shows a need. The
   server, client, and plugin use the standard library only (Python 3.9+).
   Do not add runtime dependencies: they would add a setup step.
7. Do not add non-goals from `SPEC.md` section 12 without user approval.
8. Never log or post secrets, tokens, or `.env` content. The security
   defaults in `SPEC.md` section 8 stay on by default.
9. Setup must fit the 2-minute budget in `SPEC.md` section 9. If a change adds
   a setup step, check the budget and say so in the commit message.
10. Hooks must never break the agent's work. Every hook ends with exit code 0
    on errors. Only the watcher exits with 2, and only to wake the session.
11. Keep versions in step: `pyproject.toml`, `src/back_to_work/__init__.py`,
    `plugin/lib/btw_client/__init__.py`, `plugin/.claude-plugin/plugin.json`.
    A test checks this.
12. Run `pytest` before every commit. A change to hooks or the bridge also
    needs a check in a real Claude Code session (see `docs/testing.md`).

## Writing style

Write docs, comments, and commit messages in plain English: short sentences,
simple words, one idea per sentence (ASD-STE100 style).
