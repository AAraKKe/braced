"""Allocation failure at every point of a dumps call: MemoryError (or the JSONEncodeError that was
being raised), no fault, no leak. Uses the allocator hook in fuzz/alloc_failures.c."""

import os
import subprocess
import sys
import sysconfig

import needs
from test_dumps_hostile import run

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BODY = """
import ctypes
lib = ctypes.PyDLL(%r)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long,
                         ctypes.c_int]
class Y: pass
def default(o): return {"d": ["x" * 2000, 1.5]}
def bad_default(o): raise ValueError
docs = [
    (["a" * 100] * 400, {}),
    ({"a" * 16300: [None] * 9000}, {}),
    (["a" * 16300] + [1.5] * 9000, {}),
    ([("\\x00" * 700), "\\u65e5" * 5000, "\\xe9\\U0001f680" * 900], {}),
    ({str(i): {str(j): [i, j] for j in range(30)} for i in range(30)}, {"option": OPT_SORT_KEYS}),
    ({str(i): {str(j): [i, j] for j in range(9)} for i in range(30)}, {"option": OPT_INDENT_2}),
    ([braced.Fragment("\\xe9" * 3000), braced.Fragment(b"1" * 9000)], {}),
    ([Y(), [Y()]], {"default": default}),
    ([Y()], {"default": bad_default}),
    ([Y()], {}),
    ("\\ud800", {}), (2**70, {}), ([1, 2, 3], {}),
]
injected = 0
for doc, kwargs in docs:
    try: want = dumps(doc, **kwargs)
    except JSONEncodeError as e: want = str(e)
    for once in (0, 1):
        before = sys.getrefcount(doc)
        for k in range(400):
            result, exc, failures = lib.oom_call(dumps, (doc,), kwargs, k, once)
            if failures == 0:
                assert (result if exc is None else str(exc)) == want
                break
            injected += 1
            if exc is None: assert result == want
            else: assert isinstance(exc, (MemoryError, JSONEncodeError)), repr(exc)
            del exc, result
        else:
            raise AssertionError("never ran out of failure points")
        assert sys.getrefcount(doc) == before
    try: again = dumps(doc, **kwargs)
    except JSONEncodeError as e: again = str(e)
    assert again == want
assert injected > 40, injected  # the Rust dumps allocates less often than the C one
from braced import OPT_CACHE_UTF8
# New strs for every step, or the first success would leave nothing to allocate.
def new(): return ["".join(["\\xe9"] * 40), {"".join(["\\u65e5", str(i)]): "".join(["\\U0001f680"] * n) for i, n in enumerate((1, 9, 600))}]
want = dumps(new())
cached = 0
for option in (OPT_CACHE_UTF8, OPT_CACHE_UTF8 | OPT_SORT_KEYS, OPT_CACHE_UTF8 | OPT_INDENT_2):
    want = dumps(new(), option=option & ~OPT_CACHE_UTF8)
    for once in (0, 1):
        for k in range(400):
            doc = new()
            result, exc, failures = lib.oom_call(dumps, (doc,), {"option": option}, k, once)
            if failures == 0: break
            cached += 1
            if exc is None: assert result == want
            else: assert type(exc) is MemoryError, repr(exc)
            assert dumps(doc, option=option) == dumps(doc, option=option & ~OPT_CACHE_UTF8) == want
        else:
            raise AssertionError("never ran out of failure points")
        assert result == want
assert cached > 6 * 7, cached
print("injected", injected)
"""


def test_allocation_failures(tmp_path):
    so = tmp_path / "oom.so"
    link = ["-bundle", "-undefined", "dynamic_lookup"] if sys.platform == "darwin" else ["-shared"]
    subprocess.run([needs.compiler(), "-std=c11", "-O1", "-fPIC", *link, "-I" + sysconfig.get_path("include"),
                    "fuzz/alloc_failures.c", "-o", str(so)], cwd=ROOT, check=True)
    run(BODY % str(so))
