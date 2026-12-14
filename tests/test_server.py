import json
import threading
import time
import urllib.request

import pytest

from btw_client.api import ApiError, Client

from conftest import ROOM


def post(c, summary="s", kind="finding", **kw):
    return c.post_message(room=kw.pop("room", ROOM), branch=kw.pop("branch", "main"),
                          kind=kind, summary=summary, **kw)


def test_health_and_auth(server, token):
    assert Client(server.url, "nope").health()["ok"]
    with pytest.raises(ApiError) as e:
        Client(server.url, "nope").whoami()
    assert e.value.status == 401
    assert Client(server.url, token).whoami()["name"] == "tester"


def test_revoked_token(server, store, token):
    tid = store.list_tokens()[0]["id"]
    store.revoke_token(tid)
    with pytest.raises(ApiError):
        Client(server.url, token).whoami()


def test_tokens_are_stored_hashed(store, token):
    raw = store.db.execute("SELECT token_hash FROM tokens").fetchone()[0]
    assert token not in raw and len(raw) == 64


def test_post_and_query(server, token):
    c = Client(server.url, token)
    a = post(c, "first", files=["./src/a.py", "src/a.py"], session="s1")
    post(c, "second", kind="decision", branch="dev", session="s2")
    post(c, "third", kind="commit", session="s2", body="details")
    r = c.messages(ROOM, limit=10)
    assert [m["summary"] for m in r["messages"]] == ["first", "second", "third"]
    assert r["messages"][0]["files"] == ["src/a.py"]
    assert r["messages"][2]["has_body"] and "body" not in r["messages"][2]
    assert r["last_id"] == r["messages"][-1]["id"]
    assert [m["summary"] for m in c.messages(ROOM, after=a["id"])["messages"]] == ["second", "third"]
    assert [m["summary"] for m in c.messages(ROOM, branch="dev")["messages"]] == ["second"]
    assert [m["summary"] for m in c.messages(ROOM, exclude_session="s2")["messages"]] == ["first"]
    # live = agent kinds only
    assert [m["summary"] for m in c.messages(ROOM, live=True)["messages"]] == ["first", "second"]
    # newest
    assert [m["summary"] for m in c.messages(ROOM, limit=1)["messages"]] == ["third"]
    assert [m["summary"] for m in c.messages(ROOM, limit=1, newest=False)["messages"]] == ["first"]
    assert c.message(a["id"])["summary"] == "first"


def test_caused_by_push_is_not_live(server, token):
    c = Client(server.url, token)
    post(c, "reaction", caused_by_push=True)
    assert c.messages(ROOM, live=True)["messages"] == []
    assert len(c.messages(ROOM)["messages"]) == 1


@pytest.mark.parametrize("bad", [
    {"summary": ""},
    {"summary": "x" * 281},
    {"kind": "chat"},
    {"body": "x" * 4097},
    {"files": ["a"] * 51},
    {"files": "a.py"},
    {"room": ""},
    {"caused_by_push": "yes"},
])
def test_validation(server, token, bad):
    c = Client(server.url, token)
    fields = {"room": ROOM, "branch": "main", "kind": "finding", "summary": "ok", **bad}
    with pytest.raises(ApiError) as e:
        c.post_message(**fields)
    assert e.value.status == 400


def test_accounts_are_isolated(server, store, token):
    other = store.create_token("x", account="other")
    post(Client(server.url, token), "mine")
    assert Client(server.url, other).messages(ROOM)["messages"] == []
    assert Client(server.url, other).rooms()["rooms"] == []


def test_rooms(server, token):
    c = Client(server.url, token)
    post(c, "a")
    post(c, "b", branch="dev")
    rooms = c.rooms()["rooms"]
    assert rooms[0]["room"] == ROOM and rooms[0]["messages"] == 2
    assert {b["branch"] for b in rooms[0]["branches"]} == {"main", "dev"}


def test_hot_files(server, token):
    c = Client(server.url, token)
    post(c, "about a", files=["src/a.py"], session="s1")
    post(c, "about b", files=["src/b.py"], session="s2")
    r = c.hot_files(ROOM, ["src/a.py", "src/b.py", "src/c.py"], exclude_session="s2")["files"]
    assert list(r) == ["src/a.py"]
    assert c.hot_files(ROOM, ["src/a.py"], since=0)["files"] == {}


def test_cursors_only_move_forward(server, token):
    c = Client(server.url, token)
    assert c.get_cursor(ROOM, "k") is None
    assert c.put_cursor(ROOM, "k", 5)["last_id"] == 5
    assert c.put_cursor(ROOM, "k", 3)["last_id"] == 5
    assert c.get_cursor(ROOM, "k") == 5


def test_wait_returns_when_a_message_arrives(server, token):
    c = Client(server.url, token)
    threading.Timer(0.5, lambda: post(c, "late", session="other")).start()
    t = time.time()
    r = c.wait(ROOM, after=0, exclude_session="me", timeout=10)
    assert [m["summary"] for m in r["messages"]] == ["late"]
    assert time.time() - t < 5


def test_wait_times_out_empty(server, token):
    r = Client(server.url, token).wait(ROOM, after=0, timeout=1)
    assert r["messages"] == []


def test_wait_ignores_non_live(server, token):
    c = Client(server.url, token)
    post(c, "commit", kind="commit")
    assert c.wait(ROOM, after=0, timeout=1)["messages"] == []


def test_rate_limit(store, token):
    from back_to_work.server import Settings, make_server
    srv = make_server(store, "127.0.0.1", 0, Settings(room_posts_per_minute=3))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(f"http://127.0.0.1:{srv.server_address[1]}", token)
        for _ in range(3):
            post(c)
        with pytest.raises(ApiError) as e:
            post(c)
        assert e.value.status == 429
    finally:
        srv.shutdown()
        srv.server_close()


def test_browser_requests_are_refused(server, token):
    req = urllib.request.Request(server.url + "/v1/health", headers={"Origin": "https://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403


def test_bad_json_and_unknown_route(server, token):
    req = urllib.request.Request(server.url + "/v1/messages", data=b"not json", method="POST",
                                 headers={"Authorization": f"Bearer {token}"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 400 and "JSON" in json.loads(e.value.read())["error"]
    with pytest.raises(ApiError) as e2:
        Client(server.url, token)._req("GET", "/v1/nothing")
    assert e2.value.status == 404


def test_purge(store, token):
    tid = store.authenticate(token)["id"]
    store.add_message("default", tid, {"room": ROOM, "kind": "finding", "summary": "old", "files": ["a"]})
    store.db.execute("UPDATE messages SET created_at = created_at - 40*86400")
    store.db.commit()
    assert store.purge(30) == 1
    assert store.query("default", ROOM) == []
    assert store.db.execute("SELECT COUNT(*) FROM message_files").fetchone()[0] == 0
