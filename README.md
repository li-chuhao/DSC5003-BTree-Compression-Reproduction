# DSC5003 Track 2: B-tree compression reproduction

Code for the Track 2 reproduction of Gao, Ballijepalli and Wang, *Revisiting
B-tree Compression: An Experimental Study* (SIGMOD 2024).

## Structure

```
.
├── README.md
├── requirements.txt
├── .gitignore
├── python/
│   ├── btree_compression.ipynb   # byte-level B+ tree, experiments, figures
│   ├── btree_compression.py      # same code as a script
│   └── results/                  # python_results.csv, fig1..fig5.png (written by the run)
├── sql/
│   ├── schema.sql                # node / entry tables
│   ├── btree_sqlite.py           # SQL implementation, benchmark, correctness check
│   ├── build_demo_db.py          # builds the eight single-configuration databases
│   ├── make_submission_db.py     # merges them into the one-file package
│   ├── inspect_queries.sql       # queries used while checking the trees
│   ├── dbs/                      # eight databases, one per configuration
│   ├── results/                  # sql_fixed32.csv, sql_urlvar.csv, sql_results.csv
│   └── sqlite-reproduction/      # one file to open in DB Browser, no Python needed
│       ├── btree-compression.db
│       ├── reproduce.sql
│       └── README.md
└── assets/
    └── page_layout.png           # drawing of the 512 B page format
```

## Dependencies

```bash
pip install -r requirements.txt
```

`requirements.txt`: matplotlib, notebook, jupyterlab. Python 3.11 or newer;
tested with CPython 3.13.18 and 3.14.6 (Anaconda) on Windows 11. The SQL
edition needs only the standard `sqlite3` module.

## How to run

Python edition, interactive:

```bash
jupyter notebook python/btree_compression.ipynb      # Run All, top to bottom
```

Python edition, headless (rewrites `python/results/`):

```bash
cd python && python btree_compression.py
```

SQL edition:

```bash
cd sql
python btree_sqlite.py --n 4000 --ds fixed32 --out results/sql_fixed32.csv
python btree_sqlite.py --n 2000 --ds urlvar  --out results/sql_urlvar.csv
```

Rebuild the SQL databases and the package (optional, both are committed):

```bash
cd sql
python build_demo_db.py        # eight databases, about three minutes
python make_submission_db.py   # merges them into sql/sqlite-reproduction/
```

To read the stored trees without Python, open
`sql/sqlite-reproduction/btree-compression.db` in DB Browser for SQLite; the
steps are in `sql/sqlite-reproduction/README.md`.
