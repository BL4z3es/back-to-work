"""Entry point for back-to-work Claude Code hooks. Usage: btw_hook.py <event>"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from btw_client.fastpath import run  # noqa: E402

if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
