"""Install cocomem into opencode: an MCP server and an instructions file in its global config.

opencode reads its global configuration from ``opencode.jsonc``, ``opencode.json`` or
``config.json`` in ``$XDG_CONFIG_HOME/opencode`` (by default ``~/.config/opencode``, on
macOS too). Install adds ``mcp.cocomem`` to that file, writes ``cocomem.md`` next to it
and names that file in the config's ``instructions``.

It does not use the global ``AGENTS.md``: opencode reads only the first global rules file
that exists, so creating ``AGENTS.md`` would hide a ``~/.claude/CLAUDE.md`` that opencode
reads now.

The config may hold comments (JSONC). cocomem cannot change such a file without losing
them, so it changes only a file that is plain JSON, and otherwise says what to add.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from cocomem.integrations._files import INSTRUCTIONS, IntegrationError, read_text, write_text

SERVER = "cocomem"
SERVER_ENTRY: dict[str, Any] = {"type": "local", "command": ["cocomem", "mcp"], "enabled": True}
INSTRUCTIONS_FILE = "cocomem.md"
# opencode passes its whole environment to a local MCP server, so CocoIndex's usage-event
# variables reach the daemon that the server may start without being named here.

# The global config files opencode reads, the one it prefers to write first.
CONFIG_FILES = ("opencode.jsonc", "opencode.json", "config.json")
_NEW_CONFIG_FILE = "opencode.json"
_INSTRUCTIONS_HEADER = (
    "<!-- Written by `cocomem install opencode`; `cocomem uninstall opencode` removes it. -->\n"
)


def config_home() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".config"
    return base / "opencode"


def folder_for_root(root: Path) -> Path:
    """The config folder. It cannot be told from the database path, which is in the data
    folder; opencode finds both from the environment, and so does cocomem."""
    return config_home()


def _config_path(folder: Path) -> Path:
    """The global config file opencode uses: the first that exists, as opencode looks."""
    for name in CONFIG_FILES:
        if (folder / name).exists():
            return folder / name
    return folder / _NEW_CONFIG_FILE


def _instructions_path(folder: Path) -> Path:
    return folder / INSTRUCTIONS_FILE


def _manual_steps(folder: Path) -> str:
    snippet = json.dumps(
        {"mcp": {SERVER: SERVER_ENTRY}, "instructions": [str(_instructions_path(folder))]},
        indent=2,
    )
    return f"Add this to the config by hand:\n{snippet}"


# --- reading JSONC -------------------------------------------------------------------------

_JSONC_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/|,(?=\s*[}\]])', re.DOTALL)


def _strip_jsonc(text: str) -> str:
    """JSON text from JSONC: comments and trailing commas removed, strings untouched."""
    return _JSONC_TOKEN_RE.sub(lambda m: m.group(0) if m.group(0)[0] == '"' else "", text)


def _load(path: Path, text: str) -> tuple[dict[str, Any], bool]:
    """The config, and whether the text is plain JSON (so it can be written back)."""
    if not text.strip():
        return {}, True
    try:
        data = json.loads(text)
        plain = True
    except ValueError:
        try:
            data = json.loads(_strip_jsonc(text))
        except ValueError as e:
            raise IntegrationError(f"{path} is not valid JSON ({e}); nothing was changed") from e
        plain = False
    if not isinstance(data, dict):
        raise IntegrationError(f"{path} does not hold a JSON object; nothing was changed")
    return data, plain


def _dump(data: dict[str, Any], text: str) -> str:
    """The config as JSON, indented as the file was (two spaces when it was empty)."""
    match = re.search(r"\n([ \t]+)\S", text)
    indent = match.group(1) if match else "  "
    return json.dumps(data, indent=indent, ensure_ascii=False) + "\n"


# --- install -------------------------------------------------------------------------------


def install(folder: Path | None = None) -> list[str]:
    """Add the MCP server and the instructions. Safe to run twice. Returns what it did."""
    folder = folder or config_home()
    path = _config_path(folder)
    instructions = _instructions_path(folder)
    text = read_text(path) or ""
    data, plain = _load(path, text)

    servers = data.get("mcp")
    if servers is not None and not isinstance(servers, dict):
        raise IntegrationError(f"{path} has an 'mcp' that is not an object; nothing was changed")
    entries = data.get("instructions")
    if entries is not None and not isinstance(entries, list):
        raise IntegrationError(
            f"{path} has 'instructions' that are not a list; nothing was changed"
        )
    has_server = isinstance(servers, dict) and SERVER in servers
    has_entry = isinstance(entries, list) and str(instructions) in entries

    done: list[str] = []
    if not has_server or not has_entry:
        if not plain:
            raise IntegrationError(
                f"{path} has comments, which cocomem would lose; nothing was changed. "
                + _manual_steps(folder)
            )
        if not has_server:
            data["mcp"] = {**(servers or {}), SERVER: SERVER_ENTRY}
        if not has_entry:
            data["instructions"] = [*(entries or []), str(instructions)]
        write_text(path, _dump(data, text))
        what = " and ".join(
            w
            for w, needed in (
                ("the MCP server", not has_server),
                ("the instructions", not has_entry),
            )
            if needed
        )
        done.append(f"added {what} to {path}")
    elif data["mcp"][SERVER] != SERVER_ENTRY:
        done.append(f"{path} already has an mcp.{SERVER} entry; left as it is")

    body = _INSTRUCTIONS_HEADER + INSTRUCTIONS
    if read_text(instructions) != body:
        write_text(instructions, body)
        done.append(f"wrote {instructions}")
    return done


def uninstall(folder: Path | None = None) -> list[str]:
    """Remove what install added: the MCP server, the instructions entry and file."""
    folder = folder or config_home()
    instructions = _instructions_path(folder)
    done: list[str] = []
    for name in CONFIG_FILES:
        path = folder / name
        text = read_text(path)
        if text is None:
            continue
        data, plain = _load(path, text)
        servers = data.get("mcp")
        entries = data.get("instructions")
        ours_server = isinstance(servers, dict) and servers.get(SERVER) == SERVER_ENTRY
        edited_server = isinstance(servers, dict) and SERVER in servers and not ours_server
        ours_entry = isinstance(entries, list) and str(instructions) in entries
        if edited_server:
            done.append(f"the mcp.{SERVER} entry in {path} was edited; remove it by hand")
        if not ours_server and not ours_entry:
            continue
        if not plain:
            done.append(f"{path} has comments; remove the cocomem entries from it by hand")
            continue
        if ours_server and isinstance(servers, dict):
            del servers[SERVER]
            if not servers:
                del data["mcp"]
        if ours_entry and isinstance(entries, list):
            entries[:] = [e for e in entries if e != str(instructions)]
            if not entries:
                del data["instructions"]
        if data:
            write_text(path, _dump(data, text))
        else:
            path.unlink()  # install made the file, or it held only what install added
        done.append(f"removed cocomem from {path}")
    text = read_text(instructions)
    if text is not None:
        if text.startswith(_INSTRUCTIONS_HEADER):
            instructions.unlink()
            done.append(f"removed {instructions}")
        else:
            done.append(f"{instructions} was not written by cocomem; left as it is")
    return done


def is_installed(folder: Path | None = None) -> bool:
    folder = folder or config_home()
    for name in CONFIG_FILES:
        try:
            text = read_text(folder / name)
            if text is None:
                continue
            servers = _load(folder / name, text)[0].get("mcp")
        except (IntegrationError, OSError):
            continue
        if isinstance(servers, dict) and SERVER in servers:
            return True
    return False
