# DSC5003 Track 2 — Revisiting B-tree Compression (reproduction)

Reproduction of Gao, Ballijepalli & Wang, *Revisiting B-tree Compression: An
Experimental Study* (Proc. ACM Manag. Data 2(3), Article 169, SIGMOD 2024,
DOI 10.1145/3654972).

The repository contains two independent implementations of the same experiment:

| Edition | What it is | Where |
|---|---|---|
| Python 3.13 | byte-level, page-based B+ tree in a raw page file, compiled-style page format | `python/btree_compression.ipynb` (main), `python/btree_compression.py` (same code as a script) |
| SQL | the same tree stored as relational tables (`node` = one page, `entry` = one slot), every tree operation issued as SQL against SQLite | `sql/btree_sqlite.py`, `sql/schema.sql` |

Scope reproduced: **baseline, Tail, Head, Head+Tail**. DB2, WiredTiger, MyISAM
and PostgreSQL/PostgreSQL-style prefix search are *not* reproduced: they are
closed or C-only systems whose page layout cannot be replaced, and the proposal
does not commit to them. SQLite is used as (a) the correctness oracle and (b)
the uncompressed reference, never as a host for the compressed variants, because
its B+ tree page format is fixed.

## Layout

```
code/
├── README.md
├── requirements.txt
├── python/
│   ├── btree_compression.ipynb   # implementation + experiments (sections 5.x, 6.x)
│   ├── btree_compression.py      # identical code, runnable as a script
│   └── results/                  # CSV + five figures, produced by the run
└── sql/
    ├── schema.sql                # node / entry / flat tables
    ├── btree_sqlite.py           # SQL implementation, benchmark, oracle
    └── results/                  # CSV per dataset
```

## Environment

```bash
pip install -r requirements.txt
```

Tested with CPython 3.13.18 and 3.14.6 (Anaconda kernel) on Windows 11,
matplotlib 3.11.x, SQLite 3.x (stdlib `sqlite3`).

## How to run

Python edition, interactive (recommended for the demo video):

```bash
jupyter notebook python/btree_compression.ipynb      # Run All, top to bottom
```

Python edition, headless (regenerates `python/results/`):

```bash
cd python && python btree_compression.py
```

SQL edition:

```bash
cd sql
python btree_sqlite.py --n 4000  --ds fixed32 --out results/sql_fixed32.csv
python btree_sqlite.py --n 2000  --ds urlvar   --out results/sql_urlvar.csv
```

Runtime: the Python run is about three minutes (12 configurations, three
datasets); the SQL run is about one minute per dataset.

## Design

**Page format (Python).** 512 B pages by default — the paper's in-memory
configuration; set `PAGE_SIZE = 4096` in the first code cell for the 4 KB disk
configuration. Header 16 B (flags, prefix length, entry count, data start,
level, next leaf / right child), 2 B per slot, one shared prefix per page,
entries `key_len (2 B) | suffix | ptr (4 B)` growing downward from the page end.
A node splits when its encoded size no longer fits the page, so "shorter keys =
more entries per page" is enforced by the byte budget rather than by a key
counter.

**Interfaces.** All four configurations share one structure code path:

```python
encode/decode  -> build_page / parse_page        # compression happens here
split_key      -> BTree.choose_separator(left_max, right_min)
search/insert  -> BTree.search / BTree.insert
```

* `choose_separator` returns `right_min` (baseline, Head) or the shortest string
in `(left_max, right_min]` (Tail, Head+Tail).
* Head stores `prefix = lcp(first_key, last_key)` of the page and keeps suffixes;
  because the prefix is recomputed on every write, no entry ever needs the
  parent's bounds.
* Internal splits push the middle separator up unchanged; the new separator
  (the only place compression can act) is created on the leaf split, where both
  boundary keys are known.

**Correctness.** Every configuration is compared with SQLite on 1 000–2 000
point queries and 30–50 range queries, plus a structural check (leaves on one
level, sorted pages, unbroken leaf chain, no cycle). All 12 configurations
report 0 mismatches.

## Results (Python edition, `python/results/python_results.csv`)

| Dataset | Mode | Height | Fanout | File bytes | Ratio | Page reads / query |
|---|---|---|---|---|---|---|
| fixed32-5k | none | 4 | 9.11 | 341,504 | 1.000 | 0.76 |
| fixed32-5k | tail | 3 | 33.06 | 305,664 | 1.117 | 0.62 |
| fixed32-5k | head | 4 | 9.27 | 314,368 | 1.086 | 0.71 |
| fixed32-5k | head+tail | 3 | 33.18 | 289,792 | 1.178 | 0.59 |
| fixed32-20k | none | 5 | 9.22 | 1,351,680 | 1.000 | 1.57 |
| fixed32-20k | tail | 4 | 29.86 | 1,239,552 | 1.090 | 1.02 |
| fixed32-20k | head | 5 | 9.60 | 1,244,672 | 1.086 | 1.50 |
| fixed32-20k | head+tail | 4 | 32.17 | 1,154,048 | 1.171 | 0.98 |
| urlvar-8k | none | 5 | 7.21 | 724,992 | 1.000 | 1.35 |
| urlvar-8k | tail | 4 | 11.67 | 681,984 | 1.063 | 1.08 |
| urlvar-8k | head | 4 | 9.09 | 419,840 | 1.727 | 0.85 |
| urlvar-8k | head+tail | 4 | 16.59 | 391,680 | 1.851 | 0.73 |

SQL edition (`sql/results/`), logical bytes, node budget 512 B:

| Dataset | Mode | Height | Fanout | Logical bytes | Ratio |
|---|---|---|---|---|---|
| fixed32-4k | none | 4 | 9.72 | 188,800 | 1.000 |
| fixed32-4k | tail | 3 | 28.94 | 175,122 | 1.078 |
| fixed32-4k | head | 4 | 9.35 | 181,831 | 1.038 |
| fixed32-4k | head+tail | 3 | 28.71 | 167,592 | 1.127 |
| urlvar-2k | none | 4 | 7.91 | 123,651 | 1.000 |
| urlvar-2k | tail | 4 | 11.59 | 117,368 | 1.054 |
| urlvar-2k | head | 4 | 8.37 | 77,996 | 1.585 |
| urlvar-2k | head+tail | 3 | 15.85 | 71,615 | 1.727 |

## What the numbers say

1. **Space and tree shape reproduce.** Fanout grows by roughly 3x under Tail
   (short separators in internal pages), the height drops by one level in
   almost every configuration, and Head+Tail is always the smallest tree.
2. **Head only pays off when keys share prefixes.** On random 32 B keys it
   earns 1.04–1.09; on URL-like keys it earns 1.59–1.73, and it is the variant
   that makes Head+Tail beat plain Tail by a wide margin. This is the same
   distribution dependence the paper reports.
3. **The CPU advantage does not reproduce in Python.** The paper measures
   +40.7% point-query throughput for Head+Tail. Here the heavier variants are
   *slower*, because decoding cost grows with the number of entries per page and
   Tail makes internal pages wide (33 separators instead of 9). Fewer levels and
   fewer page reads are real (0.76 -> 0.59 reads per query) but they are paid
   back in interpreter work. The honest claim is: *space and height yes,
   latency no, and we can explain why*.

## Mapping to the report

| Report section | Where in the code |
|---|---|
| 4 Technical design | page format and the three interfaces |
| 5.1 Modules | `Pager`, `build_page`, `parse_page`, `BTree.*`, `oracle_check` |
| 5.2 Page encoding / buffer pool | `Pager`, `build_page`, `parse_page` |
| 5.3 Search | `BTree._descend`, `BTree.search`, `BTree.scan` |
| 5.4 Insert / split | `BTree.insert`, `BTree.split_leaf` |
| 5.5 Compression | `BTree.choose_separator`, page prefix in `BTree.store` |
| 5.6 Validation | `oracle_check`, `structural_check` |
| 5.7 SQLite edition | `sql/btree_sqlite.py`, `sql/schema.sql` |
| 6.1–6.2 Setup | `gen_fixed`, `gen_variable`, `run_one` |
| 6.3 Results | batch cell + `results/python_results.csv` |
| 6.4 Figures | figure cell + `results/fig1..fig5.png` |
| 7 Challenges | the three points above, plus SQLite's fixed page format |

## Known limitations

* Python throughput is 10^4 inserts/s and 10^3–10^4 queries/s; absolute numbers
  are not comparable with the paper's C++ Mops. Only relative trends are used.
* Scale is 5k–20k keys instead of 60M (TPC-H): the page-rewrite path is
  O(entries) per insert and does not survive 10^8 keys in pure Python.
* Inserts rebuild the whole page (copy-on-write), so the write amplification
  measured here is a property of the implementation, not of B+ trees in general.
* REPEATS = 1 by default; set `REPEATS = 3` in the config cell before quoting
  final numbers in the report.
