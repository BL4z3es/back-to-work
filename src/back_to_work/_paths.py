"""Find the bundled Claude Code plugin and make its client library importable.

In an installed package the plugin is at back_to_work/_marketplace/.
In a source checkout it is at the repository root.
"""

from __future__ import annotations

import sys
from pathlib import Path


def marketplace_dir() -> Path:
    pkg = Path(__file__).resolve().parent
    for cand in (pkg / "_marketplace", pkg.parent.parent):
        if (cand / ".claude-plugin" / "marketplace.json").is_file() and (cand / "plugin").is_dir():
            return cand
    raise RuntimeError("cannot find the bundled back-to-work plugin")


def plugin_dir() -> Path:
    return marketplace_dir() / "plugin"


def use_client_lib() -> None:
    lib = str(plugin_dir() / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
