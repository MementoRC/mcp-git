"""Merge-queue entries and where to post for them (#398 phase 2).

GitHub builds each merge-group commit on a branch named
``gh-readonly-queue/<base>/pr-<N>-<sha>``; the ref's object is the merge-group
commit and ``<sha>`` is the PR head it was built from. The oracle posts again
at the group commit, but only while the PR's head is still exactly ``<sha>``
and the PR passes the same decision it gets at its head.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .posting import Target

__all__ = ["QueueEntry", "parse_queue_refs", "queue_target"]

_REF = re.compile(
    r"^refs/heads/gh-readonly-queue/(?P<base>.+)/pr-(?P<number>\d+)-(?P<sha>[0-9a-f]{40})$"
)
_SHA = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class QueueEntry:
    base: str
    number: int
    head_sha: str
    group_sha: str


def parse_queue_refs(refs: Sequence[dict[str, Any]]) -> list[QueueEntry]:
    """Entries for every well-formed queue ref; anything else is ignored."""
    entries: list[QueueEntry] = []
    for ref in refs:
        found = _REF.match(str(ref.get("ref", "")))
        obj = ref.get("object")
        group = obj.get("sha") if isinstance(obj, dict) else None
        if found and isinstance(group, str) and _SHA.match(group):
            entries.append(
                QueueEntry(found["base"], int(found["number"]), found["sha"], group)
            )
    return entries


def queue_target(entry: QueueEntry) -> Target:
    """Post at the group commit, rerun the ``merge_group`` guard run if any."""
    return Target(
        sha=entry.group_sha,
        expect_head=entry.head_sha,
        expect_base=entry.base,
        event="merge_group",
        rerun_idle=False,
        rerun_required=False,
    )
