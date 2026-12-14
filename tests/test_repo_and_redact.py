import pytest

from btw_client.redact import redact
from btw_client.repo import detect, normalize_remote, parse_mini_toml

from conftest import ROOM, git


@pytest.mark.parametrize("url,expected", [
    ("git@github.com:Acme/Widget.git", "github.com/Acme/Widget"),
    ("https://github.com/Acme/Widget.git", "github.com/Acme/Widget"),
    ("https://github.com/Acme/Widget", "github.com/Acme/Widget"),
    ("https://user:pw@GitHub.com/Acme/Widget.git/", "github.com/Acme/Widget"),
    ("ssh://git@github.com:22/Acme/Widget.git", "github.com/Acme/Widget"),
    ("gitlab.example.com:group/sub/proj.git", "gitlab.example.com/group/sub/proj"),
    ("/srv/git/project.git", None),
    ("file:///srv/git/project.git", None),
    ("", None),
])
def test_normalize_remote(url, expected):
    assert normalize_remote(url) == expected


def test_mini_toml():
    t = parse_mini_toml('# c\nroom = "my-room" # x\nwake = false\nsecret_scan=true\nn = 3\n[x]\nbad\n')
    assert t == {"room": "my-room", "wake": False, "secret_scan": True, "n": 3}


def test_detect(repo, tmp_path):
    ctx = detect(str(repo))
    assert ctx.room == ROOM and ctx.branch == "main"
    assert ctx.rel_path(str(repo / "src" / "a.py")) == "src/a.py"
    assert ctx.rel_path("/etc/passwd") is None
    assert detect(str(tmp_path)) is None  # not a repo


def test_override_and_no_remote(repo):
    git(repo, "remote", "remove", "origin")
    assert detect(str(repo)).room is None
    (repo / ".back-to-work.toml").write_text('room = "shared-room"\nwake = false\n')
    ctx = detect(str(repo))
    assert ctx.room == "shared-room" and ctx.settings["wake"] is False


def test_detached_branch(repo):
    git(repo, "checkout", "-q", "--detach")
    assert detect(str(repo)).branch == "detached"


# Every value below must be removed by the secret scan (SPEC.md section 11).
KNOWN_SECRETS = [
    "AKIAIOSFODNN7EXAMPLE",
    "ghp_" + "a" * 36,
    "github_pat_" + "B" * 40,
    "glpat-" + "c" * 20,
    "xoxb-1234567890-abcdefghij",
    "sk-ant-api03-" + "d" * 40,
    "sk-proj-" + "e" * 40,
    "sk_live_" + "f" * 24,
    "AIza" + "g" * 35,
    "npm_" + "h" * 36,
    "btw_" + "i" * 43,
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
]


@pytest.mark.parametrize("secret", KNOWN_SECRETS)
def test_known_secret_formats_are_redacted(secret):
    out, n = redact(f"look: {secret} done", environ={})
    assert n >= 1 and secret not in out and "[REDACTED]" in out


@pytest.mark.parametrize("text,leak", [
    ("db at postgres://app:hunter2hunter2@db:5432/x", "hunter2hunter2"),
    ("password = 'correct-horse-battery'", "correct-horse-battery"),
    ("API_KEY: abcdef1234567890", "abcdef1234567890"),
    ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz"),
])
def test_contextual_secrets(text, leak):
    out, _ = redact(text, environ={})
    assert leak not in out


def test_env_value_redaction():
    env = {"MY_SERVICE_TOKEN": "s3cr3t-value-xyz", "HOME": "/home/me", "SHORT_KEY": "abc"}
    out, n = redact("token s3cr3t-value-xyz in /home/me abc", environ=env)
    assert "s3cr3t-value-xyz" not in out and "[REDACTED:MY_SERVICE_TOKEN]" in out
    assert "/home/me" in out and "abc" in out and n == 1


def test_normal_text_untouched():
    text = "Login test fails on main because TOKEN_TTL is 0 in config/test.toml. See #12."
    assert redact(text, environ={}) == (text, 0)


def test_redaction_can_be_turned_off():
    s = "ghp_" + "a" * 36
    assert redact(s, secret_scan=False, env_redaction=False, environ={})[0] == s
