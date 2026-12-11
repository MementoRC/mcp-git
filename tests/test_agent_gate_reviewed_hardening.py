"""Reviewed-exemption hardening: content-level, lookup isolation, slug, cache.

Real git throughout; the only fake is ``_github_url`` (a local bare repo).
"""

import tempfile

import pytest
from git import Repo

from mcp_server_git.git import _reviewed_refs
from mcp_server_git.git._incoming_paths import sequencer_todo_paths
from mcp_server_git.git._merge_cmd import git_merge
from mcp_server_git.git._reviewed_refs import reviewed_lookup, reviewed_tips
from mcp_server_git.identity.refusal import IdentityRefused
from tests._agent_gate_helpers import (
    commit_all,
    install_github,
    make_repo,
    protect,
    publish,
)
from tests.test_agent_gate_history_ops import (
    LOCKED,
    _assert_ok,
    _assert_refused,
    _branch,
    _commit,
    _file,
    _git_path,
    _head,
    _write,
)

SLUG = "acme/widget"
BODY = "one\ntwo\nthree\nfour\nfive\nsix\n"


@pytest.fixture(autouse=True)
def _fresh_cache():
    _reviewed_refs.reset_cache()
    yield
    _reviewed_refs.reset_cache()


@pytest.fixture
def github(tmp_path, monkeypatch):
    return install_github(tmp_path, monkeypatch)


@pytest.fixture
def repo(tmp_path, github) -> Repo:
    protect("deny")
    return make_repo(tmp_path / "work")


def _reviewed_rename(repo: Repo) -> None:
    """``side`` renames b.txt into the locked dir; that commit is on GitHub."""
    _commit(repo, "b.txt", BODY)
    repo.git.checkout("-b", "side")
    repo.git.mv("b.txt", "docs/locked/b.txt")
    commit_all(repo, "move b under locked")
    publish(repo, repo.head.commit.hexsha)
    repo.git.checkout("feature")


def test_git_merge_refuses_when_unreviewed_edit_lands_in_reviewed_rename_target(repo):
    _reviewed_rename(repo)
    _write(repo, "b.txt", BODY + "evil\n")
    commit_all(repo, "unreviewed edit of b")
    before = _head(repo)

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before
    assert not _file(repo, "docs/locked/b.txt").exists()


def test_git_merge_allows_reviewed_rename_when_no_unreviewed_edit(repo):
    _reviewed_rename(repo)
    _commit(repo, "mine.txt")

    _assert_ok(git_merge(repo, "side"))

    assert _file(repo, "docs/locked/b.txt").read_text() == BODY


def _evil_remote(repo: Repo, tmp_path, github) -> tuple[str, str]:
    """GitHub's development = HEAD; an evil bare repo's development = a locked commit."""
    good = _head(repo)
    publish(repo, good)
    (locked,) = _branch(repo, "side", LOCKED)
    evil = tmp_path / "evil.git"
    Repo.init(evil, bare=True)
    repo.git.push(str(evil), f"{locked}:refs/heads/development")
    return good, str(evil)


def test_reviewed_tips_ignores_git_config_env_insteadof_when_set_in_environ(
    repo, github, tmp_path, monkeypatch
):
    good, evil = _evil_remote(repo, tmp_path, github)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{evil}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(github))

    assert reviewed_tips(repo, [SLUG]) == [good]


def test_reviewed_tips_ignores_git_dir_env_when_set_in_environ(
    repo, github, tmp_path, monkeypatch
):
    good, evil = _evil_remote(repo, tmp_path, github)
    other = Repo.init(tmp_path / "other")
    with other.config_writer() as cfg:
        cfg.set_value(f'url "{evil}"', "insteadOf", str(github))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other" / ".git"))

    assert _reviewed_refs._ls_remote(str(github), None) == (good,)


def test_reviewed_tips_ignores_parent_repo_insteadof_when_tmpdir_is_a_repo(
    repo, github, tmp_path, monkeypatch
):
    good, evil = _evil_remote(repo, tmp_path, github)
    parent = tmp_path / "tmpdir"
    parent.mkdir()
    with Repo.init(parent).config_writer() as cfg:
        cfg.set_value(f'url "{evil}"', "insteadOf", str(github))
    monkeypatch.setattr(tempfile, "tempdir", str(parent))

    assert reviewed_tips(repo, [SLUG]) == [good]


@pytest.mark.parametrize(
    ("slug", "clean"),
    [
        ("acme/widget", "acme/widget"),
        ("acme/widget.git", "acme/widget"),
        ("a_b-c.d/e.f", "a_b-c.d/e.f"),
        ("../evil", None),
        ("acme/..", None),
        (".acme/widget", None),
        ("acme/.widget", None),
        ("acme/wid..get", None),
        ("acme/widget/extra", None),
        ("acme", None),
        ("acme/wid get", None),
        ("acme/wid?x=1", None),
        ("", None),
    ],
)
def test_clean_slug_returns_owner_repo_only_when_slug_is_well_formed(slug, clean):
    assert _reviewed_refs._clean_slug(slug) == clean


def test_reviewed_lookup_fails_without_asking_github_when_slug_is_invalid(
    repo, monkeypatch
):
    asked: list[str] = []
    monkeypatch.setattr(
        _reviewed_refs, "_github_url", lambda slug: asked.append(slug) or "x"
    )

    tips, complete = reviewed_lookup(repo, ["../evil"])

    assert (tips, complete) == ([], False)
    assert asked == []


def test_git_merge_refuses_after_cache_cleared_when_development_was_rewound(
    repo, github
):
    base = _head(repo)
    (locked,) = _branch(repo, "side", LOCKED)
    publish(repo, locked)
    assert reviewed_tips(repo, [SLUG]) == [locked]
    publish(repo, base)  # GitHub's development rewinds
    assert reviewed_tips(repo, [SLUG]) == [locked]  # still cached

    _reviewed_refs.reset_cache()

    _assert_refused(git_merge(repo, "side"))


def test_git_merge_refuses_with_hint_when_strict_and_url_is_not_github(
    repo, tmp_path, monkeypatch
):
    cfg = tmp_path / "identities.toml"
    cfg.write_text("[policy]\nstrict = true\n")
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    (locked,) = _branch(repo, "side", LOCKED)
    publish(repo, locked)  # strict mode still allows this local "GitHub"
    monkeypatch.setattr(
        _reviewed_refs, "_github_url", lambda slug: f"https://git.example.test/{slug}"
    )
    before = _head(repo)

    result = git_merge(repo, "side")

    _assert_refused(result)
    assert "could not be verified against GitHub" in result
    assert _head(repo) == before


def test_git_merge_refuses_when_staged_change_touches_protected_path_and_incoming_is_clean(
    repo,
):
    _branch(repo, "side", "plain.txt")
    _write(repo, LOCKED)
    repo.git.add(LOCKED)
    before = _head(repo)

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before


def test_slug_tips_keeps_newer_entry_when_older_lookup_finishes_last(repo, monkeypatch):
    newer = ("n" * 40,)

    def _slow_older(url, auth):
        key = next(iter(_reviewed_refs._cache), None)
        assert key is None
        _reviewed_refs._cache[(SLUG, url, "")] = (
            _reviewed_refs.time.monotonic() + 1,
            newer,
        )
        return ("o" * 40,)

    monkeypatch.setattr(_reviewed_refs, "_ls_remote", _slow_older)

    assert _reviewed_refs._slug_tips(SLUG) == newer
    assert next(iter(_reviewed_refs._cache.values()))[1] == newer


def _rebase_dir(repo: Repo):
    path = _git_path(repo, "rebase-merge")
    path.mkdir(exist_ok=True)
    return path


def test_sequencer_todo_paths_allows_reset_when_label_is_in_done_file(repo):
    (_rebase_dir(repo) / "git-rebase-todo").write_text("reset X\n")
    (_rebase_dir(repo) / "done").write_text("pick abc subject\nlabel X\n")

    assert sequencer_todo_paths(repo, "rebase") == []


def test_sequencer_todo_paths_refuses_reset_when_no_done_file(repo):
    (_rebase_dir(repo) / "git-rebase-todo").write_text("reset X\n")

    with pytest.raises(IdentityRefused):
        sequencer_todo_paths(repo, "rebase")
