# -*- coding: utf-8 -*-
"""Build one self-contained SQLite file that a grader can open in DB Browser.

Source of truth is the eight standalone databases in sql/dbs/ (each built
by build_demo_db.py, whose page counts are the physical sizes quoted in
Table 9). This script merges them into a single file with prefixed table
names, adds a cfg table, and creates views that recompute every number of
Table 9 plus a set of structural checks.

Output: sql/sqlite-reproduction/btree-compression.db
Usage:  python make_submission_db.py
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent
DBS = HERE / "dbs"
OUTDIR = HERE / "sqlite-reproduction"
OUT = OUTDIR / "btree-compression.db"

CFG = [
    ("f32", "fixed32-4k", "none", "baseline", 4000, 1, "fixed32-4000_none.db"),
    ("f32", "fixed32-4k", "tail", "Tail", 4000, 2, "fixed32-4000_tail.db"),
    ("f32", "fixed32-4k", "head", "Head", 4000, 3, "fixed32-4000_head.db"),
    ("f32", "fixed32-4k", "headtail", "Head+Tail", 4000, 4, "fixed32-4000_headtail.db"),
    ("url", "urlvar-2k", "none", "baseline", 2000, 5, "urlvar-2000_none.db"),
    ("url", "urlvar-2k", "tail", "Tail", 2000, 6, "urlvar-2000_tail.db"),
    ("url", "urlvar-2k", "head", "Head", 2000, 7, "urlvar-2000_head.db"),
    ("url", "urlvar-2k", "headtail", "Head+Tail", 2000, 8, "urlvar-2000_headtail.db"),
]

NODE_DDL = """CREATE TABLE {t}_node (
    page_id INTEGER PRIMARY KEY,
    parent_id INTEGER,
    is_leaf INTEGER NOT NULL,
    level INTEGER NOT NULL,
    next_leaf INTEGER,
    right_child INTEGER,
    prefix_len INTEGER NOT NULL DEFAULT 0,
    prefix TEXT NOT NULL DEFAULT ''
)"""
ENTRY_DDL = """CREATE TABLE {t}_entry (
    page_id INTEGER NOT NULL,
    slot INTEGER NOT NULL,
    key_suffix TEXT NOT NULL,
    ptr INTEGER NOT NULL,
    PRIMARY KEY (page_id, slot)
)"""


def cfg_id(short, mode):
    return short + "/" + mode


def main():
    if not DBS.exists():
        sys.exit("run build_demo_db.py first: %s is missing" % DBS)
    OUTDIR.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()

    bundle = sqlite3.connect(str(OUT))
    bundle.execute("PRAGMA journal_mode = DELETE")
    bundle.execute("PRAGMA page_size = 4096")

    bundle.execute("""CREATE TABLE cfg (
        cfg TEXT PRIMARY KEY, dataset TEXT, mode TEXT, mode_label TEXT,
        n INTEGER, root INTEGER, ord INTEGER, pages INTEGER, db_bytes INTEGER, source TEXT)""")
    bundle.execute("CREATE TABLE demo (ds TEXT PRIMARY KEY, key TEXT, expect_rid INTEGER, note TEXT)")

    for short, dataset, mode, label, n, order, fname in CFG:
        src = DBS / fname
        if not src.exists():
            sys.exit("missing source db: %s" % src)
        s = sqlite3.connect(str(src))
        pages = s.execute("PRAGMA page_count").fetchone()[0]
        psize = s.execute("PRAGMA page_size").fetchone()[0]
        root = s.execute("SELECT value FROM meta WHERE name='root'").fetchone()[0]
        t = "%s_%s" % (short, mode)
        bundle.execute(NODE_DDL.format(t=t))
        bundle.execute(ENTRY_DDL.format(t=t))
        rows = s.execute("SELECT page_id,parent_id,is_leaf,level,next_leaf,right_child,"
                         "prefix_len,prefix FROM node").fetchall()
        bundle.executemany("INSERT INTO %s_node VALUES (?,?,?,?,?,?,?,?)" % t, rows)
        rows = s.execute("SELECT page_id,slot,key_suffix,ptr FROM entry ORDER BY page_id,slot").fetchall()
        bundle.executemany("INSERT INTO %s_entry VALUES (?,?,?,?)" % t, rows)
        s.close()
        bundle.execute("INSERT INTO cfg VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (cfg_id(short, mode), dataset, mode, label, n, root, order,
                        pages, pages * psize, fname))
        print("%-16s pages=%-3d root=%-3d rows=%d" % (t, pages, root, len(rows)))

    # ---------------- demo keys for the search walk ----------------
    sys.path.insert(0, str(HERE))
    import btree_sqlite as bt

    keys_f = bt.gen_fixed(4000, seed=11 + 4000)
    keys_u = bt.gen_variable(2000)
    bundle.execute("INSERT INTO demo VALUES ('f32',?,?,?)", (keys_f[432], 432, "key #432 of fixed32-4000"))
    bundle.execute("INSERT INTO demo VALUES ('url',?,?,?)", (keys_u[777], 777, "key #777 of urlvar-2000"))

    # ---------------- views ----------------
    page_blocks, slot_blocks, child_blocks = [], [], []
    for short, dataset, mode, label, n, order, fname in CFG:
        t = "%s_%s" % (short, mode)
        c = cfg_id(short, mode)
        page_blocks.append("""
SELECT '{c}' AS cfg, n.page_id, n.is_leaf, n.level, n.next_leaf, n.right_child,
       n.prefix_len, n.prefix, COUNT(e.slot) AS n_slots,
       20 + 2 * COUNT(e.slot) + n.prefix_len
            + COALESCE(SUM(2 + LENGTH(e.key_suffix) + 4), 0) AS page_bytes,
       MIN(n.prefix || e.key_suffix) AS min_key,
       MAX(n.prefix || e.key_suffix) AS max_key
FROM {t}_node n LEFT JOIN {t}_entry e ON e.page_id = n.page_id
GROUP BY n.page_id""".format(c=c, t=t))
        slot_blocks.append("""
SELECT '{c}' AS cfg, e.page_id, e.slot, n.prefix || e.key_suffix AS key, e.ptr
FROM {t}_entry e JOIN {t}_node n ON n.page_id = e.page_id""".format(c=c, t=t))
        child_blocks.append("""
SELECT '{c}' AS cfg, n.page_id, e.ptr AS child
FROM {t}_node n JOIN {t}_entry e ON e.page_id = n.page_id WHERE n.is_leaf = 0
UNION ALL
SELECT '{c}', n.page_id, n.right_child FROM {t}_node n WHERE n.is_leaf = 0""".format(c=c, t=t))

    bundle.executescript("""
CREATE VIEW v_page AS %s;
CREATE VIEW v_slot AS %s;
CREATE VIEW v_child AS %s;

CREATE VIEW v_stats AS
SELECT p.cfg, MAX(p.level) + 1 AS height, COUNT(*) AS nodes,
       SUM(p.is_leaf) AS leaves, SUM(p.page_bytes) AS logical_bytes,
       (SELECT ROUND(AVG(q.n_slots + 1), 2) FROM v_page q
        WHERE q.cfg = p.cfg AND q.is_leaf = 0) AS fanout
FROM v_page p GROUP BY p.cfg;

CREATE VIEW v_results AS
SELECT c.ord, c.dataset, c.mode_label AS mode, s.height, s.fanout, s.nodes, s.leaves,
       s.logical_bytes,
       ROUND(b.logical_bytes * 1.0 / s.logical_bytes, 3) AS ratio_logical,
       c.pages, c.db_bytes,
       ROUND(bb.db_bytes * 1.0 / c.db_bytes, 3) AS ratio_file
FROM v_stats s
JOIN cfg c ON c.cfg = s.cfg
JOIN v_stats b ON b.cfg = replace(c.cfg, '/' || c.mode, '/none')
JOIN cfg bb ON bb.cfg = replace(c.cfg, '/' || c.mode, '/none');

CREATE VIEW v_prefix AS
SELECT s.cfg, c.dataset, c.mode_label AS mode,
       MAX(p.prefix_len) AS max_prefix_len,
       (SELECT p2.prefix FROM v_page p2 WHERE p2.cfg = s.cfg
        ORDER BY p2.prefix_len DESC, p2.page_id LIMIT 1) AS example_prefix,
       ROUND(AVG(LENGTH(s.key)), 1) AS avg_key_len,
       ROUND(AVG(LENGTH(s.key) - p.prefix_len), 1) AS avg_stored_suffix,
       ROUND(AVG(p.prefix_len), 1) AS avg_prefix_len
FROM v_slot s
JOIN v_page p ON p.cfg = s.cfg AND p.page_id = s.page_id
JOIN cfg c ON c.cfg = s.cfg
GROUP BY s.cfg;

CREATE VIEW v_levels AS
SELECT cfg, level, is_leaf, COUNT(*) AS pages
FROM v_page GROUP BY cfg, level, is_leaf ORDER BY cfg, level;

CREATE VIEW v_leaf_order AS
SELECT cfg, page_id, min_key, max_key, next_leaf,
       LEAD(page_id) OVER (PARTITION BY cfg ORDER BY min_key) AS expected_next
FROM v_page WHERE is_leaf = 1;
""" % ("\nUNION ALL".join(page_blocks), "\nUNION ALL".join(slot_blocks), "\nUNION ALL".join(child_blocks)))

    checks = """
CREATE VIEW v_sort_violations AS
SELECT a.cfg, COUNT(*) AS violations
FROM v_slot a JOIN v_slot b
  ON b.cfg = a.cfg AND b.page_id = a.page_id AND b.slot = a.slot - 1
WHERE a.key <= b.key
GROUP BY a.cfg;

CREATE VIEW v_checks AS
-- 1. every page fits the 512 B budget
SELECT cfg, 'page_budget_512B' AS check_name,
       CASE WHEN SUM(page_bytes > 512) = 0 THEN 'PASS' ELSE 'FAIL' END AS status,
       'max page = ' || MAX(page_bytes) || ' B, pages over budget = ' || SUM(page_bytes > 512) AS detail
FROM v_page GROUP BY cfg
UNION ALL
-- 2. all leaves on level 0, no internal page on level 0
SELECT cfg, 'leaf_level_uniform',
       CASE WHEN SUM(CASE WHEN is_leaf = 1 AND level <> 0 THEN 1 ELSE 0 END)
                 + SUM(CASE WHEN is_leaf = 0 AND level = 0 THEN 1 ELSE 0 END) = 0
            THEN 'PASS' ELSE 'FAIL' END,
       'height = ' || (MAX(level) + 1)
FROM v_page GROUP BY cfg
UNION ALL
-- 3. no inverted or duplicate key inside a page
SELECT c2.cfg, 'sorted_within_page',
       CASE WHEN COALESCE(v.violations, 0) = 0 THEN 'PASS' ELSE 'FAIL' END,
       'violations = ' || COALESCE(v.violations, 0)
FROM cfg c2 LEFT JOIN v_sort_violations v ON v.cfg = c2.cfg
UNION ALL
-- 4. every key present exactly once
SELECT s.cfg, 'key_count_and_unique',
       CASE WHEN COUNT(*) = MAX(c.n) AND COUNT(DISTINCT s.key) = MAX(c.n)
            THEN 'PASS' ELSE 'FAIL' END,
       COUNT(*) || ' leaf slots vs n = ' || MAX(c.n)
FROM v_slot s JOIN v_page p ON p.cfg = s.cfg AND p.page_id = s.page_id
JOIN cfg c ON c.cfg = s.cfg
WHERE p.is_leaf = 1
GROUP BY s.cfg
UNION ALL
-- 5. prefix_len always equals the stored prefix length
SELECT cfg, 'prefix_len_consistent',
       CASE WHEN SUM(prefix_len <> LENGTH(prefix)) = 0 THEN 'PASS' ELSE 'FAIL' END,
       'pages with prefix = ' || SUM(prefix_len > 0) || ' / ' || COUNT(*)
FROM v_page GROUP BY cfg
UNION ALL
-- 6. leaf chain follows key order and ends with the -1 sentinel
SELECT cfg, 'leaf_chain_in_key_order',
       CASE WHEN SUM(bad) = 0 THEN 'PASS' ELSE 'FAIL' END,
       'broken links = ' || SUM(bad)
FROM (SELECT cfg,
             CASE WHEN next_leaf <> COALESCE(LEAD(page_id) OVER (PARTITION BY cfg ORDER BY min_key), -1)
             THEN 1 ELSE 0 END AS bad
      FROM v_page WHERE is_leaf = 1)
GROUP BY cfg;
"""
    bundle.executescript(checks)

    # reachability needs a recursive CTE -> separate view
    bundle.executescript("""
CREATE VIEW v_reach AS
WITH RECURSIVE walk(cfg, page_id) AS (
    SELECT cfg, root FROM cfg
    UNION ALL
    SELECT w.cfg, ch.child FROM walk w
    JOIN v_child ch ON ch.cfg = w.cfg AND ch.page_id = w.page_id
)
SELECT w.cfg,
       COUNT(DISTINCT w.page_id) AS pages_reachable,
       (SELECT COUNT(*) FROM v_page p WHERE p.cfg = w.cfg) AS pages_total
FROM walk w GROUP BY w.cfg;
""")

    # a real search, executed as SQL: root -> leaf, then the slot lookup
    for ds, ds_label, t in (("f32", "fixed32-4k", "f32_headtail"),
                            ("url", "urlvar-2k", "url_headtail")):
        root = bundle.execute("SELECT root FROM cfg WHERE cfg=?", (ds + "/headtail",)).fetchone()[0]
        bundle.executescript("""
CREATE VIEW v_search_path_{ds} AS
WITH RECURSIVE walk(step, page_id) AS (
    SELECT 0, {root}
    UNION ALL
    SELECT w.step + 1,
           COALESCE(
             (SELECT e.ptr FROM {t}_entry e
              WHERE e.page_id = w.page_id
                AND (SELECT n2.prefix FROM {t}_node n2 WHERE n2.page_id = w.page_id) || e.key_suffix
                    > (SELECT key FROM demo WHERE ds = '{ds}')
              ORDER BY e.slot LIMIT 1),
             (SELECT n3.right_child FROM {t}_node n3 WHERE n3.page_id = w.page_id))
    FROM walk w JOIN {t}_node n ON n.page_id = w.page_id
    WHERE n.is_leaf = 0
)
SELECT w.step, w.page_id, n.level, n.is_leaf,
       (SELECT COUNT(*) FROM {t}_entry e WHERE e.page_id = w.page_id) AS slots,
       (SELECT key FROM demo WHERE ds = '{ds}') AS searched_key
FROM walk w JOIN {t}_node n ON n.page_id = w.page_id
ORDER BY w.step;
""".format(ds=ds, root=root, t=t))

    bundle.executescript("""
CREATE VIEW v_search_result AS
SELECT 'fixed32-4k' AS dataset, (SELECT key FROM demo WHERE ds='f32') AS searched_key,
       (SELECT expect_rid FROM demo WHERE ds='f32') AS expected_rid,
       (SELECT e.ptr FROM f32_headtail_entry e
        WHERE e.page_id = (SELECT page_id FROM v_search_path_f32 ORDER BY step DESC LIMIT 1)
          AND (SELECT n.prefix FROM f32_headtail_node n WHERE n.page_id = e.page_id) || e.key_suffix
              = (SELECT key FROM demo WHERE ds='f32')) AS found_rid
UNION ALL
SELECT 'urlvar-2k', (SELECT key FROM demo WHERE ds='url'),
       (SELECT expect_rid FROM demo WHERE ds='url'),
       (SELECT e.ptr FROM url_headtail_entry e
        WHERE e.page_id = (SELECT page_id FROM v_search_path_url ORDER BY step DESC LIMIT 1)
          AND (SELECT n.prefix FROM url_headtail_node n WHERE n.page_id = e.page_id) || e.key_suffix
              = (SELECT key FROM demo WHERE ds='url'));
""")

    bundle.commit()

    # browse-friendly materialised copies, ordered so the grid opens in Table 9 order
    bundle.executescript("""
DROP TABLE IF EXISTS results;
CREATE TABLE results AS SELECT * FROM v_results ORDER BY ord;
DROP TABLE IF EXISTS checks;
CREATE TABLE checks AS SELECT * FROM v_checks ORDER BY cfg, check_name;
DROP TABLE IF EXISTS reach;
CREATE TABLE reach AS SELECT * FROM v_reach ORDER BY cfg;
""")
    bundle.commit()
    bundle.execute("VACUUM")
    bundle.commit()

    # ---------------- self-verification ----------------
    print("\n--- v_results ---")
    q = "SELECT dataset,mode,height,fanout,nodes,leaves,logical_bytes,ratio_logical,pages,db_bytes,ratio_file FROM v_results ORDER BY ord"
    rows = bundle.execute(q).fetchall()
    for r in rows:
        print("%-11s %-9s h=%d fan=%-6.2f nodes=%-4d logical=%-7d %s file=%-6s"
              % (r[0], r[1], r[2], r[3], r[4], r[6], r[7], r[10]))

    print("\n--- v_checks ---")
    bad = 0
    for r in bundle.execute("SELECT cfg, check_name, status, detail FROM v_checks ORDER BY cfg, check_name"):
        print("%-16s %-24s %s  %s" % r)
        if r[2] != "PASS":
            bad += 1

    print("\n--- v_reach ---")
    for r in bundle.execute("SELECT * FROM v_reach ORDER BY cfg"):
        print(r)
        if r[1] != r[2]:
            bad += 1

    print("\n--- v_prefix ---")
    for r in bundle.execute("SELECT * FROM v_prefix ORDER BY cfg"):
        print(r)

    print("\n--- search walk (fixed32-4k, Head+Tail) ---")
    for r in bundle.execute("SELECT step, page_id, level, is_leaf, slots FROM v_search_path_f32"):
        print(r)
    print("\n--- search walk (urlvar-2k, Head+Tail) ---")
    for r in bundle.execute("SELECT step, page_id, level, is_leaf, slots FROM v_search_path_url"):
        print(r)
    print("\n--- v_search_result ---")
    for r in bundle.execute("SELECT * FROM v_search_result"):
        print(r)
        if r[3] != r[2]:
            bad += 1
            print("  !! rid mismatch")

    print("\nbundle pages:", bundle.execute("PRAGMA page_count").fetchone()[0],
          "size:", OUT.stat().st_size)
    bundle.close()
    print("\nFAILED CHECKS:", bad)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
