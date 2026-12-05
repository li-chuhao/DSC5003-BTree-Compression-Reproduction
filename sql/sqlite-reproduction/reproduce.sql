-- DSC5003 Track 2, SQLite edition: everything recomputed in SQL
-- Open btree-compression.db in DB Browser for SQLite, go to "Execute SQL",
-- and run ONE block at a time (DB Browser only shows the last statement's result).
-- Every block below is a single statement on purpose.
--
-- results / checks / reach are snapshots materialised from the views at build time,
-- so that Browse Data opens them already sorted. The v_* views recompute the same
-- numbers live from the node/entry tables; block 2 is the live version of block 1.

-- ---------------------------------------------------------- 1. Table 9 (snapshot)
SELECT ord, dataset, mode, height, fanout, nodes, leaves, logical_bytes,
       ratio_logical, pages, db_bytes, ratio_file
FROM results;

-- ---------------------------------------------------------- 2. Table 9, recomputed live
SELECT ord, dataset, mode, height, fanout, nodes, leaves, logical_bytes,
       ratio_logical, pages, db_bytes, ratio_file
FROM v_results ORDER BY ord;

-- ---------------------------------------------------------- 3. structure checks: 6 per configuration
SELECT cfg, SUM(status = 'PASS') AS passed, COUNT(*) AS checks
FROM checks GROUP BY cfg ORDER BY cfg;

-- ---------------------------------------------------------- 4. anything that failed (empty = good)
SELECT * FROM checks WHERE status <> 'PASS';

-- ---------------------------------------------------------- 5. no orphan pages
SELECT * FROM reach;

-- ---------------------------------------------------------- 6. Head compression: prefix per mode
SELECT * FROM v_prefix ORDER BY cfg;

-- ---------------------------------------------------------- 7. level distribution of one tree
SELECT * FROM v_levels WHERE cfg = 'f32/headtail';

-- ---------------------------------------------------------- 8. one metric recomputed from raw pages
-- must return 167592 bytes, 489 nodes, height 3
SELECT cfg, SUM(page_bytes) AS logical_bytes, COUNT(*) AS nodes, MAX(level) + 1 AS height
FROM v_page WHERE cfg = 'f32/headtail' GROUP BY cfg;

-- ---------------------------------------------------------- 9. a real search, page by page
SELECT * FROM v_search_path_f32;

-- ---------------------------------------------------------- 10. the rid it returns vs the rid inserted
SELECT * FROM v_search_result;

-- ---------------------------------------------------------- 11. what one leaf page actually stores
SELECT page_id, slot, key_suffix, ptr
FROM f32_headtail_entry WHERE page_id = 69 ORDER BY slot;

-- ---------------------------------------------------------- 12. physical sizes, measured on the 8 standalone files
SELECT c.dataset, c.mode_label, c.source, c.pages, c.db_bytes,
       bb.db_bytes AS baseline_bytes,
       ROUND(bb.db_bytes * 1.0 / c.db_bytes, 3) AS ratio_file
FROM cfg c JOIN cfg bb ON bb.cfg = replace(c.cfg, '/' || c.mode, '/none')
ORDER BY c.ord;

-- ---------------------------------------------------------- 13. the two rows quoted in Section 6.5
SELECT dataset, mode, logical_bytes, ratio_logical, db_bytes, ratio_file
FROM results WHERE mode = 'Head+Tail';
