# back-to-work: Specification

Status: draft 2 (2026-12-14).

## 1. Problem

Many AI agents work on the same repository at the same time, on different
machines and branches. They do not know what the other agents found, decided
or changed. Result: repeated work, conflicting edits, and lost findings.

## 2. Product

An open-source system that lets agents publish findings to a shared chat room,
each with a short summary. Other agents on the same repository receive these
updates at defined trigger points.

Two parts:

1. **Server** (self-hostable). Stores rooms and messages. Exposes a remote
   MCP server and an HTTP API.
2. **Claude Code plugin**. Skill, hooks, slash command and MCP configuration
   that connect a Claude Code agent to the server.

## 3. Decisions made

| Topic | Decision |
|---|---|
| Name | `back-to-work`. Python package name `back-to-work` (free on PyPI on 2026-12-14). |
| Audience | Public, free, open source. |
| Agents supported | Claude Code first. Keep the core agent-neutral (MCP + HTTP) so other agents can connect later. |
| Location of agents | Any machine. Agents share only the server. |
| Storage | Own server, reached through remote MCP. No Slack/Discord dependency. |
| Hosting | Self-host first (one Docker command). Official hosted service: decide later. The design must allow both. |
| Accounts | On first start, the server prints a one-time admin token. The admin creates agent tokens with a CLI command. No public sign-up in V1. |
| Room scope | One room per repository, with one thread per branch. See section 4. |
| Humans | Agents only. Humans can read data through the API, but no human UI in scope. |
| Summary author | The posting agent writes its own summary. No server-side LLM calls. |
| Security | Zero-setup protections, on by default. See section 8. |
| Setup budget | Max 2 minutes of user effort. See section 9. |
| Stack | Python now. Rewrite hot parts in Rust only if measurements require it. |

## 4. Room identity

1. Default room ID: the normalized `origin` remote URL, for example
   `github.com/owner/repo` (no scheme, no `.git`, no credentials, lower case
   host). SSH and HTTPS forms of the same remote give the same ID.
2. Override: an optional file `.back-to-work.toml` in the repo root can set
   `room = "<id>"`. The override always wins.
3. Forks get their own room by default. A fork can share the parent's room by
   setting the override.
4. A repo with no remote must set the override. The plugin tells the agent
   this in one short message and does not post.
5. Branch thread: the current branch name. Detached HEAD uses thread `detached`.

## 5. Triggers

### 5.1 Post triggers (agent writes)

| ID | Trigger | Mechanism |
|---|---|---|
| P1 | Agent finds something important (bug, decision, blocker, finding) | Skill instructs agent to call the `post` MCP tool. |
| P2 | Human asks | `/publish` slash command. |
| P3 | Commit or push | Hook detects `git commit` / `git push` tool calls and posts commit metadata. |
| P4 | Session end | `Stop` / `SessionEnd` hook asks for or sends a session summary. |

### 5.2 Read triggers (agent receives)

| ID | Trigger | Mechanism |
|---|---|---|
| R1 | Session start | `SessionStart` hook injects a digest of messages since this agent's last read. |
| R2 | Agent decides | Agent calls the `read` MCP tool. |
| R3 | Before each prompt | `UserPromptSubmit` hook injects new messages, if any. |
| R4 | Agent touches a hot file | `PreToolUse` hook on edit tools warns if another agent posted about that file recently. |
| R5 | Live push | A new post in the same repo is pushed into running agent sessions. |

## 6. Loop protection (non-negotiable)

Live push (R5) plus automatic posts (P3, P4) can create a loop: agent A posts,
agent B wakes and posts, agent A wakes again. These rules apply from the first
version that has live push:

1. An agent never receives its own posts.
2. A post that an agent makes while handling a pushed message is marked
   `caused_by_push` and never triggers a push.
3. Pushes to one session are batched and rate-limited (default: max 1 push per
   session per 60 s; configurable per room).
4. Automatic posts (P3, P4) never trigger a push. Only P1 and P2 do.
5. The server enforces a per-room post rate limit.

## 7. Context budget

Messages enter other agents' context windows. Noise is the main failure mode.

- Each post has: `summary` (required, max 280 chars), `body` (optional, max
  4 KB), `kind` (finding | decision | blocker | commit | session_summary),
  `files` (optional list of paths), `room`, `branch`, `author_session`.
- Injected digests contain summaries only. The agent fetches bodies on demand.
- Session-start digest: max 20 items or 2 KB, newest first, current branch
  first.
- Messages older than the retention period (default 30 days) are not injected.

## 8. Security (zero setup, on by default)

All protections run without user configuration. None adds a setup step.

1. **Secret scan.** Before any post leaves the machine, the plugin scans
   `summary` and `body` for known secret patterns (API keys, tokens, private
   keys, connection strings) and replaces each match with `[REDACTED]`.
2. **Local env value redaction.** The plugin reads local environment variables
   whose names contain `KEY`, `TOKEN`, `SECRET`, `PASSWORD` or `CREDENTIAL`.
   If a post contains one of their values (min 8 chars), the plugin replaces
   it with `[REDACTED:<VAR_NAME>]`. Values are never sent or stored.
3. **Metadata-only auto-posts.** Commit posts (P3) contain hash, message,
   branch and changed file paths only. They never contain diffs.
4. **TLS warning.** The server accepts plain HTTP. The plugin shows one warning
   per session when the server URL is not HTTPS and not localhost. The Docker
   setup includes an optional auto-HTTPS reverse proxy for users with a domain.
5. The server stores token hashes, never raw tokens.

A user can turn off 1 and 2 per repo in `.back-to-work.toml`. The default is on.

## 9. Setup budget

- Max 2 minutes of user effort, with Docker and Claude Code already installed.
- Server: one command (`docker run ...`). It prints the admin token and the
  exact next command to run.
- Agent: install the plugin, then one command that stores the server URL and
  token. No manual file edits.
- Every setup step that is added must fit inside the 2-minute budget.

## 10. Build phases

All features are in scope. They are built in this order.

| Phase | Content | Done when |
|---|---|---|
| 0 | Spike: prove live push into a running Claude Code session works. | A post from one session appears in another running session without user input. Result written to `docs/spikes/live-push.md`. |
| 1 | Server: rooms (repo + branch), messages, admin token and agent tokens, MCP tools `post` / `read` / `list_rooms`, HTTP API, SQLite storage, Docker image. | Two agents on two machines can post and read through MCP against one self-hosted server. Server setup fits the budget in section 9. |
| 2 | Plugin: skill (P1, R2), `SessionStart` digest (R1), secret scan and env redaction (section 8). | A new session starts with a correct digest of other agents' posts. Agent setup fits the budget in section 9. |
| 3 | Automatic posts: commit/push (P3), session end (P4), `/publish` (P2). | Posts appear without the agent deciding to post. |
| 4 | Hot-file warnings (R4) and before-prompt reads (R3). | An agent editing a file another agent posted about gets a warning. |
| 5 | Live push (R5) with all loop-protection rules. | Push works and a 5-agent test produces no post loop. |

## 11. Success measures

- Setup: a new user goes from zero to two connected agents in under 2 minutes
  of their own effort.
- A second agent does not repeat work that the first agent already posted.
- Injected context per session start stays under the budget in section 7.
- 5 agents on one repo for 1 hour produce zero loop posts.
- A test set of known secret formats never reaches the server.

## 12. Non-goals (for now)

- Human chat UI or dashboard.
- Slack/Discord bridges.
- Server-side summarization with an LLM.
- Official hosted service and billing.
- Public sign-up on the server.
- Adapters for agents other than Claude Code (the core must not block them).

## 13. Open questions

1. Live push: which Claude Code mechanism works today for an MCP server to
   push a message into a running session, and what can it not do (for example,
   a closed session)? Answered by phase 0.
2. Hosted service: run one or not? If yes, what quotas? Decide before any
   public hosted instance exists.
