# image-categoriser

Give every container image in a vulnerability scan table a **category** and a **label**, using rules kept in an
Excel sheet, and store the result in Postgres so reports can group findings by category.

```
scan_results (raw rows) ──► job.py + rules.xlsx ──► image_category_map (one row per image)
                                                          │
reports read ◄── scan_results_categorised (view) = raw rows + image_category + image_label
```

## Rules sheet

One sheet named `Categories` with three columns. Each **query** is a pandas expression on three fields of an image,
used exactly as written.

| label | query | category |
|---|---|---|
| Ingress controller | `Registry == "registry.example.com" & Repository.str.contains("mirror/ingress-nginx")` | Platform |
| Monitoring | `Registry == "registry.example.com" & (Artefact == "prometheus" \| Artefact == "grafana")` | Platform |
| Team apps | `Registry == "registry.example.com" & Repository.str.startswith("apps/")` | Applications |
| Docker Hub | `Registry == "docker.io"` | Third party |

| Field | Example for `registry.example.com/apps/shop/checkout:1.4.2` |
|---|---|
| `Registry` | `registry.example.com` |
| `Repository` | `apps/shop/checkout` (a trailing `:tag` or `@digest` is removed) |
| `Artefact` | `checkout` (the last part of the repository) |

- Join conditions with `&` (and) and `|` (or). `AND` / `OR` in capitals are not valid and stop the job.
- `A & B | C` means `(A & B) | C`. Use brackets when you mean `A & (B | C)`.
- Values are lower case with no spaces (see `image_name_key()` in the SQL), so write rule text in lower case.
- **Order matters.** With `match_mode="first"` (default) the earliest matching row wins, so put catch-all rules
  last. With `"last"` the latest matching row wins.
- Blank rows are skipped. A row with only some of the three cells filled in is an error.
- An image no rule matches gets `Uncategorised`.

`examples/make_rules.py` writes an example sheet, `examples/rules.xlsx`.

## Setup

```bash
pip install -r requirements.txt
psql "$DATABASE_URL" -f image_category.sql     # once; edit the schema and table names first
```

`image_category.sql` creates, in schema `public` against the raw table `scan_results`:

| Object | Purpose |
|---|---|
| `image_name_key(text)` | Cleans a name: no spaces, lower case, blank / `nan` / `none` / `null` / `n/a` / `-` become NULL |
| `image_category_map` | One row per image: category, label, `rule_row` (Excel row that decided it), `match_count` |
| index on `scan_results` | Makes the view's join fast |
| `scan_results_categorised` | Every raw column plus `image_category` and `image_label` (NULL for non-image rows) |

The raw table needs the columns `resource_type` (images are `'Image'`), `image_registry` and `image_repository`.

## Running it

```python
import logging
import job

logging.basicConfig(level=logging.INFO)
exit_code = job.run(
    "postgresql://user@host/db",
    "examples/rules.xlsx",
    source_table="public.scan_results",
    map_table="public.image_category_map",
    match_mode="first",
)
```

Call it after the scan results are loaded and committed, so a categorisation failure never undoes the load.

| Exit | Meaning | Mapping |
|---|---|---|
| 0 | OK | rebuilt |
| 1 | Database error (connection, missing table, ...) | unchanged |
| 2 | Rules unusable (missing file or sheet, missing column, half-filled row, query that doesn't run) | unchanged |
| 4 | No image rows in the raw table (failed load?) | unchanged |

## How it works

1. **Load rules.** Every query is test-run once on a dummy image, so a broken rule stops the job with its Excel row
   before the database is touched.
2. **Fetch images.** `SELECT DISTINCT` cleaned registry + repository from the raw table. Postgres does the
   de-duplication, so Python only holds one row per image, however many findings or weeks the table holds.
3. **Categorise.** Strip the tag or digest, build `Registry` / `Repository` / `Artefact`, run each rule on all images
   at once, and keep the first (or last) match.
4. **Write.** DELETE + INSERT into `image_category_map` in one transaction, under an advisory lock so two runs can't
   overlap. Readers keep seeing the previous mapping until it commits.

Find images that more than one rule matched (the sheet order decided them):

```sql
SELECT registry_key, repository_key, image_label, rule_row, match_count
FROM public.image_category_map WHERE match_count > 1 ORDER BY match_count DESC;
```

## Tests

```bash
python -m pytest
```

Tested with Python 3.11, pandas 2.2.3, psycopg 3.3.9, openpyxl 3.1.5 and Postgres 16.
