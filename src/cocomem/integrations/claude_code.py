"""Install cocomem into a Claude Code profile: the skill file and two hooks."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from cocomem.integrations._files import IntegrationError, read_text, write_text

SESSION_START_COMMAND = "cocomem brief --hook 2>/dev/null || true"
POST_COMPACT_COMMAND = "cocomem hook post-compact 2>/dev/null || true"
HOOKS: dict[str, str] = {
    "SessionStart": SESSION_START_COMMAND,
    "PostCompact": POST_COMPACT_COMMAND,
}
_TIMEOUT_S = 10
_RECORD_VERSION = 1


def skill_text() -> str:
    return resources.files("cocomem.integrations").joinpath("skill/SKILL.md").read_text("utf-8")


def _skill_path(profile: Path) -> Path:
    return profile / "skills" / "cocomem" / "SKILL.md"


def _record_path(profile: Path) -> Path:
    return profile / "skills" / "cocomem" / "install.json"


def _backup_path(settings_path: Path) -> Path:
    return settings_path.with_name(settings_path.name + ".cocomem.bak")


@dataclass
class _Created:
    """What install added to ``settings.json`` besides the hooks themselves.

    Uninstall removes these, and only these, when they are empty again. Kept in a file
    next to the skill, because the settings file cannot say who made an empty list.
    """

    settings_file: bool = False
    hooks_key: bool = False
    events: set[str] = field(default_factory=set)  # event lists under ``hooks``

    def to_json(self) -> str:
        created = {
            "settings_file": self.settings_file,
            "hooks_key": self.hooks_key,
            "events": sorted(self.events),
        }
        return json.dumps({"version": _RECORD_VERSION, "created": created}, indent=2) + "\n"


def _load_created(profile: Path) -> _Created:
    """The record of an earlier install; an empty one when there is none that can be read,
    so that uninstall then removes the hooks and nothing else."""
    try:
        data = json.loads(_record_path(profile).read_text(encoding="utf-8"))
        created = data["created"]
        return _Created(
            settings_file=created["settings_file"] is True,
            hooks_key=created["hooks_key"] is True,
            events={e for e in created["events"] if isinstance(e, str)},
        )
    except (OSError, ValueError, KeyError, TypeError):
        return _Created()


def _parse(path: Path, text: str | None) -> dict[str, Any]:
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise IntegrationError(f"{path} is not valid JSON ({e}); nothing was changed") from e
    if not isinstance(data, dict):
        raise IntegrationError(f"{path} is not a JSON object; nothing was changed")
    return data


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _is_ours(hook: object, command: str) -> bool:
    return isinstance(hook, dict) and hook.get("command") == command


def _has_hook(entries: list[Any], command: str) -> bool:
    return any(
        _is_ours(hook, command)
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list)
        for hook in entry["hooks"]
    )


def _with_ours(path: Path, data: dict[str, Any], created: _Created) -> dict[str, Any] | None:
    """The settings with cocomem's hooks added, or None when they are all there.

    Notes in ``created`` each container it had to make.
    """
    out = copy.deepcopy(data)
    made_hooks_key = "hooks" not in out
    hooks = out.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise IntegrationError(f"{path}: 'hooks' is not an object; nothing was changed")
    changed = False
    for event, command in HOOKS.items():
        made_event = event not in hooks
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise IntegrationError(f"{path}: hooks.{event} is not a list; nothing was changed")
        if _has_hook(entries, command):
            continue
        entries.append({"hooks": [{"type": "command", "command": command, "timeout": _TIMEOUT_S}]})
        changed = True
        if made_event:
            created.events.add(event)
    if not changed:
        return None
    created.hooks_key = created.hooks_key or made_hooks_key
    return out


def _without_ours(data: dict[str, Any], created: _Created) -> dict[str, Any]:
    """The settings with cocomem's hooks removed, and the containers install made."""
    out = copy.deepcopy(data)
    hooks = out.get("hooks")
    if not isinstance(hooks, dict):
        return out
    for event, command in HOOKS.items():
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        kept: list[Any] = []
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
                inner = [h for h in entry["hooks"] if not _is_ours(h, command)]
                if len(inner) != len(entry["hooks"]):
                    if not inner and set(entry) == {"hooks"}:
                        continue  # the entry that install added
                    entry = {**entry, "hooks": inner}
            kept.append(entry)
        hooks[event] = kept
        if not kept and event in created.events:
            del hooks[event]
    if not hooks and created.hooks_key:
        del out["hooks"]
    return out


def install(profile: Path) -> list[str]:
    """Write the skill and add the hooks. Safe to run twice. Returns what it did.

    ``settings.json`` is read and checked before anything is written.
    """
    settings_path = profile / "settings.json"
    settings_text = read_text(settings_path)
    created = _load_created(profile)
    recorded = created.to_json()
    new_settings = _with_ours(settings_path, _parse(settings_path, settings_text), created)
    if new_settings is not None and settings_text is None:
        created.settings_file = True

    done: list[str] = []
    skill = _skill_path(profile)
    if read_text(skill) != skill_text():
        write_text(skill, skill_text())
        done.append(f"wrote {skill}")
    if created.to_json() != recorded or not _record_path(profile).exists():
        write_text(_record_path(profile), created.to_json())
    if new_settings is not None:
        backup = _backup_path(settings_path)
        if settings_text is not None and not backup.exists():
            write_text(backup, settings_text)
        write_text(settings_path, _dump(new_settings))
        done.append(f"added hooks to {settings_path}")
    return done


def uninstall(profile: Path) -> list[str]:
    """Remove what install added, and nothing else. Returns what it did.

    A list or an object that install made is removed only when it is empty again, and
    ``settings.json`` itself only when install made it and nothing else is in it.
    """
    settings_path = profile / "settings.json"
    settings_text = read_text(settings_path)
    data = _parse(settings_path, settings_text)
    created = _load_created(profile)
    cleaned = _without_ours(data, created)

    done: list[str] = []
    backup = _backup_path(settings_path)
    if cleaned != data:
        original = read_text(backup)
        if not cleaned and created.settings_file:
            settings_path.unlink()
        elif original is not None and _same_json(original, cleaned):
            # Nothing else changed since install: put the original text back.
            write_text(settings_path, original)
        else:
            write_text(settings_path, _dump(cleaned))
        done.append(f"removed hooks from {settings_path}")
    backup.unlink(missing_ok=True)

    skill = _skill_path(profile)
    if skill.exists():
        skill.unlink()
        done.append(f"removed {skill}")
    _record_path(profile).unlink(missing_ok=True)
    try:
        skill.parent.rmdir()
    except OSError:
        pass  # not there, or the user keeps other files in it
    return done


def _same_json(text: str, data: dict[str, Any]) -> bool:
    try:
        return bool(json.loads(text) == data)
    except ValueError:
        return False


def is_installed(profile: Path) -> bool:
    if not _skill_path(profile).exists():
        return False
    try:
        settings_path = profile / "settings.json"
        hooks = _parse(settings_path, read_text(settings_path)).get("hooks")
    except (IntegrationError, OSError):
        return False
    if not isinstance(hooks, dict):
        return False
    return all(
        isinstance(hooks.get(event), list) and _has_hook(hooks[event], command)
        for event, command in HOOKS.items()
    )


def folder_for_root(root: Path) -> Path:
    """A Claude Code source is a profile's ``projects`` folder; the profile is its parent."""
    return root.parent
