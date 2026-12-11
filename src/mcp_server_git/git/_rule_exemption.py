"""Reviewed exemptions scoped per ``[[protected]]`` rule.

A repository can match rules of several slugs (an ``origin`` and an
``upstream`` remote, each with its own rules). A path protected by rule R is
exempt only through the reviewed tips (GitHub ``development``/``main``) of R's
slug: content reviewed in slug A never exempts a path that only B's rules
protect. A path that rules of several slugs protect must be exempt through
EACH of them (the stricter reading: a path in the checked list matches all its
rules, deny and flag alike).

This is applied to the incoming range, the merge-tree result and the
post-rebase/cherry-pick content check.
"""

from collections.abc import Callable, Iterable, Mapping

from ..utils.git_import import Repo
from ._reviewed_content import unreviewed_content_paths

__all__ = ["Owners", "SlugTips", "lookup_by_slug", "range_live", "unreviewed_by_rule"]

Owners = Mapping[str, frozenset[str]]
"""``{path: slugs of the rules that protect it}`` (``path_rule_slugs``)."""
SlugTips = Mapping[str, tuple[str, ...]]
"""``{slug: its reviewed tips present locally}``."""

Lookup = Callable[[Repo, Iterable[str]], tuple[list[str], bool]]


def _slugs(owners: Owners, paths: Iterable[str]) -> list[str]:
    return sorted({s for p in paths for s in owners.get(p, ())})


def lookup_by_slug(
    repo: Repo, owners: Owners, lookup: Lookup
) -> tuple[dict[str, tuple[str, ...]], bool]:
    """``({slug: tips}, every lookup succeeded)`` for the slugs in *owners*.

    *lookup* is ``reviewed_lookup`` (passed in so callers keep their own
    patchable reference); it is called once per slug, never with a pooled list.
    """
    by_slug: dict[str, tuple[str, ...]] = {}
    complete = True
    for slug in _slugs(owners, owners):
        tips, ok = lookup(repo, [slug])
        by_slug[slug] = tuple(tips)
        complete = complete and ok
    return by_slug, complete


def range_live(
    owners: Owners,
    by_slug: SlugTips,
    scan: Callable[[tuple[str, ...]], Iterable[str]],
) -> set[str]:
    """Protected paths still touched by a commit no reviewed tip of their rules has.

    *scan(tips)* lists the paths of the range minus what *tips* reach; it runs
    once per slug that has tips. A slug without tips exempts nothing.
    """
    live: set[str] = set()
    for slug in _slugs(owners, owners):
        tips = by_slug.get(slug, ())
        touched = set(scan(tips)) if tips else set(owners)
        live.update(p for p, s in owners.items() if slug in s and p in touched)
    return live


def unreviewed_by_rule(
    repo: Repo, tree: str, owners: Owners, by_slug: SlugTips, paths: Iterable[str]
) -> set[str]:
    """Of *paths*, those whose entry in *tree* matches no tip of one of their slugs.

    A path with no owner (no rule) is unreviewed: nothing can exempt it.
    """
    wanted = sorted(set(paths))
    stale = {p for p in wanted if not owners.get(p)}
    for slug in _slugs(owners, wanted):
        mine = [p for p in wanted if slug in owners.get(p, ())]
        stale |= unreviewed_content_paths(repo, tree, by_slug.get(slug, ()), mine)
    return stale
