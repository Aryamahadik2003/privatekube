import pytest

from privacyfw.annotations import (
    ANN_SENSITIVE,
    parse_depends_on,
    parse_purpose,
    parse_sensitive,
)
from privacyfw.models import Code


@pytest.mark.parametrize("raw,expected", [(None, False), ("false", False), ("true", True)])
def test_sensitive_valid(raw, expected):
    ann = {} if raw is None else {ANN_SENSITIVE: raw}
    assert parse_sensitive(ann) == (expected, [])


@pytest.mark.parametrize("raw", ["True", "TRUE", "yes", "1", " true", "", "false "])
def test_sensitive_invalid_fails_closed(raw):
    sensitive, problems = parse_sensitive({ANN_SENSITIVE: raw})
    assert sensitive is False
    assert [p.code for p in problems] == [Code.INVALID_SENSITIVE]


@pytest.mark.parametrize("raw", ["medical", "a", "health-data_v2.1", "Medical", "x" * 63])
def test_purpose_valid(raw):
    assert parse_purpose(raw) == (raw, [])


def test_purpose_absent_is_none_without_problem():
    assert parse_purpose(None) == (None, [])


@pytest.mark.parametrize(
    "raw", ["", "medical,billing", " medical", "medical ", "-x", "x-", "med ical", "x" * 64]
)
def test_purpose_invalid(raw):
    purpose, problems = parse_purpose(raw)
    assert purpose is None
    assert [p.code for p in problems] == [Code.INVALID_PURPOSE]


def test_purpose_list_message_says_exactly_one():
    _, problems = parse_purpose("a,b")
    assert "exactly one purpose" in problems[0].message


def test_depends_on_qualified_and_shorthand_and_dedup():
    deps, problems = parse_depends_on("demo/db, cache ,demo/db", "demo")
    assert deps == [("demo", "db"), ("demo", "cache")]
    assert problems == []


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_depends_on_empty_means_no_dependencies(raw):
    assert parse_depends_on(raw, "demo") == ([], [])


@pytest.mark.parametrize(
    "raw", ["demo/db,,demo/cache", "demo/db,", "a/b/c", "Demo/db", "demo/DB", "demo/-db", "/db"]
)
def test_depends_on_malformed(raw):
    _, problems = parse_depends_on(raw, "demo")
    assert problems and all(p.code == Code.MALFORMED_DEPENDENCY for p in problems)


def test_depends_on_keeps_cross_namespace_entries_for_the_graph_to_judge():
    deps, problems = parse_depends_on("other/db", "demo")
    assert deps == [("other", "db")] and problems == []
