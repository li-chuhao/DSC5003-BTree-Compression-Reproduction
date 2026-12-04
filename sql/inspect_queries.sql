-- DSC5003 Track 2 — SQLite 版核对查询
-- 在 DB Browser for SQLite 的 “Execute SQL” 标签里逐段粘贴执行（每段用 Ctrl+Return 运行）。
-- 打开哪个 .db，前 6 条就在查哪个 .db 的那个模式。

-- Q1 文件字节 = 页数 × 页大小（对应 CSV 的 db_bytes）
PRAGMA page_count;
PRAGMA page_size;

-- Q2 逻辑字节（对应 CSV 的 logical_bytes；页头 20 B + 2 B 槽 + 前缀 + 每条 2 B 长度 + 后缀 + 4 B 指针）
SELECT SUM(20 + 2 * cnt + prefix_len + suf) AS logical_bytes
FROM (
    SELECT n.page_id, n.prefix_len, COUNT(*) AS cnt,
           SUM(2 + LENGTH(e.key_suffix) + 4) AS suf
    FROM node n
    JOIN entry e ON e.page_id = n.page_id
    GROUP BY n.page_id, n.prefix_len
);

-- Q3 树高、总页数、叶页数（对应 CSV 的 height / nodes / leaves）
SELECT MAX(level) + 1 AS height,
       COUNT(*)      AS nodes,
       SUM(is_leaf)  AS leaves
FROM node;

-- Q4 扇出：内部页的子指针数 = 该页槽数 + 1（对应 CSV 的 fanout）
SELECT ROUND(AVG(c), 2) AS fanout
FROM (
    SELECT page_id, COUNT(*) + 1 AS c
    FROM entry
    WHERE page_id IN (SELECT page_id FROM node WHERE is_leaf = 0)
    GROUP BY page_id
);

-- Q5 哪些页存了前缀、前缀多长（Head 压缩的直接证据）
SELECT page_id, is_leaf, level, prefix_len, prefix
FROM node
ORDER BY prefix_len DESC
LIMIT 5;

-- Q6 某一页的槽：看 suffix 到底有多短（把 3 换成 Q5 里查到的 page_id）
SELECT slot, key_suffix, ptr
FROM entry
WHERE page_id = 3
ORDER BY slot
LIMIT 10;

-- Q7 跨库算压缩率：在 headtail 库上执行，挂上同数据集的基线库
--    路径按需改成你的绝对路径；逻辑率 = 基线逻辑字节 / 当前逻辑字节，文件率同理
ATTACH DATABASE 'D:\Files\000 MSDS\DSC5003\Project\code\sql\dbs\fixed32-4000_none.db' AS base;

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
