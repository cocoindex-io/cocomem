"""Installing cocomem into the agents whose sessions it indexes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from cocomem.integrations import claude_code, codex
from cocomem.integrations._files import IntegrationError
from cocomem.settings import Settings, expand

__all__ = ["AGENTS", "IntegrationError", "Target", "target_of", "targets"]


class _Integration(Protocol):
    def install(self, folder: Path, /) -> list[str]: ...

    def uninstall(self, folder: Path, /) -> list[str]: ...

    def is_installed(self, folder: Path, /) -> bool: ...


AGENTS: dict[str, _Integration] = {"claude-code": claude_code, "codex": codex}


@dataclass(frozen=True)
class Target:
    """Where one agent reads its configuration: a Claude Code profile, or the Codex home."""

    agent: str
    folder: Path

    def install(self) -> list[str]:
        return AGENTS[self.agent].install(self.folder)

    def uninstall(self) -> list[str]:
        return AGENTS[self.agent].uninstall(self.folder)

    def is_installed(self) -> bool:
        return AGENTS[self.agent].is_installed(self.folder)


def target_of(agent: str, root: str) -> Target:
    """The integration target of a source, from its agent and its root folder."""
    folder = expand(root)
    # A Claude Code source is a profile's ``projects`` folder; a Codex source is the home.
    return Target(agent, folder.parent if agent == "claude-code" else folder)


def targets(settings: Settings, agent: str | None = None) -> list[Target]:
    """The targets of the enabled sources, each once; of one agent when one is given."""
    found: dict[Target, None] = {}
    for source in settings.sources:
        if source.enabled and source.agent in AGENTS and agent in (None, source.agent):
            found[target_of(source.agent, source.root)] = None
    return list(found)
