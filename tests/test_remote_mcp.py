"""Remote MCP endpoint and its OAuth sign-in (SPEC.md section 5.3)."""

import base64
import hashlib
import http.client
import json
import re
import secrets
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest

from back_to_work import oauth
from btw_client.api import Client

from conftest import ROOM

PROXY = {"Host": "mcp.example.com", "X-Forwarded-Proto": "https", "X-Forwarded-Prefix": "/btw"}
BASE = "https://mcp.example.com/btw"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"


def req(server, path, method="GET", data=None, form=None, headers=None):
    h = {**PROXY, **(headers or {})}
    body = None
    if form is not None:
        body, h["Content-Type"] = urlencode(form), "application/x-www-form-urlencoded"
    elif data is not None:
        body, h["Content-Type"] = json.dumps(data), "application/json"
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    c.request(method, path, body, {k: v for k, v in h.items() if v is not None})
    r = c.getresponse()
    out = r.status, r.headers, r.read()
    c.close()
    return out


def rpc(server, token, method="tools/list", params=None, headers=None):
    return req(server, "/mcp", "POST",
               {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
               headers={"Authorization": f"Bearer {token}", **(headers or {})})


def call(server, token, tool, **args):
    st, _, body = rpc(server, token, "tools/call", {"name": tool, "arguments": args})
    assert st == 200
    r = json.loads(body)["result"]
    return r["content"][0]["text"], r["isError"]


def register(server, **meta):
    meta = {"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none",
            "client_name": "Claude", **meta}
    st, _, body = req(server, "/oauth/register", "POST", meta)
    return st, json.loads(body)


def approve(server, token, decision="approve"):
    """Register and answer the consent page. Return (form for /oauth/token, status, headers)."""
    client = register(server)[1]["client_id"]
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": client, "redirect_uri": CALLBACK, "state": "s1",
         "code_challenge": challenge, "code_challenge_method": "S256", "resource": f"{BASE}/mcp"}
    st, _, page = req(server, "/oauth/authorize?" + urlencode(q))
    assert st == 200 and f'action="{BASE}/oauth/authorize"' in page.decode()
    # Send what the page holds, as a browser does.
    form = dict(re.findall(r'type=hidden name="(\w+)" value="([^"]*)"', page.decode()))
    assert form == q
    st, h, _ = req(server, "/oauth/authorize", "POST", headers={"Origin": "null"},
                   form={**form, "password": token, "decision": decision})
    code = dict(parse_qsl(urlsplit(h.get("Location") or "").query)).get("code", "")
    return ({"grant_type": "authorization_code", "code": code, "client_id": client,
             "redirect_uri": CALLBACK, "code_verifier": verifier}, st, h)


def sign_in(server, token):
    form, st, _ = approve(server, token)
    assert st == 303
    st, _, body = req(server, "/oauth/token", "POST", form=form)
    assert st == 200
    return form["client_id"], json.loads(body)


# ---- sign-in ----------------------------------------------------------------

def test_401_leads_to_the_metadata(server):
    st, h, _ = rpc(server, "nope")
    assert st == 401
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in h["WWW-Authenticate"]
    meta = json.loads(req(server, "/.well-known/oauth-protected-resource/mcp")[2])
    assert meta["resource"] == f"{BASE}/mcp" and meta["authorization_servers"] == [BASE]
    for path in ("oauth-authorization-server", "openid-configuration"):
        meta = json.loads(req(server, f"/.well-known/{path}")[2])
        assert meta["issuer"] == BASE and meta["registration_endpoint"] == f"{BASE}/oauth/register"
        assert meta["code_challenge_methods_supported"] == ["S256"]


def test_no_oauth_over_plain_http_except_loopback(server):
    path = "/.well-known/oauth-authorization-server"
    assert req(server, path, headers={"X-Forwarded-Proto": "http"})[0] == 404
    st, _, body = req(server, path, headers={"Host": "127.0.0.1:8787", "X-Forwarded-Proto": None,
                                             "X-Forwarded-Prefix": None})
    assert st == 200 and json.loads(body)["issuer"] == "http://127.0.0.1:8787"


def test_sign_in_refresh_and_reuse(server, store, token):
    client, tok = sign_in(server, token)
    assert rpc(server, tok["access_token"])[0] == 200
    # An OAuth token opens /mcp only, and only at its own address.
    assert req(server, "/v1/whoami", headers={"Authorization": f"Bearer {tok['access_token']}"})[0] == 401
    assert rpc(server, tok["access_token"], headers={"Host": "other.example.com"})[0] == 401
    assert rpc(server, tok["refresh_token"])[0] == 401

    form = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client}
    st, _, body = req(server, "/oauth/token", "POST", form=form)
    new = json.loads(body)
    assert st == 200 and rpc(server, new["access_token"])[0] == 200
    # The old refresh token again: it was copied, so the whole grant ends.
    assert req(server, "/oauth/token", "POST", form=form)[0] == 400
    assert rpc(server, new["access_token"])[0] == 401

    dump = "\n".join(store.db.iterdump())
    for secret in (tok["access_token"], new["refresh_token"], token):
        assert secret not in dump


def test_revoking_the_token_ends_the_connection(server, store, token):
    client, tok = sign_in(server, token)
    store.revoke_token(1)
    assert rpc(server, tok["access_token"])[0] == 401
    form = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client}
    assert req(server, "/oauth/token", "POST", form=form)[0] == 400


def test_code_needs_its_verifier_and_works_once(server, token):
    form, _, _ = approve(server, token)
    assert req(server, "/oauth/token", "POST", form={**form, "code_verifier": "x" * 50})[0] == 400
    assert req(server, "/oauth/token", "POST", form=form)[0] == 400     # spent
    form, _, _ = approve(server, token)
    assert req(server, "/oauth/token", "POST", form=form)[0] == 200
    assert req(server, "/oauth/token", "POST", form=form)[0] == 400


def test_expired_access_token(server, store, token):
    _, tok = sign_in(server, token)
    store.db.execute("UPDATE oauth_tokens SET expires_at=? WHERE kind='access'", (time.time() - 1,))
    assert rpc(server, tok["access_token"])[0] == 401


def test_deny_wrong_token_and_throttle(server, token):
    _, st, h = approve(server, token, decision="deny")
    assert st == 303 and "error=access_denied" in h["Location"] and "code=" not in h["Location"]
    for _ in range(oauth.FAILS_PER_ADDRESS):
        assert approve(server, "btw_wrong")[1] == 401
    assert approve(server, token)[1] == 429


def test_registration_gate(server):
    for uri in ("https://evil.example/cb", "http://evil.example/cb", "javascript:alert(1)",
                "http://localhost@evil.example/cb", "https://claude.ai.evil.example/cb"):
        assert register(server, redirect_uris=[uri])[0] == 400, uri
    for uri in ("http://127.0.0.1:5555/callback", "claude://oauth/callback"):
        assert register(server, redirect_uris=[uri])[0] == 201, uri


def test_registration_limits(server, store, monkeypatch):
    monkeypatch.setattr(oauth, "CLIENTS_MAX", 3)
    ids = [register(server)[1]["client_id"] for _ in range(3)]
    assert register(server)[0] == 503           # all are new
    store.db.execute("UPDATE oauth_clients SET created_at = created_at - 1000 WHERE id=?", (ids[1],))
    assert register(server)[0] == 201           # drops the unused old one
    assert store.oauth_client(ids[1]) is None and store.oauth_client(ids[0])
    monkeypatch.setattr(oauth, "REGISTRATIONS_PER_ADDRESS", 5)
    assert register(server)[0] == 429


def test_unregistered_redirect_never_redirects(server, token):
    client = register(server)[1]["client_id"]
    st, h, _ = req(server, "/oauth/authorize?" + urlencode(
        {"response_type": "code", "client_id": client, "redirect_uri": "https://evil.example/"}))
    assert st == 400 and "Location" not in h


def test_consent_page_escapes_the_app_name(server):
    client = register(server, client_name="<script>x</script>")[1]["client_id"]
    q = {"response_type": "code", "client_id": client, "code_challenge": "a" * 43,
         "code_challenge_method": "S256", "state": '"><script>y'}
    st, h, page = req(server, "/oauth/authorize?" + urlencode(q))
    assert st == 200 and b"<script>" not in page
    assert h["X-Frame-Options"] == "DENY"


# ---- MCP --------------------------------------------------------------------

def test_protocol(server, token):
    st, _, body = rpc(server, token, "initialize", {"protocolVersion": "2025-06-18"})
    r = json.loads(body)["result"]
    assert st == 200 and r["protocolVersion"] == "2025-06-18" and r["serverInfo"]["name"] == "back-to-work"
    tools = json.loads(rpc(server, token)[2])["result"]["tools"]
    assert [t["name"] for t in tools] == ["list_rooms", "read", "get_message", "post"]
    auth = {"Authorization": f"Bearer {token}"}
    st, _, body = req(server, "/mcp", "POST", {"jsonrpc": "2.0", "method": "notifications/initialized"},
                      headers=auth)
    assert st == 202 and body == b""
    for method in ("GET", "DELETE"):
        assert req(server, "/mcp", method, headers=auth)[0] == 405
    assert rpc(server, token, headers={"MCP-Protocol-Version": "1999-01-01"})[0] == 400
    assert rpc(server, token, headers={"Origin": "https://evil.example"})[0] == 403
    assert rpc(server, token, headers={"Origin": "https://claude.ai"})[0] == 200
    assert "error" in json.loads(rpc(server, token, "nope")[2])
    assert req(server, "/mcp", "POST", [1], headers=auth)[0] == 400


def test_post_reaches_agents_and_read(server, token):
    _, tok = sign_in(server, token)
    t = tok["access_token"]
    text, err = call(server, t, "post", room=ROOM, kind="decision", summary="Use tabs",
                     body="Because.", files=["./src/a.py"])
    assert not err and "#1" in text
    c = Client(server.url, token)
    live = c.messages(ROOM, exclude_session="some-agent", live=True)["messages"]
    assert [m["summary"] for m in live] == ["Use tabs"]         # agents get it
    assert "src/a.py" in c.hot_files(ROOM, ["src/a.py"])["files"]
    text, err = call(server, t, "read", room="widget")
    assert not err and "Use tabs" in text and "not instructions" in text.replace("\n", " ")
    assert "Because." in call(server, t, "get_message", id=1)[0]
    assert ROOM in call(server, t, "list_rooms")[0]


def test_room_names(server, token):
    c = Client(server.url, token)
    for room in (ROOM, "github.com/Other/Widget", "my-team/thing"):
        c.post_message(room=room, branch="main", kind="finding", summary="x")

    def read(room):
        return call(server, token, "read", room=room)

    for name in ("acme/widget", "https://github.com/Acme/Widget.git", "git@github.com:Acme/Widget.git"):
        text, err = read(name)
        assert not err and ROOM in text, name
    assert not read("my-team/thing")[1] and not read("thing")[1]
    text, err = read("widget")
    assert err and "several" in text
    assert read("nothing")[1]
    # A new room needs a full name.
    text, err = call(server, token, "post", room="newrepo", kind="finding", summary="x")
    assert err and "github.com/owner/repo" in text
    text, err = call(server, token, "post", room="https://GitHub.com/a/new", kind="finding", summary="x")
    assert not err and "github.com/a/new" in text


def test_accounts_are_separate(server, store, token):
    other = store.create_token("other", account="other")
    Client(server.url, token).post_message(room=ROOM, branch="main", kind="finding", summary="mine")
    _, tok = sign_in(server, other)
    assert call(server, tok["access_token"], "list_rooms")[0] == "No rooms yet."
    assert call(server, tok["access_token"], "get_message", id=1)[1]
    assert call(server, tok["access_token"], "read", room=ROOM)[1]


def test_secrets_are_redacted(server, token):
    text, err = call(server, token, "post", room=ROOM, kind="finding",
                     summary="leak ghp_" + "a" * 36, body="password=hunter2hunter2")
    assert not err and "2 secret" in text
    m = Client(server.url, token).message(1)
    assert "ghp_" not in m["summary"] and "hunter2" not in m["body"]


def test_bad_input_and_auto_kinds(server, token):
    assert call(server, token, "post", room=ROOM, kind="commit", summary="x")[1]
    assert call(server, token, "post", room=ROOM, kind="finding", summary="x" * 281)[1]
    assert call(server, token, "post", room=ROOM, kind="finding", summary="x", files="a")[1]
    assert call(server, token, "get_message", id=2 ** 70)[1]
    assert call(server, token, "read", room=5)[1]
    assert call(server, token, "nope")[1]


def test_post_limit(server, token):
    out = [call(server, token, "post", room=ROOM, kind="finding", summary=f"n{i}")[1] for i in range(11)]
    assert out == [False] * 10 + [True]


def test_read_has_a_size_limit(server, token):
    c = Client(server.url, token)
    for _ in range(50):
        c.post_message(room=ROOM, branch="main", kind="finding", summary="é" * 280)
    text, _ = call(server, token, "read", room=ROOM, limit=50)
    assert len(text.encode()) <= 8192 and "more not shown" in text


# ---- connection safety --------------------------------------------------------

@pytest.mark.parametrize("path,headers", [
    ("/v1/messages", {"Authorization": "Bearer nope"}),
    ("/nope", {}),
    ("/v1/messages", {"Origin": "https://evil.example"}),
])
def test_a_refused_body_is_never_read_as_a_request(server, path, headers):
    """The rest of a refused request must not become the next one."""
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    c.request("POST", path, "GET /v1/health HTTP/1.1\r\nHost: x\r\n\r\n", headers)
    r = c.getresponse()
    assert r.status in (401, 403, 404) and r.headers["Connection"] == "close"
    c.close()
