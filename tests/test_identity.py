"""Project identity: which project a working directory belongs to, and its checkout root."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from builders import git, git_repo, git_worktree
from cocomem import identity
from cocomem.identity import normalize_remote, resolve_checkout
from cocomem.model import Checkout
from cocomem.paths import Paths

REMOTE = "git@github.com:Acme/Widgets.git"
PROJECT = "github.com/Acme/Widgets"


def cached_cwds(paths: Paths) -> list[str]:
    if not paths.identity_db.exists():
        return []
    conn = sqlite3.connect(paths.identity_db)
    try:
        return [row[0] for row in conn.execute("SELECT cwd FROM cwd_checkout ORDER BY cwd")]
    finally:
        conn.close()


def cached_rows(paths: Paths) -> list[tuple[str, str, str | None]]:
    conn = sqlite3.connect(paths.identity_db)
    try:
        return conn.execute(
            "SELECT cwd, project_id, checkout_root FROM cwd_checkout ORDER BY cwd"
        ).fetchall()
    finally:
        conn.close()


def clear_cache(paths: Paths) -> None:
    conn = sqlite3.connect(paths.identity_db)
    try:
        conn.execute("DELETE FROM cwd_checkout")
        conn.commit()
    finally:
        conn.close()


def test_resolve_worktree_to_main_repo(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    worktree = git_worktree(repo, tmp_path / "trees" / "feature")
    (repo / "src" / "pkg").mkdir(parents=True)

    # Both checkouts are one project, and each has its own root.
    assert resolve_checkout(str(repo), paths=cocomem_home) == Checkout(
        project_id=PROJECT, project_name="Widgets", checkout_root=str(repo)
    )
    assert resolve_checkout(str(worktree), paths=cocomem_home) == Checkout(
        project_id=PROJECT, project_name="Widgets", checkout_root=str(worktree)
    )
    # A folder inside a checkout has the root of that checkout.
    assert resolve_checkout(str(repo / "src" / "pkg"), paths=cocomem_home).checkout_root == str(
        repo
    )

    # With no remote, the project is the path of the main repository, for a worktree too.
    local = git_repo(tmp_path / "local")
    local_tree = git_worktree(local, tmp_path / "trees" / "local-feature")
    main_root = os.path.realpath(local)
    assert resolve_checkout(str(local), paths=cocomem_home) == Checkout(
        project_id=f"path:{main_root}", project_name="local", checkout_root=str(local)
    )
    assert resolve_checkout(str(local_tree), paths=cocomem_home) == Checkout(
        project_id=f"path:{main_root}", project_name="local", checkout_root=str(local_tree)
    )

    # A repository URL from the session log sets the project. The root still comes from git.
    logged = git_repo(tmp_path / "logged", remote="https://example.com/other/name.git")
    (logged / "sub").mkdir()
    assert resolve_checkout(
        str(logged / "sub"), "https://github.com/acme/from-log.git", paths=cocomem_home
    ) == Checkout(
        project_id="github.com/acme/from-log", project_name="from-log", checkout_root=str(logged)
    )


def test_resolve_deleted_worktree_uses_cache_then_path_rule(
    cocomem_home: Paths, tmp_path: Path
) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    worktree = git_worktree(repo, repo / ".claude" / "worktrees" / "x")
    (worktree / "sub").mkdir()
    cwd = str(worktree / "sub")
    expected = Checkout(project_id=PROJECT, project_name="Widgets", checkout_root=str(worktree))

    # Resolved while it exists, the worktree is still known after it is deleted.
    assert resolve_checkout(cwd, paths=cocomem_home) == expected
    assert cached_cwds(cocomem_home) == [cwd]
    git(repo, "worktree", "remove", "--force", str(worktree))
    assert not worktree.exists()
    git(repo, "remote", "set-url", "origin", "git@github.com:acme/renamed.git")
    assert resolve_checkout(cwd, paths=cocomem_home) == expected  # from the cache

    # With an empty cache, the path says where the checkout was and which repository it
    # belonged to.
    git(repo, "remote", "set-url", "origin", REMOTE)
    clear_cache(cocomem_home)
    assert resolve_checkout(cwd, paths=cocomem_home) == expected
    assert cached_cwds(cocomem_home) == [cwd]
    # The same for a `worktrees` folder that is not under `.claude`.
    assert resolve_checkout(str(repo / "worktrees" / "y" / "deep" / "er"), paths=cocomem_home) == (
        Checkout(
            project_id=PROJECT, project_name="Widgets", checkout_root=str(repo / "worktrees" / "y")
        )
    )

    # No repository anywhere above: a path project, which is not cached, so a later run
    # can do better.
    clear_cache(cocomem_home)
    lost = str(tmp_path / "nowhere" / "project")
    assert resolve_checkout(lost, paths=cocomem_home) == Checkout(
        project_id=f"path:{lost}", project_name="project", checkout_root=lost
    )
    lost_tree = str(tmp_path / "nowhere" / ".claude" / "worktrees" / "z" / "sub")
    assert resolve_checkout(lost_tree, paths=cocomem_home).project_id == f"path:{lost_tree}"
    plain = tmp_path / "plain"
    plain.mkdir()
    assert resolve_checkout(str(plain), paths=cocomem_home) == Checkout(
        project_id=f"path:{plain}", project_name="plain", checkout_root=str(plain)
    )
    assert cached_cwds(cocomem_home) == []

    # Once the folder is a repository, the next run finds it.
    git_repo(plain, remote="https://github.com/acme/plain")
    assert resolve_checkout(str(plain), paths=cocomem_home).project_id == "github.com/acme/plain"
    assert cached_cwds(cocomem_home) == [str(plain)]


def test_missing_cwd_and_repo_url_fallback(cocomem_home: Paths, tmp_path: Path) -> None:
    assert resolve_checkout(None, paths=cocomem_home) == Checkout(
        project_id="unknown", project_name="unknown", checkout_root=None
    )
    assert resolve_checkout("", "git@github.com:acme/tool.git", paths=cocomem_home) == Checkout(
        project_id="github.com/acme/tool", project_name="tool", checkout_root=None
    )
    lost = str(tmp_path / "nowhere" / "clone")
    assert resolve_checkout(lost, "https://github.com/acme/tool", paths=cocomem_home) == Checkout(
        project_id="github.com/acme/tool", project_name="tool", checkout_root=lost
    )
    assert cached_cwds(cocomem_home) == []


def test_deleted_folder_of_a_live_working_tree(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    worktree = git_worktree(repo, repo / ".claude" / "worktrees" / "x")
    (repo / "worktrees" / "docs").mkdir(parents=True)  # a plain folder with that name

    # The folder is gone and its working tree is not: the root is the top of the working
    # tree, so that file paths of the session are relative to the repository.
    for cwd, root in (
        (repo / "build" / "gone", repo),
        (repo / "build" / "gone" / "deeper", repo),
        (worktree / "build" / "gone", worktree),
        (repo / "worktrees" / "docs" / "gone", repo),
    ):
        assert not cwd.exists()
        assert resolve_checkout(str(cwd), paths=cocomem_home) == Checkout(
            project_id=PROJECT, project_name="Widgets", checkout_root=str(root)
        ), cwd
    assert len(cached_cwds(cocomem_home)) == 4

    # A repository that is itself under a folder named `worktrees`: the worktree that is
    # gone is the one deeper in the path.
    nested = git_repo(tmp_path / "worktrees" / "proj", remote=REMOTE)
    gone = nested / ".claude" / "worktrees" / "y"
    assert resolve_checkout(str(gone / "sub"), paths=cocomem_home) == Checkout(
        project_id=PROJECT, project_name="Widgets", checkout_root=str(gone)
    )


def test_git_failure_is_not_cached(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    cwd = str(repo)
    fallback = Checkout(project_id=f"path:{cwd}", project_name="repo", checkout_root=cwd)
    real_run = subprocess.run

    def timing_out(only: str | None = None) -> Callable[..., object]:
        def run(command: list[str], **kwargs: object) -> object:
            if only is None or only in command:
                raise subprocess.TimeoutExpired(command, 5.0)
            return real_run(command, **kwargs)  # type: ignore[call-overload]

        return run

    # Every git call times out.
    monkeypatch.setattr(identity.subprocess, "run", timing_out())
    assert resolve_checkout(cwd, paths=cocomem_home) == fallback
    assert cached_cwds(cocomem_home) == []

    # Git finds the working tree, and then the question about the remote times out. "No
    # answer" is not "no remote": a path project is not stored for this repository.
    monkeypatch.setattr(identity.subprocess, "run", timing_out(only="config"))
    assert resolve_checkout(cwd, paths=cocomem_home) == fallback
    assert cached_cwds(cocomem_home) == []

    # Git exits with an error it should not have.
    def breaking(command: list[str], **kwargs: object) -> object:
        return subprocess.CompletedProcess(command, 2, stdout="", stderr="broken")

    monkeypatch.setattr(identity.subprocess, "run", breaking)
    assert resolve_checkout(cwd, paths=cocomem_home) == fallback
    assert cached_cwds(cocomem_home) == []

    # The next call, with git working, gets the real answer.
    monkeypatch.setattr(identity.subprocess, "run", real_run)
    assert resolve_checkout(cwd, paths=cocomem_home) == Checkout(
        project_id=PROJECT, project_name="Widgets", checkout_root=cwd
    )
    assert cached_cwds(cocomem_home) == [cwd]


def test_cached_path_project_is_resolved_again(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = git_repo(tmp_path / "repo")
    cwd = str(repo)
    local = Checkout(
        project_id=f"path:{os.path.realpath(repo)}", project_name="repo", checkout_root=cwd
    )
    assert resolve_checkout(cwd, paths=cocomem_home) == local
    assert cached_rows(cocomem_home) == [(cwd, local.project_id, cwd)]

    # While git cannot answer, the cached answer stands.
    def no_git(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("git", 5.0)

    with monkeypatch.context() as patched:
        patched.setattr(identity.subprocess, "run", no_git)
        assert resolve_checkout(cwd, paths=cocomem_home) == local

    # The repository gains a remote: the next call sees it, and the row is updated.
    git(repo, "remote", "add", "origin", REMOTE)
    remote = Checkout(project_id=PROJECT, project_name="Widgets", checkout_root=cwd)
    assert resolve_checkout(cwd, paths=cocomem_home) == remote
    assert cached_rows(cocomem_home) == [(cwd, PROJECT, cwd)]

    # A project from a remote is used as it is: no git call, whatever the remote is now.
    git(repo, "remote", "set-url", "origin", "git@github.com:acme/renamed.git")
    with monkeypatch.context() as patched:
        patched.setattr(identity.subprocess, "run", no_git)
        assert resolve_checkout(cwd, paths=cocomem_home) == remote


def test_repo_url_upgrades_a_cached_path_project(cocomem_home: Paths, tmp_path: Path) -> None:
    url = "https://github.com/acme/from-log.git"
    from_log = "github.com/acme/from-log"

    # A folder that still exists: a Claude Code session cached a path project, then a
    # Codex session of the same folder names the repository.
    repo = git_repo(tmp_path / "repo")
    cwd = str(repo)
    assert resolve_checkout(cwd, paths=cocomem_home).project_id.startswith("path:")
    assert resolve_checkout(cwd, url, paths=cocomem_home) == Checkout(
        project_id=from_log, project_name="from-log", checkout_root=cwd
    )
    assert cached_rows(cocomem_home) == [(cwd, from_log, cwd)]
    # The upgraded row is used from then on, with or without the URL.
    assert resolve_checkout(cwd, paths=cocomem_home).project_id == from_log

    # A folder that is gone: the cached checkout root is kept.
    clear_cache(cocomem_home)
    other = git_repo(tmp_path / "other")
    worktree = git_worktree(other, other / ".claude" / "worktrees" / "x")
    gone = str(worktree)
    assert resolve_checkout(gone, paths=cocomem_home).project_id.startswith("path:")
    git(other, "worktree", "remove", "--force", gone)
    assert resolve_checkout(gone, paths=cocomem_home).project_id.startswith("path:")
    assert resolve_checkout(gone, url, paths=cocomem_home) == Checkout(
        project_id=from_log, project_name="from-log", checkout_root=gone
    )
    assert cached_rows(cocomem_home) == [(gone, from_log, gone)]
    assert resolve_checkout(gone, paths=cocomem_home).project_id == from_log

    # A folder that exists and is no longer a repository: git has no answer, the log has.
    clear_cache(cocomem_home)
    former = git_repo(tmp_path / "former")
    assert resolve_checkout(str(former), paths=cocomem_home).project_id.startswith("path:")
    shutil.rmtree(former / ".git")
    assert resolve_checkout(str(former), url, paths=cocomem_home) == Checkout(
        project_id=from_log, project_name="from-log", checkout_root=str(former)
    )

    # A URL with no host changes nothing.
    clear_cache(cocomem_home)
    path_project = resolve_checkout(cwd, paths=cocomem_home)
    assert resolve_checkout(cwd, "/srv/git/repo.git", paths=cocomem_home) == path_project


def test_two_threads_resolve_a_new_directory_at_once(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    cocomem_home.identity_db.unlink(missing_ok=True)  # the first use creates the cache too
    workers = 8
    start = threading.Barrier(workers)

    def resolve() -> Checkout:
        start.wait()
        return resolve_checkout(str(repo), paths=cocomem_home)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = [future.result() for future in [pool.submit(resolve) for _ in range(workers)]]
    expected = Checkout(project_id=PROJECT, project_name="Widgets", checkout_root=str(repo))
    assert results == [expected] * workers
    assert cached_rows(cocomem_home) == [(str(repo), PROJECT, str(repo))]


def test_two_processes_resolve_a_new_directory_at_once(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    cocomem_home.identity_db.unlink(missing_ok=True)
    go = tmp_path / "go"
    script = (
        "import json, os, sys, time\n"
        "from cocomem.identity import resolve_checkout\n"
        "while not os.path.exists(sys.argv[2]):\n"
        "    time.sleep(0.005)\n"
        "checkout = resolve_checkout(sys.argv[1])\n"
        "print(json.dumps([checkout.project_id, checkout.project_name, checkout.checkout_root]))\n"
    )
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(repo), str(go)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    time.sleep(0.5)  # every process has imported the module and waits for the signal
    go.touch()
    for process in processes:
        out, err = process.communicate(timeout=60)
        assert process.returncode == 0, err
        assert json.loads(out) == [PROJECT, "Widgets", str(repo)]
    assert cached_rows(cocomem_home) == [(str(repo), PROJECT, str(repo))]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:Owner/Repo.git", "github.com/Owner/Repo"),
        ("https://github.com/Owner/Repo", "github.com/Owner/Repo"),
        ("ssh://git@github.com/Owner/Repo.git", "github.com/Owner/Repo"),
        ("https://GitHub.com/Owner/Repo.git/", "github.com/Owner/Repo"),
        ("https://user:secret@github.com/Owner/Repo.git", "github.com/Owner/Repo"),
        ("ssh://git@git.example.com:2222/team/sub/repo.git", "git.example.com/team/sub/repo"),
        ("git://example.org/repo.git\n", "example.org/repo"),
        ("example.org:team/repo", "example.org/team/repo"),
        ("/srv/git/repo.git", ""),
        ("../sibling", ""),
        ("file:///srv/git/repo.git", ""),
        ("", ""),
    ],
)
def test_remote_url_normalization(url: str, expected: str) -> None:
    assert normalize_remote(url) == expected


def test_local_remote_is_not_a_project_id(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "clone", remote=str(tmp_path / "upstream.git"))
    assert resolve_checkout(str(repo), paths=cocomem_home).project_id == (
        f"path:{os.path.realpath(repo)}"
    )


def test_checkout_root_is_spelled_like_the_cwd(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "real" / "repo", remote=REMOTE)
    (repo / "src").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    cwd = tmp_path / "link" / "repo" / "src"
    # Git prints the resolved path; file paths of the session are spelled like its cwd.
    assert resolve_checkout(str(cwd), paths=cocomem_home).checkout_root == str(
        tmp_path / "link" / "repo"
    )


def test_identity_db_is_private_and_shared(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    old_umask = os.umask(0o022)
    try:
        resolve_checkout(str(repo), paths=cocomem_home)
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE(cocomem_home.identity_db.stat().st_mode) == 0o600

    conn = sqlite3.connect(cocomem_home.identity_db)
    try:
        rows = conn.execute(
            "SELECT cwd, project_id, project_name, checkout_root, resolved_at FROM cwd_checkout"
        ).fetchall()
    finally:
        conn.close()
    assert [row[:4] for row in rows] == [(str(repo), PROJECT, "Widgets", str(repo))]
    assert rows[0][4].endswith("Z")

    # A file that was left open to others is closed again.
    cocomem_home.identity_db.chmod(0o644)
    resolve_checkout(str(repo), paths=cocomem_home)
    assert stat.S_IMODE(cocomem_home.identity_db.stat().st_mode) == 0o600


def test_uses_cocomem_dir_when_no_paths_are_given(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    assert resolve_checkout(str(repo)).project_id == PROJECT
    assert cached_cwds(cocomem_home) == [str(repo)]


def test_cache_hit_runs_no_git(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    first = resolve_checkout(str(repo), paths=cocomem_home)

    def no_git(*args: object, **kwargs: object) -> None:
        raise AssertionError("git was called")

    monkeypatch.setattr(identity.subprocess, "run", no_git)
    assert resolve_checkout(str(repo), paths=cocomem_home) == first
    assert resolve_checkout(str(repo) + "/", paths=cocomem_home) == first


def test_never_raises_when_git_or_the_cache_fails(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)

    # The cache file is not a database: resolution works without it.
    cocomem_home.identity_db.write_text("not a database, and long enough to have a header")
    assert resolve_checkout(str(repo), paths=cocomem_home).project_id == PROJECT

    # Git is not installed: the answer is the uncached fallback.
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    cocomem_home.identity_db.unlink()
    assert resolve_checkout(str(repo), paths=cocomem_home) == Checkout(
        project_id=f"path:{repo}", project_name="repo", checkout_root=str(repo)
    )
    assert cached_cwds(cocomem_home) == []


def test_git_variables_of_a_hook_do_not_leak_in(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = git_repo(tmp_path / "repo", remote=REMOTE)
    other = git_repo(tmp_path / "other", remote="git@github.com:acme/other.git")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert resolve_checkout(str(repo), paths=cocomem_home) == Checkout(
        project_id=PROJECT, project_name="Widgets", checkout_root=str(repo)
    )
