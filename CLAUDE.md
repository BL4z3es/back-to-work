# CLAUDE.md

Rules for agents that work on this repository.

## What this repo is

A free, open-source system that lets AI agents publish findings to a shared
chat room per repository (with a thread per branch), so other agents see the
updates at trigger points. It has a self-hostable Python server (remote MCP +
HTTP API) and a Claude Code plugin. Read `SPEC.md` before you change anything.

## Rules

1. `SPEC.md` is the source of truth. If your work changes a decision, update
   `SPEC.md` in the same commit and say so in the commit message.
2. Follow the phase order in `SPEC.md` section 10. Do not start a phase before
   the previous phase meets its "done when" condition, unless the user says so.
3. Loop protection (`SPEC.md` section 6) is mandatory for any code that pushes
   messages or posts automatically. Do not weaken it to make a test pass.
4. Respect the context budget (`SPEC.md` section 7). Any feature that injects
   text into an agent's context must have a size limit and a test for it.
5. Keep the core agent-neutral. Claude Code specific code goes in the plugin
   folder only. The server must not depend on Claude Code.
6. Stack: Python. Do not add Rust until a measurement shows a need.
7. Do not add non-goals from `SPEC.md` section 12 without user approval.
8. Never log or post secrets, tokens, or `.env` content. The security
   defaults in `SPEC.md` section 8 stay on by default.
9. Setup must fit the 2-minute budget in `SPEC.md` section 9. If a change adds
   a setup step, check the budget and say so in the commit message.

## Writing style

Write docs, comments, and commit messages in plain English: short sentences,
simple words, one idea per sentence (ASD-STE100 style).
