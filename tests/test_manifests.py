"""The files that publish cocomem to registries and plugin galleries stay in step with the
package and with what ``cocomem install`` writes.

``server.json`` is for the MCP registry, ``plugin.json`` and ``mcp.json`` the portable Agent
Plugins manifest that Codex reads, ``.claude-plugin/`` the Claude Code plugin and its
marketplace, ``gemini-extension.json`` and ``GEMINI.md`` the Gemini CLI extension.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from cocomem.integrations import _files, claude_code, cursor, gemini_cli

ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = ("plugin.json", ".claude-plugin/plugin.json", "gemini-extension.json")


def _json(name: str) -> dict[str, Any]:
    data = json.loads((ROOT / name).read_text("utf-8"))
    assert isinstance(data, dict)
    return data


def test_versions_agree() -> None:
    versions = {name: _json(name)["version"] for name in MANIFESTS}
    assert len(set(versions.values())) == 1, versions
    assert re.fullmatch(r"\d+\.\d+\.\d+", next(iter(versions.values())))


def test_names_agree() -> None:
    for name in MANIFESTS:
        assert _json(name)["name"] == "cocomem", name
    (entry,) = _json(".claude-plugin/marketplace.json")["plugins"]
    assert entry["name"] == "cocomem"
    assert entry["source"] == "./"


def test_registry_server_json() -> None:
    server = _json("server.json")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    assert server["name"] == "io.github.cocoindex-io/cocomem"
    assert len(server["description"]) <= 100
    # The release workflow fills the version in from the tag.
    assert server["version"] == "0.0.0"
    (package,) = server["packages"]
    assert package["version"] == "0.0.0"
    assert package["registryType"] == "pypi"
    assert package["identifier"] == pyproject["project"]["name"]
    assert [a["value"] for a in package["packageArguments"]] == ["mcp"]
    # The registry accepts a publish only when the README on PyPI carries this line.
    readme = (ROOT / "README.md").read_text("utf-8")
    assert f"<!-- mcp-name: {server['name']} -->" in readme


def test_mcp_server_entries_match_install() -> None:
    expected = {"command": "cocomem", "args": ["mcp"]}
    assert gemini_cli.SERVER == expected
    assert cursor.SERVER == expected
    gemini = _json("gemini-extension.json")
    assert gemini["mcpServers"] == {gemini_cli.SERVER_NAME: gemini_cli.SERVER}
    assert gemini["contextFileName"] == "GEMINI.md"
    assert _json("mcp.json")["mcpServers"] == {"cocomem": {"type": "stdio", **expected}}


def test_claude_plugin_hooks_match_install() -> None:
    hooks = _json(".claude-plugin/plugin.json")["hooks"]
    found = {
        event: [hook["command"] for entry in entries for hook in entry["hooks"]]
        for event, entries in hooks.items()
    }
    assert found == {event: [command] for event, command in claude_code.HOOKS.items()}


def test_gemini_context_is_the_instructions() -> None:
    assert (ROOT / "GEMINI.md").read_text("utf-8") == _files.INSTRUCTIONS


def test_glama_names_maintainers() -> None:
    assert _json("glama.json")["maintainers"]
