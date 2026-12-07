"""settings.yml: sources, exclusions and daemon options."""

from __future__ import annotations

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
    """What not to index. An argument of the pipeline's components.

    ``cocomem.ingest.is_excluded`` applies it to a session.
    """

    paths: tuple[str, ...] = ()  # globs on a session's working directory; absolute
    projects: tuple[str, ...] = ()  # project ids
    sessions: tuple[str, ...] = ()  # session ids


def exclude_path(value: str) -> str:
    """An ``exclude.paths`` entry in the form the pipeline matches: ``~`` expanded, no
    trailing slash, absolute."""
    pattern = os.path.expanduser(value.strip())
    if not os.path.isabs(pattern):
        raise SettingsError(
            f"exclude path {value!r} is not absolute: give the full path of a working "
            "directory, or a glob of it (for example ~/private or ~/work/*)"
        )
    return pattern.rstrip("/") or "/"


@dataclass
class Source:
    name: str
    agent: str
    root: str  # as written by the user; may start with ~
    enabled: bool = True
    extra: dict[str, Any] = field(default_factory=dict)  # unknown keys, kept on save

    def spec(self) -> SourceSpec:
        return SourceSpec(name=self.name, agent=self.agent, root=str(expand(self.root)))

    def real_root(self) -> Path:
        """The root with symbolic links resolved: what tells two sources apart."""
        return Path(os.path.realpath(expand(self.root)))


@dataclass
class DaemonSettings:
    idle_timeout_minutes: float = 180.0
    keep_alive_with_mcp: bool = True
    supervised: bool = False
    extra: dict[str, Any] = field(default_factory=dict)  # unknown keys, kept on save


@dataclass
class Settings:
    sources: list[Source] = field(default_factory=list)
    exclude: ExcludeSpec = field(default_factory=ExcludeSpec)
    daemon: DaemonSettings = field(default_factory=DaemonSettings)
    # Unknown keys, kept on save: at the top level, and under ``exclude``. (Those of
    # ``exclude`` are not in ``ExcludeSpec``, which is an argument of every session.)
    extra: dict[str, Any] = field(default_factory=dict)
    exclude_extra: dict[str, Any] = field(default_factory=dict)

    def enabled_specs(self) -> tuple[SourceSpec, ...]:
        return tuple(s.spec() for s in self.sources if s.enabled)

    def validate(self) -> None:
        from cocomem.adapters import all_adapters

        agents = sorted(all_adapters())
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
            if s.agent not in agents:
                raise SettingsError(
                    f"source {s.name!r} has the agent {s.agent!r}; "
                    f"the agent must be one of: {', '.join(agents)}"
                )
        real = [(s, s.real_root()) for s in self.sources if s.enabled]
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
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise SettingsError(f"{paths.settings} is not valid YAML: {e}") from e
    try:
        settings = _from_dict(_mapping(data, "the file"))
        settings.validate()
    except SettingsError as e:
        raise SettingsError(f"{paths.settings}: {e}") from e
    return settings


# --- reading the file's values -----------------------------------------------------------
#
# A value of the wrong type is an error that names its key. Nothing is converted: a quoted
# "false" is not a boolean, and a string is not a list of its characters.


def _mapping(value: object, key: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise SettingsError(f"{key} must be a mapping")
    return value


def _string(value: object, key: str) -> str:
    if not isinstance(value, str) or not value:
        raise SettingsError(f"{key} must be a string")
    return value


def _boolean(value: object, key: str) -> bool:
    if not isinstance(value, bool):
        raise SettingsError(f"{key} must be true or false")
    return value


def _number(value: object, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SettingsError(f"{key} must be a number")
    return float(value)


def _strings(value: object, key: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SettingsError(f"{key} must be a list")
    return [_string(item, f"{key}[{i}]") for i, item in enumerate(value)]


def _rest(data: dict[str, Any], known: tuple[str, ...]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in known}


_TOP_KEYS = ("version", "sources", "exclude", "daemon")
_SOURCE_KEYS = ("name", "agent", "root", "enabled")
_EXCLUDE_KEYS = ("paths", "projects", "sessions")
_DAEMON_KEYS = ("idle_timeout_minutes", "keep_alive_with_mcp", "supervised")


def _from_dict(data: dict[str, Any]) -> Settings:
    version = data.get("version", SETTINGS_VERSION)
    if isinstance(version, bool) or not isinstance(version, int):
        raise SettingsError("version must be a whole number")
    if version > SETTINGS_VERSION:
        raise SettingsError(
            f"version is {version}, and this cocomem reads up to version "
            f"{SETTINGS_VERSION}: upgrade cocomem"
        )

    raw_sources = data.get("sources")
    if raw_sources is not None and not isinstance(raw_sources, list):
        raise SettingsError("sources must be a list")
    sources: list[Source] = []
    for i, raw in enumerate(raw_sources or []):
        key = f"sources[{i}]"
        item = _mapping(raw, key)
        for required in ("name", "agent", "root"):
            if required not in item:
                raise SettingsError(f"{key} needs name, agent and root; {required} is missing")
        sources.append(
            Source(
                name=_string(item["name"], f"{key}.name"),
                agent=_string(item["agent"], f"{key}.agent"),
                root=_string(item["root"], f"{key}.root"),
                enabled=_boolean(item.get("enabled", True), f"{key}.enabled"),
                extra=_rest(item, _SOURCE_KEYS),
            )
        )

    ex = _mapping(data.get("exclude"), "exclude")
    d = _mapping(data.get("daemon"), "daemon")
    defaults = DaemonSettings()
    return Settings(
        sources=sources,
        exclude=ExcludeSpec(
            paths=tuple(exclude_path(p) for p in _strings(ex.get("paths"), "exclude.paths")),
            projects=tuple(_strings(ex.get("projects"), "exclude.projects")),
            sessions=tuple(_strings(ex.get("sessions"), "exclude.sessions")),
        ),
        daemon=DaemonSettings(
            idle_timeout_minutes=_number(
                d.get("idle_timeout_minutes", defaults.idle_timeout_minutes),
                "daemon.idle_timeout_minutes",
            ),
            keep_alive_with_mcp=_boolean(
                d.get("keep_alive_with_mcp", defaults.keep_alive_with_mcp),
                "daemon.keep_alive_with_mcp",
            ),
            supervised=_boolean(d.get("supervised", defaults.supervised), "daemon.supervised"),
            extra=_rest(d, _DAEMON_KEYS),
        ),
        extra=_rest(data, _TOP_KEYS),
        exclude_extra=_rest(ex, _EXCLUDE_KEYS),
    )


def to_dict(settings: Settings) -> dict[str, Any]:
    return {
        "version": SETTINGS_VERSION,
        "sources": [
            {"name": s.name, "agent": s.agent, "root": s.root, "enabled": s.enabled, **s.extra}
            for s in settings.sources
        ],
        "exclude": {
            "paths": list(settings.exclude.paths),
            "projects": list(settings.exclude.projects),
            "sessions": list(settings.exclude.sessions),
            **settings.exclude_extra,
        },
        "daemon": {
            "idle_timeout_minutes": settings.daemon.idle_timeout_minutes,
            "keep_alive_with_mcp": settings.daemon.keep_alive_with_mcp,
            "supervised": settings.daemon.supervised,
            **settings.daemon.extra,
        },
        **settings.extra,
    }


def save_settings(paths: Paths, settings: Settings) -> None:
    settings.validate()
    paths.ensure()
    write_private(paths.settings, yaml.safe_dump(to_dict(settings), sort_keys=False))


def is_supervised(settings: Settings | None) -> bool:
    """Supervision is explicit: the setting, or the environment variable for containers."""
    if os.environ.get("COCOMEM_DAEMON_SUPERVISED") == "1":
        return True
    return bool(settings and settings.daemon.supervised)
