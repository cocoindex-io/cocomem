"""Run the daemon at login: a launchd agent on macOS, a systemd user unit on Linux.

The service only keeps ``cocomem run-daemon`` running. That the daemon is supervised is
recorded in ``settings.yml`` (``daemon.supervised``), which is what clients read: under a
supervisor a client never starts a daemon itself.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from cocomem import telemetry
from cocomem.paths import ENV_DIR, Paths
from cocomem.settings import SettingsError, load_settings, save_settings

SERVICE_LABEL = "io.cocoindex.cocomem"
SYSTEMD_UNIT = "cocomem.service"

# launchd unloads a service some time after ``bootout`` returns, and refuses a
# ``bootstrap`` of the same label until then.
_UNLOAD_TIMEOUT_S = 10.0
_UNLOAD_POLL_S = 0.1


class ServiceError(RuntimeError):
    """The login service could not be installed or removed."""


def _platform() -> str:
    return sys.platform


def launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"


def systemd_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / SYSTEMD_UNIT


def service_path() -> Path:
    """Where this platform's unit file is."""
    platform = _platform()
    if platform == "darwin":
        return launchd_plist_path()
    if platform.startswith("linux"):
        return systemd_unit_path()
    raise ServiceError(f"A login service is not supported on {platform}.")


def service_installed() -> bool:
    try:
        return service_path().exists()
    except ServiceError:
        return False


def service_hint() -> str:
    """One sentence on how to look at the service, for a message about a missing daemon."""
    if _platform() == "darwin":
        look = f"launchctl print gui/{os.getuid()}/{SERVICE_LABEL}"
    else:
        look = f"systemctl --user status {SYSTEMD_UNIT}"
    return (
        f"If it runs as a login service, check it with: {look}. "
        "To stop running it as a service: cocomem daemon uninstall"
    )


def service_command() -> list[str]:
    return [sys.executable, "-m", "cocomem", "run-daemon"]


def service_environment() -> dict[str, str]:
    """The environment the service passes on: where the state is, where programs are, and
    CocoIndex's usage-event settings.

    A login service does not get the user's shell environment, so it is given what the
    installing process has.
    """
    env: dict[str, str] = {}
    home = os.environ.get(ENV_DIR)
    if home:
        env[ENV_DIR] = str(Path(home).expanduser().absolute())
    path = os.environ.get("PATH")
    if path:
        env["PATH"] = path  # a login service starts with a short PATH, without git
    for name in telemetry.PASSED_ON:
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


# --- unit text -----------------------------------------------------------------------------


def launchd_plist(command: list[str], environment: dict[str, str], paths: Paths) -> str:
    """The text of the launchd agent."""
    # No ProcessType is set, on purpose. launchd then runs the job below ordinary processes,
    # and that is enough. "Background" also keeps it on the efficiency cores and throttles
    # its disk I/O, and a full scan then takes about four times as long.
    job: dict[str, object] = {
        "Label": SERVICE_LABEL,
        "ProgramArguments": list(command),
        "RunAtLoad": True,
        "KeepAlive": True,
        "WorkingDirectory": str(paths.home),
        # The daemon sends its own output to the log. These catch what is printed before
        # it gets that far, such as an import error.
        "StandardOutPath": str(paths.daemon_log),
        "StandardErrorPath": str(paths.daemon_log),
    }
    if environment:
        job["EnvironmentVariables"] = dict(environment)
    return plistlib.dumps(job, sort_keys=False).decode("utf-8")


def _systemd_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def systemd_unit(command: list[str], environment: dict[str, str], paths: Paths) -> str:
    """The text of the systemd user unit."""
    # In ExecStart, % starts a specifier and $ a variable.
    exec_start = " ".join(
        _systemd_quote(part.replace("%", "%%").replace("$", "$$")) for part in command
    )
    # WorkingDirectory takes the rest of the line as it is, so no quotes; % is a specifier
    # there too.
    working_directory = str(paths.home).replace("%", "%%")
    lines = [
        "[Unit]",
        "Description=cocomem daemon: indexes the session history of coding agents",
        # A daemon that cannot start is started again every 5 s, ten times, and then the
        # unit is left failed: no process is started for ever, and `systemctl --user
        # status` shows the failure. The default limit, five starts in 10 s, would never
        # be reached with this RestartSec.
        "StartLimitIntervalSec=300",
        "StartLimitBurst=10",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={exec_start}",
        f"WorkingDirectory={working_directory}",
        "Restart=always",
        "RestartSec=5",
    ]
    for key, value in environment.items():
        assignment = f"{key}={value}".replace("%", "%%")
        lines.append(f"Environment={_systemd_quote(assignment)}")
    lines += ["", "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


# --- install and uninstall -----------------------------------------------------------------


def _run(command: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as e:
        if not check:
            return subprocess.CompletedProcess(command, 127, "", str(e))
        raise ServiceError(f"could not run {command[0]}: {e}") from e
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ServiceError(
            f"`{' '.join(command)}` failed with status {result.returncode}: {detail}"
        )
    return result


def _launchd_domain() -> str:
    return f"gui/{os.getuid()}"


def _launchd_unload_and_wait() -> None:
    """Unload the launchd agent, and return when launchd no longer knows it."""
    target = f"{_launchd_domain()}/{SERVICE_LABEL}"
    _run(["launchctl", "bootout", target], check=False)
    # launchctl has no call that waits for this, so ask until the service is not found.
    deadline = time.monotonic() + _UNLOAD_TIMEOUT_S
    while _run(["launchctl", "print", target], check=False).returncode == 0:
        if time.monotonic() >= deadline:
            raise ServiceError(
                f"The earlier launchd agent {SERVICE_LABEL} did not unload within "
                f"{_UNLOAD_TIMEOUT_S:.0f} s."
            )
        time.sleep(_UNLOAD_POLL_S)


def _load(unit: Path) -> None:
    if _platform() == "darwin":
        # A second bootstrap of a loaded agent fails, so unload an earlier one first.
        _launchd_unload_and_wait()
        _run(["launchctl", "bootstrap", _launchd_domain(), str(unit)], check=True)
    else:
        _run(["systemctl", "--user", "daemon-reload"], check=True)
        _run(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT], check=True)


def _unload() -> None:
    if _platform() == "darwin":
        _run(["launchctl", "bootout", f"{_launchd_domain()}/{SERVICE_LABEL}"], check=False)
    else:
        _run(["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT], check=False)


def _set_supervised(paths: Paths, value: bool) -> None:
    settings = load_settings(paths)
    if settings.daemon.supervised != value:
        settings.daemon.supervised = value
        save_settings(paths, settings)


def _service_name() -> str:
    return (
        f"launchd agent {SERVICE_LABEL}"
        if _platform() == "darwin"
        else f"systemd user unit {SYSTEMD_UNIT}"
    )


def install_service(paths: Paths) -> list[str]:
    """Run the daemon as a login service from now on. Returns lines that say what was done.

    The order matters: stop the daemon while clients may still start one, mark it as
    supervised so that no client starts another, then hand it to the supervisor.
    """
    from cocomem.daemon import client

    unit = service_path()
    # Fails before anything is changed when cocomem is not set up.
    was_supervised = load_settings(paths).daemon.supervised
    if _platform() == "darwin":
        text = launchd_plist(service_command(), service_environment(), paths)
    else:
        text = systemd_unit(service_command(), service_environment(), paths)
    try:
        earlier: str | None = unit.read_text(encoding="utf-8")
    except OSError:
        earlier = None  # no service was installed before

    client.stop_running_daemon(paths)
    _set_supervised(paths, True)
    try:
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(text, encoding="utf-8")
        _load(unit)
    except (ServiceError, OSError) as e:
        restored = _roll_back(paths, unit, earlier, was_supervised)
        problem = str(e) if isinstance(e, ServiceError) else f"could not write {unit}: {e}"
        raise ServiceError(f"{problem}\n{restored}") from e
    return [
        f"Wrote {unit}",
        f"The daemon now runs at login, as the {_service_name()}.",
    ]


def _roll_back(paths: Paths, unit: Path, earlier: str | None, was_supervised: bool) -> str:
    """Undo a failed install. Returns a sentence that says what state is left."""
    if earlier is None:
        # Supervised with no supervisor would leave every client waiting for a daemon.
        _unload()
        unit.unlink(missing_ok=True)
        _set_supervised(paths, False)
        return "No login service is installed."
    # A service was installed before, and the failed load has unloaded it. Put its file
    # back and load it again, so a failed reinstall does not remove a service that worked.
    try:
        unit.write_text(earlier, encoding="utf-8")
        _set_supervised(paths, was_supervised)
        _load(unit)
    except (ServiceError, OSError) as e:
        return (
            f"The earlier service file {unit} was put back, but it could not be loaded "
            f"again ({e}). Run `cocomem daemon install` again, or `cocomem daemon uninstall`."
        )
    return f"The earlier login service ({unit}) was put back and runs again."


def uninstall_service(paths: Paths) -> list[str]:
    """Stop running the daemon as a login service. Returns lines that say what was done."""
    from cocomem.daemon import client

    unit = service_path()
    installed = unit.exists()
    _unload()
    unit.unlink(missing_ok=True)
    if _platform() != "darwin":
        _run(["systemctl", "--user", "daemon-reload"], check=False)
    try:
        _set_supervised(paths, False)
    except SettingsError:
        pass  # no settings, or settings that cannot be read: nothing to clear
    # The supervisor stops its daemon when the unit is unloaded. Make sure none is left;
    # the next command starts one in the normal way.
    client.stop_running_daemon(paths)
    if not installed:
        return ["The login service was not installed."]
    return [
        f"Removed {unit}",
        "The daemon no longer runs at login. The next cocomem command starts it.",
    ]
