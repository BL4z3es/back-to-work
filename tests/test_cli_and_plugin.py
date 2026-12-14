import json
import re

from back_to_work import cli
from back_to_work._paths import marketplace_dir
from btw_client import hooks
from btw_client.config import load_config

from conftest import ROOM, ROOT


def test_token_commands(tmp_path, capsys):
    d = str(tmp_path / "data")
    assert cli.main(["token", "create", "--name", "laptop", "--data", d, "--url", "http://x:1"]) == 0
    out = capsys.readouterr().out
    token = re.search(r"btw_\S+", out).group(0)
    assert f"back-to-work connect http://x:1 {token}" in out
    cli.main(["token", "list", "--data", d])
    assert "laptop" in capsys.readouterr().out
    assert cli.main(["token", "revoke", "1", "--data", d]) == 0
    assert cli.main(["token", "revoke", "1", "--data", d]) == 1


def test_connect_post_read(client_env, token, repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BTW_CONFIG_DIR", str(tmp_path / "fresh"))
    assert cli.main(["connect", client_env.url, "btw_wrong"]) == 1
    assert load_config() is None
    assert cli.main(["connect", client_env.url, token, "--no-plugin"]) == 0
    assert load_config().token == token
    cfg_file = tmp_path / "fresh" / "config.json"
    assert oct(cfg_file.stat().st_mode & 0o777) == "0o600"
    monkeypatch.chdir(repo)
    assert cli.main(["post", "human note", "--kind", "decision", "--files", "a.py"]) == 0
    capsys.readouterr()
    assert cli.main(["read"]) == 0
    assert "human note" in capsys.readouterr().out
    assert cli.main(["status"]) == 0
    assert ROOM in capsys.readouterr().out


def test_plugin_files_are_consistent():
    mkt = marketplace_dir()
    assert mkt == ROOT
    m = json.loads((mkt / ".claude-plugin" / "marketplace.json").read_text())
    src = m["plugins"][0]["source"]
    plugin = (mkt / src).resolve()
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == m["plugins"][0]["name"] == "back-to-work"
    hooks_cfg = json.loads((plugin / "hooks" / "hooks.json").read_text())["hooks"]
    events = set()
    for entries in hooks_cfg.values():
        for e in entries:
            for h in e["hooks"]:
                ev = h["command"].rsplit(" ", 1)[-1]
                events.add(ev)
                assert "${CLAUDE_PLUGIN_ROOT}" in h["command"]
                if ev == "watch":
                    assert h["asyncRewake"] is True
                    assert h["timeout"] > hooks.WATCH_MAX_SECONDS
                else:
                    assert not h.get("asyncRewake")
    assert events <= set(hooks.HANDLERS)
    assert set(hooks_cfg) == {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                              "Stop", "SessionEnd"}
    mcp = json.loads((plugin / ".mcp.json").read_text())
    assert (plugin / mcp["mcpServers"]["btw"]["args"][0].replace("${CLAUDE_PLUGIN_ROOT}/", "")).exists()
    assert (plugin / "skills" / "back-to-work" / "SKILL.md").exists()
    assert (plugin / "commands" / "publish.md").exists()


def test_versions_match():
    from back_to_work import __version__
    from btw_client import VERSION
    manifest = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert __version__ == VERSION == manifest["version"]
    assert f'version = "{__version__}"' in pyproject
