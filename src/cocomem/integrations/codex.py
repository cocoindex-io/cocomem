"""Install cocomem into Codex: an MCP server entry and a section in AGENTS.md."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from cocomem import telemetry
from cocomem.integrations._files import (
    IntegrationError,
    block_span,
    install_md_section,
    markers,
    read_text,
    uninstall_block,
    uninstall_md_section,
    with_block,
    without_block,
    without_marker_lines,
    write_text,
)

_TOML_START = "# >>> cocomem >>>"
_TOML_END = "# <<< cocomem <<<"
_ENV_VARS = ", ".join(f'"{name}"' for name in telemetry.PASSED_ON)
# Codex starts an MCP server with only a few of its variables (HOME, PATH and the like) and
# the ones named in `env_vars`. cocomem's server may start the daemon, so it names CocoIndex's
# usage-event variables: without them, a user's opt-out would not reach that daemon.
_TOML_BLOCK = f"""{_TOML_START}
[mcp_servers.cocomem]
command = "cocomem"
args = ["mcp"]
# CocoIndex's usage-event opt-out and tag, for the cocomem daemon this server may start
env_vars = [{_ENV_VARS}]
{_TOML_END}
"""
# What earlier versions wrote. Install replaces such a block with the one above; a block
# the user changed is left as it is.
_EARLIER_TOML_BLOCKS = (
    f"""{_TOML_START}
[mcp_servers.cocomem]
command = "cocomem"
args = ["mcp"]
{_TOML_END}
""",
)


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _parse_toml(path: Path, text: str) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise IntegrationError(f"{path} is not valid TOML ({e}); nothing was changed") from e


def _has_server(data: dict[str, object]) -> bool:
    servers = data.get("mcp_servers")
    return isinstance(servers, dict) and "cocomem" in servers


def _install_config(path: Path) -> str | None:
    """Add the MCP server to ``config.toml``. Returns what was done, if anything."""
    text = read_text(path) or ""
    state = markers(text, _TOML_START, _TOML_END)
    if _has_server(_parse_toml(path, text)):
        if state == "block":
            a, b = block_span(text, _TOML_START, _TOML_END)
            if text[a:b].rstrip("\n") not in (x.rstrip("\n") for x in _EARLIER_TOML_BLOCKS):
                return None  # the current block, or one the user changed
            write_text(path, text[:a] + _TOML_BLOCK + text[b:])
            return f"updated the MCP server in {path}"
        # The user's own entry, or cocomem's block after an edit: both work as they are.
        return f"{path} already has an mcp_servers.cocomem entry; left as it is"
    # No entry. What is left of an earlier block goes first, so that there is one block.
    if state == "block":
        text = without_block(text, _TOML_START, _TOML_END)
    elif state == "damaged":
        text = without_marker_lines(text, _TOML_START, _TOML_END)
    new = with_block(text, _TOML_BLOCK)
    try:
        ok = _has_server(tomllib.loads(new))
    except tomllib.TOMLDecodeError:
        ok = False
    if not ok:
        raise IntegrationError(
            f"cocomem cannot add its MCP server to {path} without breaking the file; "
            "nothing was changed. Add this by hand:\n" + _TOML_BLOCK
        )
    write_text(path, new)
    return f"added the MCP server to {path}"


def _uninstall_toml_block(path: Path) -> bool | None:
    """Remove cocomem's block from ``config.toml``, checking that the rest still parses."""

    def check(old: str, new: str) -> None:
        try:
            tomllib.loads(old)
        except tomllib.TOMLDecodeError:
            return  # it was not valid before either; the block still goes
        _parse_toml(path, new)

    return uninstall_block(path, _TOML_START, _TOML_END, check=check)


def install(home: Path | None = None) -> list[str]:
    """Add the MCP server and the AGENTS.md section. Safe to run twice. Returns what it did.

    Each file is read and checked before it is written.
    """
    home = home or codex_home()
    done = [_install_config(home / "config.toml"), install_md_section(home / "AGENTS.md")]
    return [line for line in done if line is not None]


def uninstall(home: Path | None = None) -> list[str]:
    """Remove the two blocks that install added, and the blank line before each."""
    home = home or codex_home()
    done: list[str] = []
    for path, removed, what in (
        (home / "config.toml", _uninstall_toml_block(home / "config.toml"), "the MCP server"),
        (home / "AGENTS.md", uninstall_md_section(home / "AGENTS.md"), "the section"),
    ):
        if removed:
            done.append(f"removed {what} from {path}")
        elif removed is None:
            done.append(f"the cocomem block in {path} was edited; remove it by hand")
    return done


def is_installed(home: Path | None = None) -> bool:
    home = home or codex_home()
    try:
        text = read_text(home / "config.toml") or ""
        return _has_server(tomllib.loads(text))
    except (IntegrationError, OSError, tomllib.TOMLDecodeError):
        return False


def folder_for_root(root: Path) -> Path:
    """A Codex source is the Codex home itself."""
    return root
