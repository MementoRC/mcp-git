"""Review follow-ups on the identity gate (PR #371)."""

import pytest

from mcp_server_git.git._push_auth import configured_push_url
from mcp_server_git.git._remote_url import refuse_embedded_secret
from mcp_server_git.identity import slug_from_url
from mcp_server_git.identity.config import IdentityError, on_map_reload
from mcp_server_git.identity.context import identity_scope
from mcp_server_git.identity.credential_nonces import NonceGrant, match_target
from mcp_server_git.identity.refusal import IDENTITY_UNAVAILABLE, IdentityRefused
from mcp_server_git.utils.git_import import Repo


@pytest.mark.parametrize(
    "owner,name",
    [("acme", ".."), ("..", "widget"), ("acme/../other", "widget"), ("a", "b/c")],
)
def test_identity_scope_raises_when_target_has_path_segments(owner, name):
    with pytest.raises(IdentityError):
        with identity_scope({"repo_owner": owner, "repo_name": name}):
            pass


def test_identity_scope_accepts_ordinary_repo_names():
    with identity_scope({"repo_owner": "acme", "repo_name": "my.repo-1_x"}):
        pass


def test_refuse_embedded_secret_raises_when_url_has_password():
    with pytest.raises(IdentityRefused) as exc:
        refuse_embedded_secret("https://bot:ghp_secret@github.com/acme/widget.git")
    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert "ghp_secret" not in str(exc.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/widget.git",
        "git@github.com:acme/widget.git",
        "/srv/repos/widget.git",
    ],
)
def test_refuse_embedded_secret_passes_when_url_has_no_password(url):
    refuse_embedded_secret(url)


def test_slug_from_url_parses_explicit_https_port_when_port_is_443():
    assert slug_from_url("https://github.com:443/acme/widget.git") == "acme/widget"
    assert slug_from_url("git@github.com:acme/widget.git") == "acme/widget"


def test_match_target_accepts_host_with_port_when_port_is_443():
    grant = NonceGrant("bot", ("acme/widget",), 10**12)
    assert match_target(grant, "https", "github.com:443", "acme/widget") == (
        "acme/widget"
    )


def test_configured_push_url_returns_scp_remote_when_remote_is_a_literal_url(tmp_path):
    repo = Repo.init(tmp_path)
    assert (
        configured_push_url(repo, "git@github.com:acme/widget.git")
        == "git@github.com:acme/widget.git"
    )


def test_on_map_reload_registration_is_idempotent_when_registered_twice():
    def hook() -> None:
        pass

    on_map_reload(hook)
    on_map_reload(hook)
