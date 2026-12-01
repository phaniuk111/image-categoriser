"""Add an image category and label to loaded vulnerability scan results, using the Excel rules.

Each rule's query is a pandas expression on Registry, Repository and Artefact. The job runs every
rule on each distinct image in the raw table and rebuilds image_category_map (one row per image)
in one transaction. Reports read the view in image_category.sql.
"""
import logging
import re
from pathlib import Path

import pandas as pd
import psycopg
from psycopg import sql

LOGGER = logging.getLogger("image_categorise")
UNCATEGORISED = "Uncategorised"


# ============================================================== 1. rules
def _text(value) -> str:
    """Excel cell -> one line of text ('' if the cell is empty)."""
    return " ".join(str(value).split()) if pd.notna(value) else ""


def matches(images: pd.DataFrame, query: str) -> pd.Series:
    """Run one rule's pandas query -> True/False per image."""
    return images.eval(query, engine="python").fillna(False).astype(bool)


def load_rules(path: Path, sheet: str = "Categories") -> list[dict]:
    """Excel rows -> [{'row', 'label', 'category', 'query'}]. Stops at the first rule that can't run."""
    df = pd.read_excel(path, sheet_name=sheet, dtype=str)       # .xlsx, read with openpyxl
    df.columns = [str(c).strip().lower() for c in df.columns]
    missing = {"label", "query", "category"} - set(df.columns)
    if missing:
        raise ValueError(f"sheet '{sheet}' has no column(s) {sorted(missing)}")

    test_image = pd.DataFrame({"Registry": ["x"], "Repository": ["x"], "Artefact": ["x"]})
    rules = []
    for idx, row in df.iterrows():
        excel_row = idx + 2                                # pandas counts from 0, and row 1 is the header
        label = _text(row["label"]).rstrip(":").strip()
        query = _text(row["query"])
        category = _text(row["category"])
        if not (label or query or category):
            continue                                       # empty row
        if not (label and query and category):
            raise ValueError(f"Excel row {excel_row}: label, query and category must all be filled in")
        try:
            matches(test_image, query)                     # does pandas accept the query?
        except Exception as exc:
            raise ValueError(f"Excel row {excel_row} ({label}): query doesn't run: {exc}") from exc
        rules.append({"row": excel_row, "label": label, "category": category, "query": query})
    if not rules:
        raise ValueError("no rules found")
    return rules


# ============================================================== 2. categorise
TAG_OR_DIGEST = re.compile(r"(@.*|:[^/]*)$")              # ':1.2.3' or '@sha256:...' at the end


def categorise(images: pd.DataFrame, rules: list[dict], mode: str = "first") -> pd.DataFrame:
    """images: registry_key, repository_key (one row per image).
    Adds category, label, rule_row (Excel row of the winning rule) and match_count."""
    repo = images["repository_key"].str.replace(TAG_OR_DIGEST, "", regex=True)
    fields = pd.DataFrame({"Registry": images["registry_key"],     # what the rules can test
                           "Repository": repo,
                           "Artefact": repo.str.rsplit("/", n=1).str[-1]})
    out = images.assign(category=None, label=None, rule_row=None, match_count=0)
    for rule in rules:
        hit = matches(fields, rule["query"])
        out["match_count"] += hit
        if mode == "first":
            hit &= out["label"].isna()                     # first: only images no rule has claimed yet
        out.loc[hit, "category"] = rule["category"]        # last: later rules overwrite
        out.loc[hit, "label"] = rule["label"]
        out.loc[hit, "rule_row"] = rule["row"]
    out[["category", "label"]] = out[["category", "label"]].fillna(UNCATEGORISED)
    return out


# ============================================================== 3. database
# {key} is the cleaning function from image_category.sql: no spaces, lower case, blank = NULL.
FETCH_IMAGES = """
    SELECT DISTINCT COALESCE({key}(image_registry), '') AS registry_key,
                    {key}(image_repository)             AS repository_key
    FROM {raw}
    WHERE resource_type = 'Image' AND {key}(image_repository) IS NOT NULL"""

INSERT_MAP = """
    INSERT INTO {map} (registry_key, repository_key, image_category, image_label, rule_row, match_count)
    VALUES (%s, %s, %s, %s, %s, %s)"""


def run(dsn: str, rules_path: Path, source_table: str, map_table: str,
        match_mode: str = "first", rules_sheet: str = "Categories") -> int:
    """Rebuild image_category_map from the raw table (both given as schema.table).
    Returns 0 ok, 1 database error, 2 rules unusable, 4 no image rows. On failure nothing changes."""
    try:
        rules = load_rules(rules_path, rules_sheet)
    except Exception as exc:                               # missing file, wrong sheet, bad rule
        LOGGER.error("Rules not usable: %s", exc)
        return 2
    LOGGER.info("Loaded %d rules from %s, %s match wins", len(rules), rules_path, match_mode)

    names = {"raw": sql.Identifier(*source_table.split(".")),
             "map": sql.Identifier(*map_table.split(".")),
             "key": sql.Identifier(*source_table.split(".")[:-1], "image_name_key")}
    try:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:   # commit at the end, roll back on any error
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('image_categorise'))")   # one run at a time
            cur.execute(sql.SQL(FETCH_IMAGES).format(**names))
            images = pd.DataFrame(cur.fetchall(), columns=["registry_key", "repository_key"])
            if images.empty:
                LOGGER.error("No image rows in %s - did the load fail? Mapping left as it was", source_table)
                return 4

            result = categorise(images, rules, match_mode)

            cur.execute(sql.SQL("DELETE FROM {map}").format(**names))
            cur.executemany(sql.SQL(INSERT_MAP).format(**names), [
                (r.registry_key, r.repository_key, r.category, r.label,
                 None if pd.isna(r.rule_row) else int(r.rule_row), int(r.match_count))
                for r in result.itertuples(index=False)])
    except psycopg.Error as exc:
        LOGGER.error("Database error, mapping left as it was: %s", exc)
        return 1

    LOGGER.info("Categorised %d images:\n%s", len(result), result["category"].value_counts().to_string())
    return 0
