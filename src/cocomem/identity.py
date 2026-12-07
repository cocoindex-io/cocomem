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
_PATH_PREFIX = "path:"

_GIT_TIMEOUT_S = 5.0
_BUSY_TIMEOUT_S = 5.0

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$")
# A `/worktrees/<name>` part of a path. This covers `.claude/worktrees/<name>`.
_WORKTREE_PART_RE = re.compile(r"/worktrees/[^/]+")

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
    if cached is None:
        checkout, exact = _resolve(cwd, repo_url)
        if exact:
            _cache_put(paths, cwd, checkout)
        return checkout
    if not cached.project_id.startswith(_PATH_PREFIX):
        return cached

    # A path project is the weakest answer the cache holds: the repository had no remote
    # then. It may have one now, or the session log may name one.
    better: Checkout | None = None
    if os.path.isdir(cwd):
        checkout, exact = _resolve(cwd, repo_url)
        if exact:
            better = checkout
    if better is None and repo_url and (project_id := normalize_remote(repo_url)):
        better = _checkout(project_id, cached.checkout_root)
    if better is None or better == cached:
        return cached
    _cache_put(paths, cwd, better)
    return better


def _resolve(cwd: str, repo_url: str | None) -> tuple[Checkout, bool]:
    """The answer for ``cwd`` from git and from the path, and whether it is exact.

    An answer that is not exact is the fallback: no repository was found, or a git call
    failed. It must not be cached, so that a later run can do better.
    """
    # Git is asked from the nearest folder that still exists. When a worktree is gone,
    # its path still says where its checkout started, and the folders above it say which
    # repository it belonged to.
    ancestor = _nearest_existing_dir(cwd)
    gone_root = _gone_worktree_root(cwd)
    try:
        repo = _git_repo(ancestor) if ancestor is not None else None
        if ancestor is None or repo is None:
            return _fallback(cwd, repo_url, gone_root or cwd), False
        # For a folder deleted from a working tree that is still there, the checkout root
        # is the top of that working tree, so file paths are relative to the repository.
        checkout_root = gone_root or _lexical_root(ancestor, repo.toplevel)
        return _checkout(_project_id(ancestor, repo, repo_url), checkout_root), True
    except _GitFailedError:
        return _fallback(cwd, repo_url, gone_root or cwd), False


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


class _GitFailedError(Exception):
    """A git call did not run to an answer: git is missing, or it timed out, or it broke.

    This is not the same as git answering "no" (not a repository, no remote). An answer
    built on a failed call would be a guess, and a guess must not reach the cache.
    """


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
    """The answer when no repository was found. It is never cached."""
    project_id = normalize_remote(repo_url) if repo_url else ""
    if not project_id:
        project_id = f"{_PATH_PREFIX}{cwd}" if cwd else UNKNOWN_PROJECT
    return _checkout(project_id, checkout_root)


def _project_id(directory: str, repo: _GitRepo, repo_url: str | None) -> str:
    """The project of a directory inside a git working tree."""
    project_id = normalize_remote(repo_url) if repo_url else ""
    if not project_id:
        # `git config --get` exits with 1 when the key is not set: there is no remote.
        origin = _git(directory, "config", "--get", "remote.origin.url", no_answer=(1,))
        project_id = normalize_remote(origin) if origin else ""
    return project_id or f"{_PATH_PREFIX}{repo.main_root}"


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


def _gone_worktree_root(cwd: str) -> str | None:
    """The root of the worktree that held ``cwd``, when that worktree no longer exists."""
    for part in _WORKTREE_PART_RE.finditer(cwd):
        root = cwd[: part.end()]
        if not os.path.isdir(root):
            return root
    return None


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
    # `rev-parse` exits with 128 outside a repository, and in a bare one. The common
    # directory is printed relative to `directory` when it is under it.
    out = _git(directory, "rev-parse", "--show-toplevel", "--git-common-dir", no_answer=(128,))
    lines = out.splitlines() if out else []
    if len(lines) != 2 or not lines[0] or not lines[1]:
        return None
    return _GitRepo(
        toplevel=lines[0], common_dir=os.path.realpath(os.path.join(directory, lines[1]))
    )


def _git(directory: str, *args: str, no_answer: tuple[int, ...]) -> str | None:
    """The output of ``git -C <directory> <args>``, or None when git answers "no".

    ``no_answer`` lists the exit codes that are such an answer. Any other failure raises
    ``_GitFailedError``.
    """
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
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise _GitFailedError(str(e)) from e
    if result.returncode in no_answer:
        return None
    if result.returncode != 0:
        raise _GitFailedError(f"git {args[0]} exited with {result.returncode}")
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
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cwd_checkout'"
        ).fetchone()
        if has_table is None:
            # The first use. Another process may be here at the same moment; the busy
            # timeout makes one of them wait for the other.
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
