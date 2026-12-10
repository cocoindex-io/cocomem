"""Install cocomem into Cursor: an MCP server entry in ``~/.cursor/mcp.json``, and the
cocomem skill in ``~/.cursor/skills``.

Cursor keeps its user rules in its settings, not in a file, so there is no file of always-on
instructions to add a section to. A user-level skill is the file-based place Cursor reads:
its description tells the agent when to use cocomem.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cocomem.integrations._files import IntegrationError, read_text, write_text
from cocomem.integrations.claude_code import skill_text

SERVER_NAME = "cocomem"
SERVER = {"command": "cocomem", "args": ["mcp"]}
_RECORD_VERSION = 1


def cursor_home() -> Path:
    return Path.home() / ".cursor"


def folder_for_root(root: Path) -> Path:
    """Cursor's chats are in its user folder; its MCP servers and skills in ``~/.cursor``,
    which the database path does not lead to."""
    return cursor_home()


def _mcp_path(folder: Path) -> Path:
    return folder / "mcp.json"


def _skill_path(folder: Path) -> Path:
    return folder / "skills" / "cocomem" / "SKILL.md"


def _record_path(folder: Path) -> Path:
    """What install created in ``mcp.json``, so that uninstall removes only that."""
    return folder / "skills" / "cocomem" / "install.json"


def _load_mcp(path: Path) -> tuple[str | None, dict[str, Any]]:
    text = read_text(path)
    if text is None or not text.strip():
        return text, {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise IntegrationError(f"{path} is not valid JSON ({e}); nothing was changed") from e
    if not isinstance(data, dict):
        raise IntegrationError(f"{path} does not hold a JSON object; nothing was changed")
    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        raise IntegrationError(f"{path}: mcpServers is not an object; nothing was changed")
    return text, data


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _load_record(folder: Path) -> dict[str, bool]:
    try:
        data = json.loads(_record_path(folder).read_text(encoding="utf-8"))
        created = data["created"]
        return {key: created.get(key) is True for key in ("file", "servers_key", "server")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"file": False, "servers_key": False, "server": False}


def install(folder: Path) -> list[str]:
    """Add the MCP server and write the skill. Safe to run twice. Returns what it did."""
    done: list[str] = []
    mcp = _mcp_path(folder)
    text, data = _load_mcp(mcp)  # raises before anything is written
    record = _load_record(folder)
    servers = data.get("mcpServers")
    if isinstance(servers, dict) and SERVER_NAME in servers:
        if not record["server"]:
            done.append(f"{mcp} already has an mcpServers.{SERVER_NAME} entry; left as it is")
    else:
        record = {
            "file": text is None or not text.strip(),
            "servers_key": servers is None,
            "server": True,
        }
        data.setdefault("mcpServers", {})[SERVER_NAME] = dict(SERVER)
        write_text(mcp, _dump(data))
        done.append(f"added the MCP server to {mcp}")
    skill = _skill_path(folder)
    if read_text(skill) != skill_text():
        write_text(skill, skill_text())
        done.append(f"wrote {skill}")
    payload = {"version": _RECORD_VERSION, "created": record}
    record_text = json.dumps(payload, indent=2) + "\n"
    if read_text(_record_path(folder)) != record_text:
        write_text(_record_path(folder), record_text)
    return done


def uninstall(folder: Path) -> list[str]:
    """Remove what install added: the server entry it made, and the skill."""
    done: list[str] = []
    mcp = _mcp_path(folder)
    record = _load_record(folder)
    text, data = _load_mcp(mcp)
    servers = data.get("mcpServers")
    if record["server"] and isinstance(servers, dict) and SERVER_NAME in servers:
        if servers[SERVER_NAME] != SERVER:
            done.append(f"the {SERVER_NAME} entry in {mcp} was edited; remove it by hand")
        else:
            del servers[SERVER_NAME]
            if not servers and record["servers_key"]:
                del data["mcpServers"]
            if not data and record["file"]:
                mcp.unlink()
            else:
                write_text(mcp, _dump(data))
            done.append(f"removed the MCP server from {mcp}")
    skill = _skill_path(folder)
    if skill.exists():
        skill.unlink()
        done.append(f"removed {skill}")
    _record_path(folder).unlink(missing_ok=True)
    try:
        skill.parent.rmdir()
    except OSError:
        pass  # not empty, or not there
    return done


def is_installed(folder: Path) -> bool:
    try:
        _text, data = _load_mcp(_mcp_path(folder))
    except (IntegrationError, OSError):
        return False
    servers = data.get("mcpServers")
    return isinstance(servers, dict) and SERVER_NAME in servers and _skill_path(folder).exists()
