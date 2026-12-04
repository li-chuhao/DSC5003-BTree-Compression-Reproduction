# -*- coding: utf-8 -*-
"""Track 2 reproduction, SQLite edition.

The B+ tree is stored in relational tables (node = one page, entry = one
slot), and every tree operation is issued as SQL. The three compression
variants are modelled exactly as in the Python edition:

* Tail  - the separator promoted on a leaf split is shortened to the shortest
          string that still separates the two halves.
* Head  - every page stores one shared prefix plus suffixes.
* Head+Tail - both.

SQLite's own B+ tree (`flat`, WITHOUT ROWID) cannot be encoded differently, so
it is used only as (a) the correctness oracle and (b) the uncompressed size
baseline. The node budget below is the logical page size we are simulating.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import sqlite3
import statistics
import time
from pathlib import Path

NODE_BUDGET = 512          # logical page size, same as the Python edition
HEADER = 20
SLOT = 2                   # 2 B per slot
PTR = 4                    # 4 B pointer per entry
KLEN = 2                   # 2 B key-length field per entry
NONE = -1
MODES = ("none", "tail", "head", "headtail")


def lcp(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


class SqlTree:
    def __init__(self, path, mode="none", budget=NODE_BUDGET, radius=0.25):
        assert mode in MODES
        self.path = Path(path)
        if self.path.exists():
            self.path.unlink()
        self.mode = mode
        self.budget = budget
        self.radius = radius
        self.db = sqlite3.connect(str(self.path))
        self.db.executescript((Path(__file__).parent / "schema.sql").read_text(encoding="utf-8"))
        self.page_reads = 0
        self.db.execute("INSERT INTO meta VALUES ('next_pid', 1)")
        self.db.execute("INSERT INTO meta VALUES ('root', 0)")
        self._store(0, 1, 0, NONE, NONE, [], [], "")
        self.db.commit()

    # ------------------------------------------------------------------ io
    @property
    def head_on(self):
        return self.mode in ("head", "headtail")

    @property
    def tail_on(self):
        return self.mode in ("tail", "headtail")

    def _root(self):
        return self.db.execute("SELECT value FROM meta WHERE name='root'").fetchone()[0]

    def _load(self, pid):
        row = self.db.execute(
            "SELECT level, is_leaf, next_leaf, right_child, prefix FROM node WHERE page_id=?",
            (pid,)).fetchone()
        self.page_reads += 1
        level, is_leaf, next_leaf, right_child, prefix = row
        keys, ptrs = [], []
        for suf, ptr in self.db.execute(
                "SELECT key_suffix, ptr FROM entry WHERE page_id=? ORDER BY slot", (pid,)):
            keys.append(prefix + suf)
            ptrs.append(ptr)
        return {"pid": pid, "level": level, "is_leaf": bool(is_leaf),
                "next_leaf": next_leaf, "right_child": right_child,
                "prefix": prefix, "keys": keys, "ptrs": ptrs}

    def _node_bytes(self, keys, prefix):
        return HEADER + SLOT * len(keys) + len(prefix) + sum(
            KLEN + len(k) - len(prefix) + PTR for k in keys)

    def _store(self, pid, is_leaf, level, next_leaf, right_child, keys, ptrs, prefix=None):
        """Rewrite one page. Returns False when it does not fit the budget."""
        if self.head_on and len(keys) >= 2:
            prefix = lcp(keys[0], keys[-1])
        elif prefix is None:
            prefix = ""
        if self._node_bytes(keys, prefix) > self.budget:
            return False
        self.db.execute("DELETE FROM entry WHERE page_id=?", (pid,))
        self.db.executemany(
            "INSERT INTO entry (page_id, slot, key_suffix, ptr) VALUES (?,?,?,?)",
            [(pid, i, k[len(prefix):], p) for i, (k, p) in enumerate(zip(keys, ptrs))])
        self.db.execute(
            """INSERT INTO node (page_id, is_leaf, level, next_leaf, right_child, prefix_len, prefix)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(page_id) DO UPDATE SET
                 is_leaf=excluded.is_leaf, level=excluded.level,
                 next_leaf=excluded.next_leaf, right_child=excluded.right_child,
                 prefix_len=excluded.prefix_len, prefix=excluded.prefix""",
            (pid, int(is_leaf), level, next_leaf, right_child, len(prefix), prefix))
        return True

    def _alloc(self):
        pid = self.db.execute("SELECT value FROM meta WHERE name='next_pid'").fetchone()[0]
        self.db.execute("UPDATE meta SET value=? WHERE name='next_pid'", (pid + 1,))
        return pid

    def _set_root(self, pid):
        self.db.execute("UPDATE meta SET value=? WHERE name='root'", (pid,))

    # --------------------------------------------------------------- search
    def _descend(self, key):
        path = []
        pid = self._root()
        while True:
            node = self._load(pid)
            if node["is_leaf"]:
                return node, path
            i = bisect.bisect_right(node["keys"], key)
            path.append((pid, i))
            pid = node["right_child"] if i == len(node["keys"]) else node["ptrs"][i]

    def search(self, key):
        node, _ = self._descend(key)
        i = bisect.bisect_left(node["keys"], key)
        if i < len(node["keys"]) and node["keys"][i] == key:
            return node["ptrs"][i]
        return None

    def scan(self, lo, hi):
        pid = self._root()
        while True:
            node = self._load(pid)
            if node["is_leaf"]:
                break
            i = bisect.bisect_right(node["keys"], lo)
            pid = node["right_child"] if i == len(node["keys"]) else node["ptrs"][i]
        out = []
        while pid != NONE:
            node = self._load(pid)
            for k, p in zip(node["keys"], node["ptrs"]):
                if k < lo:
                    continue
                if k > hi:
                    return out
                out.append((k, p))
            pid = node["next_leaf"]
        return out

    # --------------------------------------------------------------- insert
    def choose_separator(self, left_max, right_min):
        if not self.tail_on:
            return right_min
        cut = lcp(left_max, right_min)
        if len(cut) < len(right_min):
            return cut + right_min[len(cut):len(cut) + 1]
        return right_min

    def _split_leaf(self, keys, ptrs):
        n = len(keys)
        lo = max(1, int(round(n * (0.5 - self.radius))))
        hi = min(n - 1, int(round(n * (0.5 + self.radius))))
        best = None
        for m in range(lo, hi + 1):
            sep = self.choose_separator(keys[m - 1], keys[m])
            lp = lcp(keys[0], keys[m - 1]) if self.head_on and m >= 2 else ""
            rp = lcp(keys[m], keys[-1]) if self.head_on and n - m >= 2 else ""
            size = self._node_bytes(keys[:m], lp) + self._node_bytes(keys[m:], rp) + len(sep)
            score = (abs((n - m) - m), size)
            if best is None or score < best[0]:
                best = (score, m, sep)
        m = best[1]
        return m, best[2]

    def insert(self, key, rid):
        node, path = self._descend(key)
        keys, ptrs = list(node["keys"]), list(node["ptrs"])
        i = bisect.bisect_left(keys, key)
        if i < len(keys) and keys[i] == key:
            return False
        keys.insert(i, key)
        ptrs.insert(i, rid)
        if self._store(node["pid"], node["is_leaf"], node["level"], node["next_leaf"],
                       node["right_child"], keys, ptrs):
            return True

        m, sep = self._split_leaf(keys, ptrs)
        right_pid = self._alloc()
        assert self._store(node["pid"], True, node["level"], right_pid, NONE,
                           keys[:m], ptrs[:m])
        assert self._store(right_pid, True, node["level"], node["next_leaf"], NONE,
                           keys[m:], ptrs[m:])

        cur_pid, new_pid, up_key = node["pid"], right_pid, sep
        while path:
            parent_pid, idx = path.pop()
            pnode = self._load(parent_pid)
            pkeys = list(pnode["keys"])
            pch = list(pnode["ptrs"]) + ([pnode["right_child"]] if not pnode["is_leaf"] else [])
            pkeys.insert(idx, up_key)
            pch.insert(idx + 1, new_pid)
            if self._store(parent_pid, False, pnode["level"], NONE, pch[-1],
                           pkeys, pch[:-1]):
                return True
            n = len(pkeys)
            m = max(1, n // 2)
            promoted = pkeys[m]
            new_right = self._alloc()
            assert self._store(parent_pid, False, pnode["level"], NONE, pch[m],
                               pkeys[:m], pch[:m])
            assert self._store(new_right, False, pnode["level"], NONE, pch[-1],
                               pkeys[m + 1:], pch[m + 1:-1])
            cur_pid, new_pid, up_key = parent_pid, new_right, promoted

        new_root = self._alloc()
        level = self._load(cur_pid)["level"] + 1
        assert self._store(new_root, False, level, NONE, new_pid, [up_key], [cur_pid])
        self._set_root(new_root)
        return True

    # ---------------------------------------------------------------- stats
    def walk(self):
        order, queue, seen = [], [self._root()], set()
        while queue:
            pid = queue.pop(0)
            if pid in seen:
                raise RuntimeError("cycle in tree")
            seen.add(pid)
            node = self._load(pid)
            order.append(node)
            if not node["is_leaf"]:
                queue.extend(node["ptrs"] + [node["right_child"]])
        return order

    def stats(self):
        order = self.walk()
        leaves = [n for n in order if n["is_leaf"]]
        internals = [n for n in order if not n["is_leaf"]]
        fanout = (sum(len(n["ptrs"]) + 1 for n in internals) / len(internals)) if internals else 0.0
        logical = sum(self._node_bytes(n["keys"], n["prefix"]) for n in order)
        suffix = self.db.execute(
            "SELECT SUM(length(key_suffix)) FROM entry").fetchone()[0] or 0
        return {
            "height": max(n["level"] for n in order) + 1,
            "fanout": round(fanout, 2),
            "nodes": len(order),
            "leaves": len(leaves),
            "internals": len(internals),
            "logical_bytes": logical,
            "suffix_bytes": suffix,
            "entries": len(order) and self.db.execute("SELECT COUNT(*) FROM entry").fetchone()[0],
        }

    def db_bytes(self):
        self.db.commit()
        self.db.execute("VACUUM")
        pages = self.db.execute("PRAGMA page_count").fetchone()[0]
        size = self.db.execute("PRAGMA page_size").fetchone()[0]
        return pages * size

    def close(self):
        self.db.commit()
        self.db.close()


def gen_fixed(n, key_len=32, alphabet=10, seed=1):
    import random
    rnd = random.Random(seed)
    chars = "0123456789abcdefghij"[0:alphabet]
    seen, keys = set(), []
    while len(keys) < n:
        s = "".join(rnd.choice(chars) for _ in range(key_len))
        if s not in seen:                   # keep insertion order: no set iteration
            seen.add(s)
            keys.append(s)
    rnd.shuffle(keys)
    return keys


def gen_variable(n, seed=2):
    import random
    rnd = random.Random(seed)
    stems = ["https://www.", "http://wiki.", "https://news.", "ftp://data.",
             "https://blog.", "http://forum.", "https://shop.", "https://cdn."]
    bodies = ["example.org/", "cityu.edu.hk/", "archive.net/", "docs.io/",
              "media.tv/", "store.co/", "lab.dev/", "open.src/"]
    seen, keys = set(), []
    while len(keys) < n:
        s = rnd.choice(stems) + rnd.choice(bodies) + "".join(
            rnd.choice("abcdefghijklmnopqrstuvwxyz0123456789/_.") for _ in range(rnd.randint(1, 40)))
        s = s[:64]
        if s not in seen:
            seen.add(s)
            keys.append(s)
    rnd.shuffle(keys)
    return keys


def run_one(keys, mode, n_query=3000):
    path = Path(tempfile_name("sql"))
    tree = SqlTree(path, mode)
    t0 = time.perf_counter()
    for rid, k in enumerate(keys):
        tree.insert(k, rid)
    insert_s = time.perf_counter() - t0
    st = tree.stats()

    qs = keys[:n_query]
    lat, reads_before = [], tree.page_reads
    t0 = time.perf_counter()
    for i, k in enumerate(qs):
        t = time.perf_counter()
        tree.search(k)
        d = time.perf_counter() - t
        if i >= int(0.2 * n_query):
            lat.append(d * 1000)
    search_s = time.perf_counter() - t0
    st.update({
        "tree": mode, "n": len(keys),
        "insert_qps": round(len(keys) / insert_s, 1),
        "search_qps": round(n_query / search_s, 1),
        "p50_ms": round(statistics.median(lat), 3),
        "p99_ms": round(sorted(lat)[int(0.99 * (len(lat) - 1))], 3),
        "page_reads_per_query": round((tree.page_reads - reads_before) / n_query, 2),
        "db_bytes": tree.db_bytes(),
    })
    tree.close()
    path.unlink(missing_ok=True)
    return st


def tempfile_name(tag):
    import tempfile
    return tempfile.mktemp(prefix="dsc5003_", suffix=f"_{tag}.db")


def oracle(keys, tree, n_point=1000, n_range=30, seed=3):
    import random
    rnd = random.Random(seed)
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, rid INTEGER) WITHOUT ROWID")
    db.executemany("INSERT INTO kv VALUES (?,?)", [(k, i) for i, k in enumerate(keys)])
    bad = 0
    for k in rnd.sample(keys, min(n_point, len(keys))):
        want = db.execute("SELECT rid FROM kv WHERE key=?", (k,)).fetchone()
        got = tree.search(k)
        if (want[0] if want else None) != got:
            bad += 1
    for _ in range(n_range):
        a, b = sorted(rnd.sample(keys, 2))
        want = [r[0] for r in db.execute(
            "SELECT rid FROM kv WHERE key>=? AND key<=? ORDER BY key", (a, b))]
        if want != [p for _, p in tree.scan(a, b)]:
            bad += 1
    db.close()
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5000)
    ap.add_argument("--ds", default="fixed32", choices=["fixed32", "urlvar"])
    ap.add_argument("--out", default=str(Path(__file__).parent / "results" / "sql_results.csv"))
    args = ap.parse_args()

    keys = gen_fixed(args.n, seed=11 + args.n) if args.ds == "fixed32" else gen_variable(args.n)
    rows, base_db, base_logical = [], None, None
    for mode in MODES:
        st = run_one(keys, mode)
        st["dataset"] = f"{args.ds}-{len(keys)}"
        if mode == "none":
            base_db = st["db_bytes"]
            base_logical = st["logical_bytes"]
        st["ratio_db"] = round(base_db / st["db_bytes"], 3) if base_db else 1.0
        st["ratio_logical"] = round(base_logical / st["logical_bytes"], 3) if base_logical else 1.0
        rows.append(st)
        print(f"{st['dataset']:<14} {mode:<9} h={st['height']} fan={st['fanout']:<6} "
              f"logical={st['logical_bytes']:<8} db={st['db_bytes']:<9} "
              f"ratio_logical={st['ratio_logical']}")

    tree = SqlTree(tempfile_name("chk"), "headtail")
    for rid, k in enumerate(keys):
        tree.insert(k, rid)
    print("oracle headtail mismatches:", oracle(keys, tree))
    tree.close()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("written", out)


if __name__ == "__main__":
    main()
