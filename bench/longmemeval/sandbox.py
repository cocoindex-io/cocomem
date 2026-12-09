"""The bubblewrap sandbox every agent run, judge call and index build runs in.

The sandbox's root is empty. It gets the system folders read-only, the network, and only
the folders of one run:

- ``/work``: the agent's working directory, writable and empty.
- The question's history, read-only, in the arms that have one: at ``/work/history``
  (the hinted arms), or where Claude Code keeps its own sessions,
  ``/home/agent/.claude/projects/-work`` (the out-of-the-box arms).
- ``/home/agent``: a fresh home, with Claude Code's configuration in ``.claude``. Nothing
  from the user's own profile is in it, so no setting, plugin, hook, skill, memory or
  CLAUDE.md of theirs can load.
- ``/cocomem``: the question's cocomem index, in the cocomem arm only.

The dataset, the other questions and the user's home are not mounted, so a run cannot
read the answers.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from common import SANDBOX_COCOMEM_DIR, SANDBOX_CWD, SANDBOX_HOME, TOKEN_FILE, VENV

CLAUDE_IN_SANDBOX = "/opt/claude/bin/claude"
COCOMEM_BIN_IN_SANDBOX = "/opt/cocomem/bin"
BASE_PATH = "/usr/local/bin:/usr/bin:/bin"


def claude_binary() -> Path:
    found = os.environ.get("COCOMEM_BENCH_CLAUDE") or _which("claude")
    if not found:
        raise SystemExit("claude is not on PATH; set COCOMEM_BENCH_CLAUDE")
    return Path(found).resolve()


def _which(name: str) -> str | None:
    for d in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(d) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def oauth_token() -> str:
    """The long-lived token from ``claude setup-token``, which the user saved to a file."""
    if not TOKEN_FILE.is_file():
        raise SystemExit(
            f"No token at {TOKEN_FILE}. Run `claude setup-token` and save the token there "
            "(chmod 600)."
        )
    if TOKEN_FILE.stat().st_mode & 0o077:
        raise SystemExit(f"{TOKEN_FILE} is readable by others; chmod 600 it")
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit(f"{TOKEN_FILE} is empty")
    return token


@dataclass
class Sandbox:
    home: Path  # host folder mounted at /home/agent
    cwd: Path  # host folder mounted at /work
    history: Path | None = None  # host folder mounted read-only at ``history_at``
    history_at: str = f"{SANDBOX_CWD}/history"
    # Mount each file of ``history`` read-only at ``history_at``, leaving that folder
    # writable, instead of mounting the folder read-only.
    history_files: bool = False
    cocomem_dir: Path | None = None  # host folder mounted at /cocomem; puts cocomem on PATH
    cocomem_daemon: bool = False  # only for building the index
    env: dict[str, str] = field(default_factory=dict)

    def command(self, argv: list[str]) -> list[str]:
        for d in (self.home, self.cwd):
            d.mkdir(parents=True, exist_ok=True)
        args = [
            "bwrap",
            "--die-with-parent",
            "--new-session",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
            "--unshare-cgroup-try",
            "--ro-bind", "/usr", "/usr",
            "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/sbin", "/sbin",
        ]  # fmt: skip
        if Path("/lib64").exists():
            args += ["--symlink", "usr/lib64", "/lib64"]
        args += [
            "--ro-bind", "/etc", "/etc",
            "--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve",
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--bind", str(self.home), SANDBOX_HOME,
            "--bind", str(self.cwd), SANDBOX_CWD,
            "--ro-bind", str(claude_binary()), CLAUDE_IN_SANDBOX,
        ]  # fmt: skip
        if self.history is not None and self.history_files:
            for f in sorted(self.history.iterdir()):
                args += ["--ro-bind", str(f), f"{self.history_at}/{f.name}"]
        elif self.history is not None:
            args += ["--ro-bind", str(self.history), self.history_at]
        path = f"{Path(CLAUDE_IN_SANDBOX).parent}:{BASE_PATH}"
        env = {
            "HOME": SANDBOX_HOME,
            "USER": "agent",
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            "TMPDIR": "/tmp",
            "CLAUDE_CONFIG_DIR": f"{SANDBOX_HOME}/.claude",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            # CocoIndex's release builds send anonymous usage events when an index updates
            # (index builds); nothing in a run should reach the network but the model API.
            "COCOINDEX_DISABLE_USAGE_TRACKING": "1",
        }
        if self.cocomem_dir is not None:
            # The venv's scripts name its Python by absolute path, and that Python is a
            # link into uv's store, through a link per minor version. The Python is
            # mounted at both of those paths, as on the host.
            python_link = Path(os.readlink(VENV / "bin" / "python"))
            python_home = Path(os.path.realpath(python_link)).parent.parent
            python_homes = {python_home, python_link.parent.parent}
            bin_dir = VENV.parent / "bin-cocomem"
            bin_dir.mkdir(exist_ok=True)
            link = bin_dir / "cocomem"
            if not link.is_symlink():
                link.symlink_to(VENV / "bin" / "cocomem")
            self.cocomem_dir.mkdir(parents=True, exist_ok=True)
            args += [
                "--ro-bind", str(VENV), str(VENV),
                *(a for h in sorted(python_homes) for a in ("--ro-bind", str(python_home), str(h))),
                "--ro-bind", str(bin_dir), COCOMEM_BIN_IN_SANDBOX,
                "--bind", str(self.cocomem_dir), SANDBOX_COCOMEM_DIR,
            ]  # fmt: skip
            path = f"{COCOMEM_BIN_IN_SANDBOX}:{path}"
            env["COCOMEM_DIR"] = SANDBOX_COCOMEM_DIR
            env["COCOINDEX_DISABLE_USAGE_TRACKING"] = "1"  # a benchmark run is not usage
            if not self.cocomem_daemon:
                # Read the index as it is: no daemon, nothing changes during the run.
                env["COCOMEM_NO_DAEMON"] = "1"
        env["PATH"] = path
        env.update(self.env)
        args += ["--chdir", SANDBOX_CWD, "--clearenv"]
        for key, value in env.items():
            args += ["--setenv", key, value]
        return args + ["--", *argv]
