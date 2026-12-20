"""Pure parsers for a repo's protected-path sources (#398 phase 2). No I/O.

Two sources, both read at the PR's base commit by :mod:`applicability`:

* ``.acceptance.yml``: the paths roth_planner's gate guards, namely
  ``protected.paths``, ``spec.paths``, ``glue.paths`` and ``derivations.dir``
  (mirrors ``Config.is_guarded``), plus ``integration_branch``.
* the oracle-guard caller workflow: ``with:`` inputs such as ``oracle-path``
  (a directory, trailing ``/``) and ``manifest-path`` (one file).

PyYAML is not a declared dependency, so these are deliberately narrow line
parsers. Anything they do not recognise (inline lists, block scalars, anchors,
aliases, tags, ``${{ ... }}`` expressions, tabs, duplicate or missing keys)
raises :class:`ProtectedSourceError` and the caller fails closed: the PR goes
through the full gate. Matching lives in :mod:`path_match`.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

__all__ = [
    "AcceptanceConfig",
    "ProtectedSourceError",
    "parse_acceptance_yml",
    "parse_guard_inputs",
]

_NON_LITERAL_START = "&*![{|>"
_LISTS = {("protected", "paths"), ("spec", "paths"), ("glue", "paths")}
_DERIVATIONS = ("derivations", "dir")
_SECTIONS = {"protected", "spec", "glue", "derivations"}
_KEY = re.compile(r"^([A-Za-z0-9_-]+):\s*(.*)$")


class ProtectedSourceError(Exception):
    """The protected-path source is unreadable, unrecognised or empty."""


@dataclass(frozen=True)
class AcceptanceConfig:
    """Patterns the gate guards and the branch it reads its config from."""

    patterns: tuple[str, ...]
    integration_branch: str


def _scalar(raw: str) -> str:
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        end = raw.find(raw[0], 1)
        rest = raw[end + 1 :].strip() if end > 0 else "x"
        if end < 1 or (rest and not rest.startswith("#")):
            raise ProtectedSourceError(f"unparseable quoted value: {raw!r}")
        if raw[0] == '"' and "\\" in raw[1:end]:
            raise ProtectedSourceError(f"escape in double-quoted value: {raw!r}")
        return raw[1:end]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def _literal(raw: str) -> str:
    """A plain or quoted string, never a YAML or workflow construct."""
    raw = raw.strip()
    if raw[:1] in _NON_LITERAL_START:
        raise ProtectedSourceError(f"not a literal value: {raw!r}")
    value = _scalar(raw)
    if not value or "${" in value or "{{" in value:
        raise ProtectedSourceError(f"empty or templated value: {raw!r}")
    return value


def _split_key(stripped: str) -> tuple[str, str] | None:
    """``key`` and the value text (comment removed) of a ``key: value`` line."""
    found = _KEY.match(stripped)
    if not found:
        return None
    rest = found.group(2)
    return found.group(1), "" if rest.startswith("#") else rest


@dataclass
class _Walk:
    section: str | None = None
    open_list: tuple[str, str] | None = None
    list_indent: int = 0
    base_indent: int | None = None
    lists: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    scalars: dict[str, str] = field(default_factory=dict)

    def scalar(self, name: str, rest: str) -> None:
        if name in self.scalars:
            raise ProtectedSourceError(f"duplicate key {name}")
        self.scalars[name] = _literal(rest)

    def top(self, stripped: str) -> None:
        self.open_list = None
        self.base_indent = None
        parsed = _split_key(stripped)
        self.section = parsed[0] if parsed else None
        if parsed is None:
            return
        key, rest = parsed
        if key == "integration_branch":
            self.scalar(key, rest)
        elif key in _SECTIONS and rest:
            raise ProtectedSourceError(f"{key} must be a block mapping")

    def nested(self, stripped: str, indent: int) -> None:
        if self.section not in _SECTIONS:
            return
        if self.open_list and stripped.startswith("- "):
            self.lists[self.open_list].append(_literal(stripped[2:]))
            return
        if self.base_indent is None:
            self.base_indent = indent
        if indent < self.base_indent:
            raise ProtectedSourceError(f"inconsistent indentation: {stripped!r}")
        parsed = _split_key(stripped)
        if self.open_list and (parsed is None or indent > self.list_indent):
            raise ProtectedSourceError(f"unexpected line in paths: {stripped!r}")
        self.open_list = None
        if parsed is not None and indent == self.base_indent:
            self._key(self.section, *parsed, indent)  # deeper keys are not ours

    def _key(self, section: str, key: str, rest: str, indent: int) -> None:
        target = (section, key)
        if target in _LISTS:
            if rest or target in self.lists:
                raise ProtectedSourceError(f"{section}.{key} must be one block list")
            self.lists[target] = []
            self.open_list, self.list_indent = target, indent
        elif target == _DERIVATIONS:
            self.scalar("derivations.dir", rest)

    def result(self) -> AcceptanceConfig:
        patterns: list[str] = []
        for target in sorted(_LISTS):
            items = self.lists.get(target)
            if not items:
                raise ProtectedSourceError(f"{'.'.join(target)} missing or empty")
            patterns += items
        for name in ("derivations.dir", "integration_branch"):
            if name not in self.scalars:
                raise ProtectedSourceError(f"{name} is missing")
        patterns.append(self.scalars["derivations.dir"])
        return AcceptanceConfig(tuple(patterns), self.scalars["integration_branch"])


def parse_acceptance_yml(text: str) -> AcceptanceConfig:
    """Guarded patterns and the integration branch of an ``.acceptance.yml``."""
    walk = _Walk()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if line[indent : indent + 1] == "\t":
            raise ProtectedSourceError("tab indentation is not supported")
        if indent == 0:
            walk.top(stripped)
        else:
            walk.nested(stripped, indent)
    return walk.result()


def _non_empty(items: Sequence[str], what: str) -> tuple[str, ...]:
    values = tuple(i for i in items if i)
    if not values or len(values) != len(items):
        raise ProtectedSourceError(f"{what} is empty or has an empty entry")
    return values


_USES = re.compile(r"^(\s+)uses:\s*\S*oracle-guard\S*")
_WITH = re.compile(r"^(\s+)with:\s*(#.*)?$")
_INPUT = re.compile(r"^\s+([A-Za-z0-9_-]+):\s*(.*)$")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _live(line: str) -> bool:
    return bool(line.strip()) and not line.strip().startswith("#")


def _extent(lines: list[str], at: int, floor: int) -> tuple[int, int]:
    """The run of lines around *at* that are blank, comments or indented >= floor."""
    lo, hi = at, at + 1
    while lo > 0 and (not _live(lines[lo - 1]) or _indent(lines[lo - 1]) >= floor):
        lo -= 1
    while hi < len(lines) and (not _live(lines[hi]) or _indent(lines[hi]) >= floor):
        hi += 1
    return lo, hi


def _guard_with_block(text: str) -> list[str]:
    """Direct ``key: value`` lines of the ``with:`` of the one oracle-guard call."""
    lines = text.splitlines()
    if any(
        "\t" in line[: len(line) - len(line.lstrip())] for line in lines if _live(line)
    ):
        raise ProtectedSourceError("tab indentation is not supported")
    calls = [i for i, line in enumerate(lines) if _USES.match(line)]
    if len(calls) != 1:
        raise ProtectedSourceError("need exactly one oracle-guard workflow call")
    floor = _indent(lines[calls[0]])
    lo, hi = _extent(lines, calls[0], floor)
    withs = [
        i
        for i in range(lo, hi)
        if _live(lines[i]) and _indent(lines[i]) == floor and _WITH.match(lines[i])
    ]
    if len(withs) != 1:
        raise ProtectedSourceError("oracle-guard call needs exactly one with: block")
    body: list[str] = []
    for line in lines[withs[0] + 1 : hi]:
        if not _live(line):
            continue
        if _indent(line) <= floor:
            break  # a sibling key (secrets:, env:, ...) ends the with: body
        body.append(line)
    if not body:
        raise ProtectedSourceError("oracle-guard with: block is empty")
    first = _indent(body[0])
    if any(floor < _indent(line) < first for line in body):
        raise ProtectedSourceError("inconsistent indentation in with: block")
    return [line for line in body if _indent(line) == first]


def parse_guard_inputs(text: str, names: Sequence[str]) -> tuple[str, ...]:
    """Values of the *names* inputs of the oracle-guard call's own ``with:``.

    A value containing commas yields the whole value and each part, so a path
    with a literal comma and a comma-separated list are both covered.
    """
    values: dict[str, list[str]] = {}
    for line in _guard_with_block(text):
        match = _INPUT.match(line)
        if not match or match.group(1) not in names:
            continue
        raw = _scalar(match.group(2))
        if not raw or raw[0] in "|>[{&*!" or "${" in raw or "{{" in raw:
            raise ProtectedSourceError(f"input {match.group(1)} is not a plain value")
        parts = [part.strip() for part in raw.split(",")]
        values.setdefault(match.group(1), []).extend(
            [raw, *parts] if len(parts) > 1 else parts
        )
    missing = [n for n in names if n not in values]
    if missing:
        raise ProtectedSourceError(f"guard input(s) not found: {missing}")
    return _non_empty([v for name in names for v in values[name]], "guard inputs")
