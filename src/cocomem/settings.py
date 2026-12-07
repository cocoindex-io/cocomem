"""settings.yml: sources, exclusions and daemon options."""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from cocomem.paths import Paths, write_private

SETTINGS_VERSION = 1
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


class SettingsError(ValueError):
    """settings.yml is missing or not valid."""


class NotSetUpError(SettingsError):
    """There is no settings.yml yet."""


@dataclass(frozen=True)
class SourceSpec:
    """One root folder of one agent. An argument of the pipeline's components."""

    name: str
    agent: str
    root: str  # absolute, user expanded


@dataclass(frozen=True)
class ExcludeSpec:
    """What not to index. An argument of the pipeline's components."""

    paths: tuple[str, ...] = ()  # globs on a session's working directory
    projects: tuple[str, ...] = ()  # project ids
    sessions: tuple[str, ...] = ()  # session ids

    def matches(self, session_id: str, cwd: str | None, project_id: str) -> bool:
        if session_id in self.sessions or project_id in self.projects:
            return True
        if cwd:
            return any(_glob_match(cwd, pattern) for pattern in self.paths)
        return False


def _glob_match(path: str, pattern: str) -> bool:
    pattern = os.path.expanduser(pattern)
    return fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(path, pattern + "/*")


@dataclass
class Source:
    name: str
    agent: str
    root: str  # as written by the user; may start with ~
    enabled: bool = True

    def spec(self) -> SourceSpec:
        return SourceSpec(name=self.name, agent=self.agent, root=str(expand(self.root)))


@dataclass
class DaemonSettings:
    idle_timeout_minutes: float = 180.0
    keep_alive_with_mcp: bool = True
    supervised: bool = False


@dataclass
class Settings:
    sources: list[Source] = field(default_factory=list)
    exclude: ExcludeSpec = field(default_factory=ExcludeSpec)
    daemon: DaemonSettings = field(default_factory=DaemonSettings)
    extra: dict[str, Any] = field(default_factory=dict)  # unknown top-level keys, kept on save

    def enabled_specs(self) -> tuple[SourceSpec, ...]:
        return tuple(s.spec() for s in self.sources if s.enabled)

    def validate(self) -> None:
        seen: set[str] = set()
        for s in self.sources:
            if not _NAME_RE.match(s.name):
                raise SettingsError(
                    f"source name {s.name!r} is not valid: use lower-case letters, digits "
                    "and '-', at most 32 characters"
                )
            if s.name in seen:
                raise SettingsError(f"two sources are named {s.name!r}")
            seen.add(s.name)
        enabled = [s for s in self.sources if s.enabled]
        real = [(s, Path(os.path.realpath(expand(s.root)))) for s in enabled]
        for i, (a, pa) in enumerate(real):
            for b, pb in real[i + 1 :]:
                if pa == pb or pa in pb.parents or pb in pa.parents:
                    raise SettingsError(
                        f"sources {a.name!r} ({a.root}) and {b.name!r} ({b.root}) overlap: "
                        "one root is the same as, or inside, the other"
                    )


def expand(path: str) -> Path:
    return Path(os.path.expanduser(path)).absolute()


def is_set_up(paths: Paths) -> bool:
    return paths.settings.exists()


def settings_mtime_us(paths: Paths) -> int | None:
    try:
        return paths.settings.stat().st_mtime_ns // 1000
    except FileNotFoundError:
        return None


def load_settings(paths: Paths) -> Settings:
    try:
        text = paths.settings.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise NotSetUpError("cocomem is not set up. Run: cocomem init") from None
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise SettingsError(f"{paths.settings} is not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise SettingsError(f"{paths.settings} must be a mapping")
    settings = _from_dict(data)
    settings.validate()
    return settings


def _from_dict(data: dict[str, Any]) -> Settings:
    known = {"version", "sources", "exclude", "daemon"}
    try:
        sources = [
            Source(
                name=str(s["name"]),
                agent=str(s["agent"]),
                root=str(s["root"]),
                enabled=bool(s.get("enabled", True)),
            )
            for s in (data.get("sources") or [])
        ]
    except (KeyError, TypeError) as e:
        raise SettingsError(f"each source needs name, agent and root ({e})") from e
    ex = data.get("exclude") or {}
    d = data.get("daemon") or {}
    return Settings(
        sources=sources,
        exclude=ExcludeSpec(
            paths=tuple(str(x) for x in ex.get("paths") or ()),
            projects=tuple(str(x) for x in ex.get("projects") or ()),
            sessions=tuple(str(x) for x in ex.get("sessions") or ()),
        ),
        daemon=DaemonSettings(
            idle_timeout_minutes=float(d.get("idle_timeout_minutes", 180)),
            keep_alive_with_mcp=bool(d.get("keep_alive_with_mcp", True)),
            supervised=bool(d.get("supervised", False)),
        ),
        extra={k: v for k, v in data.items() if k not in known},
    )


def to_dict(settings: Settings) -> dict[str, Any]:
    out: dict[str, Any] = {
        "version": SETTINGS_VERSION,
        "sources": [
            {"name": s.name, "agent": s.agent, "root": s.root, "enabled": s.enabled}
            for s in settings.sources
        ],
        "exclude": {
            "paths": list(settings.exclude.paths),
            "projects": list(settings.exclude.projects),
            "sessions": list(settings.exclude.sessions),
        },
        "daemon": {
            "idle_timeout_minutes": settings.daemon.idle_timeout_minutes,
            "keep_alive_with_mcp": settings.daemon.keep_alive_with_mcp,
            "supervised": settings.daemon.supervised,
        },
    }
    out.update(settings.extra)
    return out


def save_settings(paths: Paths, settings: Settings) -> None:
    settings.validate()
    paths.ensure()
    write_private(paths.settings, yaml.safe_dump(to_dict(settings), sort_keys=False))


def is_supervised(settings: Settings | None) -> bool:
    """Supervision is explicit: the setting, or the environment variable for containers."""
    if os.environ.get("COCOMEM_DAEMON_SUPERVISED") == "1":
        return True
    return bool(settings and settings.daemon.supervised)
