-- Logical B+ tree stored as relational tables.
-- Each row in `node` is one page; each row in `entry` is one slot.
-- The page budget (NODE_BUDGET bytes) is enforced in Python, because SQL
-- cannot change the physical format of SQLite's own B+ tree.

PRAGMA page_size = 4096;
PRAGMA journal_mode = OFF;
PRAGMA synchronous = OFF;

CREATE TABLE meta (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);

CREATE TABLE node (
    page_id     INTEGER PRIMARY KEY,
    parent_id   INTEGER,
    is_leaf     INTEGER NOT NULL,
    level       INTEGER NOT NULL,
    next_leaf   INTEGER,
    right_child INTEGER,
    prefix_len  INTEGER NOT NULL DEFAULT 0,
    prefix      TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE entry (
    page_id    INTEGER NOT NULL,
    slot       INTEGER NOT NULL,
    key_suffix TEXT    NOT NULL,
    ptr        INTEGER NOT NULL,
    PRIMARY KEY (page_id, slot)
);

-- Uncompressed reference tree: SQLite's own B+ tree, used as the oracle and
-- as the size baseline. Its page format cannot be modified.
CREATE TABLE flat (
    key TEXT PRIMARY KEY,
    rid INTEGER NOT NULL
) WITHOUT ROWID;

CREATE INDEX idx_flat_rid ON flat (rid);
