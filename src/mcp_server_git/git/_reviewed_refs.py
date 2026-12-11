"""Commits already reviewed through a pull request, taken from GitHub itself.

Merge and rebase count the incoming commits of the other side, except commits
reachable from this repository's ``development`` or ``main`` ON GITHUB: those
went through review before they landed there.

Nothing local is trusted for that: remote-tracking refs and the repo's git
config (``remote.*.url``, ``url.*.insteadOf``, fetch refspecs) can all be
forged by an agent through mcp-git's own tools. The tips come from a
``git ls-remote`` against the canonical ``https://github.com/<slug>.git`` run
from a scratch directory with system and global config disabled, so no repo,
global or system config can rewrite the URL. Commits are content-addressed, so
ancestry checked locally against an authoritative tip SHA cannot be forged.
Any failure means no exemption (strict).
"""

import logging
import re
import subprocess
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

from ..identity.env_policy import build_child_env
from ..identity.refusal import IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._git_env import git_env
from ._lock_retry import READ_ONLY_ENV
from ._push_auth import PushAuth
from ._transport_auth import transport_env, url_transport_auth
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = ["LOOKUP_FAILED_HINT", "reset_cache", "reviewed_lookup", "reviewed_tips"]

_REFS = ("refs/heads/development", "refs/heads/main")
_TIMEOUT = 15
_TTL = 15.0
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_CONFIG_VAR = re.compile(r"^GIT_CONFIG_(COUNT|PARAMETERS|KEY_\d+|VALUE_\d+)$", re.I)
# Variables that redirect git to another repo, config, object store or transport
# (standard http(s)_proxy stay: they are the owner's).
_DROPPED = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CONFIG",
        "GIT_PROXY_COMMAND",
        "GIT_SSL_NO_VERIFY",
        "GIT_SSL_CAINFO",
        "GIT_SSL_CAPATH",
    }
)
_cache: dict[tuple[str, str, str], tuple[float, tuple[str, ...]]] = {}

LOOKUP_FAILED_HINT = (
    "Reviewed status could not be verified against GitHub (the lookup of "
    "development/main failed): fetch the reviewed branch, and check network "
    "access and the agent identity."
)


def _github_url(slug: str) -> str:
    return f"https://github.com/{slug}.git"


def _parse_tips(out: str) -> tuple[str, ...]:
    tips: list[str] = []
    for line in out.splitlines():
        sha, _, name = line.partition("\t")
        if name.strip() in _REFS and _SHA.match(sha) and sha not in tips:
            tips.append(sha)
    return tuple(tips)


def _isolation_base() -> dict[str, str]:
    """The child env minus everything that can redirect or reconfigure git."""
    return {
        k: v
        for k, v in build_child_env().items()
        if k.upper() not in _DROPPED and not _CONFIG_VAR.match(k)
    }


def _isolation(
    grant_env: Mapping[str, str], scratch: Path, empty: Path
) -> dict[str, str]:
    return {
        **grant_env,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(empty),
        "HOME": str(scratch),
        "XDG_CONFIG_HOME": str(scratch),
        "GIT_CEILING_DIRECTORIES": str(scratch.parent),
        "GIT_TERMINAL_PROMPT": "0",
    }


def _clean_slug(slug: str) -> str | None:
    """*slug* without one trailing ``.git``, or None unless ``owner/repo``."""
    name = slug.removesuffix(".git")
    if not _SLUG.match(name):
        return None
    if any(part.startswith(".") for part in name.split("/")) or ".." in name:
        return None
    return name


def _ls_remote(url: str, auth: PushAuth | None) -> tuple[str, ...]:
    """Tip SHAs of development/main at *url*; raises on any failure."""
    with tempfile.TemporaryDirectory(prefix="mcp-git-reviewed-") as raw:
        scratch = Path(raw).resolve()
        empty = scratch / "empty.gitconfig"
        empty.write_text("", encoding="utf-8")
        work = scratch / "cwd"
        work.mkdir()
        with transport_env(auth) as grant:
            done = subprocess.run(
                ["git", "ls-remote", "--end-of-options", url, *_REFS],
                cwd=work,
                env=git_env(
                    ["git", "ls-remote"],
                    base=_isolation_base(),
                    extra=_isolation(grant.get("env", {}), scratch, empty),
                ),
                capture_output=True,
                text=True,
                timeout=_TIMEOUT,
                check=False,
            )
    if done.returncode != 0:
        raise RuntimeError(f"ls-remote exited {done.returncode}")
    return _parse_tips(done.stdout)


def reset_cache() -> None:
    """Forget cached lookups (tests only)."""
    _cache.clear()


def _slug_tips(slug: str) -> tuple[str, ...] | None:
    """Cached (15s, successes only) GitHub tips for one slug; None on failure."""
    name = _clean_slug(slug)
    if name is None:
        logger.warning("reviewed-tip lookup refused for invalid slug %r", slug)
        return None
    url = _github_url(name)
    try:
        auth = url_transport_auth(url)
        key = (name.lower(), url, auth.source if auth else "")
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < _TTL:
            return hit[1]
        started = time.monotonic()  # stamps the entry: when the lookup began
        tips = _ls_remote(url, auth)
    except (IdentityRefused, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        logger.warning("reviewed-tip lookup for %s failed: %s", slug, exc)
        return None
    newer = _cache.get(key)
    if newer is None or newer[0] <= started:  # a slower, older lookup never wins
        _cache[key] = (started, tips)
        return tips
    return newer[1]


def _commit_exists(repo: Repo, sha: str) -> bool:
    try:
        repo.git.execute(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"], env=READ_ONLY_ENV
        )
    except GitCommandError as exc:  # absent object: not a usable tip
        logger.debug("cat-file %s: %s", sha, clean_git_error_text(exc.stderr, "stderr"))
        return False
    return True


def reviewed_lookup(repo: Repo, slugs: Iterable[str]) -> tuple[list[str], bool]:
    """``(tips present locally, every slug's lookup succeeded)``."""
    tips: list[str] = []
    complete = True
    for slug in dict.fromkeys(slugs):
        found = _slug_tips(slug)
        if found is None:
            complete = False
            continue
        tips.extend(t for t in found if t not in tips and _commit_exists(repo, t))
    return tips, complete


def reviewed_tips(repo: Repo, slugs: Iterable[str]) -> list[str]:
    """Locally present SHAs of GitHub's ``development``/``main`` for *slugs*.

    Failures contribute nothing, so the result is empty (strict) rather than
    ever trusting a local ref.
    """
    return reviewed_lookup(repo, slugs)[0]
