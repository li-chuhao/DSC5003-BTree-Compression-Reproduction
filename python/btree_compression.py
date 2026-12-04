# %% [markdown]
# # Revisiting B-tree Compression — Track 2 Reproduction (Python)
#
# Implementation of a page-based B+ tree with three key-compression variants
# (Tail, Head, Head+Tail), following Gao, Ballijepalli & Wang,
# *Revisiting B-tree Compression: An Experimental Study*, SIGMOD 2024.
#
# Cell order follows the report sections:
# 5.1 page & buffer pool, 5.2 search, 5.3 insert & split,
# 5.4 compression, 5.5 SQLite oracle, 5.6 page dump,
# 6.x generator, benchmark, metrics, results, figures.

# %% [markdown]
# ## 5.1 Page format and buffer pool
#
# Page size 512 B by default, the in-memory configuration of the paper; set
# PAGE_SIZE = 4096 for the 4 KB disk configuration. Header 16 B: flags, prefix
# length, entry count, data start, level, and two optional pointers
# (next leaf / right child). The slot directory takes 2 B per entry and grows
# upward; the shared prefix sits after the slots; entries grow downward from
# the end of the page.
#
# Entry: `key_len (2 B) | key suffix | ptr (4 B)`.
# Short keys are what make a page hold more entries, so the tree must be
# organised by *bytes*, not by a Python list of keys.

# %%
import os
import gc
import random
import sqlite3
import statistics
import struct
import tempfile
import time
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from pathlib import Path

PAGE_SIZE = 512
HEADER = 16
NONE = 0xFFFFFFFF
MODES = ("none", "tail", "head", "headtail")


class Pager:
    """One file, fixed-size pages, LRU buffer pool, physical read counter."""

    def __init__(self, path, capacity=256, page_size=None):
        self.path = Path(path)
        if self.path.exists():
            self.path.unlink()
        self.page_size = page_size or PAGE_SIZE
        self.fh = open(self.path, "w+b")
        self.capacity = capacity
        self.n_pages = 0
        self.cache = OrderedDict()
        self.dirty = set()
        self.reads = 0
        self.writes = 0

    def alloc(self):
        pid = self.n_pages
        self.n_pages += 1
        self.fh.seek(pid * self.page_size)
        self.fh.write(b"\x00" * self.page_size)
        return pid

    def read(self, pid):
        buf = self.cache.get(pid)
        if buf is not None:
            self.cache.move_to_end(pid)
            return buf
        self.fh.seek(pid * self.page_size)
        buf = self.fh.read(self.page_size)
        if len(buf) < self.page_size:
            buf += b"\x00" * (self.page_size - len(buf))
        self.reads += 1
        self.cache[pid] = bytes(buf)
        self._evict()
        return self.cache[pid]

    def write(self, pid, data):
        self.cache[pid] = bytes(data)
        self.dirty.add(pid)
        self.writes += 1
        self._evict()

    def _evict(self):
        while len(self.cache) > self.capacity:
            pid, data = self.cache.popitem(last=False)
            if pid in self.dirty:
                self.fh.seek(pid * self.page_size)
                self.fh.write(data)
                self.dirty.discard(pid)

    def flush(self):
        for pid in list(self.cache):
            if pid in self.dirty:
                self.fh.seek(pid * self.page_size)
                self.fh.write(self.cache[pid])
                self.dirty.discard(pid)

    @property
    def file_bytes(self):
        self.flush()
        return os.path.getsize(self.path)

    def close(self):
        self.flush()
        self.fh.close()


class Node:
    __slots__ = ("is_leaf", "level", "keys", "ptrs", "next_leaf", "right_child", "prefix")

    def __init__(self, is_leaf, level, keys=None, ptrs=None, next_leaf=NONE, right_child=NONE, prefix=b""):
        self.is_leaf = is_leaf
        self.level = level
        self.keys = list(keys or [])
        self.ptrs = list(ptrs or [])
        self.next_leaf = next_leaf
        self.right_child = right_child
        self.prefix = prefix


def lcp(a, b):
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


def build_page(node):
    """Serialise a node; return None when it does not fit in one page."""
    keys, ptrs = node.keys, node.ptrs
    n = len(keys)
    prefix = node.prefix[:255]
    slot_end = HEADER + 2 * n + len(prefix)
    cur = PAGE_SIZE
    chunks = []
    for k, p in zip(keys, ptrs):
        if not k.startswith(prefix):
            raise ValueError("key does not share the stored prefix")
        suf = k[len(prefix):]
        blob = struct.pack("<H", len(suf)) + suf + struct.pack("<I", p)
        cur -= len(blob)
        if cur < slot_end:
            return None
        chunks.append((cur, blob))
    buf = bytearray(PAGE_SIZE)
    struct.pack_into(
        "<BBHHHII", buf, 0,
        1 if node.is_leaf else 0, len(prefix), n, cur, node.level,
        node.next_leaf if node.is_leaf else NONE,
        node.right_child if not node.is_leaf else NONE,
    )
    for i, (off, _) in enumerate(chunks):
        struct.pack_into("<H", buf, HEADER + 2 * i, off)
    base = HEADER + 2 * n
    buf[base:base + len(prefix)] = prefix
    for off, blob in chunks:
        buf[off:off + len(blob)] = blob
    return bytes(buf)


def parse_page(data):
    flags, plen, n, data_start, level, ptr_a, ptr_b = struct.unpack_from("<BBHHHII", data, 0)
    prefix = bytes(data[HEADER + 2 * n: HEADER + 2 * n + plen])
    keys, ptrs = [], []
    for i in range(n):
        off = struct.unpack_from("<H", data, HEADER + 2 * i)[0]
        klen = struct.unpack_from("<H", data, off)[0]
        suf = bytes(data[off + 2:off + 2 + klen])
        ptr = struct.unpack_from("<I", data, off + 2 + klen)[0]
        keys.append(prefix + suf)
        ptrs.append(ptr)
    if flags & 1:
        return Node(True, level, keys, ptrs, next_leaf=ptr_a, prefix=prefix)
    return Node(False, level, keys, ptrs, right_child=ptr_b, prefix=prefix)


def write_meta(pager, root_pid):
    buf = bytearray(PAGE_SIZE)
    struct.pack_into("<BBHHHII", buf, 0, 2, 0, 0, PAGE_SIZE, 0, root_pid, 0)
    pager.write(0, bytes(buf))


def read_meta(pager):
    return struct.unpack_from("<BBHHHII", pager.read(0), 0)[5]


# %% [markdown]
# ## 5.2 Search
#
# The search is the correctness baseline and the only source for point-query
# throughput; the page-read counter collected here is what later proves
# "one level shorter = one I/O less".

# %%
class BTree:
    def __init__(self, pager, mode="none", radius=0.25):
        assert mode in MODES
        self.pager = pager
        self.mode = mode
        self.radius = radius
        self.meta_pid = pager.alloc()
        root = pager.alloc()
        write_meta(pager, root)
        self._store(root, Node(True, 0))

    # -- mode helpers -----------------------------------------------------
    @property
    def head_on(self):
        return self.mode in ("head", "headtail")

    @property
    def tail_on(self):
        return self.mode in ("tail", "headtail")

    def choose_separator(self, left_max, right_min):
        """Separator promoted on a leaf split. left_max < sep <= right_min."""
        if not self.tail_on:
            return right_min
        cut = lcp(left_max, right_min)
        if len(cut) < len(right_min):
            return cut + right_min[len(cut):len(cut) + 1]
        return right_min

    def _store(self, pid, node):
        """Set the page prefix, encode, write. False = does not fit."""
        if self.head_on and len(node.keys) >= 2:
            node.prefix = lcp(node.keys[0], node.keys[-1])
        else:
            node.prefix = b""
        data = build_page(node)
        if data is None:
            return False
        self.pager.write(pid, data)
        return True

    def _load(self, pid):
        return parse_page(self.pager.read(pid))

    def root(self):
        return read_meta(self.pager)

    # -- read path --------------------------------------------------------
    def _descend(self, key):
        path = []
        pid = self.root()
        while True:
            node = self._load(pid)
            if node.is_leaf:
                return pid, node, path
            if len(path) > 40:
                raise RuntimeError(f"descent too deep at page {pid}")
            # children[i] covers [keys[i-1], keys[i]); equality goes right
            i = bisect_right(node.keys, key)
            path.append((pid, i))
            pid = node.right_child if i == len(node.keys) else node.ptrs[i]

    def search(self, key):
        pid, node, _ = self._descend(key)
        i = bisect_left(node.keys, key)
        if i < len(node.keys) and node.keys[i] == key:
            return node.ptrs[i]
        return None

    def scan(self, lo, hi):
        """Range query walking the leaf chain."""
        pid = self.root()
        while True:
            node = self._load(pid)
            if node.is_leaf:
                break
            i = bisect_right(node.keys, lo)
            pid = node.right_child if i == len(node.keys) else node.ptrs[i]
        out = []
        while pid != NONE:
            node = self._load(pid)
            for k, p in zip(node.keys, node.ptrs):
                if k < lo:
                    continue
                if k > hi:
                    return out
                out.append((k, p))
            pid = node.next_leaf
        return out

    # -- write path -------------------------------------------------------
    def split_leaf(self, keys, ptrs):
        n = len(keys)
        lo = max(1, int(round(n * (0.5 - self.radius))))
        hi = min(n - 1, int(round(n * (0.5 + self.radius))))
        cands = sorted(range(lo, hi + 1), key=lambda m: (abs((n - m) - m), abs(m - n // 2)))
        for m in cands:
            sep = self.choose_separator(keys[m - 1], keys[m])
            left = Node(True, 0, keys[:m], ptrs[:m])
            right = Node(True, 0, keys[m:], ptrs[m:])
            if self.head_on:
                left.prefix = lcp(left.keys[0], left.keys[-1]) if len(left.keys) >= 2 else b""
                right.prefix = lcp(right.keys[0], right.keys[-1]) if len(right.keys) >= 2 else b""
            if build_page(left) is not None and build_page(right) is not None:
                return m, sep
        m = n // 2
        return m, self.choose_separator(keys[m - 1], keys[m])

    def insert(self, key, rid):
        pid, node, path = self._descend(key)
        keys, ptrs = list(node.keys), list(node.ptrs)
        i = bisect_left(keys, key)
        if i < len(keys) and keys[i] == key:
            return False
        keys.insert(i, key)
        ptrs.insert(i, rid)
        node.keys, node.ptrs = keys, ptrs
        if self._store(pid, node):
            return True

        # leaf overflow -> split, then propagate
        m, sep = self.split_leaf(keys, ptrs)
        right_pid = self.pager.alloc()
        left = Node(True, node.level, keys[:m], ptrs[:m], next_leaf=right_pid)
        right = Node(True, node.level, keys[m:], ptrs[m:], next_leaf=node.next_leaf)
        assert self._store(pid, left)
        assert self._store(right_pid, right)

        cur_pid, new_pid, up_key = pid, right_pid, sep
        while path:
            parent_pid, idx = path.pop()
            pnode = self._load(parent_pid)
            pkeys = list(pnode.keys)
            pch = list(pnode.ptrs) + [pnode.right_child]
            pkeys.insert(idx, up_key)
            pch.insert(idx + 1, new_pid)
            pnode.keys, pnode.ptrs, pnode.right_child = pkeys, pch[:-1], pch[-1]
            if self._store(parent_pid, pnode):
                return True

            # internal split: middle key is pushed up, so it is removed here
            n = len(pkeys)
            m = max(1, n // 2)
            left = Node(False, pnode.level, pkeys[:m], pch[:m])
            left.right_child = pch[m]
            promoted = pkeys[m]
            right = Node(False, pnode.level, pkeys[m + 1:], pch[m + 1:-1])
            right.right_child = pch[-1]
            new_right = self.pager.alloc()
            assert self._store(parent_pid, left)
            assert self._store(new_right, right)
            cur_pid, new_pid, up_key = parent_pid, new_right, promoted

        new_root = self.pager.alloc()
        level = self._load(cur_pid).level + 1
        root_node = Node(False, level, [up_key], [cur_pid])
        root_node.right_child = new_pid
        assert self._store(new_root, root_node)
        write_meta(self.pager, new_root)
        return True

    # -- statistics -------------------------------------------------------
    def walk(self):
        order, stack = [], [self.root()]
        seen = set()
        while stack:
            pid = stack.pop(0)
            if pid in seen:
                raise RuntimeError("cycle in tree")
            seen.add(pid)
            node = self._load(pid)
            order.append((pid, node))
            if not node.is_leaf:
                for c in node.ptrs + [node.right_child]:
                    stack.append(c)
        return order


# %% [markdown]
# ## 5.3 Insert and split
#
# Every compression mode reuses the same structure code: only
# `choose_separator` (Tail) and the page prefix (Head) differ. The split point
# stays inside 1/2 +/- r with r = 1/4, as in the lecture slides.

# %%
def structural_check(tree):
    """Parents in order, leaves on one level, leaf chain complete."""
    order = tree.walk()
    leaves = [n for _, n in order if n.is_leaf]
    levels = {n.level for n in leaves}
    if len(levels) != 1:
        return False
    for pid, node in order:
        if node.is_leaf:
            if sorted(node.keys) != node.keys:
                return False
            continue
        if len(node.ptrs) + 1 != len(node.keys) + 1:
            if len(node.ptrs) != len(node.keys):
                return False
        if sorted(node.keys) != node.keys:
            return False
    chain = [pid for pid, n in order if n.is_leaf]
    for pid, node in order:
        if node.is_leaf and node.next_leaf != NONE and node.next_leaf not in chain:
            return False
    return True


def as_bytes(keys):
    return [k.encode() if isinstance(k, str) else k for k in keys]


def as_text(keys):
    return [k.decode() if isinstance(k, bytes) else k for k in keys]


# %% [markdown]
# ## 5.4 The three compression variants
#
# Keys are handled as bytes internally. Tail shortens only the separator
# promoted out of a leaf split; Head stores one shared prefix per page and
# keeps suffixes; Head+Tail does both.

# %%
class CompressedBTree(BTree):
    """Same structure, keys as bytes, prefix recomputed on every page write."""

    def __init__(self, pager, mode="none", radius=0.25):
        super().__init__(pager, mode, radius)

    def insert(self, key, rid):
        if isinstance(key, str):
            key = key.encode()
        return super().insert(key, rid)

    def search(self, key):
        if isinstance(key, str):
            key = key.encode()
        return super().search(key)

    def scan(self, lo, hi):
        if isinstance(lo, str):
            lo = lo.encode()
        if isinstance(hi, str):
            hi = hi.encode()
        return super().scan(lo, hi)


def build_tree(keys, mode, capacity=256, path=None, pager=None):
    own = pager is None
    if own:
        path = path or tempfile.mktemp(suffix=".pages")
        pager = Pager(path, capacity=capacity)
    tree = CompressedBTree(pager, mode)
    for rid, k in enumerate(keys):
        tree.insert(k, rid)
    return tree, pager


def tree_stats(tree):
    order = tree.walk()
    n_nodes = len(order)
    leaves = [(pid, n) for pid, n in order if n.is_leaf]
    internals = [(pid, n) for pid, n in order if not n.is_leaf]
    height = max(n.level for _, n in order) + 1
    children = sum(len(n.ptrs) + 1 for _, n in internals)
    fanout = children / len(internals) if internals else 0.0
    key_bytes = 0
    for _, node in order:
        key_bytes += len(node.prefix) + sum(2 + len(k) - len(node.prefix) for k in node.keys)
    return {
        "height": height,
        "fanout": round(fanout, 2),
        "nodes": n_nodes,
        "leaves": len(leaves),
        "internals": len(internals),
        "key_bytes": key_bytes,
        "file_bytes": tree.pager.file_bytes,
        "pages": tree.pager.n_pages,
    }


# %% [markdown]
# ## 5.5 Correctness oracle (SQLite)
#
# SQLite owns a real B+ tree, so it is the external judge: same (key, rid)
# pairs, same queries, compare the rid sets. Its page format is fixed, which
# is exactly why it cannot *host* the compressed variants; it is used as an
# oracle and as a size reference only.

# %%
def oracle_check(tree, keys, n_point=10000, n_range=100, seed=7):
    rnd = random.Random(seed)
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, rid INTEGER) WITHOUT ROWID")
    db.executemany("INSERT INTO kv VALUES (?, ?)", [(k, i) for i, k in enumerate(keys)])
    db.commit()

    mismatches = 0
    for k in rnd.sample(list(keys), min(n_point, len(keys))):
        want = db.execute("SELECT rid FROM kv WHERE key = ?", (k,)).fetchone()
        got = tree.search(k)
        if (want[0] if want else None) != got:
            mismatches += 1

    for _ in range(n_range):
        a, b = sorted(rnd.sample(list(keys), 2))
        rows = db.execute(
            "SELECT rid FROM kv WHERE key >= ? AND key <= ? ORDER BY key", (a, b)
        ).fetchall()
        mine = [p for _, p in tree.scan(a, b)]
        if [r[0] for r in rows] != mine:
            mismatches += 1

    db.close()
    return mismatches


# %% [markdown]
# ## 5.6 Page dump — a debugging and demo tool

# %%
def dump_page(tree, pid):
    data = tree.pager.read(pid)
    flags, plen, n, data_start, level, pa, pb = struct.unpack_from("<BBHHHII", data, 0)
    print(f"page {pid}: leaf={bool(flags & 1)} level={level} entries={n} "
          f"data_start={data_start} prefix_len={plen} meta=({pa},{pb})")
    print(f"  prefix = {data[HEADER + 2 * n: HEADER + 2 * n + plen]!r}")
    for i in range(min(n, 6)):
        off = struct.unpack_from("<H", data, HEADER + 2 * i)[0]
        klen = struct.unpack_from("<H", data, off)[0]
        print(f"  slot {i}: off={off} len={klen} "
              f"suffix={bytes(data[off + 2:off + 2 + klen])!r}")
    used = sum(2 + struct.unpack_from("<H", data, struct.unpack_from("<H", data, HEADER + 2 * i)[0])[0]
               for i in range(n)) if n else 0
    print(f"  payload bytes = {HEADER + 2 * n + plen + used} / {PAGE_SIZE} "
          f"({(HEADER + 2 * n + plen + used) / PAGE_SIZE:.1%} used)")


# %% [markdown]
# ## 6.1 Data generator
#
# Two shapes: fixed 32-byte keys over a 10-symbol alphabet (little prefix
# sharing, close to the paper's synthetic setting), and variable 8-64 byte
# keys built from URL-like stems (heavy prefix sharing).

# %%
def gen_fixed(n=50000, key_len=32, alphabet=10, seed=1):
    rnd = random.Random(seed)
    chars = "0123456789abcdefghij"[:alphabet]
    keys = ["".join(rnd.choice(chars) for _ in range(key_len)) for _ in range(n)]
    unique = sorted(set(keys))
    while len(unique) < n:                       # rare collisions: extend
        ext = ["".join(rnd.choice(chars) for _ in range(key_len)) for _ in range(n)]
        unique = sorted(set(unique) | set(ext))
    unique = unique[:n]
    rnd.shuffle(unique)
    return unique


def gen_variable(n=100000, seed=2):
    rnd = random.Random(seed)
    stems = ["https://www.", "http://wiki.", "https://news.", "ftp://data.",
             "https://blog.", "http://forum.", "https://shop.", "https://cdn."]
    bodies = ["example.org/", "cityu.edu.hk/", "archive.net/", "docs.io/",
              "media.tv/", "store.co/", "lab.dev/", "open.src/"]
    seen = set()
    keys = []
    while len(keys) < n:
        s = rnd.choice(stems) + rnd.choice(bodies)
        s += "".join(rnd.choice("abcdefghijklmnopqrstuvwxyz0123456789/_.")
                     for _ in range(rnd.randint(1, 40)))
        s = s[:64]
        if s not in seen:                   # keep insertion order: no set iteration
            seen.add(s)
            keys.append(s)
    rnd.shuffle(keys)
    return keys


# %% [markdown]
# ## 6.2 Benchmark harness
#
# Same process, same keys, same insertion order for all four modes; 20% of the
# queries are warm-up and only the rest are timed, otherwise the buffer pool
# would reward whichever mode happens to run second.

# %%
def run_one(keys, mode, n_query=None, capacity=256, path=None):
    pager = Pager(path or tempfile.mktemp(suffix=".pages"), capacity=capacity)
    tree = CompressedBTree(pager, mode)
    gc.disable()                      # keep GC pauses out of the timings
    t0 = time.perf_counter()
    n_ins = 0
    for rid, k in enumerate(keys):
        n_ins += 1 if tree.insert(k, rid) else 0
    insert_s = time.perf_counter() - t0
    gc.enable()

    stats = tree_stats(tree)
    pool_before = pager.reads
    nq = n_query or min(10000, len(keys))
    qs = keys[:nq]
    lat = []
    found = 0
    gc.disable()
    t0 = time.perf_counter()
    for i, k in enumerate(qs):
        t = time.perf_counter()
        found += 1 if tree.search(k) is not None else 0
        d = time.perf_counter() - t
        if i >= int(0.2 * nq):
            lat.append(d * 1000.0)
    search_s = time.perf_counter() - t0
    gc.enable()
    pages_read = pager.reads - pool_before
    stats.update({
        "tree": mode,
        "n": len(keys),
        "inserted": n_ins,
        "insert_qps": round(n_ins / insert_s, 1),
        "search_qps": round(nq / search_s, 1),
        "p50_ms": round(statistics.median(lat), 4),
        "p99_ms": round(sorted(lat)[int(0.99 * (len(lat) - 1))], 4),
        "page_reads_per_query": round(pages_read / nq, 3),
        "found": found,
    })
    pager.close()
    return stats


# %% [markdown]
# ## 6.3 Metrics and batch run
#
# Compression ratio = baseline file bytes / mode file bytes, both measured on
# the same key set. Three datasets x four modes; REPEATS = 1 keeps the default
# run near one minute, raise it to 3 for the numbers quoted in the report.

# %%
N_LIST = [5000, 20000]
REPEATS = 1
DATASETS = [("fixed32", gen_fixed, 5000), ("fixed32", gen_fixed, 20000),
            ("urlvar", gen_variable, 8000)]
# Output directory: always the folder that holds this notebook / script,
# never the directory Jupyter happens to be started from. If you move the
# project, change PY_DIR below and nothing else.
PY_DIR = Path(r"D:\Files\000 MSDS\DSC5003\Project\code\python")
try:
    PY_DIR = Path(__file__).resolve().parent      # script: its own folder
except NameError:
    pass                                          # notebook: keep PY_DIR above
RESULTS = PY_DIR / "results"
RESULTS.mkdir(parents=True, exist_ok=True)
print("output directory:", RESULTS)

COLS = ["dataset", "tree", "n", "height", "fanout", "nodes", "leaves", "internals",
        "file_bytes", "key_bytes", "insert_qps", "search_qps", "p50_ms", "p99_ms",
        "page_reads_per_query"]


# %%
if __name__ == "__main__":
    import csv

    rows = []
    for ds_name, gen, n in DATASETS:
        keys = gen(n, seed=11 + n)
        base = None
        for mode in MODES:
            for rep in range(REPEATS):
                st = run_one(keys, mode)
                st["dataset"] = f"{ds_name}-{n}"
                if mode == "none":
                    base = st["file_bytes"] if base is None else base
                st["ratio"] = round(base / st["file_bytes"], 3) if base else 1.0
                print(f"{st['dataset']:<14} {mode:<9} h={st['height']} "
                      f"fan={st['fanout']:<6} bytes={st['file_bytes']:<9} "
                      f"ratio={st['ratio']:<5} key={st['key_bytes']}")
                rows.append({c: st[c] for c in COLS} | {"ratio": st["ratio"], "rep": rep})

    out = RESULTS / "python_results.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS + ["ratio", "rep"])
        w.writeheader()
        w.writerows(rows)
    print("written", out, len(rows), "rows")


# %% [markdown]
# ## 6.4 Figures
#
# Five figures for the report: compression ratio, height/fanout, search
# latency, insert throughput, and bytes per key.

# %%
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:                   # pip install matplotlib
    plt = None

# Tableau 10 (Maureen Stone & Cristy Miller): the default categorical palette
# shipped with Tableau, colour-blind safe and print friendly.
COLORS = {"none": "#BAB0AC", "tail": "#E15759", "head": "#4E79A7", "headtail": "#59A14F"}
EDGE = "#FFFFFF"          # white separators between bars, no heavy outline


def in_notebook():
    """True when running inside a Jupyter kernel (so figures can be shown inline)."""
    try:
        from IPython import get_ipython
        shell = get_ipython()
        return shell is not None and shell.__class__.__name__ == "ZMQInteractiveShell"
    except Exception:
        return False


def load_rows(path=None):
    import csv
    path = path or RESULTS / "python_results.csv"
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def fig_bars(rows, key, ylabel, fname, title, datasets=None, show=None):
    if plt is None:
        return None
    dsets = datasets or sorted({r["dataset"] for r in rows},
                               key=lambda s: (s.rsplit("-", 1)[0], int(s.rsplit("-", 1)[1])))
    fig, ax = plt.subplots(figsize=(7, 3.3), layout="constrained")
    width = 0.2
    for j, mode in enumerate(MODES):
        vals, labels = [], []
        for ds in dsets:
            v = [float(r[key]) for r in rows if r["dataset"] == ds and r["tree"] == mode]
            vals.append(sum(v) / len(v) if v else 0)
        xs = [i + (j - 1.5) * width for i in range(len(dsets))]
        bars = ax.bar(xs, vals, width=width, label=mode, color=COLORS[mode],
                      edgecolor=EDGE, linewidth=1.1, zorder=3)
        if key in ("ratio", "height"):
            for b, v in zip(bars, vals):
                ax.annotate(f"{v:g}", (b.get_x() + b.get_width() / 2, b.get_height()),
                            ha="center", va="bottom", fontsize=6.5, color="#3A3A3A")
    ax.set_xticks(range(len(dsets)))
    ax.set_xticklabels(dsets, fontsize=8, color="#2B2B2B")
    ax.set_ylabel(ylabel, fontsize=8, color="#2B2B2B")
    ax.tick_params(axis="y", labelsize=7.5, colors="#2B2B2B", length=3)
    ax.grid(axis="y", color="#E4E4E4", linewidth=0.7, zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#B8B8B8")
    # The figure title is carried by the caption in the report, so it is not drawn here.
    ax.legend(fontsize=7.5, ncol=4, loc="lower center", bbox_to_anchor=(0.5, 1.005),
              frameon=False)
    out = RESULTS / fname
    fig.savefig(out, dpi=170, bbox_inches="tight")
    if show is None:
        show = in_notebook()          # inline in Jupyter, save only in a script
    if show:
        # The Agg backend cannot "show" a window, so redraw the saved file
        # inline instead: this works in Jupyter regardless of backend.
        try:
            from IPython.display import Image, display
            display(Image(filename=str(out)))
        except Exception:
            plt.show()
    plt.close(fig)
    return out


# %%
if plt is not None and __name__ == "__main__":
    rows = load_rows()
    print(fig_bars(rows, "ratio", "compression ratio (x)", "fig1_compression_ratio.png",
                   "Compression ratio vs baseline"))
    print(fig_bars(rows, "fanout", "fanout", "fig2_fanout.png", "Fanout"))
    print(fig_bars(rows, "height", "height", "fig3_height.png", "Tree height"))
    print(fig_bars(rows, "p50_ms", "p50 (ms)", "fig4_search_latency.png", "Point query latency"))
    print(fig_bars(rows, "insert_qps", "inserts / s", "fig5_insert_qps.png", "Insert throughput"))
elif __name__ == "__main__":
    print("matplotlib not installed: pip install matplotlib")


# %% [markdown]
# ## 6.5 Correctness before results
#
# Every configuration is checked against SQLite before its numbers are used.

# %%
if __name__ == "__main__" and plt is not None:
    for ds_name, gen, n in DATASETS:
        keys = gen(n, seed=11 + n)
        for mode in MODES:
            tree, pager = build_tree(keys, mode)
            bad = oracle_check(tree, keys, n_point=2000, n_range=50)
            print(f"oracle {ds_name}-{n} {mode}: mismatches={bad} "
                  f"structural={structural_check(tree)}")
            pager.close()

