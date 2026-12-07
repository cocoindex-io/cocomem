"""Project identity: which project a working directory belongs to, and its checkout root."""

from __future__ import annotations

import os
import sqlite3
import stat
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

    # A deleted folder with no worktree part: the project of the nearest folder that
    # exists, and the folder itself as the root.
    gone = str(repo / "build" / "gone")
    assert resolve_checkout(gone, paths=cocomem_home) == Checkout(
        project_id=PROJECT, project_name="Widgets", checkout_root=gone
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
