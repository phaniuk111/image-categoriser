"""Tests for the rules and categorising in job.py (no database needed): python -m pytest"""
import pandas as pd
import pytest

from job import categorise, load_rules

REG = "registry.example.com"
RULES = [  # label, query, category
    ("Ingress controller", f'Registry == "{REG}" & Repository.str.contains("mirror/ingress-nginx") '
                           '& Artefact.str.contains("controller")', "Platform"),
    ("Team apps", f'Registry == "{REG}" & Repository.str.startswith("apps/")', "Applications"),
    ("Docker Hub", 'Registry == "docker.io"', "Third party"),
]


def write_rules(path, rows, columns=("label", "query", "category")):
    pd.DataFrame(rows, columns=list(columns)).to_excel(path, sheet_name="Categories", index=False)
    return path


@pytest.fixture
def rules(tmp_path):
    return load_rules(write_rules(tmp_path / "rules.xlsx", RULES))


def images(*pairs):
    return pd.DataFrame(pairs, columns=["registry_key", "repository_key"])


def test_load_rules_reads_every_rule_with_its_excel_row(rules):
    assert [(r["row"], r["label"], r["category"]) for r in rules] == [
        (2, "Ingress controller", "Platform"), (3, "Team apps", "Applications"), (4, "Docker Hub", "Third party")]


def test_categorise_strips_tag_and_digest_and_leaves_unmatched_uncategorised(rules):
    out = categorise(images(
        (REG, "mirror/ingress-nginx/controller:v1.10.0"),
        (REG, "mirror/ingress-nginx/controller@sha256:9ae9"),
        (REG, "apps/shop/checkout/1.4.2"),                # version as a folder: still matches startswith
        ("docker.io", "library/nginx"),
        (REG, "tools/build/runner"),
    ), rules)
    assert out["label"].tolist() == ["Ingress controller", "Ingress controller", "Team apps",
                                     "Docker Hub", "Uncategorised"]
    assert out["category"].tolist()[-1] == "Uncategorised"
    assert out["rule_row"].tolist() == [2, 2, 3, 4, None]


def test_first_match_keeps_the_earlier_rule_last_match_takes_the_later(tmp_path):
    overlap = [("Specific", f'Registry == "{REG}" & Artefact == "app"', "A"),
               ("Catch-all", f'Registry == "{REG}"', "B")]
    rules = load_rules(write_rules(tmp_path / "r.xlsx", overlap))
    img = images((REG, "x/app"))
    first, last = categorise(img, rules, "first"), categorise(img, rules, "last")
    assert (first.at[0, "label"], last.at[0, "label"]) == ("Specific", "Catch-all")
    assert first.at[0, "match_count"] == last.at[0, "match_count"] == 2


def test_blank_rows_are_skipped(tmp_path):
    rows = [RULES[0], (None, None, None), RULES[2]]
    assert [r["row"] for r in load_rules(write_rules(tmp_path / "r.xlsx", rows))] == [2, 4]


@pytest.mark.parametrize("rows, columns, message", [
    ([("X", 'Registy == "docker.io"', "C")], None, "Excel row 2 (X): query doesn't run"),        # misspelled field
    ([("X", 'Registry == "a" AND Artefact == "b"', "C")], None, "query doesn't run"),           # AND in capitals
    ([("X", 'Registry == "docker.io"', None)], None, "must all be filled in"),                  # half-filled row
    ([("X", 'Registry == "docker.io"')], ("label", "query"), "no column(s) ['category']"),      # missing column
    ([], None, "no rules found"),
])
def test_unusable_rules_are_rejected_with_the_excel_row(tmp_path, rows, columns, message):
    path = write_rules(tmp_path / "bad.xlsx", rows, columns or ("label", "query", "category"))
    with pytest.raises(ValueError) as err:
        load_rules(path)
    assert message in str(err.value)
