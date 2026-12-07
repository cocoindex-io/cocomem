"""Which project a working directory belongs to, and where its checkout starts.

Two questions about a session's working directory:

- Which project is this? The same answer for every worktree and clone of a repository.
- What is the checkout root? The directory the session's file paths are relative to.
  It differs for each worktree.

Both answers are cached in ``identity.db``, because most working directories are
worktrees that are deleted later. That file is not derived data: it records facts about
directories that may no longer exist, so a rebuild keeps it.

This module is on the read path and must not import ``cocoindex``.
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime
from urllib.parse import urlsplit

from cocomem.model import Checkout
from cocomem.paths import FILE_MODE, Paths, PermissionsError, get_paths, secure_file

UNKNOWN_PROJECT = "unknown"

_GIT_TIMEOUT_S = 5.0
_BUSY_TIMEOUT_S = 5.0

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$")
# The first `/worktrees/<name>` part of a path, with the `.claude` before it if any.
_WORKTREE_RE = re.compile(r"^(?P<base>.*?)(?:/\.claude)?/worktrees/(?P<name>[^/]+)")

# Variables that point git at one repository. Inside a git hook they are set, and they
# would make every directory look like that repository.
_GIT_LOCATION_ENV = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"}
    | {"GIT_NAMESPACE", "GIT_PREFIX"}
)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS cwd_checkout (
  cwd           TEXT PRIMARY KEY,
  project_id    TEXT NOT NULL,
  project_name  TEXT NOT NULL,
  checkout_root TEXT,
  resolved_at   TEXT NOT NULL
)
"""


def resolve_checkout(
    cwd: str | None, repo_url: str | None = None, *, paths: Paths | None = None
) -> Checkout:
    """The project and the checkout root of a session's working directory.

    ``repo_url`` is the repository URL when the session log records one. Never raises:
    a git failure or an unusable cache only makes the answer less exact.
    """
    if not cwd:
        return _fallback(None, repo_url, None)
    cwd = os.path.normpath(cwd)
    if paths is None:
        paths = get_paths()

    cached = _cache_get(paths, cwd)
    if cached is not None:
        return cached

    if os.path.isdir(cwd):
        repo = _git_repo(cwd)
        if repo is None:
            return _fallback(cwd, repo_url, cwd)
        checkout = _checkout(_project_id(cwd, repo, repo_url), _lexical_root(cwd, repo.toplevel))
    else:
        # The directory is gone. A worktree path still says where its checkout started and
        # where its main repository is; any other path is its own checkout root.
        worktree = _WORKTREE_RE.match(cwd)
        if worktree is not None:
            checkout_root = cwd[: worktree.end()]
            start = worktree.group("base") or os.sep
        else:
            checkout_root = cwd
            start = cwd
        ancestor = _nearest_existing_dir(start)
        repo = _git_repo(ancestor) if ancestor is not None else None
        if ancestor is None or repo is None:
            return _fallback(cwd, repo_url, checkout_root)
        checkout = _checkout(_project_id(ancestor, repo, repo_url), checkout_root)

    _cache_put(paths, cwd, checkout)
    return checkout


def normalize_remote(url: str) -> str:
    """A remote URL as ``host/owner/repo``: no scheme, no user, no ``.git``, lower-case host.

    Returns an empty string for a URL with no host, such as a local path.
    """
    url = url.strip()
    if _SCHEME_RE.match(url):
        parts = urlsplit(url)
        host = parts.hostname or ""
        path = parts.path
    elif (match := _SCP_RE.match(url)) is not None:  # git@host:owner/repo.git
        host, path = match.group(1), match.group(2)
    else:
        return ""
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")].rstrip("/")
    if not host or not path:
        return ""
    return f"{host.lower()}/{path}"


# --- resolution --------------------------------------------------------------------------


class _GitRepo:
    """The working tree that contains a directory."""

    def __init__(self, toplevel: str, common_dir: str) -> None:
        self.toplevel = toplevel
        self.common_dir = common_dir

    @property
    def main_root(self) -> str:
        """The root of the main repository. A linked worktree shares its common directory."""
        common = self.common_dir.rstrip("/")
        return os.path.dirname(common) if os.path.basename(common) == ".git" else common


def _checkout(project_id: str, checkout_root: str | None) -> Checkout:
    name = project_id.rstrip("/").rsplit("/", 1)[-1]
    return Checkout(
        project_id=project_id, project_name=name or project_id, checkout_root=checkout_root
    )


def _fallback(cwd: str | None, repo_url: str | None, checkout_root: str | None) -> Checkout:
    """The answer when no repository was found. It is not cached, so a later run can do better."""
    project_id = normalize_remote(repo_url) if repo_url else ""
    if not project_id:
        project_id = f"path:{cwd}" if cwd else UNKNOWN_PROJECT
    return _checkout(project_id, checkout_root)


def _project_id(directory: str, repo: _GitRepo, repo_url: str | None) -> str:
    """The project of a directory inside a git working tree."""
    project_id = normalize_remote(repo_url) if repo_url else ""
    if not project_id:
        origin = _git(directory, "config", "--get", "remote.origin.url")
        project_id = normalize_remote(origin) if origin else ""
    return project_id or f"path:{repo.main_root}"


def _lexical_root(cwd: str, toplevel: str) -> str:
    """The checkout root, spelled the way ``cwd`` is spelled.

    Git prints the top level with symbolic links resolved. A session's file paths are
    spelled like its working directory, so the root has to be too, or no file would be
    found under it.
    """
    real_top = os.path.realpath(toplevel)
    real_cwd = os.path.realpath(cwd)
    if real_cwd == real_top:
        return cwd
    if real_cwd.startswith(real_top.rstrip(os.sep) + os.sep):
        candidate = cwd
        for _ in os.path.relpath(real_cwd, real_top).split(os.sep):
            candidate = os.path.dirname(candidate)
        if os.path.realpath(candidate) == real_top:
            return candidate
    return toplevel


def _nearest_existing_dir(path: str) -> str | None:
    while True:
        if os.path.isdir(path):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def _git_repo(directory: str) -> _GitRepo | None:
    """The working tree that contains ``directory``, or None when it is not inside one."""
    out = _git(
        directory, "rev-parse", "--show-toplevel", "--path-format=absolute", "--git-common-dir"
    )
    if out is None:
        # A git without --path-format prints the common directory relative to `directory`.
        out = _git(directory, "rev-parse", "--show-toplevel", "--git-common-dir")
    lines = out.splitlines() if out else []
    if len(lines) != 2 or not lines[0] or not lines[1]:
        return None
    return _GitRepo(
        toplevel=lines[0], common_dir=os.path.normpath(os.path.join(directory, lines[1]))
    )


def _git(directory: str, *args: str) -> str | None:
    """The output of ``git -C <directory> <args>``, or None when git fails in any way."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        result = subprocess.run(
            ["git", "-C", directory, *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


# --- cache -------------------------------------------------------------------------------


def _connect(paths: Paths) -> sqlite3.Connection:
    paths.ensure()
    db = paths.identity_db
    if not db.exists():
        # Created here, not by SQLite, so the file never exists with a wider mode.
        os.close(os.open(db, os.O_RDWR | os.O_CREAT, FILE_MODE))
    secure_file(db)
    conn = sqlite3.connect(db, timeout=_BUSY_TIMEOUT_S)
    try:
        conn.execute(_CREATE_TABLE)
        conn.commit()
    except BaseException:
        conn.close()
        raise
    return conn


def _cache_get(paths: Paths, cwd: str) -> Checkout | None:
    try:
        with closing(_connect(paths)) as conn:
            row = conn.execute(
                "SELECT project_id, project_name, checkout_root FROM cwd_checkout WHERE cwd = ?",
                (cwd,),
            ).fetchone()
    except (sqlite3.Error, OSError, PermissionsError):
        return None
    if row is None:
        return None
    return Checkout(project_id=row[0], project_name=row[1], checkout_root=row[2])


def _cache_put(paths: Paths, cwd: str, checkout: Checkout) -> None:
    resolved_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with closing(_connect(paths)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO cwd_checkout"
                " (cwd, project_id, project_name, checkout_root, resolved_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    cwd,
                    checkout.project_id,
                    checkout.project_name,
                    checkout.checkout_root,
                    resolved_at,
                ),
            )
            conn.commit()
    except (sqlite3.Error, OSError, PermissionsError):
        pass
