"""Shared fixtures. No test reads the developer's real agent logs or ~/.cocomem."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from cocomem.paths import ENV_DIR, Paths, get_paths


@pytest.fixture
def cocomem_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Paths]:
    """A private COCOMEM_DIR for one test, and a HOME that holds no real agent data."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(ENV_DIR, str(tmp_path / "cocomem"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("COCOMEM_DAEMON_SUPERVISED", raising=False)
    paths = get_paths()
    paths.ensure()
    yield paths
