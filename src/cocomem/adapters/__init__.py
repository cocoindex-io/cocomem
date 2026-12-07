"""Adapters: one per agent whose session files cocomem can read."""

from __future__ import annotations

from cocomem.adapters.base import Adapter


def all_adapters() -> dict[str, Adapter]:
    from cocomem.adapters.claude_code import ClaudeCodeAdapter
    from cocomem.adapters.codex import CodexAdapter

    adapters: list[Adapter] = [ClaudeCodeAdapter(), CodexAdapter()]
    return {a.agent: a for a in adapters}


def adapter_for(agent: str) -> Adapter:
    try:
        return all_adapters()[agent]
    except KeyError:
        raise ValueError(f"no adapter for agent {agent!r}") from None
