# Opening the reproduction in DB Browser for SQLite (no Python)

`btree-compression.db` holds eight built trees: two datasets (fixed32-4k,
urlvar-2k) times four modes (baseline, Tail, Head, Head+Tail). One row of
`node` is one page, one row of `entry` is one slot. Every number in the result
table is computed by SQL from these two tables.

## How to open

1. Start DB Browser for SQLite (checked with 3.13.1).
2. **File → Open Database** (Ctrl+O), choose `btree-compression.db`.
3. Switch to **Browse Data** and pick `results` in the `Table:` box.

## How to run the queries

Go to **Execute SQL** and open `reproduce.sql` with **File → Open SQL File**.
Run it one block at a time, because DB Browser only shows the result of the last
statement. The blocks are: the result table as stored, the same table
recomputed live, the six structural checks per configuration, the list of
failures, reachable pages, prefix statistics, level distribution, one recomputed
metric, one search walk, the rid it finds, the contents of one page, the
physical size, and the two ratios.

To see a single page: **Browse Data**, table `f32_headtail_entry`, filter
`page_id = 69`. The seven rows are the stored suffixes; the prefix is in
`f32_headtail_node` at the same `page_id`. Prefix plus suffix is the original
key.

## Object list

| Object | Type | Content |
|---|---|---|
| `results` | table | 8 rows, snapshot of the result table |
| `v_results` | view | the same 8 rows, recomputed on every query |
| `checks` | table | 8 configurations x 6 structural checks, 48 rows |
| `v_checks` | view | same, recomputed |
| `reach` / `v_reach` | table / view | pages reachable from the root vs. total pages |
| `v_prefix` | view | longest prefix, example prefix, mean key length, mean stored suffix per mode |
| `v_levels` | view | pages per level |
| `v_search_path_f32` | view | the three pages a lookup walks in the fixed32 Head+Tail tree |
| `v_search_path_url` | view | same for the URL dataset |
| `v_search_result` | view | rid found vs. rid inserted |
| `page` / `v_page` | view | bytes, slots and min/max key of every page |
| `cfg` | table | size, root page, page count, file bytes and source file of each configuration |
| `demo` | table | the two queried keys and their rids |

## Before you rebuild

`python build_demo_db.py` and `python make_submission_db.py`, run from `sql/`,
regenerate `sql/dbs/` and this file. Both are committed, so rebuilding is only
needed to check that they can be regenerated. While browsing, do not press
**Write Changes** and do not run `VACUUM` on this file; either one rewrites
`page_count`.
