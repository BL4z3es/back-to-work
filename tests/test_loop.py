"""Loop protection (SPEC.md section 6 and the success measure in section 11).

Five agents share one room for a simulated hour. Each agent is as bad as
possible: it reacts to EVERY update it receives with a new post, and every
turn ends with a commit and a session summary. The rules must stop this from
becoming a loop: no reaction, commit, or summary may wake another agent.
"""

import time

from btw_client import hooks, state
from btw_client.api import Client
from btw_client.bridge import Bridge

from conftest import ROOM


def test_five_reactive_agents_do_not_loop(client_env, repo, token):
    agents = [f"agent-{i}" for i in range(5)]
    bridges = {a: Bridge(str(repo), a) for a in agents}
    for a in agents:
        hooks.session_start({"session_id": a, "cwd": str(repo)})

    api = Client(client_env.url, token)
    # One real finding starts it all.
    first = bridges["agent-0"].tool_post({"summary": "Real finding: cache key bug", "kind": "finding"})
    assert "Posted" in first

    wakes = 0
    clock = {"t": time.time()}
    for minute in range(60):
        clock["t"] += 60
        for a in agents:
            with state.session(a) as st:
                st["last_live_poll"] = 0  # let the mid-turn check run every minute
            _, out, _ = hooks.post_tool({"session_id": a, "cwd": str(repo), "tool_name": "Read",
                                         "tool_input": {}})
            if out:
                wakes += 1
                # Worst case: the agent reacts to every delivery...
                bridges[a].tool_post({"summary": f"{a} reacts at minute {minute}", "kind": "finding"})
                # ...and also produces automatic posts.
                api.post_message(room=ROOM, branch="main", kind="commit", session=a,
                                 summary=f"{a} commit {minute}")
                api.post_message(room=ROOM, branch="main", kind="session_summary", session=a,
                                 summary=f"{a} summary {minute}")

    all_msgs = api.messages(ROOM, limit=200)["messages"]
    reactions = [m for m in all_msgs if "reacts" in m["summary"]]
    # Only the 4 other agents get the real finding, once each.
    assert wakes == 4
    assert len(reactions) == 4
    assert all(m["caused_by_push"] for m in reactions)
    # Nothing that was caused by a delivery, and no automatic post, is live.
    live = api.messages(ROOM, limit=200, live=True)["messages"]
    assert [m["summary"] for m in live] == ["Real finding: cache key bug"]
