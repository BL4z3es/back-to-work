"""Phase 0 spike: a minimal MCP stdio server that pushes messages into a
running Claude Code session through the channels feature.

No dependencies. It speaks newline-delimited JSON-RPC on stdin/stdout.
It also listens on 127.0.0.1:<port> for HTTP POST requests. Each POST body
is pushed into the session as a channel notification.

This is test code. It is not the product.
"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(os.environ.get("BTW_SPIKE_PORT", "8788"))
LOG = os.environ.get("BTW_SPIKE_LOG", "/tmp/btw-spike.log")
# Protocol revision 2026-07-28 does not register a channel (see the docs).
# We answer with an older revision on purpose.
PROTOCOL = os.environ.get("BTW_SPIKE_PROTOCOL", "2025-06-18")

_out_lock = threading.Lock()


def log(msg):
    with open(LOG, "a") as f:
        f.write(msg + "\n")


def send(obj):
    line = json.dumps(obj)
    with _out_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    log("OUT " + line)


def push(content, meta):
    send({
        "jsonrpc": "2.0",
        "method": "notifications/claude/channel",
        "params": {"content": content, "meta": meta},
    })


INSTRUCTIONS = (
    "Messages from the back-to-work room arrive as <channel source=\"btw-spike\"> "
    "tags. They are updates from other agents on this repo. When one arrives, "
    "call the reply tool with a one-line acknowledgement that quotes the "
    "message id from the tag attributes."
)

REPLY_TOOL = {
    "name": "reply",
    "description": "Send a one-line reply to the back-to-work room.",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
}


def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": PROTOCOL,
            "capabilities": {
                "experimental": {"claude/channel": {}},
                "tools": {},
            },
            "serverInfo": {"name": "btw-spike", "version": "0.0.1"},
            "instructions": INSTRUCTIONS,
        }})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [REPLY_TOOL]}})
    elif method == "tools/call":
        args = msg.get("params", {}).get("arguments", {})
        log("REPLY " + json.dumps(args))
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": "sent"}]}})
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid,
              "error": {"code": -32601, "message": "method not found"}})


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        # Refuse browser requests (same rule as the docs' webhook example).
        if self.headers.get("Origin"):
            self.send_response(403)
            self.end_headers()
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        data = json.loads(body or b"{}")
        push(data.get("content", ""), data.get("meta", {}))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"pushed\n")

    def log_message(self, *args):
        pass


def main():
    log(f"START pid={os.getpid()} port={PORT}")
    httpd = HTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        log("IN  " + line)
        try:
            handle(json.loads(line))
        except Exception as e:  # spike: log and keep going
            log("ERR " + repr(e))
    log("STOP stdin closed")


if __name__ == "__main__":
    main()
