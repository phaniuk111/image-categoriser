-- Image category objects used by job.py
-- Run ONCE, after the raw table exists. Replace "public" and "scan_results" with your schema and raw table.
BEGIN;

-- 1. Cleaning function, used on both sides of the join:
--    no spaces/line breaks, lower case, blank or nan/none/null/n/a/- = NULL
CREATE OR REPLACE FUNCTION public.image_name_key(t text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS
$$ SELECT CASE WHEN k IN ('nan', 'none', 'null', 'n/a', '-') THEN NULL ELSE k END
   FROM (SELECT NULLIF(lower(regexp_replace(t, '\s+', '', 'g')), '') AS k) s $$;

-- 2. One row per image (registry + repository); every tag of an image shares it. Rebuilt by the job.
CREATE TABLE IF NOT EXISTS public.image_category_map (
    registry_key   text NOT NULL,   -- COALESCE(image_name_key(image_registry), '')
    repository_key text NOT NULL,   -- image_name_key(image_repository)
    image_category text NOT NULL,   -- rules "category" column, or Uncategorised
    image_label    text NOT NULL,   -- rules "label" column, or Uncategorised
    rule_row       int,             -- Excel row of the rule that decided it
    match_count    int  NOT NULL,   -- how many rules matched (>1 = overlap)
    PRIMARY KEY (registry_key, repository_key)
);

-- 3. Index on the raw table for the join
CREATE INDEX IF NOT EXISTS scan_results_image_key_idx
    ON public.scan_results ((COALESCE(public.image_name_key(image_registry), '')),
                           public.image_name_key(image_repository));

-- 4. What reports read: every raw column + image_category + image_label (NULL for non-image rows)
CREATE OR REPLACE VIEW public.scan_results_categorised AS
SELECT r.*,
       CASE WHEN r.resource_type = 'Image' THEN COALESCE(m.image_category, 'Uncategorised') END AS image_category,
       CASE WHEN r.resource_type = 'Image' THEN COALESCE(m.image_label, 'Uncategorised') END    AS image_label
FROM public.scan_results r
LEFT JOIN public.image_category_map m
       ON m.registry_key   = COALESCE(public.image_name_key(r.image_registry), '')
      AND m.repository_key = public.image_name_key(r.image_repository);

COMMIT;
