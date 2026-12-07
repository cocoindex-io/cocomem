"""Find the session stores of known agents on this machine."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePath

from cocomem.adapters import all_adapters
from cocomem.adapters.base import Adapter
from cocomem.settings import Source, SourceSpec


@dataclass
class Found:
    """One session store that discovery found."""

    agent: str
    name: str  # suggested source name
    root: str  # with ~ for the home directory
    n_sessions: int
    supported: bool = True
    note: str | None = None

    def source(self) -> Source:
        return Source(name=self.name, agent=self.agent, root=self.root)


def iter_session_files(adapter: Adapter, root: Path) -> Iterator[tuple[PurePath, str]]:
    """(relative path, session id) of every session file under a source root."""
    if not root.is_dir():
        return
    stack: list[Path] = [root]
    while stack:
        directory = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            rel = PurePath(os.path.relpath(entry.path, root))
            if entry.is_dir(follow_symlinks=False):
                if adapter.is_dir_included(rel):
                    stack.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                session_id = adapter.session_id(rel)
                if session_id is not None:
                    yield rel, session_id


def _tilde(path: Path) -> str:
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text == home or text.startswith(home + os.sep) else text


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug or "source")[:32].strip("-")


def _source_name(agent: str, root: Path) -> str:
    if agent == "claude-code":
        # ~/.claude/projects -> claude; ~/.claude-work/projects -> claude-work
        return _slug(root.parent.name.lstrip("."))
    return _slug(root.name.lstrip("."))


def discover() -> list[Found]:
    """Supported stores first (with session counts), then stores cocomem cannot read yet."""
    found: list[Found] = []
    names: set[str] = set()
    for agent, adapter in all_adapters().items():
        for root in adapter.default_roots():
            name = _source_name(agent, root)
            base, n = name, 2
            while name in names:
                name = f"{base[:29]}-{n}"
                n += 1
            names.add(name)
            sessions = {sid for _rel, sid in iter_session_files(adapter, root)}
            found.append(
                Found(
                    agent=agent,
                    name=name,
                    root=_tilde(root),
                    n_sessions=len(sessions),
                    note=_retention_note(agent, root),
                )
            )
    found.extend(_unsupported())
    return found


def _retention_note(agent: str, root: Path) -> str | None:
    """What the agent's own retention setting says, when it can be read."""
    if agent != "claude-code":
        return None
    try:
        data = json.loads((root.parent / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    days = data.get("cleanupPeriodDays") if isinstance(data, dict) else None
    if isinstance(days, int | float):
        return f"Claude Code deletes transcripts after {days:g} days (cleanupPeriodDays)"
    return None


def _unsupported() -> list[Found]:
    home = Path.home()
    support = (
        home / "Library" / "Application Support"
        if sys.platform == "darwin"
        else Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    )
    candidates = [
        ("copilot-chat", support / "Code" / "User" / "workspaceStorage"),
        ("gemini-cli", home / ".gemini" / "tmp"),
        ("opencode", home / ".local" / "share" / "opencode" / "opencode.db"),
        ("cursor", support / "Cursor" / "User" / "globalStorage" / "state.vscdb"),
    ]
    return [
        Found(
            agent=agent,
            name=agent,
            root=_tilde(path),
            n_sessions=0,
            supported=False,
            note="found, not supported yet",
        )
        for agent, path in candidates
        if path.exists()
    ]


def duplicate_session_ids(specs: tuple[SourceSpec, ...]) -> dict[str, list[str]]:
    """Session ids that are in more than one source: id -> source names. From file names."""
    adapters = all_adapters()
    owners: dict[str, list[str]] = {}
    for spec in specs:
        adapter = adapters.get(spec.agent)
        if adapter is None:
            continue
        ids = {sid for _rel, sid in iter_session_files(adapter, Path(spec.root))}
        for sid in ids:
            owners.setdefault(sid, []).append(spec.name)
    return {sid: names for sid, names in owners.items() if len(names) > 1}


def sessions_with_several_files(spec: SourceSpec) -> dict[str, list[str]]:
    """Session ids that have more than one file in a source: id -> relative paths."""
    adapter = all_adapters().get(spec.agent)
    if adapter is None:
        return {}
    files: dict[str, list[str]] = {}
    for rel, sid in iter_session_files(adapter, Path(spec.root)):
        files.setdefault(sid, []).append(rel.as_posix())
    return {sid: sorted(paths) for sid, paths in files.items() if len(paths) > 1}
