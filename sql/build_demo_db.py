# -*- coding: utf-8 -*-
"""Build persistent SQLite files so they can be opened in DB Browser.

Usage (from code\\sql):
    python build_demo_db.py            # all eight: two datasets x four modes
    python build_demo_db.py --ds fixed32 --n 4000 --mode headtail

The files land in code\\sql\\dbs\\ and are NOT produced by btree_sqlite.py,
which uses temporary databases and deletes them after the run.
"""

import argparse
import sqlite3
from pathlib import Path

import btree_sqlite as bt

HERE = Path(__file__).parent
DBDIR = HERE / "dbs"


def build(ds, n, mode):
    keys = bt.gen_fixed(n, seed=11 + n) if ds == "fixed32" else bt.gen_variable(n)
    out = DBDIR / ("%s-%d_%s.db" % (ds, n, mode))
    tree = bt.SqlTree(out, mode)
    for rid, k in enumerate(keys):
        tree.insert(k, rid)
    st = tree.stats()
    st["db_bytes"] = tree.db_bytes()
    tree.close()
    db = sqlite3.connect(str(out))
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    psize = db.execute("PRAGMA page_size").fetchone()[0]
    db.close()
    return out, st, pages, psize


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ds", default="all", choices=["all", "fixed32", "urlvar"])
    ap.add_argument("--n", type=int, default=0, help="0 = use the report scale")
    ap.add_argument("--mode", default="all", choices=["all"] + list(bt.MODES))
    args = ap.parse_args()

    DBDIR.mkdir(exist_ok=True)
    jobs = []
    for ds, n in (("fixed32", 4000), ("urlvar", 2000)):
        if args.ds not in ("all", ds):
            continue
        for mode in bt.MODES:
            if args.mode not in ("all", mode):
                continue
            jobs.append((ds, args.n or n, mode))

    print(f"{'file':<34}{'h':>3}{'fan':>7}{'nodes':>7}{'logical':>10}{'pages':>7}{'bytes':>9}")
    for ds, n, mode in jobs:
        out, st, pages, psize = build(ds, n, mode)
        print(f"{out.name:<34}{st['height']:>3}{st['fanout']:>7}{st['nodes']:>7}"
              f"{st['logical_bytes']:>10}{pages:>7}{st['db_bytes']:>9}")
    print("\npage_size =", psize, "| folder:", DBDIR)


if __name__ == "__main__":
    main()
