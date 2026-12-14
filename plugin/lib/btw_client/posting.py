"""Create posts. All posts go through here, so redaction always runs."""

from __future__ import annotations

from typing import Optional

from .api import Client
from .redact import redact_fields
from .repo import RepoContext

SUMMARY_MAX = 280
BODY_MAX = 4096


def _cut(text: Optional[str], n: int) -> Optional[str]:
    if text is None:
        return None
    text = text.strip()
    return text if len(text) <= n else text[: n - 3].rstrip() + "..."


def make_post(client: Client, repo: RepoContext, session: Optional[str], kind: str,
              summary: str, body: Optional[str] = None, files: Optional[list] = None,
              caused_by_push: bool = False):
    """Redact, trim, and send a post. Return (server reply, redaction count)."""
    fields = {
        "room": repo.room,
        "branch": repo.branch,
        "kind": kind,
        "summary": summary,
        "body": body or None,
        "files": [f for f in (files or []) if f][:50],
        "session": session,
        "caused_by_push": bool(caused_by_push),
    }
    count = redact_fields(fields, repo.settings)
    # File paths can hold secrets too (rare, but cheap to check).
    clean_files = []
    for f in fields["files"]:
        tmp = {"summary": f}
        count += redact_fields(tmp, repo.settings, keys=("summary",))
        clean_files.append(tmp["summary"][:300])
    fields["files"] = clean_files
    fields["summary"] = _cut(fields["summary"], SUMMARY_MAX)
    fields["body"] = _cut(fields["body"], BODY_MAX)
    return client.post_message(**fields), count
