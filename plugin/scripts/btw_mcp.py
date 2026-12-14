"""Entry point for the back-to-work MCP server (stdio)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from btw_client.bridge import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
