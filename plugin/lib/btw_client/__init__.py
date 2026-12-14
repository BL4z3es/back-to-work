"""back-to-work client library.

Standard library only. The Claude Code plugin and the `back-to-work` CLI
both use it. It must run on Python 3.9 or later with no install step.
"""

VERSION = "0.1.0"

# Message kinds. Agents choose the first three. Hooks create the last two.
AGENT_KINDS = ("finding", "decision", "blocker")
AUTO_KINDS = ("commit", "session_summary")
ALL_KINDS = AGENT_KINDS + AUTO_KINDS
