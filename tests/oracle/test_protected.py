"""Protected-path parsers and matcher on realistic fixtures (#398 phase 2)."""

import pytest

from mcp_server_git.oracle.path_match import compile_patterns, first_protected
from mcp_server_git.oracle.protected import (
    ProtectedSourceError,
    parse_acceptance_yml,
    parse_guard_inputs,
)

from .fake_phase2 import ACCEPTANCE_YML, GUARD_YML, acceptance

INPUTS = ("oracle-path", "manifest-path")


def test_parse_acceptance_yml_returns_every_guarded_path_when_real_shape():
    config = parse_acceptance_yml(ACCEPTANCE_YML)
    assert config.integration_branch == "main"
    assert set(config.patterns) == {
        "tests/acceptance/**",
        "tests/acceptance.sha256",
        "scripts/acceptance_gate/**",
        ".github/workflows/acceptance-gate.yml",
        "tests/acceptance/features/*.feature",
        "tests/acceptance/test_*.py",
        "tests/acceptance/derivations",
    }


def test_parse_acceptance_yml_unions_spec_glue_and_derivations_when_all_set():
    config = parse_acceptance_yml(acceptance())
    assert set(config.patterns) == {
        "tests/acceptance/**",
        "specs/*.feature",
        "glue/test_*.py",
        "derivs",
    }


@pytest.mark.parametrize(
    "text",
    [
        "schema: 1\n",
        "protected:\n  other: 1\n",
        "protected:\n  paths: []\n",
        "protected:\n  paths: [a, b]\n",
        "protected: {paths: [a]}\n",
        "protected:\n  paths:\n",
        "protected:\n\tpaths:\n    - a\n",
        acceptance().replace("    - tests/acceptance/**", "    - 'unterminated"),
        acceptance().replace("    - tests/acceptance/**", "    - a\n    nested: 1"),
        acceptance().replace("integration_branch: main\n", ""),
        acceptance().replace("derivations:\n  dir: derivs\n", ""),
        acceptance().replace("glue:\n  paths:\n    - glue/test_*.py\n", "glue:\n"),
        acceptance().replace("  paths:\n    - specs/*.feature", "  paths: [specs]"),
        acceptance().replace("  dir: derivs", "  dir: [derivs]"),
        acceptance() + "protected:\n  paths:\n    - dup\n",
        acceptance().replace("integration_branch: main", "integration_branch: *main"),
    ],
)
def test_parse_acceptance_yml_raises_when_a_guarded_key_is_missing_or_unparseable(
    text,
):
    with pytest.raises(ProtectedSourceError):
        parse_acceptance_yml(text)


@pytest.mark.parametrize(
    "item",
    ["&anchor", "*alias", "!tag x", "[a, b]", "{a: b}", "|", ">", "${{ vars.P }}/x"]
    + ["a/{{ x }}", "a/${P}"],
)
def test_parse_acceptance_yml_raises_when_item_is_not_a_literal(item):
    text = acceptance().replace("    - tests/acceptance/**", f"    - {item}")
    with pytest.raises(ProtectedSourceError):
        parse_acceptance_yml(text)


def test_parse_acceptance_yml_raises_when_double_quoted_item_has_an_escape():
    text = acceptance().replace(
        "    - tests/acceptance/**", '    - "tests/\\u0061cceptance/**"'
    )
    with pytest.raises(ProtectedSourceError, match="escape"):
        parse_acceptance_yml(text)


def test_parse_acceptance_yml_accepts_backslash_when_single_quoted():
    text = acceptance().replace("    - tests/acceptance/**", "    - 'tests\\x/**'")
    assert "tests\\x/**" in parse_acceptance_yml(text).patterns


def test_parse_guard_inputs_raises_when_double_quoted_value_has_an_escape():
    text = GUARD_YML.replace(
        "oracle-path: tests/acceptance/oracle/",
        'oracle-path: "tests/\\u0061cceptance/oracle/"',
    )
    with pytest.raises(ProtectedSourceError, match="escape"):
        parse_guard_inputs(text, INPUTS)


def test_parse_acceptance_yml_accepts_quoted_bracket_glob_when_quoted():
    text = acceptance().replace("    - tests/acceptance/**", "    - '[ab]/x'")
    assert "[ab]/x" in parse_acceptance_yml(text).patterns


def test_parse_acceptance_yml_ignores_paths_when_key_is_in_another_section():
    text = acceptance().replace("overlay:", "paths:\n    - zzz\n  other:")
    assert "zzz" not in parse_acceptance_yml(text).patterns


def test_parse_guard_inputs_returns_both_values_when_workflow_is_the_real_shape():
    assert parse_guard_inputs(GUARD_YML, INPUTS) == (
        "tests/acceptance/oracle/",
        "tests/acceptance/oracle/MANIFEST.sha256",
    )


def test_parse_guard_inputs_splits_commas_when_value_is_a_list():
    values = parse_guard_inputs(GUARD_YML, ("required-check-names",))
    assert values == (
        "oracle-audit,cross-model-review",
        "oracle-audit",
        "cross-model-review",
    )


def test_first_protected_matches_when_guard_path_has_a_literal_comma():
    text = GUARD_YML.replace("tests/acceptance/oracle/\n", "tests/a,b/oracle/\n")
    patterns = compile_patterns(parse_guard_inputs(text, INPUTS))
    assert first_protected(["tests/a,b/oracle/x.py"], patterns) is not None


def test_parse_guard_inputs_raises_when_input_is_outside_the_with_block():
    text = GUARD_YML.replace(
        "      manifest-path: tests/acceptance/oracle/MANIFEST.sha256\n", ""
    )
    text += "  other:\n    manifest-path: tests/elsewhere\n"
    with pytest.raises(ProtectedSourceError, match="not found"):
        parse_guard_inputs(text, INPUTS)


def test_parse_guard_inputs_raises_when_input_is_nested_below_the_with_block():
    text = GUARD_YML.replace(
        "      manifest-path: tests/acceptance/oracle/MANIFEST.sha256\n",
        "      extra:\n        manifest-path: tests/x\n",
    )
    with pytest.raises(ProtectedSourceError, match="not found"):
        parse_guard_inputs(text, INPUTS)


@pytest.mark.parametrize(
    "extra", ["", "  second:\n    uses: o/r/.github/workflows/oracle-guard.yml@x\n"]
)
def test_parse_guard_inputs_raises_when_there_is_not_exactly_one_call(extra):
    text = GUARD_YML.replace("    with:\n", "") if not extra else GUARD_YML + extra
    with pytest.raises(ProtectedSourceError):
        parse_guard_inputs(text, INPUTS)


@pytest.mark.parametrize("sibling", ["secrets", "env"])
def test_parse_guard_inputs_raises_when_input_is_only_under_a_sibling_key(sibling):
    text = GUARD_YML.replace(
        "      manifest-path: tests/acceptance/oracle/MANIFEST.sha256\n", ""
    )
    text += f"    {sibling}:\n      manifest-path: tests/elsewhere\n"
    with pytest.raises(ProtectedSourceError, match="not found"):
        parse_guard_inputs(text, INPUTS)


def test_parse_guard_inputs_raises_when_with_block_has_an_odd_dedent():
    text = GUARD_YML.replace("      manifest-path:", "     manifest-path:")
    with pytest.raises(ProtectedSourceError, match="indentation"):
        parse_guard_inputs(text, INPUTS)


def test_parse_acceptance_yml_ignores_keys_when_nested_below_a_section_key():
    text = acceptance().replace(
        "derivations:\n  dir: derivs\n", "derivations:\n  extra:\n    dir: derivs\n"
    )
    with pytest.raises(ProtectedSourceError, match="derivations.dir"):
        parse_acceptance_yml(text)


def test_parse_acceptance_yml_raises_when_a_section_is_indented_inconsistently():
    text = acceptance().replace("glue:\n  paths:", "glue:\n    format: x\n  paths:")
    with pytest.raises(ProtectedSourceError, match="indentation"):
        parse_acceptance_yml(text)


@pytest.mark.parametrize(
    ("pattern", "path", "hit"),
    [
        ("src/[ab].py", "src/a.py", True),
        ("src/[ab].py", "src/c.py", False),
        ("src/[!ab].py", "src/c.py", True),
        ("src/[!ab].py", "src/a.py", False),
        ("src/[a-c]/x", "src/b/x", True),
        ("src/[ab].py", "src/[ab].py", True),
        ("src/[unclosed", "src/[unclosed/x", True),
    ],
)
def test_first_protected_compiles_character_classes_when_pattern_has_brackets(
    pattern, path, hit
):
    patterns = compile_patterns([pattern])
    assert (first_protected([path], patterns) == path) is hit


def test_compile_patterns_raises_when_character_class_range_is_reversed():
    with pytest.raises(ProtectedSourceError):
        compile_patterns(["src/[z-a]"])


def test_parse_guard_inputs_raises_when_input_is_missing():
    with pytest.raises(ProtectedSourceError, match="not found"):
        parse_guard_inputs(GUARD_YML, ("no-such-input",))


def test_parse_guard_inputs_raises_when_no_guard_workflow_is_called():
    with pytest.raises(ProtectedSourceError, match="exactly one oracle-guard"):
        parse_guard_inputs(GUARD_YML.replace("oracle-guard", "other"), INPUTS)


@pytest.mark.parametrize(
    "value", ["|", "${{ vars.ORACLE }}", "tests/{{ x }}/", "a/${P}", "[a]"]
)
def test_parse_guard_inputs_raises_when_value_is_not_a_plain_literal(value):
    text = GUARD_YML.replace(
        "oracle-path: tests/acceptance/oracle/", f"oracle-path: {value}"
    )
    with pytest.raises(ProtectedSourceError, match="plain value"):
        parse_guard_inputs(text, INPUTS)


def _patterns(text=ACCEPTANCE_YML):
    return compile_patterns(parse_acceptance_yml(text).patterns)


@pytest.mark.parametrize(
    ("path", "hit"),
    [
        ("tests/acceptance/a/b.py", True),
        ("tests/acceptance/features/x.feature", True),
        ("tests/acceptance.sha256", True),
        ("scripts/acceptance_gate/run.py", True),
        (".github/workflows/acceptance-gate.yml", True),
        ("tests/acceptance_other.py", False),
        ("src/app.py", False),
        ("README.md", False),
        ("Tests/Acceptance/features/x.feature", True),
        ("TESTS/ACCEPTANCE.SHA256", True),
        ("tests\\acceptance\\a.py", True),
        ("tests//acceptance/a.py", True),
        ("tests/./acceptance.sha256", True),
        ("tests/x/../acceptance.sha256", True),
        ("../escape", True),
    ],
)
def test_first_protected_matches_acceptance_globs_when_path_is_listed(path, hit):
    assert (first_protected([path], _patterns()) == path) is hit


@pytest.mark.parametrize(
    "pattern",
    [
        "tests//acceptance/**",
        "tests/./acceptance/**",
        "Tests\\Acceptance\\**",
        "TESTS/acceptance/",
    ],
)
def test_first_protected_protects_when_pattern_has_spelling_variants(pattern):
    patterns = compile_patterns([pattern])
    assert first_protected(["tests/acceptance/x.py"], patterns) is not None


@pytest.mark.parametrize(
    ("path", "hit"),
    [
        ("tests/acceptance/oracle/case.py", True),
        ("tests/acceptance/oracle/MANIFEST.sha256", True),
        ("tests/acceptance/oracle", True),
        ("Tests/Acceptance/Oracle/Case.py", True),
        ("tests/acceptance/other.py", False),
        ("src/oracle.py", False),
    ],
)
def test_first_protected_matches_guard_inputs_when_dir_or_file_is_listed(path, hit):
    patterns = compile_patterns(parse_guard_inputs(GUARD_YML, INPUTS))
    assert (first_protected([path], patterns) == path) is hit


def test_first_protected_keeps_single_star_in_one_segment_when_pattern_is_shallow():
    patterns = compile_patterns(["tests/*.feature"])
    assert first_protected(["tests/a.feature"], patterns) == "tests/a.feature"
    assert first_protected(["tests/x/a.feature"], patterns) is None


@pytest.mark.parametrize("bad", ["", "/abs", "a/../b", "../x", "a\\..\\b"])
def test_compile_patterns_raises_when_entry_escapes_the_repo(bad):
    with pytest.raises(ProtectedSourceError):
        compile_patterns([bad])


def test_compile_patterns_raises_when_list_is_empty():
    with pytest.raises(ProtectedSourceError):
        compile_patterns([])
