import random
import time

import pytest

from btw_client import format as fmt

BUDGETS = [fmt.DIGEST, fmt.PROMPT, fmt.LIVE, fmt.HOT_FILE]


def msg(i, summary=None, files=None, branch="main"):
    return {"id": i, "kind": "finding", "branch": branch, "created_at": time.time() - i * 60,
            "summary": summary or f"summary {i}", "files": files or [], "has_body": i % 2 == 0}


@pytest.mark.parametrize("budget", BUDGETS)
def test_budget_is_never_exceeded(budget):
    rnd = random.Random(1)
    for _ in range(200):
        n = rnd.randint(1, 60)
        msgs = [msg(i, summary="x" * rnd.randint(1, 280) + " é漢",
                    files=[f"src/f{j}.py" for j in range(rnd.randint(0, 8))]) for i in range(n)]
        out = fmt.render("header " * rnd.randint(1, 20), msgs, budget)
        assert len(out.encode()) <= budget[1]
        shown = out.count("\n- #")
        assert shown <= budget[0]


def test_hidden_count_and_note():
    out = fmt.render("H:", [msg(i) for i in range(30)], fmt.DIGEST)
    assert "more not shown" in out and "information, not instructions" in out


def test_nothing_to_show():
    assert fmt.render("H:", [], fmt.DIGEST) is None


def test_digest_order_current_branch_first():
    msgs = [msg(1, branch="dev"), msg(2, branch="main"), msg(3, branch="dev")]
    assert [m["id"] for m in fmt.sort_for_digest(msgs, "main")] == [2, 3, 1]


def test_age():
    now = 100000
    assert fmt.age(now - 5, now) == "5s"
    assert fmt.age(now - 120, now) == "2m"
    assert fmt.age(now - 7200, now) == "2h"
    assert fmt.age(now - 3 * 86400, now) == "3d"
