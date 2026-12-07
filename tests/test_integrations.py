"""Installing into an agent's configuration must be reversible and safe to repeat."""

from __future__ import annotations

import json
from pathlib import Path

from cocomem.integrations import claude_code, codex


def test_install_claude_code_is_reversible(tmp_path: Path) -> None:
    profile = tmp_path / ".claude"
    profile.mkdir()
    original = (
        '{\n    "model": "x",\n    "hooks": {"SessionStart": [{"hooks": '
        '[{"type": "command", "command": "echo hi"}]}], "Stop": []}\n}\n'
    )
    settings = profile / "settings.json"
    settings.write_text(original)

    assert claude_code.install(profile)
    assert claude_code.install(profile) == []  # the second run changes nothing
    assert claude_code.is_installed(profile)

    data = json.loads(settings.read_text())
    starts = [h["command"] for e in data["hooks"]["SessionStart"] for h in e["hooks"]]
    assert starts == ["echo hi", claude_code.SESSION_START_COMMAND]
    compacts = [h["command"] for e in data["hooks"]["PostCompact"] for h in e["hooks"]]
    assert compacts == [claude_code.POST_COMPACT_COMMAND]
    assert data["hooks"]["Stop"] == [] and data["model"] == "x"
    assert (
        (profile / "skills" / "cocomem" / "SKILL.md").read_text().startswith("---\nname: cocomem")
    )
    assert (profile / "settings.json.cocomem.bak").read_text() == original

    assert claude_code.uninstall(profile)
    assert settings.read_text() == original
    assert not (profile / "skills" / "cocomem").exists()
    assert not (profile / "settings.json.cocomem.bak").exists()
    assert not claude_code.is_installed(profile)


def test_uninstall_claude_code_keeps_later_changes(tmp_path: Path) -> None:
    profile = tmp_path / ".claude"
    profile.mkdir()
    settings = profile / "settings.json"
    settings.write_text('{"model": "x"}')
    claude_code.install(profile)
    data = json.loads(settings.read_text())
    data["model"] = "y"  # the user edits the file after install
    settings.write_text(json.dumps(data))

    claude_code.uninstall(profile)
    assert json.loads(settings.read_text()) == {"model": "y"}


def test_install_claude_code_without_settings_file(tmp_path: Path) -> None:
    profile = tmp_path / ".claude"
    profile.mkdir()
    claude_code.install(profile)
    assert claude_code.is_installed(profile)
    claude_code.uninstall(profile)
    assert not (profile / "settings.json").exists()


def test_install_codex_is_reversible(tmp_path: Path) -> None:
    home = tmp_path / ".codex"
    home.mkdir()
    config_original = 'model = "x"\n\n[mcp_servers.other]\ncommand = "other"\n'
    agents_original = "# My rules\n\nBe brief.\n"
    (home / "config.toml").write_text(config_original)
    (home / "AGENTS.md").write_text(agents_original)

    assert len(codex.install(home)) == 2
    assert codex.install(home) == []
    assert codex.is_installed(home)
    config = (home / "config.toml").read_text()
    assert config.startswith(config_original) and "[mcp_servers.cocomem]" in config
    assert config.count("[mcp_servers.cocomem]") == 1
    assert "cocomem" in (home / "AGENTS.md").read_text()

    assert len(codex.uninstall(home)) == 2
    assert (home / "config.toml").read_text() == config_original
    assert (home / "AGENTS.md").read_text() == agents_original
    assert not codex.is_installed(home)


def test_install_codex_into_empty_home(tmp_path: Path) -> None:
    home = tmp_path / ".codex"
    codex.install(home)
    assert codex.is_installed(home)
    codex.uninstall(home)
    assert not (home / "config.toml").exists() and not (home / "AGENTS.md").exists()


def test_install_codex_leaves_a_foreign_entry(tmp_path: Path) -> None:
    home = tmp_path / ".codex"
    home.mkdir()
    (home / "config.toml").write_text('[mcp_servers.cocomem]\ncommand = "mine"\n')
    done = codex.install(home)
    assert any("left as it is" in line for line in done)
    assert (home / "config.toml").read_text().count("[mcp_servers.cocomem]") == 1
