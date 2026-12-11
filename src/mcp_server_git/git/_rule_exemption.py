"""Reviewed exemptions scoped per ``[[protected]]`` rule.

A repository can match rules of several slugs (an ``origin`` and an
``upstream`` remote, each with its own rules). A path is reviewed THROUGH a
slug when the reviewed tips (GitHub ``development``/``main``) of that slug
explain it. Each rule is then judged on its own (``_protected_paths._hits``):
a rule never hits a path reviewed through the rule's own slug, so

- deny (A) + flag (B): refused only when unreviewed through A; warned only
  when unreviewed through B. A flag rule never turns into a refusal.
- deny (A) + deny (B): refused when unreviewed through either.

Path lists carry the result as ``reviewed_by`` (``ReviewedPaths``). This is
applied to the incoming range, the merge-tree result and the
post-rebase/cherry-pick content check.
"""

import time
from collections.abc import Callable, Iterable, Mapping
from types import MappingProxyType

from ..utils.git_import import Repo
from ._reviewed_content import unreviewed_content_paths

__all__ = [
    "Owners",
    "ReviewedPaths",
    "SlugTips",
    "content_reviewed",
    "lookup_by_slug",
    "range_reviewed",
]

LOOKUP_BUDGET = 20.0
"""Seconds of GitHub lookups per gate check (the gate lock waits 30s)."""

Owners = Mapping[str, frozenset[str]]
"""``{path: slugs}``: the rules' slugs that protect (or may exempt) each path."""
SlugTips = Mapping[str, tuple[str, ...]]
"""``{slug: its reviewed tips present locally}``."""

Lookup = Callable[[Repo, Iterable[str]], tuple[list[str], bool]]


class ReviewedPaths(list[str]):
    """Paths, plus ``hint`` (appended to a refusal) and ``reviewed_by``.

    ``reviewed_by`` maps a path to the slugs it is reviewed through; a rule
    of such a slug does not hit it. Missing means reviewed through none.
    """

    hint: str = ""
    reviewed_by: Mapping[str, frozenset[str]] = MappingProxyType({})


def _slugs(owners: Owners) -> list[str]:
    return sorted({s for slugs in owners.values() for s in slugs})


def lookup_by_slug(
    repo: Repo, owners: Owners, lookup: Lookup
) -> tuple[dict[str, tuple[str, ...]], bool]:
    """``({slug: tips}, every lookup succeeded)`` for the slugs in *owners*.

    *lookup* is ``reviewed_lookup`` (passed in so callers keep their own
    patchable reference); it is called once per slug, never with a pooled list.
    The whole resolution is bounded by ``LOOKUP_BUDGET`` seconds (the caller
    holds the repository gate lock): once spent, the remaining slugs are not
    looked up and count as failed, so their paths are not exempt (fail closed).
    """
    by_slug: dict[str, tuple[str, ...]] = {}
    complete = True
    deadline = time.monotonic() + LOOKUP_BUDGET
    for slug in _slugs(owners):
        if time.monotonic() >= deadline:
            by_slug[slug] = ()
            complete = False
            continue
        tips, ok = lookup(repo, [slug])
        by_slug[slug] = tuple(tips)
        complete = complete and ok
    return by_slug, complete


def range_reviewed(
    owners: Owners,
    by_slug: SlugTips,
    scan: Callable[[tuple[str, ...]], Iterable[str]],
) -> dict[str, frozenset[str]]:
    """``{path: slugs}`` through which only reviewed commits touch each path.

    *scan(tips)* lists the paths of the range minus what *tips* reach; it runs
    once per slug that has tips. A slug without tips reviews nothing.
    """
    reviewed: dict[str, set[str]] = {}
    for slug in _slugs(owners):
        tips = by_slug.get(slug, ())
        if not tips:
            continue
        touched = set(scan(tips))
        for path, slugs in owners.items():
            if slug in slugs and path not in touched:
                reviewed.setdefault(path, set()).add(slug)
    return {p: frozenset(s) for p, s in reviewed.items()}


def content_reviewed(
    repo: Repo, tree: str, candidates: Owners, by_slug: SlugTips
) -> dict[str, frozenset[str]]:
    """Of each path's candidate slugs, those with a tip whose entry equals *tree*'s.

    An entry absent in both counts as equal (``unreviewed_content_paths``).
    """
    reviewed: dict[str, set[str]] = {}
    for slug in _slugs(candidates):
        mine = [p for p, slugs in candidates.items() if slug in slugs]
        stale = unreviewed_content_paths(repo, tree, by_slug.get(slug, ()), mine)
        for path in mine:
            if path not in stale:
                reviewed.setdefault(path, set()).add(slug)
    return {p: frozenset(s) for p, s in reviewed.items()}
