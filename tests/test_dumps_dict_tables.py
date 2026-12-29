"""Dicts whose entries `dumps` reads from their tables: all forms of the tables.

CPython makes tables of the sizes 8, 16, 32, ... and fills two thirds of them. Their indices have 1 byte up to a size of
128, 2 up to 32768, and 4 above.
"""
import json
import subprocess
import sys

import pytest

from test_loads_common import child_env

import braced

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="about the Rust dumps")

ROOM = [size * 2 // 3 for size in (8, 16, 128, 256, 512, 32768, 65536, 131072)]


def same(d, d2=None, option=0):
    """`d` is written like by json, also in a list and with the options that have loops of their own."""
    expected = json.dumps(d if d2 is None else d2, separators=(",", ":"), ensure_ascii=False).encode()
    assert braced.dumps(d, option=option) == expected
    assert braced.dumps([d, d], option=option) == b"[%b,%b]" % (expected, expected)
    assert json.loads(braced.dumps(d, option=option | braced.OPT_INDENT_2)) == json.loads(expected)


@pytest.mark.parametrize("n", sorted({m for room in ROOM for m in (room - 1, room, room + 1)} | {12, 13, 14}))       # 12: FETCH_AHEAD
def test_sizes(n):
    d = {"k%d" % i: i for i in range(n)}
    same(d)
    same(dict(list(d.items())))
    same(d.copy())
    same(dict.fromkeys(d))
    # the same keys in a table with a general function for looking them up
    d = {0: None, **d}
    del d[0]
    same(d)


@pytest.mark.parametrize("n", [5, 6, 85, 86, 341, 21845, 43690, 43691])
def test_deleted_entries(n):
    def make():
        return {"k%d" % i: [i] for i in range(n)}
    keys = list(make())
    for gone in (keys[:1], keys[-1:], keys[1:-1], keys[::2], keys[1::2], keys[:-1], keys[1:], keys):
        d = make()
        for k in gone:
            del d[k]
        same(d)
        d["new"] = "x"
        same(d)
        d["k0"] = "again"
        same(d)
    d = make()
    for _ in range(3):
        d.popitem()
        same(d)
    d["new"] = 1
    same(d)
    d.clear()
    same(d)
    d["new"] = 1
    same(d)


@pytest.mark.parametrize("n", [1, 5, 6, 86, 43691])
def test_keys_of_other_types(n):
    class Name(str):
        def __hash__(self):
            return 5 if n < 1000 else str.__hash__(self)
        __eq__ = str.__eq__
    same({Name("k%d" % i): i for i in range(n)}, option=braced.OPT_NON_STR_KEYS)
    same({("k%d" if i % 2 else "é%d") % i if i % 3 else Name(i): i for i in range(n)}, option=braced.OPT_NON_STR_KEYS)
    numbers = {i - 3: str(i) for i in range(n)}
    same(numbers, {str(k): v for k, v in numbers.items()}, braced.OPT_NON_STR_KEYS)
    mixed = {i if i % 2 else "k%d" % i: i for i in range(n)}
    same(mixed, {str(k): v for k, v in mixed.items()}, braced.OPT_NON_STR_KEYS)
    for d in (numbers, {"a": 1, **numbers}, {**numbers, "a": 1}, {"a": 1, Name("b"): 1}):
        with pytest.raises(braced.JSONEncodeError, match="Dict key must be str"):
            braced.dumps(d)


def test_tables_that_are_shared():
    class C:
        pass
    objects = [C() for _ in range(3)]
    for o in objects:
        for k in "abcdefgh":
            setattr(o, k, [k])
        same(vars(o))
    del objects[0].b, objects[1].h
    objects[2].new = 1
    for o in objects:
        same(vars(o))
        same(vars(o).copy())
    vars(objects[0]).clear()
    same(vars(objects[0]))
    same({})


CHECK = """
import json, braced
docs = [{}, {"a": 1}, {"k%d" % i: [i, {"x": None}] for i in range(400)}, [{"a": {"b": {}}}] * 3]
holes = {"k%d" % i: i for i in range(200)}
for i in range(0, 200, 3): del holes["k%d" % i]
for d in [*docs, holes]:
    assert braced.dumps(d) == json.dumps(d, separators=(",", ":")).encode()
assert braced.dumps({1: 2, "a": 3}, option=braced.OPT_NON_STR_KEYS) == b'{"1":2,"a":3}'
print(braced._dumps_rs.fast_dicts)
"""


def fast_dicts(**env):
    """Whether a new process reads tables, after it has shown that it writes dicts correctly."""
    p = subprocess.run([sys.executable, "-c", CHECK], capture_output=True, text=True, env=child_env(**env))
    assert (p.returncode, p.stderr) == (0, ""), (p.returncode, p.stdout, p.stderr[-4000:])
    return {"True": True, "False": False}[p.stdout.strip()]


def test_switch():
    assert fast_dicts() is braced._dumps_rs.fast_dicts
    assert fast_dicts(BRACED_SAFE_OBJECTS="1") is False
    assert fast_dicts(BRACED_SAFE_OBJECTS="1", BRACED_UNTESTED_OBJECTS="1") is False
