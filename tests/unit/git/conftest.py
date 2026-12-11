"""Shared fixtures for tests/unit/git/.

Six defects (#214-#222) all survived a green suite that mocked the exact
boundary where the bug lived. Tests that need to prove a *real* git failure
(or success) renders correctly should use the ``real_repo`` fixture below
instead of a mocked ``Repo`` -- see ``test_git_add_modes.py`` (#222) and
``test_git_add_pathspec.py`` (#218) for the precedent this follows.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("git")
from git import Repo  # noqa: E402

from mcp_server_git.git import _filter_ops, _rebase_ops

_INITIAL_BRANCH = "main"
_USER_NAME = "Test User"
_USER_EMAIL = "test@example.com"


@pytest.fixture
def real_repo(tmp_path: Path) -> Repo:
    """A real, initialized git repository with one initial commit.

    Identity and branch name are pinned explicitly so git's default-branch
    warning and version-dependent default name, and any dependency on
    ambient/global ``user.name``/``user.email`` config, can't leak into
    assertions made against this repo's output.
    """
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo = Repo.init(repo_path, initial_branch=_INITIAL_BRANCH)
    with repo.config_writer() as config:
        config.set_value("user", "name", _USER_NAME)
        config.set_value("user", "email", _USER_EMAIL)
    repo.index.commit("initial commit")
    return repo


@pytest.fixture
def signing_not_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable signing enforcement in git_rebase and git_filter_paths.

    For tests that pin rebase/filter mechanics against repos with no signing
    key; signing behaviour is covered by tests that use ``signing_repo``.
    """
    monkeypatch.setattr(_rebase_ops, "signing_enforced", lambda: False)
    monkeypatch.setattr(_filter_ops, "signing_enforced", lambda: False)


@pytest.fixture
def passthrough_head_move(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run HEAD-moving tools' argv assertions on a mocked ``Repo``.

    Replaces the protected-path check (``gated_head_move``) with a pass-through
    that hands the ref itself to the operation; the real gate is exercised on
    real repositories in ``tests/test_agent_gate_head_moves.py``.
    """
    from mcp_server_git.git import operations_extended

    monkeypatch.setattr(
        operations_extended,
        "gated_head_move",
        lambda repo, ref, run, with_tree=False: run(ref),
    )
    monkeypatch.setattr(operations_extended, "remote_tracking_ref", lambda r, n: None)


_FAKE_GPG = """#!/bin/sh
cat >/dev/null
echo "[GNUPG:] SIG_CREATED D 1 8 00 0 FAKEKEY 0 0" >&2
printf -- '-----BEGIN PGP SIGNATURE-----\\nfake\\n-----END PGP SIGNATURE-----\\n'
"""


@pytest.fixture
def signing_repo(real_repo: Repo, tmp_path: Path) -> Repo:
    """``real_repo`` whose git can GPG-sign through a stub ``gpg.program``.

    The stub emits the status line git requires, so signed commits succeed
    for real without a keyring; ``git cat-file`` then shows a ``gpgsig``.
    """
    program = tmp_path / "fake-gpg"
    program.write_text(_FAKE_GPG)
    program.chmod(0o755)
    with real_repo.config_writer() as config:
        config.set_value("gpg", "program", str(program))
        config.set_value("user", "signingkey", "FAKEKEY")
    return real_repo
