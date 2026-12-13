"""Lock-step torture of the containers loads() returns.

Every document is parsed by braced and by the stdlib; then the same random sequence of
operations is applied to both results, which must stay equal in type, value and order. This
is what would notice a dict or list that looks right but is not internally what CPython
expects (csrc/loads/fastobj.c fills them without going through the C API).

Quick by default. `BRACED_TORTURE_N=200000 BRACED_TORTURE_SEED=3 pytest ...`, or running
this file as a script (`python tests/test_loads_torture.py DOCUMENTS SEED`), goes long.
"""

import copy
import gc
import json
import os
import pickle
import random
import sys

import braced
from test_loads_common import exact, std_loads

N = int(os.environ.get("BRACED_TORTURE_N", "1500"))
SEED = int(os.environ.get("BRACED_TORTURE_SEED", "20261212"))

NAMES = ["k%d" % i for i in range(130)]
KEYS = NAMES + ["", "é", "日本", "a b", "__class__", "__dict__", "x" * 64, "x" * 70, 'q"uote', "nul\0",
                "key_with_a_long_name_7", "key_with_a_long_name_8", "self", "None"]
# Around every table size and limit: 5/10/21/42/85 entries, 30 shared keys, 85 template keys.
SIZES = (0, 1, 2, 3, 5, 6, 7, 10, 11, 15, 21, 22, 29, 30, 31, 40, 42, 43, 60, 84, 85, 86, 100)
SCALARS = [None, True, False, 0, 1, 1023, 1024, 70000, 2**30, 2**32 - 1, 2**32, -5, -70000, 2**63, 2**64 - 1,
           1.5, -0.0, 1e300, "", "a", "abc", "é" * 9, "日本語テキスト" * 3, 'esc\n"x', "longer than sixteen bytes"]


class Holder:
    pass


def touch(o, name, value):
    """Attribute access hot enough for the specializing interpreter."""
    for _ in range(12):
        setattr(o, name, value)
        getattr(o, name)
        o.attr = value
        o.attr


def as_instance_dict(d, k, i):
    if not all(type(x) is str for x in d):
        return None
    o = Holder()
    o.__dict__ = d
    seen = [getattr(o, x, None) is d[x] for x in d if x not in ("__class__", "__dict__")]
    touch(o, "new_attr", i)
    if "k1" in d:
        for _ in range(12):
            o.k1
        del o.k1
    del o.attr
    assert vars(o) is d
    return seen, len(o.__dict__)


CODE = compile("def _f():\n    global k1, k2\n    for i in range(12):\n        k1 = i\n        k2 = k1\n    return k2\n"
               "_r = _f()\n", "<torture>", "exec")


def as_globals(d, k, i):
    if not all(type(x) is str for x in d):
        return None
    exec(CODE, d)
    r = d["_r"], d["_f"](), eval("k1 + k2", d)
    for x in ("_f", "_r", "__builtins__"):
        del d[x]
    return r


def cycle(d, k, i):
    d["self"] = d
    gc.collect(i % 3)
    assert d["self"] is d
    del d["self"]


def cyclic_garbage(d, k, i):
    c = copy.copy(d)
    c["self"] = [c]
    del c
    gc.collect(i % 3)


def merge(d, k, i):
    return d | {"z": 1, k: i}, {**d}, {"z": 1} | d


def update_loop(d, k, i):
    for n in range(i):
        d["grow%d" % n] = n


def shrink(d, k, i):
    while len(d) > i % 4:
        d.popitem()


DICT_OPS = [
    lambda d, k, i: d.__setitem__("new%d" % i, i),
    lambda d, k, i: d.pop(k, None),
    lambda d, k, i: d.popitem() if d else None,
    lambda d, k, i: d.__setitem__(k, [i]),
    lambda d, k, i: d.__setitem__(5, i),                    # the table stops being str-only
    lambda d, k, i: d.__setitem__((k, None), {}),
    lambda d, k, i: d.clear(),
    lambda d, k, i: d.update({"u": 1, k: 2}),
    lambda d, k, i: d.update(u=1, v=i),
    lambda d, k, i: (d.pop(k, None), d.__setitem__(k, i)),   # moves to the end
    lambda d, k, i: (d.copy(), dict(d), copy.copy(d)),
    lambda d, k, i: copy.deepcopy(d),
    lambda d, k, i: pickle.loads(pickle.dumps(d, i % 6)),
    lambda d, k, i: d.setdefault("sd", k),
    lambda d, k, i: (list(d.items()), list(reversed(d)), list(d.values()), len(d)),
    lambda d, k, i: (d.get(k), k in d, "absent" in d, d == dict(d.items()), d.keys() & {"k1", "k2"} == set()),
    merge, update_loop, shrink, as_instance_dict, as_globals, cycle, cyclic_garbage,
]


def slices(x, k, i):
    x[i:i + 3] = [1, [2], {"3": i}]
    del x[::3]


LIST_OPS = [
    lambda x, k, i: x.append(i),
    lambda x, k, i: x.pop() if x else None,
    lambda x, k, i: x.extend(range(i)),
    lambda x, k, i: x.insert(i % (len(x) + 1), None),
    lambda x, k, i: x.clear(),
    lambda x, k, i: x.reverse(),
    lambda x, k, i: x.sort(key=repr),
    lambda x, k, i: (x + [1], x * 2, x[1:3], x[::-1], x.copy(), len(x)),
    lambda x, k, i: copy.deepcopy(x),
    lambda x, k, i: pickle.loads(pickle.dumps(x, i % 6)),
    lambda x, k, i: (x.append(x), gc.collect(i % 3), x.pop())[:0],
    slices,
]


def containers(o, out):
    if type(o) is dict:
        out.append(o)
        for v in o.values():
            containers(v, out)
    elif type(o) is list:
        out.append(o)
        for v in o:
            containers(v, out)
    return out


def torture(r, a, b):
    xs, ys = containers(a, []), containers(b, [])
    assert len(xs) == len(ys)
    for _ in range(r.choice((0, 5, 30))):
        j = r.randrange(len(xs))
        x, y = xs[j], ys[j]
        assert type(x) is type(y)
        op = r.choice(DICT_OPS if type(x) is dict else LIST_OPS)
        k, i = r.choice(list(x)) if type(x) is dict and x and r.random() < 0.7 else r.choice(KEYS), r.randrange(12)
        got, want = op(x, k, i), op(y, k, i)
        assert repr(got) == repr(want), (op, k, i)
        assert repr(x) == repr(y), (op, k, i)


def shapes(r):
    return [r.sample(KEYS, r.choice(SIZES)) for _ in range(40)]


def value(r, sh, depth):
    c = r.random()
    if depth > 0 and c < 0.25:
        return [value(r, sh, depth - 1) for _ in range(r.choice((0, 1, 2, 2, 3, 9)))]
    if depth > 0 and c < 0.65:
        s = r.choice(sh)
        if r.random() < 0.2:
            s = s[:r.randrange(len(s) + 1)]
        return {k: value(r, sh, depth - 1 if len(s) < 12 else 0) for k in s}
    if depth > 0 and c < 0.75:
        s = r.choice(sh[:12])
        return [{k: r.choice(SCALARS) for k in s} for _ in range(r.randrange(1, 6))]
    return r.choice(SCALARS)


def document(r, sh):
    v = value(r, sh, 4) if r.random() < 0.95 else [value(r, sh, 3) for _ in range(40)]
    raw = json.dumps(v, ensure_ascii=r.random() < 0.3, separators=r.choice(((",", ":"), (", ", ": "))),
                     indent=r.choice((None, None, 1, 2)))
    if r.random() < 0.2:
        raw = raw.replace('"k%d"' % r.randrange(9), '"k%d"' % r.randrange(9))  # repeated keys
    return raw.encode()


def run(n, seed):
    thresholds = gc.get_threshold()
    try:
        return _run(n, seed)
    finally:
        gc.set_threshold(*thresholds)


def _run(n, seed):
    r = random.Random(seed)
    keep = []
    for done in range(n):
        if done % 2000 == 0:
            sh = shapes(r)
        raw = document(r, sh)
        for _ in range(r.choice((1, 1, 3))):
            got = braced.loads(raw)
        want = std_loads(raw)
        assert exact(got) == exact(want), raw
        if type(got) in (dict, list):
            torture(r, got, want)
            if r.random() < 0.3:
                keep.append((got, want))    # shares key tables with later results
        if len(keep) > 40:
            for a, b in keep[:20]:
                assert repr(a) == repr(b)
            del keep[:20]
        if r.random() < 0.3:                # malformed input in between must leave no trace
            bad = bytearray(raw)
            bad[r.randrange(len(bad))] = r.choice(b'{}[],:"\\0a \xff')
            try:
                braced.loads(bytes(bad)[:r.randrange(1, len(bad) + 1)])
            except braced.JSONDecodeError:
                pass
        if done % 100 == 0:                 # 0 = never; small = due after nearly every parse
            gc.set_threshold(r.choice((0, 1, 10, 100, 2000)), r.choice((1, 10)), 10)
        if done % 500 == 0:
            gc.collect()
    for a, b in keep:
        assert repr(a) == repr(b)
    return n


def test_torture():
    assert run(N, SEED) == N


if __name__ == "__main__":
    docs, seed0 = int(sys.argv[1]), int(sys.argv[2])
    print(f"seed {seed0}: {run(docs, seed0)} documents, 0 differences, "
          f"fast_objects={braced._braced.fast_objects}", flush=True)
