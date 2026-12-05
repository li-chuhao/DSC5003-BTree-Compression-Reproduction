-- DSC5003 Track 2: queries we used while checking the SQL edition.
-- Paste them one at a time into DB Browser for SQLite, tab "Execute SQL"
-- (Ctrl+Return runs the statement).
-- Q1-Q6 apply to whichever .db is open, so open the mode you want to inspect.

-- Q1 file bytes = page count x page size (equals db_bytes in the CSV)
PRAGMA page_count;
PRAGMA page_size;

-- Q2 logical bytes (equals logical_bytes in the CSV)
-- 20 B page header + 2 B per slot + prefix + (2 B length + suffix + 4 B ptr) per entry
SELECT SUM(20 + 2 * cnt + prefix_len + suf) AS logical_bytes
FROM (
    SELECT n.page_id, n.prefix_len, COUNT(*) AS cnt,
           SUM(2 + LENGTH(e.key_suffix) + 4) AS suf
    FROM node n
    JOIN entry e ON e.page_id = n.page_id
    GROUP BY n.page_id, n.prefix_len
);

-- Q3 height, page count, leaf count (height / nodes / leaves in the CSV)
SELECT MAX(level) + 1 AS height,
       COUNT(*)      AS nodes,
       SUM(is_leaf)  AS leaves
FROM node;

-- Q4 fanout: child pointers in an internal page = slots + 1
SELECT ROUND(AVG(c), 2) AS fanout
FROM (
    SELECT page_id, COUNT(*) + 1 AS c
    FROM entry
    WHERE page_id IN (SELECT page_id FROM node WHERE is_leaf = 0)
    GROUP BY page_id
);

-- Q5 which pages carry a prefix, and how long it is
SELECT page_id, is_leaf, level, prefix_len, prefix
FROM node
ORDER BY prefix_len DESC
LIMIT 5;

-- Q6 slots of one page; change 3 to a page_id from Q5
SELECT slot, key_suffix, ptr
FROM entry
WHERE page_id = 3
ORDER BY slot
LIMIT 10;

-- Q7 cross-database ratio: run it on a headtail database and attach the
-- baseline of the same dataset. The path is relative to sql/, so open this file
-- from there or replace it with a path that works on your machine.
ATTACH DATABASE 'dbs/fixed32-4000_none.db' AS base;

SELECT ROUND((SELECT page_count FROM pragma_page_count('base')) * 1.0
             / (SELECT page_count FROM pragma_page_count('main')), 3) AS ratio_file,
       ROUND((SELECT SUM(20 + 2 * cnt + prefix_len + suf) FROM (
                SELECT n.page_id, n.prefix_len, COUNT(*) AS cnt,
                       SUM(2 + LENGTH(e.key_suffix) + 4) AS suf
                FROM base.node n JOIN base.entry e ON e.page_id = n.page_id
                GROUP BY n.page_id, n.prefix_len)) * 1.0
             / (SELECT SUM(20 + 2 * cnt + prefix_len + suf) FROM (
                SELECT n.page_id, n.prefix_len, COUNT(*) AS cnt,
                       SUM(2 + LENGTH(e.key_suffix) + 4) AS suf
                FROM node n JOIN entry e ON e.page_id = n.page_id
                GROUP BY n.page_id, n.prefix_len)), 3) AS ratio_logical;
