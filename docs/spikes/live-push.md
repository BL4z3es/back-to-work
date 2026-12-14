# Spike: live push into a running Claude Code session

Date: 2026-12-14. Claude Code version: 2.1.346. Phase 0 of `SPEC.md`.

## Result

**Live push works.** A message sent from outside reached a running Claude Code
session with no user input. The session handled it as a new turn.

The mechanism is Claude Code **channels** (research preview). An MCP server
that runs over stdio declares the capability `experimental."claude/channel"`.
It then sends the notification `notifications/claude/channel` with
`params.content` (text) and `params.meta` (string attributes). Claude sees:

```text
<channel source="btw" msg_id="m1" kind="finding">...content...</channel>
```

## What we tested

| # | Test | Result |
|---|---|---|
| 1 | Python server, stdlib only (no MCP SDK, no Node). | Works. Node is not required. |
| 2 | Push to an idle session (server given with `--mcp-config`). | Works. Session woke, answered through the `reply` tool. |
| 3 | Two pushes at once. | Both delivered in one turn. |
| 4 | Push while the agent is mid-turn. | Queued. Delivered as a new turn after the current turn ends. No interruption. |
| 5 | Push without the start flag. | Server sent it. Claude Code dropped it silently. |
| 6 | Server inside a plugin, loaded with `--dangerously-load-development-channels plugin:back-to-work@btw-local`. | Works. |
| 7 | Same as 6, from the repo files in `spikes/live-push/plugin`. | Works. |

## Findings that change the design

1. **Stdio only.** The docs say channels work only over stdio. So Claude Code
   cannot receive pushes straight from a remote MCP server. The plugin must run
   a **local bridge** process. The bridge talks to the remote server and sends
   the channel notifications. (Not tested: HTTP transport. The docs do not
   list it.)
2. **A start flag is required in every session.** Without it, pushes are
   dropped with no error. Until the plugin is on Anthropic's channel allowlist,
   the flag is `--dangerously-load-development-channels plugin:<name>@<mkt>`,
   and each start shows a warning screen that the user must confirm.
3. **Org policy.** claude.ai Team and Enterprise block channels until an org
   owner enables them. Pro, Max and Console API key users are allowed by
   default. Not available on Bedrock, Vertex or Foundry.
4. **No delivery receipt.** Claude Code does not acknowledge a notification.
   Messages sent in the first seconds after start are dropped ("Messages are
   dropped until it loads"). So push is best effort. The server-side read
   cursor and the session-start digest must be the source of truth.
5. **Agents treat pushes as information, not orders.** In tests 6 and 7 the
   agent said: "It's a notification, not a request from you, so I haven't
   acted on it." This is safe. It also means a push cannot make an agent
   change its work by itself.
6. **The server's instructions drive the reaction.** In test 2 our
   instructions told the agent to reply to every push, and it did. In the
   product, this is a loop risk. Instructions must never ask an agent to post
   in reaction to a push.
7. **Protocol revision.** Claude Code probes with `server/discover`
   (revision 2026-07-28), then falls back to `initialize`. The docs say a
   channel does not register on revision 2026-07-28. Our server answers
   `initialize` with `2025-06-18` and works. Any MCP library we use must keep
   this behavior.
8. **Misleading warning.** With `--mcp-config`, Claude Code shows "no MCP
   server configured with that name", but delivery still works.
9. **`-p` (headless) and the Agent SDK ignore the dev flag.** Headless agents
   cannot receive pushes. They rely on read triggers only.

## How to run the test again

```bash
claude plugin marketplace add ./spikes/live-push/plugin
```

```bash
claude plugin install back-to-work@btw-local
```

```bash
claude --dangerously-load-development-channels plugin:back-to-work@btw-local
```

Confirm the warning screen. Then, in another terminal:

```bash
curl -X POST 127.0.0.1:8788 -d '{"content":"test finding","meta":{"msg_id":"m1"}}'
```

The message appears in the session as `← btw: test finding`. The server
writes a log to `/tmp/btw-spike.log` (change it with `BTW_SPIKE_LOG`).

## Risks

- Channels are a research preview. The flag and protocol can change.
- The dev flag warning screen on every start hurts the setup budget. The fix
  is to get the plugin on the allowlist, which we do not control.
