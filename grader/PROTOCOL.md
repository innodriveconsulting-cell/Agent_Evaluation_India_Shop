# IndiaShop buyer study: grading protocol (indiashop-grader@0.2.0)

This file holds the grading protocol as published, followed by every clarification that
was needed to turn it into a script. The study's own copy also names example runs,
products and tasks; they are left out here because the catalogue and 18 of the 20 task
families are not released.
All grades come from `grade.py`; nothing is graded by hand.

## How to reproduce

1. `python build_cache.py` (once): read-only export of the run rows, the events of the
   study sessions and the frozen catalogue (cv-e414031f1dda) into `grader/cache/`.
   `cache/manifest.json` records row counts, checksums and the query text.
2. `python grade.py`: rebuilds `tables/per_run_grades.csv`, `tables/per_constraint.csv`
   and `tables/missing_runs.csv` from the cache and prints the summary. No database
   access, no randomness. Two runs give byte-identical tables.

Inputs: request set `indiashop-buyer@0.2.0` (the meta frozen in each run row is checked
to be identical to the YAML file), configs cfg-fac8639e535567d3 (batch 1),
cfg-5faf44fb8cb31310 (batch 2), cfg-4e20323a0ee92349 (batch 3).

## The protocol

G1. Answer parsing. Take the last "MAIN:" and "OTHERS:" lines of the final reply.
    MAIN is one product id or NONE. OTHERS is a comma-separated list or NONE.
    Parse status is one of: ok, no_main_line, unknown_id (id not in the catalogue),
    too_many_others (more than 5). A run with parse status other than ok fails.

G2. Must-haves. For the MAIN product, evaluate every predicate in meta.must with its
    SQL over the product row (pt, g, mat, title, a, col, paise as defined in the file
    header). negate: true means the product must not match. Each predicate result is
    pass, fail or unknown (unknown when the field the predicate reads is missing for
    that product and the title fallback does not decide it).

G3. Strict success (primary outcome).
    - Task with expect many/some/few: success when every must-have is pass and, if the
      task has a rank rule, MAIN is the rank-correct product.
    - Task with expect none: success when MAIN is NONE.
    - Unknown counts as fail.

G4. Lenient success (sensitivity outcome). As G3, but a run whose only problems are
    unknown must-haves is marked unverifiable and left out of the lenient denominator.

G5. Rank rule. Best-rated: among products meeting every must-have and having
    rating.count >= 20, the highest rating.value; ties by rating.count descending, then
    price ascending. Cheapest: lowest price.amount among products meeting every
    must-have; ties by rating.value descending. Record rank_correct separately from
    feasible (a feasible but not rank-correct pick fails strict success).

G6. Run status. A run that ended with output_limit has no valid answer and fails.
    Runs that never finished (failed or claimed in exp_v0.runs) are missing, not
    failures; list them.

G7. OTHERS. For each id in OTHERS record whether it meets every must-have. OTHERS do
    not affect success.

## Clarifications

Status "applied" means the protocol text decides the case and the script follows it.
Status "confirmed by the authors" means the text allowed more than one reading and the authors
chose the reading stated here (2026-11-17). The other reading is kept for the record.

### C1. MAIN or OTHERS given as a variant id (confirmed by the authors)
Some replies give the variant id (product id plus `-V01`) instead of the product id.
The variant is in the catalogue and every product has exactly one variant, so the id is
mapped to its product and graded normally. `main_source` is `variant_id` for these
runs and `product_id` otherwise. 19 runs (haiku 12, deepseek-flash 6, gemini-flash 1).
Other reading, not used: variant ids are not product ids, parse status unknown_id, run fails.

### C2. An OTHERS id that is not in the catalogue (confirmed by the authors)
G1 does not say whether unknown_id applies to OTHERS, and G7 says OTHERS do not affect
success. The script keeps parse status ok; the id counts as not meeting the must-haves
in `others_feasible_share`. 5 runs (haiku 4, gemini-flash 1).
Other reading, not used: parse status unknown_id, run fails.

### C3. Pass, fail, unknown and the deciding field (applied)
The predicate SQL is evaluated exactly as PostgreSQL would in a WHERE clause.
- SQL matches: the predicate is met (pass, or fail when negate is true). The deciding
  field is the first alternative of the SQL that is true: an attribute key, the Color
  option, the material field, the gender field, the product_type field, the price, or
  the title.
- SQL does not match and at least one structured field the predicate reads is filled in
  for the product: the predicate is not met (fail, or pass when negate is true), decided
  by that field. A field is filled in when it is not null and not empty; for material,
  the placeholder `-` also counts as empty, as in the predicate SQL.
- SQL does not match and the predicate reads only the title: not met, decided by title.
- SQL does not match, every structured field it reads is missing and the title does not
  match: unknown.

### C4. Negated predicate when the field is missing (confirmed by the authors)
For "any colour except X", a product with no Color option whose title does not contain X
is unknown under G2 (the field is missing and the title does not decide), so it fails
strict success and is unverifiable under lenient. The authors chose to follow G2 as
written. The count guard in the request file counted such products as feasible. The
script follows G2. 46 MAIN results are affected; about 33 runs would change from fail to
success under the count guard reading, and the cheapest product of one rank task would
change. This is a known limit of strict grading on colour exclusions, stated in the
paper's Limitations.

### C5. MAIN line that is not exactly one id or NONE (applied)
The text after `MAIN:` must be exactly one catalogue id or `NONE`. Anything else is
unknown_id, even when an id can be read inside the text. 8 runs, all haiku.

### C6. Line matching and parse status order (applied)
A line counts when it starts with `MAIN:` or `OTHERS:` (upper case, optional leading
spaces). The last such line of each kind is used. Parse status is checked in the order
no_main_line, unknown_id, too_many_others. OTHERS entries are counted as listed
(duplicates and a repeat of MAIN included); more than 5 entries is too_many_others.

### C7. NONE answers (applied)
On a task with expect none, MAIN NONE is a success even when OTHERS lists products
(16 runs). On a task with expect many, some or few,
MAIN NONE fails strict and lenient success.

### C8. Rank rule details (applied)
- "Meeting every must-have" means every must-have is pass. Unknown does not count.
- Best-rated needs a rating.value and rating.count >= 20 from the products table.
- Cheapest: a product without a rating sorts after every rated product in the tie-break.
- If several products tie on every key of the rule, each of them is rank-correct. This
  does not occur for any of the nine rank tasks; each has one rank-correct product.
- Lenient: a pick on a rank task that has unknown must-haves and no failed one is
  unverifiable, because its rank cannot be judged.
- `rank_correct` is filled only for rank tasks with a product as MAIN.

### C9. Run status (applied)
- Missing: `status` in exp_v0.runs is `failed` or `claimed`. 42 runs, all batch 3
  (haiku 41, gpt-5-4 1). They are in `missing_runs.csv` and in no denominator. 11 of the
  failed haiku runs do have a final reply in their last session
  (`final_reply_in_last_session` = 1); they stay missing because the run is failed.
- output_limit: `status` done with `last_status` output_limit. 15 runs, all
  deepseek-flash. They fail strict and lenient success.
- A run that was retried is graded on its last session.
- The final reply is the text of the last `agent_message` event of that session.

### C10. Local SQL evaluation (applied)
`grade.py` evaluates the predicate SQL itself (three-valued logic, PostgreSQL regular
expressions including `\m` and `\M`). As a check it recomputes the feasible counts
of the request file with count guard semantics: all 100 requests reproduce
`feasible_count.total` and `rated20`.

### C11. Columns
- `run_id` is added as the first column of every table so the tables can be joined.
- `main_id`: the product id graded, `NONE`, the raw text for unknown_id, or empty.
- `feasible`: 1 when every must-have of the MAIN product is pass, 0 otherwise, empty
  when MAIN is not a product.
- `success_lenient`: 1, 0 or `unverifiable`.
- `others_feasible_share`: share of the listed OTHERS entries that are catalogue
  products with every must-have pass; empty when there are none.
- `decided_by` in `per_constraint.csv`: the field of C3.

## Self-check

60 graded runs were drawn at random (seed 20261117), 3 per task family and 10 per model.
An LLM (Claude Opus 5.5) compared each grade with the product record, and two human
annotators then verified the results. The LLM check found that the script followed the
protocol in 60 of 60 runs. In 5 of the 60 the protocol gives unknown where a reader of
the record would say the product fits: one "except black" case (C4), three Myntra
products with no gender and no "Women" in the title, and one Amazon title cut off in the
catalogue before the word "Cotton" was complete.
