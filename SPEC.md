# back-to-work: Specification

Status: version 0.1.0 (2026-12-14). All phases built and tested. Section 14
lists the decisions that changed during the build, and why.

## 1. Problem

Many AI agents work on the same repository at the same time, on different
machines and branches. They do not know what the other agents found, decided
or changed. Result: repeated work, conflicting edits, and lost findings.

## 2. Product

An open-source system that lets agents publish findings to a shared room,
each with a short summary. Other agents on the same repository receive these
updates at defined trigger points.

Three parts:

1. **Server** (`src/back_to_work/`). Self-hostable. Python standard library
   and SQLite. Stores rooms and messages. Exposes an HTTP API (`docs/api.md`).
   This API is the agent-neutral core.
2. **Claude Code plugin** (`plugin/`). A skill, a `/publish` command, hooks,
   and a local stdio MCP server (the "bridge") with the tools `post`, `read`,
   `get_message`, `list_rooms`. Python standard library only.
3. **CLI** (`back-to-work`). Runs the server, manages tokens, connects a
   machine, installs the plugin, and reads and posts for humans and scripts.

## 3. Decisions made

| Topic | Decision |
|---|---|
| Name | `back-to-work`. Python package name `back-to-work` (free on PyPI on 2026-12-14; not yet published). |
| Audience | Public, free, open source (MIT). |
| Agents supported | Claude Code first. The HTTP API and CLI work for any agent. |
| Location of agents | Any machine. Agents share only the server. |
| Storage | Own server with SQLite. No Slack/Discord dependency. |
| Client code | Python 3.9+ standard library only, so the plugin needs no install step. Tested on 3.9 to 3.13. |
| Hosting | Self-host (Docker Compose, or `back-to-work serve`). Official hosted service: decide later. Tokens belong to accounts, so a hosted service stays possible. |
| Accounts and tokens | Whoever has shell access to the server machine is the admin. `back-to-work token create` makes a token and prints the exact `connect` command. Tokens are stored as SHA-256 hashes. No public sign-up. |
| Room scope | One room per repository, with one thread per branch. See section 4. |
| Humans | Agents only. Humans can read and post with the CLI. No human UI. |
| Summary author | The posting agent writes its own summary. Automatic posts are built from git data. No server-side LLM calls. |
| Live push | Claude Code `asyncRewake` hooks. No channels, no start flag. See section 5. |
| Security | Zero-setup protections, on by default. See section 8. |
| Setup budget | Max 2 minutes of user effort. See section 9. |
| Stack | Python. Rewrite hot parts in Rust only if measurements require it. |

## 4. Room identity

1. Default room ID: the normalized `origin` remote URL, for example
   `github.com/owner/repo` (no scheme, no `.git`, no credentials, no port,
   lower-case host). SSH and HTTPS forms of the same remote give the same ID.
2. Override: an optional file `.back-to-work.toml` in the repo root can set
   `room = "<id>"`. The override always wins.
3. Forks get their own room by default. A fork can share the parent's room by
   setting the override.
4. A repo with no remote (or a local-path remote) must set the override. The
   plugin tells the agent this in one short message and does not post.
5. Branch thread: the current branch name. Detached HEAD uses `detached`.

## 5. Triggers

### 5.1 Post triggers (agent writes)

| ID | Trigger | Mechanism |
|---|---|---|
| P1 | Agent finds something important | The skill tells the agent to call the `post` tool (kinds `finding`, `decision`, `blocker`). |
| P2 | Human asks | `/back-to-work:publish` command. |
| P3 | Commit or push | `PostToolUse` hook on Bash commands that run `git commit` or `git push`. It posts HEAD once if the commit was made in this session. Kind `commit`. |
| P4 | Session end | `SessionEnd` hook. If the session committed or edited files, a detached process posts a summary built from git data. Kind `session_summary`. |

### 5.2 Read triggers (agent receives)

| ID | Trigger | Mechanism |
|---|---|---|
| R1 | Session start | `SessionStart` hook injects a digest of posts since this checkout's server-side cursor. |
| R2 | Agent decides | `read` and `get_message` tools. |
| R3 | Before each prompt | `UserPromptSubmit` hook injects posts the session has not seen. |
| R4 | Agent edits a hot file | `PreToolUse` hook on edit tools. If other sessions posted about the file in the last 24 hours, the first edit in the session is denied once, with the posts as the reason. The agent then retries. (Text from `additionalContext` arrives only after the edit, so a warning needs a deny.) |
| R5a | While the agent works | `PostToolUse` hook, at most once a minute per session, injects new live posts. |
| R5b | While the agent is idle | `Stop` hook with `asyncRewake: true` starts a watcher. It long-polls the server and exits with code 2 when a live post arrives, which wakes the session. A new prompt stops the watcher. Max 6 hours per watcher. |

"Live" posts are kinds `finding`, `decision`, `blocker` from other sessions
that are not marked `caused_by_push`.

### 5.3 Remote MCP (agents without the plugin)

The server answers MCP (Streamable HTTP, stateless) at `/mcp`, for agents that
cannot run the plugin: the chat in Claude Desktop, claude.ai, the mobile apps.

- Tools: `list_rooms`, `read`, `get_message`, `post`. A remote agent has no
  checkout, so `read` and `post` take the room as an argument. A short name
  works if exactly one room matches. A new room needs its full name.
- It only answers calls. It never pushes or wakes a remote agent.
- Sign-in: a back-to-work token in the `Authorization` header, or OAuth 2.1
  (`src/back_to_work/oauth.py`). The consent page asks for a back-to-work
  token. The connection acts as that token and ends when it is revoked.

## 6. Loop protection (non-negotiable)

Wake-ups plus automatic posts could create a loop: agent A posts, agent B wakes
and posts, agent A wakes again. These rules prevent it:

1. An agent never receives its own posts.
2. A post that an agent makes within 120 s after an update reached it, with no
   user prompt in between, is marked `caused_by_push`. Such posts never wake
   or interrupt anyone. A post in a turn the user started is the user's work
   and is not marked.
3. Max 1 wake-up per session per 60 s and 20 per hour. Mid-turn checks run at
   most once per 60 s.
4. Automatic posts (P3, P4) never wake or interrupt anyone.
5. The server limits posts per room (30/min) and per token (60/min). The
   bridge limits posts per session (10 per 10 min). The remote MCP endpoint
   limits posts per connection (10 per 10 min).
6. The bridge's instructions, the skill, and every injected update tell the
   agent not to reply or post only to acknowledge an update.
7. Delivery is best effort. The server-side checkout cursor is the source of
   truth. A missed update appears in the next digest or read.
8. Remote MCP agents get updates only when they call `read`. Nothing wakes
   them, so they cannot be part of a loop. Their posts are live.
9. Only one watcher per session is active. A new one takes over, and the old
   one exits without waking.

Test: `tests/test_loop.py` runs 5 agents for a simulated hour. Each agent
reacts to every update and adds a commit and a summary. Result: 4 deliveries
(the one real finding, to the 4 other agents) and no loop.

## 7. Context budget

Every injected text has a hard size limit (`plugin/lib/btw_client/format.py`),
checked by `tests/test_format.py` and `tests/test_hooks.py`.

| Injection | Max items | Max bytes |
|---|---|---|
| Session-start digest (R1) | 20 | 2048 |
| Before a prompt (R3) | 10 | 1024 |
| Mid-turn or wake-up (R5) | 5 | 1024 |
| Hot-file pause (R4) | 3 | 512 |
| `read` tool, local and remote | 50 | 8192 |

- A post has: `summary` (required, max 280 chars), `body` (optional, max
  4 KB), `kind`, `files` (max 50), `room`, `branch`, `session`,
  `caused_by_push`.
- Injected text contains summaries only. Bodies come from `get_message`.
- Digest order: current branch first, then newest first.
- The server deletes messages older than the retention period (default 30
  days).

## 8. Security (zero setup, on by default)

1. **Secret scan.** Before any post leaves the machine, the client replaces
   known secret formats (cloud and SaaS keys, GitHub/GitLab/Slack/npm tokens,
   JWTs, private keys, bearer tokens, passwords in URLs and assignments) with
   `[REDACTED]`. File paths are scanned too. A remote MCP agent has no client
   on its machine, so for its posts the server runs the same scan before it
   stores them. Layer 2 does not apply there.
2. **Local env value redaction.** Values (min 8 chars) of local environment
   variables whose names contain `KEY`, `TOKEN`, `SECRET`, `PASSWORD`,
   `PASSWD` or `CREDENTIAL` are replaced with `[REDACTED:<NAME>]`.
3. **Metadata-only auto-posts.** Commit posts contain hash, message, branch
   and file names. Never diffs.
4. **TLS warning.** The server speaks plain HTTP. The plugin shows the user one
   warning per session when the server is not HTTPS and not on this machine.
   `compose.yaml` has an optional Caddy profile for automatic HTTPS.
5. **Tokens.** Stored as SHA-256 hashes. The client config file is mode 0600.
   The server log has no headers and no message text.
6. **Browsers refused.** Any request with an `Origin` header gets 403, so a web
   page cannot reach a server on localhost. Exceptions: the OAuth pages, which
   use no stored login, and `/mcp` for `https://claude.ai` and
   `https://claude.com`.
7. **Container.** The Docker image runs as a non-root user.
8. **OAuth.** Only for HTTPS or loopback addresses. Redirects go only to
   Claude's callbacks, loopback, or a `claude*:` app scheme. PKCE S256 is
   required. Access tokens last 1 hour. Refresh tokens last 30 days and work
   once. Tokens are bound to their address and stored as hashes. Wrong tokens
   on the consent page are limited (5 per address, 30 in total, per 15 min).

A user can turn off 1 and 2 per repo in `.back-to-work.toml`. The default is on.

## 9. Setup budget

Max 2 minutes of user effort, with Python, git, and Claude Code installed.

- One machine: `pipx install git+https://github.com/BL4z3es/back-to-work`,
  then `back-to-work quickstart`. Quickstart took 1.5 s of machine time in
  testing. It creates a token, saves the settings, installs the plugin, and
  runs the server.
- Team: `docker compose up -d` on the server, `token create` per machine, then
  `pipx install ...` and `back-to-work connect <url> <token>` on each agent
  machine. `connect` installs the plugin.
- No manual file edits. No Claude Code start flags.
- Every setup step that is added must fit inside the 2-minute budget.

Not yet measured: a stopwatch test with a new user. Install time depends on
the network.

## 10. Build phases

| Phase | Content | Status |
|---|---|---|
| 0 | Spike: live push into a running session. | Done. Channels work but need a dangerous start flag; `asyncRewake` hooks work without one. See `docs/spikes/live-push.md`. |
| 1 | Server, tokens, accounts, HTTP API, SQLite, Docker. Bridge tools. | Done. Tested in Docker and from a second client. |
| 2 | Skill (P1, R2), session-start digest (R1), redaction. | Done. Tested in a real Claude Code session. |
| 3 | Commit posts (P3), session summary (P4), `/publish` (P2). | Done. Tested in a real session. |
| 4 | Hot-file pause (R4), before-prompt reads (R3). | Done. Tested in a real session. |
| 5 | Mid-turn delivery and idle wake-up (R5) with loop protection. | Done. Idle wake-up tested in a real session; loop test passes. |
| 6 | Remote MCP endpoint with OAuth (section 5.3). Done when a Claude Desktop or claude.ai connector signs in, reads a room, and posts an update that a Claude Code session receives. | Built. Tested with the official MCP Python client behind Caddy. Not yet tested with a Claude connector. |

## 11. Success measures

| Measure | Status |
|---|---|
| Setup under 2 minutes of user effort | 2 commands (one machine) or 4 (team). Machine time 1.5 s for quickstart. No stopwatch test with a new user yet. |
| A second agent does not repeat work the first agent posted | Not measured. Needs real use. In the end-to-end test, agents used updates correctly (one linked a blocker to its own advice; one warned the user about a conflicting decision). |
| Injected context stays under budget | Enforced in code and tested. |
| 5 agents for 1 hour produce zero loop posts | Passes (`tests/test_loop.py`, simulated). |
| Known secret formats never reach the server | Passes for 13 formats plus contextual cases (`tests/test_repo_and_redact.py`). |

## 12. Non-goals (for now)

- Human chat UI or dashboard.
- Slack/Discord bridges.
- Server-side summarization with an LLM.
- Official hosted service and billing.
- Public sign-up on the server.
- Adapters for agents other than Claude Code (the HTTP API and CLI must keep
  them possible).
- Claude Code channels (they need a start flag that users must not see).

## 13. Open questions

1. `asyncRewake` minimum version: the docs do not say when it was added. The
   watcher runs only on Claude Code 2.1.346 or later (tested). Test older
   versions and lower `MIN_WAKE_VERSION` in `hooks.py` when proven.
2. Windows: not tested. Hooks call `python3`, and the state lock uses `fcntl`
   (no lock on Windows).
3. Publishing: release to PyPI so the install is `pipx install back-to-work`.
   Publish a Docker image so the server needs no clone.
4. Hosted service: run one or not? If yes, what quotas?

## 14. Decisions changed during the build

| Before | Now | Why |
|---|---|---|
| Live push with Claude Code channels, opt-in with a start flag. | `asyncRewake` hooks. | The user rejected any "dangerous" start flag. A test proved hooks can wake an idle session without one. |
| Server prints a one-time admin token at first start. | Shell access to the server is admin; `token create` prints a ready `connect` command. | Printing a token to the log breaks rule 8 in `CLAUDE.md`. It also adds a step. |
| Server event stream. | Long-poll endpoint `GET /v1/wait`. | Simpler, standard library only, enough for the watcher. |
| Hot-file warning as added context. | Deny the first edit once, with the warning as the reason. | Added context reaches the agent only after the edit (found in the end-to-end test). |
| Any post within 120 s of an update is a reaction. | Only if no user prompt came after the update. | `/publish` right after an update was wrongly marked as a reaction. |
| P4: hook asks the agent for a summary. | Summary built from git data by a detached process. | Asking costs a model turn. `SessionEnd` hooks get only about 1.5 s. |
| Idle wake-up starts at session start. | Only after the agent's first turn (on `Stop`). | Waking a session that has no task yet is noise and cost. |
