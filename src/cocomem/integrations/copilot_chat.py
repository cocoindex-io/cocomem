"""Install cocomem into GitHub Copilot Chat in VS Code: an MCP server in the user's
``mcp.json``, and an instructions file in the user's prompts folder.

Both are in a VS Code user folder (``.../Code/User``), the folder of the profile whose
chat sessions cocomem reads. ``mcp.json`` belongs to the user: cocomem adds its own entry
under ``servers`` and removes only that. The instructions file is cocomem's own.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cocomem.integrations._files import INSTRUCTIONS, IntegrationError, read_text, write_text

SERVER_NAME = "cocomem"
SERVER: dict[str, Any] = {"type": "stdio", "command": "cocomem", "args": ["mcp"]}
INSTRUCTIONS_FILE = "cocomem.instructions.md"
# `applyTo: '**'` attaches the file whenever the agent works with a file; the description
# lets the agent load it by relevance otherwise.
INSTRUCTIONS_TEXT = (
    "---\n"
    "description: 'Search and read the history of earlier agent sessions on this machine "
    "with the cocomem tools'\n"
    "applyTo: '**'\n"
    "---\n\n" + INSTRUCTIONS
)


def folder_for_root(root: Path) -> Path:
    """A Copilot Chat source is a VS Code user folder, where its configuration is too."""
    return root


def _mcp_path(folder: Path) -> Path:
    return folder / "mcp.json"


def _instructions_path(folder: Path) -> Path:
    return folder / "prompts" / INSTRUCTIONS_FILE


def _by_hand(path: Path) -> str:
    entry = json.dumps({"servers": {SERVER_NAME: SERVER}}, indent=2)
    return f"Add this to {path} by hand:\n{entry}"


def _load(path: Path) -> tuple[dict[str, Any], str]:
    """The configuration in ``mcp.json`` and its text; an empty one when there is none.

    VS Code allows comments and trailing commas in the file. cocomem writes the file back
    as plain JSON, which would lose them, so such a file is left alone.
    """
    text = read_text(path) or ""
    if not text.strip():
        return {}, text
    try:
        data = json.loads(text)
    except ValueError as e:
        raise IntegrationError(
            f"{path} is not plain JSON (comments or trailing commas, perhaps: {e}); "
            "nothing was changed. " + _by_hand(path)
        ) from e
    if not isinstance(data, dict):
        raise IntegrationError(f"{path} does not hold a JSON object; nothing was changed")
    servers = data.get("servers")
    if servers is not None and not isinstance(servers, dict):
        raise IntegrationError(f"`servers` in {path} is not an object; nothing was changed")
    return data, text


def _dump(data: dict[str, Any], old_text: str) -> str:
    """JSON text of the configuration, indented as the file was (with tabs, as VS Code
    writes it, when the file was empty)."""
    indent: str | int = "\t"
    for line in old_text.splitlines()[1:]:
        stripped = line.lstrip(" \t")
        if stripped and stripped != line:
            prefix = line[: len(line) - len(stripped)]
            indent = "\t" if prefix.startswith("\t") else len(prefix)
            break
    return json.dumps(data, indent=indent, ensure_ascii=False) + "\n"


def _install_server(path: Path) -> str | None:
    data, text = _load(path)
    servers = data.get("servers")
    if isinstance(servers, dict) and SERVER_NAME in servers:
        if servers[SERVER_NAME] == SERVER:
            return None
        return f"{path} already has a {SERVER_NAME} server; left as it is"
    data.setdefault("servers", {})[SERVER_NAME] = SERVER
    write_text(path, _dump(data, text))
    return f"added the MCP server to {path}"


def _install_instructions(path: Path) -> str | None:
    text = read_text(path)
    if text == INSTRUCTIONS_TEXT:
        return None
    if text is not None:
        return f"{path} was edited; left as it is"
    write_text(path, INSTRUCTIONS_TEXT)
    return f"added the instructions file {path}"


def install(folder: Path) -> list[str]:
    """Add the MCP server and the instructions file. Safe to run twice. Returns what it
    did. ``mcp.json`` is read and checked before anything is written."""
    mcp = _mcp_path(folder)
    _load(mcp)  # a file cocomem cannot change safely stops the install before any change
    done = [_install_server(mcp), _install_instructions(_instructions_path(folder))]
    return [line for line in done if line is not None]


def uninstall(folder: Path) -> list[str]:
    """Remove what install added: the server entry and the instructions file.

    ``servers``, ``mcp.json`` and the prompts folder stay, even when they are empty: the
    user may have had them before install, and an empty one does no harm."""
    done: list[str] = []
    mcp = _mcp_path(folder)
    data, text = _load(mcp)
    servers = data.get("servers")
    if isinstance(servers, dict) and SERVER_NAME in servers:
        if servers[SERVER_NAME] != SERVER:
            done.append(f"the {SERVER_NAME} server in {mcp} was changed; remove it by hand")
        else:
            del servers[SERVER_NAME]
            write_text(mcp, _dump(data, text))
            done.append(f"removed the MCP server from {mcp}")

    instructions = _instructions_path(folder)
    text_now = read_text(instructions)
    if text_now == INSTRUCTIONS_TEXT:
        instructions.unlink()
        done.append(f"removed the instructions file {instructions}")
    elif text_now is not None:
        done.append(f"{instructions} was edited; remove it by hand")
    return done


def is_installed(folder: Path) -> bool:
    try:
        data, _text = _load(_mcp_path(folder))
    except (IntegrationError, OSError):
        return False
    servers = data.get("servers")
    return isinstance(servers, dict) and SERVER_NAME in servers
