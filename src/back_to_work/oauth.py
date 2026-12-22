"""OAuth 2.1 for the remote MCP endpoint. Standard library only.

Claude Desktop, claude.ai and the mobile apps cannot send a fixed token to an
MCP server. They sign in with OAuth. A back-to-work token still works on /mcp
for clients that can send a header.

    GET  /.well-known/oauth-protected-resource[/mcp]  RFC 9728
    GET  /.well-known/oauth-authorization-server      RFC 8414
    GET  /.well-known/openid-configuration            same document
    POST /oauth/register                              RFC 7591
    GET  /oauth/authorize                             the consent page
    POST /oauth/authorize                             approve or deny
    POST /oauth/token                                 code (PKCE S256) or refresh token

Who may approve: the consent page asks for a back-to-work token. The
connection then acts as that token: same account, same rooms. When the token
is revoked, every connection made with it ends.

Registration is open, as MCP clients expect. The gate is the redirect URI:
only Claude's own callbacks, loopback, or a `claude*:` app scheme.

Access tokens last one hour and refresh tokens 30 days. A refresh token is
replaced on every use. If one is used twice, it was copied, so its grant ends.
Tokens are bound to the address they were issued for. Only hashes are stored.

The public address comes from Host, X-Forwarded-Proto and X-Forwarded-Prefix.
Plain HTTP works on loopback only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from .store import Store, hash_token

log = logging.getLogger("back_to_work.oauth")

ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400
CODE_TTL = 300
CLIENTS_MAX = 100
CLIENT_GRACE = 900            # a new client has this long to finish signing in
ABANDONED_AFTER = 86400
WINDOW = 900                  # for the limits below
FAILS_PER_ADDRESS = 5
FAILS_TOTAL = 30
REGISTRATIONS_PER_ADDRESS = 20
SCOPE = "mcp"
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")
GRANT_TYPES = ("authorization_code", "refresh_token")
CLAUDE_CALLBACKS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
)
LOOPBACK = ("localhost", "127.0.0.1", "::1")
APP_SCHEME = re.compile(r"claude[a-z0-9.+-]*")
HOST = re.compile(r"(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?")
PREFIX = re.compile(r"(?:/[a-z0-9-]{1,32}){1,4}")
PKCE = re.compile(r"[A-Za-z0-9._~-]{43,128}")
AUTH_PARAMS = ("response_type", "client_id", "redirect_uri", "state", "scope",
               "code_challenge", "code_challenge_method", "resource")

RESOURCE_PATHS = ("/.well-known/oauth-protected-resource",
                  "/.well-known/oauth-protected-resource/mcp")
SERVER_PATHS = ("/.well-known/oauth-authorization-server",
                "/.well-known/openid-configuration")
PATHS = RESOURCE_PATHS + SERVER_PATHS + ("/oauth/register", "/oauth/authorize", "/oauth/token")

Reply = Tuple[int, Dict[str, str], bytes]


def base_url(headers: Any) -> Optional[str]:
    """The public address of this server, or None where OAuth is not offered."""
    host = (headers.get("Host") or "").lower()
    proto = headers.get("X-Forwarded-Proto") or "http"
    if not HOST.fullmatch(host) or proto not in ("http", "https"):
        return None
    if proto == "http" and urlsplit(f"//{host}").hostname not in LOOPBACK:
        return None
    prefix = (headers.get("X-Forwarded-Prefix") or "").rstrip("/")
    if prefix and not PREFIX.fullmatch(prefix):
        return None
    return f"{proto}://{host}{prefix}"


def resource_url(headers: Any) -> Optional[str]:
    base = base_url(headers)
    return base and f"{base}/mcp"


def challenge(headers: Any) -> str:
    """The WWW-Authenticate value that tells a client where to sign in."""
    base = base_url(headers)
    if not base:
        return "Bearer"
    return f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"'


def redirect_allowed(uri: str) -> bool:
    if uri in CLAUDE_CALLBACKS:
        return True
    try:
        p = urlsplit(uri)
        if p.fragment or p.username or p.password:
            return False
        if p.scheme == "http" and p.hostname in LOOPBACK:
            return True
    except ValueError:
        return False
    return bool(APP_SCHEME.fullmatch(p.scheme))


def _json(status: int, obj: Any, headers: Optional[dict] = None) -> Reply:
    h = {"Content-Type": "application/json", "Cache-Control": "no-store"}
    h.update(headers or {})
    return status, h, json.dumps(obj).encode()


def _error(error: str, description: str, status: int = 400) -> Reply:
    extra = {"WWW-Authenticate": 'Basic realm="back-to-work"'} if status == 401 else {}
    return _json(status, {"error": error, "error_description": description}, extra)


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - back-to-work</title>
<style>
:root {{ color-scheme: light dark; --bg: #f3f4f6; --card: #fff; --fg: #17191c; --muted: #5c636d;
  --line: #d5d9df; --accent: #1f5fae; --on: #fff; --warn: #a8321f; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: #121417; --card: #1b1e22; --fg: #e8eaed;
  --muted: #a0a7b1; --line: #343941; --accent: #8ab8f2; --on: #10202f; --warn: #f0907c; }} }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 16px;
  background: var(--bg); color: var(--fg); font: 16px/1.5 system-ui, sans-serif; }}
main {{ width: 100%; max-width: 440px; background: var(--card); border: 1px solid var(--line);
  border-radius: 8px; padding: 24px; }}
h1 {{ font-size: 21px; line-height: 1.3; margin: 0 0 12px; overflow-wrap: anywhere; }}
p {{ margin: 0 0 12px; }}
.muted {{ color: var(--muted); font-size: 14px; }}
.warn {{ color: var(--warn); font-weight: 600; }}
code {{ word-break: break-all; }}
label {{ display: block; font-weight: 600; margin: 16px 0 6px; }}
input[type=password] {{ width: 100%; padding: 10px 12px; font: inherit; color: var(--fg);
  background: var(--bg); border: 1px solid var(--muted); border-radius: 6px; }}
.row {{ display: flex; gap: 8px; margin-top: 16px; }}
button {{ flex: 1; padding: 10px; font: inherit; font-weight: 600; border-radius: 6px;
  cursor: pointer; border: 1px solid var(--muted); background: transparent; color: var(--fg); }}
button.go {{ background: var(--accent); border-color: var(--accent); color: var(--on); }}
</style></head><body><main>{body}</main></body></html>"""

PAGE_HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "no-referrer",
}


def _page(title: str, body: str, status: int = 200) -> Reply:
    return status, dict(PAGE_HEADERS), PAGE.format(title=html.escape(title), body=body).encode()


def _problem(message: str) -> Reply:
    return _page("Cannot connect",
                 f"<h1>Cannot connect</h1><p>{html.escape(message)}</p>"
                 "<p class=muted>Start again from the app you want to connect.</p>", 400)


def _back(redirect_uri: str, params: Dict[str, str]) -> Reply:
    sep = "&" if urlsplit(redirect_uri).query else "?"
    return 303, {"Location": redirect_uri + sep + urlencode(params),
                 "Cache-Control": "no-store"}, b""


def _address(headers: Any) -> str:
    # The last entry is the one our own proxy added.
    return (headers.get("X-Forwarded-For") or "").split(",")[-1].strip() or "local"


class OAuth:
    def __init__(self, store: Store):
        self.store = store
        self.lock = threading.RLock()
        self.codes: Dict[str, dict] = {}                    # in memory, 5 minutes
        self.events: List[Tuple[float, str, str]] = []      # (time, what, address)

    # ---- limits -----------------------------------------------------------

    def _count(self, what: str, address: Optional[str] = None) -> int:
        now = time.time()
        with self.lock:
            self.events = [e for e in self.events if e[0] > now - WINDOW]
            return sum(1 for _, w, a in self.events
                       if w == what and address in (None, a))

    def _note(self, what: str, address: str) -> None:
        with self.lock:
            self.events.append((time.time(), what, address))

    # ---- routing ----------------------------------------------------------

    def handle(self, method: str, path: str, query: str, headers: Any, body: bytes) -> Reply:
        base = base_url(headers)
        if not base:
            return _json(404, {"error": "not found"})
        if path in RESOURCE_PATHS and method == "GET":
            return _json(200, {
                "resource": f"{base}/mcp",
                "authorization_servers": [base],
                "bearer_methods_supported": ["header"],
                "scopes_supported": [SCOPE],
                "resource_name": "back-to-work",
            })
        if path in SERVER_PATHS and method == "GET":
            return _json(200, {
                "issuer": base,
                "authorization_endpoint": f"{base}/oauth/authorize",
                "token_endpoint": f"{base}/oauth/token",
                "registration_endpoint": f"{base}/oauth/register",
                "response_types_supported": ["code"],
                "grant_types_supported": list(GRANT_TYPES),
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
                "scopes_supported": [SCOPE],
                "authorization_response_iss_parameter_supported": True,
            })
        if path == "/oauth/register" and method == "POST":
            return self.register(headers, body)
        if path == "/oauth/authorize" and method == "GET":
            q = dict(parse_qsl(query))
            client, redirect_uri, problem = self._check(headers, q)
            return problem or self._consent(headers, client, redirect_uri, q)
        if path == "/oauth/authorize" and method == "POST":
            return self.authorize(headers, body)
        if path == "/oauth/token" and method == "POST":
            return self.token(headers, body)
        return _json(405, {"error": "method not allowed"})

    # ---- registration -----------------------------------------------------

    def register(self, headers: Any, body: bytes) -> Reply:
        try:
            meta = json.loads(body or b"null")
        except ValueError:
            meta = None
        if not isinstance(meta, dict):
            return _error("invalid_client_metadata", "The body must be a JSON object.")
        uris = meta.get("redirect_uris")
        if (not isinstance(uris, list) or not 1 <= len(uris) <= 10
                or not all(isinstance(u, str) and len(u) <= 500 for u in uris)):
            return _error("invalid_redirect_uri", "redirect_uris must list 1 to 10 URIs.")
        if not all(redirect_allowed(u) for u in uris):
            return _error("invalid_redirect_uri",
                          "Only Claude's callback, loopback, or a claude app scheme is allowed.")
        auth = meta.get("token_endpoint_auth_method", "client_secret_basic")
        if auth not in AUTH_METHODS:
            return _error("invalid_client_metadata", "Unsupported token_endpoint_auth_method.")
        grants = meta.get("grant_types", ["authorization_code"])
        if not isinstance(grants, list) or not all(g in GRANT_TYPES for g in grants):
            return _error("invalid_client_metadata", "Unsupported grant_types.")
        if meta.get("response_types", ["code"]) != ["code"]:
            return _error("invalid_client_metadata", 'response_types must be ["code"].')
        name = meta.get("client_name")
        name = name.strip()[:100] if isinstance(name, str) else ""
        address = _address(headers)
        if self._count("register", address) >= REGISTRATIONS_PER_ADDRESS:
            return _error("temporarily_unavailable", "Too many registrations. Try later.", 429)
        self._note("register", address)
        client_id = "btwc-" + secrets.token_urlsafe(16)
        secret = secrets.token_urlsafe(32) if auth != "none" else None
        now = time.time()
        self.store.oauth_prune(now, ABANDONED_AFTER)
        if not self.store.oauth_add_client(client_id, name, uris, secret and hash_token(secret),
                                           CLIENTS_MAX, CLIENT_GRACE):
            return _error("temporarily_unavailable", "Too many registered clients.", 503)
        log.info("oauth: registered client %s", client_id)
        out = {"client_id": client_id, "client_id_issued_at": int(now), "redirect_uris": uris,
               "grant_types": grants, "response_types": ["code"],
               "token_endpoint_auth_method": auth}
        if name:
            out["client_name"] = name
        if secret:
            out.update(client_secret=secret, client_secret_expires_at=0)
        return _json(201, out)

    # ---- consent ----------------------------------------------------------

    def _check(self, headers: Any, q: dict) -> Tuple[Optional[dict], str, Optional[Reply]]:
        client = self.store.oauth_client(q.get("client_id", ""))
        if not client:
            return None, "", _problem("This app is not registered here, or its registration expired.")
        uris = client["redirect_uris"]
        redirect_uri = q.get("redirect_uri") or (uris[0] if len(uris) == 1 else "")
        if redirect_uri not in uris:
            return None, "", _problem("The app asked for an address that it did not register.")

        def fail(error: str, description: str):
            out = {"error": error, "error_description": description, "iss": base_url(headers) or ""}
            if q.get("state"):
                out["state"] = q["state"]
            return None, "", _back(redirect_uri, out)

        if q.get("response_type") != "code":
            return fail("unsupported_response_type", "Only response_type=code is supported.")
        if q.get("code_challenge_method") != "S256" or not PKCE.fullmatch(q.get("code_challenge", "")):
            return fail("invalid_request", "PKCE with code_challenge_method=S256 is required.")
        here = resource_url(headers)
        if q.get("resource") and q["resource"].rstrip("/") != here:
            return fail("invalid_target", f"This server issues tokens for {here} only.")
        return client, redirect_uri, None

    def _consent(self, headers: Any, client: Optional[dict], redirect_uri: str, q: dict,
                 error: str = "", status: int = 200) -> Reply:
        name = html.escape((client or {}).get("name") or "An app")
        dest = urlsplit(redirect_uri)
        where = "Claude" if redirect_uri in CLAUDE_CALLBACKS else "a program on this device"
        hidden = "".join(f'<input type=hidden name="{k}" value="{html.escape(q[k])}">'
                         for k in AUTH_PARAMS if q.get(k))
        action = html.escape(f"{base_url(headers)}/oauth/authorize")
        return _page("Connect", (
            f"<h1>Connect {name} to back-to-work?</h1>"
            "<p>It can read all rooms of your account and post to them. "
            "Posts can wake your agents.</p>"
            f"<p class=muted>You go back to {where}: "
            f"<code>{html.escape(dest.scheme)}://{html.escape(dest.netloc)}</code>. "
            "Approve only if you started this yourself.</p>"
            + (f"<p class=warn role=alert>{html.escape(error)}</p>" if error else "")
            + f'<form method=post action="{action}">{hidden}'
            "<label for=tok>back-to-work token</label>"
            "<input id=tok type=password name=password autocomplete=off autofocus>"
            "<p class=muted>It starts with <code>btw_</code>. The connection ends when you "
            "revoke this token.</p>"
            # Approve comes first in the source, so Enter approves.
            '<div class=row style="flex-direction:row-reverse">'
            "<button class=go type=submit name=decision value=approve>Approve</button>"
            "<button type=submit name=decision value=deny>Deny</button></div></form>"), status)

    def authorize(self, headers: Any, body: bytes) -> Reply:
        form = dict(parse_qsl(body.decode("utf-8", "replace")))
        q = {k: form[k] for k in AUTH_PARAMS if k in form}
        client, redirect_uri, problem = self._check(headers, q)
        if problem:
            return problem
        back = {"iss": base_url(headers) or ""}
        if q.get("state"):
            back["state"] = q["state"]
        if form.get("decision") != "approve":
            return _back(redirect_uri, {"error": "access_denied",
                                        "error_description": "The user said no.", **back})
        address = _address(headers)
        if (self._count("fail", address) >= FAILS_PER_ADDRESS
                or self._count("fail") >= FAILS_TOTAL):
            return self._consent(headers, client, redirect_uri, q,
                                 "Too many wrong tokens. Try again in 15 minutes.", 429)
        who = self.store.authenticate(form.get("password", "").strip())
        if not who:
            self._note("fail", address)
            log.warning("oauth: wrong token on the consent page")
            return self._consent(headers, client, redirect_uri, q,
                                 "That is not an active back-to-work token.", 401)
        now = time.time()
        code = secrets.token_urlsafe(32)
        with self.lock:
            self.codes = {k: v for k, v in self.codes.items() if v["expires_at"] > now}
            self.codes[hash_token(code)] = {
                "client_id": q["client_id"], "redirect_uri": redirect_uri,
                "redirect_given": bool(q.get("redirect_uri")), "challenge": q["code_challenge"],
                "resource": resource_url(headers), "token_id": who["id"],
                "expires_at": now + CODE_TTL}
        log.info("oauth: token %d approved client %s", who["id"], q["client_id"])
        return _back(redirect_uri, {"code": code, **back})

    # ---- tokens -----------------------------------------------------------

    def _client_auth(self, headers: Any, form: dict) -> Optional[str]:
        client_id, secret = form.get("client_id"), form.get("client_secret")
        auth = headers.get("Authorization") or ""
        if auth.lower().startswith("basic "):
            try:
                user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
            except ValueError:
                return None
            client_id, secret = unquote(user), unquote(password)
        client = self.store.oauth_client(client_id or "")
        if not client:
            return None
        if client["secret_hash"] and not (
                secret and hmac.compare_digest(hash_token(secret), client["secret_hash"])):
            return None
        return client_id

    def _issue(self, client_id: str, grant_id: str, resource: str, token_id: int) -> Reply:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = time.time()
        self.store.oauth_add_tokens(client_id, grant_id, resource, token_id, [
            (hash_token(access), "access", now + ACCESS_TTL),
            (hash_token(refresh), "refresh", now + REFRESH_TTL)])
        return _json(200, {"access_token": access, "token_type": "Bearer",
                           "expires_in": ACCESS_TTL, "refresh_token": refresh, "scope": SCOPE})

    def token(self, headers: Any, body: bytes) -> Reply:
        form = dict(parse_qsl(body.decode("utf-8", "replace")))
        now = time.time()
        here = resource_url(headers)
        with self.lock:      # a code or refresh token is spent exactly once
            client_id = self._client_auth(headers, form)
            if not client_id:
                return _error("invalid_client", "Unknown client, or the wrong secret.", 401)
            if form.get("resource") and form["resource"].rstrip("/") != here:
                return _error("invalid_target", f"This server issues tokens for {here} only.")
            grant = form.get("grant_type")
            if grant == "authorization_code":
                code = self.codes.pop(hash_token(form.get("code", "")), None)
                if not code or code["expires_at"] < now or code["client_id"] != client_id:
                    return _error("invalid_grant", "The code is unknown, used, or expired.")
                if code["redirect_given"] and form.get("redirect_uri") != code["redirect_uri"]:
                    return _error("invalid_grant", "redirect_uri does not match.")
                verifier = form.get("code_verifier", "")
                digest = hashlib.sha256(verifier.encode()).digest()
                expect = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
                if not PKCE.fullmatch(verifier) or not hmac.compare_digest(expect, code["challenge"]):
                    return _error("invalid_grant", "code_verifier does not match.")
                if code["resource"] != here:
                    return _error("invalid_grant", "The code was issued for another address.")
                return self._issue(client_id, secrets.token_urlsafe(16), here, code["token_id"])
            if grant == "refresh_token":
                h = hash_token(form.get("refresh_token", ""))
                row = self.store.oauth_token(h, "refresh")
                if not row or row["client_id"] != client_id or row["resource"] != here:
                    return _error("invalid_grant", "The refresh token is unknown or expired.")
                if row["used_at"] is not None:
                    self.store.oauth_end_grant(row["grant_id"])
                    log.warning("oauth: refresh token of %s used twice; grant ended", client_id)
                    return _error("invalid_grant", "The refresh token was already used.")
                self.store.oauth_use(h)
                return self._issue(client_id, row["grant_id"], here, row["token_id"])
        return _error("unsupported_grant_type",
                      "grant_type must be authorization_code or refresh_token.")

    def access(self, token: str, headers: Any) -> Optional[dict]:
        """Who a live access token for this address acts as, or None."""
        here = resource_url(headers)
        row = self.store.oauth_token(hash_token(token), "access") if token and here else None
        if not row or row["resource"] != here:
            return None
        self.store.touch_token(row["token_id"])
        return {"id": row["token_id"], "name": row["name"], "account": row["account"],
                "session": "mcp-" + row["grant_id"]}
