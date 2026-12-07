"""Install cocomem into a Claude Code profile: the skill file and two hooks."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any

SESSION_START_COMMAND = "cocomem brief --hook 2>/dev/null || true"
POST_COMPACT_COMMAND = "cocomem hook post-compact 2>/dev/null || true"
HOOKS: dict[str, str] = {
    "SessionStart": SESSION_START_COMMAND,
    "PostCompact": POST_COMPACT_COMMAND,
}
_TIMEOUT_S = 10


def skill_text() -> str:
    return resources.files("cocomem.integrations").joinpath("skill/SKILL.md").read_text("utf-8")


def _skill_path(profile: Path) -> Path:
    return profile / "skills" / "cocomem" / "SKILL.md"


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def _has_hook(entries: list[Any], command: str) -> bool:
    for entry in entries:
        for hook in (entry.get("hooks") or []) if isinstance(entry, dict) else []:
            if isinstance(hook, dict) and hook.get("command") == command:
                return True
    return False


def _without_ours(data: dict[str, Any]) -> dict[str, Any]:
    """The settings with cocomem's hooks removed, and nothing left behind."""
    out = json.loads(json.dumps(data))
    hooks = out.get("hooks")
    if not isinstance(hooks, dict):
        return out  # type: ignore[no-any-return]
    for event, command in HOOKS.items():
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        kept = []
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
                inner = [
                    h
                    for h in entry["hooks"]
                    if not (isinstance(h, dict) and h.get("command") == command)
                ]
                if not inner:
                    continue
                entry = {**entry, "hooks": inner}
            kept.append(entry)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not hooks:
        del out["hooks"]
    return out  # type: ignore[no-any-return]


def install(profile: Path) -> list[str]:
    """Write the skill and add the hooks. Safe to run twice. Returns what it did."""
    done: list[str] = []
    skill = _skill_path(profile)
    skill.parent.mkdir(parents=True, exist_ok=True)
    text = skill_text()
    if not skill.exists() or skill.read_text(encoding="utf-8") != text:
        skill.write_text(text, encoding="utf-8")
        done.append(f"wrote {skill}")

    settings_path = profile / "settings.json"
    data = _load(settings_path)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{settings_path}: 'hooks' is not an object")
    changed = False
    for event, command in HOOKS.items():
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f"{settings_path}: hooks.{event} is not a list")
        if not _has_hook(entries, command):
            entries.append(
                {"hooks": [{"type": "command", "command": command, "timeout": _TIMEOUT_S}]}
            )
            changed = True
    if changed:
        backup = settings_path.with_name(settings_path.name + ".cocomem.bak")
        if settings_path.exists() and not backup.exists():
            backup.write_bytes(settings_path.read_bytes())
        settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        done.append(f"added hooks to {settings_path}")
    return done


def uninstall(profile: Path) -> list[str]:
    """Remove exactly what install added. Returns what it did."""
    done: list[str] = []
    skill = _skill_path(profile)
    if skill.exists():
        skill.unlink()
        try:
            skill.parent.rmdir()
        except OSError:
            pass
        done.append(f"removed {skill}")

    settings_path = profile / "settings.json"
    if not settings_path.exists():
        return done
    data = _load(settings_path)
    cleaned = _without_ours(data)
    backup = settings_path.with_name(settings_path.name + ".cocomem.bak")
    if cleaned != data:
        original = backup.read_bytes() if backup.exists() else None
        if original is not None and _same_json(original, cleaned):
            # Nothing else changed since install: put the original bytes back.
            settings_path.write_bytes(original)
        elif cleaned:
            settings_path.write_text(json.dumps(cleaned, indent=2) + "\n", encoding="utf-8")
        else:
            settings_path.unlink()
        done.append(f"removed hooks from {settings_path}")
    backup.unlink(missing_ok=True)
    return done


def _same_json(raw: bytes, data: dict[str, Any]) -> bool:
    try:
        return bool(json.loads(raw.decode("utf-8")) == data)
    except ValueError:
        return False


def is_installed(profile: Path) -> bool:
    if not _skill_path(profile).exists():
        return False
    try:
        hooks = _load(profile / "settings.json").get("hooks") or {}
    except ValueError:
        return False
    return all(_has_hook(hooks.get(event) or [], command) for event, command in HOOKS.items())
