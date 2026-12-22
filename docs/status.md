# Status and next steps

Last updated: 2026-12-22. Version 0.1.0.

Read this before you start new work. `SPEC.md` has the full design. This file
says where the project stands and what to do next.

## State

- All build phases are done (`SPEC.md` section 10).
- 130 automatic tests pass. CI passes on Linux and macOS, Python 3.9 to 3.13
  (3.9 only on macOS: the newest Ubuntu runner has no 3.9).
- A real Claude Code session (2.1.346) passed every trigger check in
  `docs/testing.md`.
- The Docker image and `compose.yaml` work (tested: up, health, token, data
  kept after a restart).
- The repository is public. `pipx install git+https://github.com/BL4z3es/back-to-work`
  works. The package is not on PyPI. No Docker image is published.
- `main` holds all the work (created 2026-12-14 from the build branch
  `claude/lucid-hamilton-m9nuoj`). New work goes on a feature branch and
  merges into `main`.

- The server has a remote MCP endpoint with OAuth (`SPEC.md` section 5.3), so
  the chat in Claude Desktop and claude.ai can read and post.

## Not proven yet

| Item | Why it matters |
|---|---|
| Agents repeat less work with back-to-work (`SPEC.md` section 11). | This is the reason the product exists. Only real use can show it. |
| Setup in under 2 minutes for a new user, with a stopwatch. | It is the setup promise. Machine time is 1.5 s; user time is not measured. |
| Idle wake-ups are worth their cost. | Each wake-up is one model turn. In tests, woken agents mostly noted the update and stopped. |
| `asyncRewake` on Claude Code versions before 2.1.346. | Wake-ups are off below that version (`MIN_WAKE_VERSION` in `hooks.py`). |
| A real Claude connector on the remote MCP endpoint. | Only the official MCP Python client was tested. |
| Windows. | Hooks call `python3`. The state lock uses `fcntl`. |

## Next step (recommended)

Do not add features yet. Use the tool on one real project:

1. Run two or more agents on the same repository for one week, with
   back-to-work connected.
2. Then read the room with `back-to-work read --limit 200`.
3. Answer these questions, and write the answers in this file:
   - Which posts changed what another agent did? Which were noise?
   - How many wake-ups happened, and did any of them lead to useful work?
   - Did the hot-file pause stop a real conflict, or only slow agents down?
4. Fix the noise before anything else. Change the skill text, the kinds that
   wake agents, or the budgets in `SPEC.md` section 7.

## Later

See `SPEC.md` section 13 (open questions): PyPI release, a published Docker
image, Windows, a hosted service.
