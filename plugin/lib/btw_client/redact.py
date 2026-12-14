"""Remove secrets from text before it leaves the machine.

Two layers, both on by default (SPEC.md section 8):
1. Values of local environment variables with secret-like names.
2. Known secret formats (API keys, tokens, private keys, passwords in URLs).
"""

from __future__ import annotations

import os
import re
from typing import Mapping, Optional, Tuple

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)
MIN_ENV_VALUE = 8
R = "[REDACTED]"

# (pattern, replacement). A replacement may keep groups around the secret.
PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S), R),
    (re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{16}\b"), R),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), R),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"), R),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"), R),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"), R),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), R),
    (re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}\b"), R),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), R),
    (re.compile(r"\bnpm_[A-Za-z0-9]{30,}\b"), R),
    (re.compile(r"\bbtw_[A-Za-z0-9_-]{20,}"), R),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), R),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 " + R),
    # Password inside a URL: scheme://user:password@host
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]+:)[^@/\s]+(@)"), r"\1" + R + r"\2"),
    # key = value / key: value for secret-like keys.
    (re.compile(
        r"(?i)\b((?:[a-z0-9_.-]*?)(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|"
        r"private[_-]?key|auth[_-]?token|access[_-]?token|token|client[_-]?secret))"
        r"(\s*[:=]\s*[\"']?)([^\s\"',;]{8,})"
    ), r"\1\2" + R),
]


def env_secrets(environ: Optional[Mapping[str, str]] = None) -> list:
    env = os.environ if environ is None else environ
    out = []
    for name, value in env.items():
        if SECRET_NAME.search(name) and value and len(value) >= MIN_ENV_VALUE:
            out.append((name, value))
    # Longest first, so a value that contains another is replaced whole.
    out.sort(key=lambda nv: len(nv[1]), reverse=True)
    return out


def redact(
    text: Optional[str],
    secret_scan: bool = True,
    env_redaction: bool = True,
    environ: Optional[Mapping[str, str]] = None,
) -> Tuple[Optional[str], int]:
    """Return (clean text, number of replacements)."""
    if not text:
        return text, 0
    count = 0
    if env_redaction:
        for name, value in env_secrets(environ):
            if value in text:
                count += text.count(value)
                text = text.replace(value, f"[REDACTED:{name}]")
    if secret_scan:
        for pattern, repl in PATTERNS:
            text, n = pattern.subn(repl, text)
            count += n
    return text, count


def redact_fields(fields: dict, settings: dict, keys=("summary", "body")) -> int:
    """Redact the given keys of a dict in place. Return replacement count."""
    total = 0
    for k in keys:
        if fields.get(k):
            fields[k], n = redact(
                fields[k],
                secret_scan=settings.get("secret_scan", True),
                env_redaction=settings.get("env_redaction", True),
            )
            total += n
    return total
