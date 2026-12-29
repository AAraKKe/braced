"""Allocation failure at every point of a dumps call: MemoryError (or the JSONEncodeError that was
being raised), no fault, no leak. Uses the allocator hook in fuzz/alloc_failures.c."""

import os
import sys

import pytest

import braced
import needs
from test_dumps_hostile import PRELUDE, run
from test_loads_common import SANITIZER

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BODY = """
import ctypes
lib = ctypes.PyDLL(%r)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long,
                         ctypes.c_int]
lib.oom_prepare()
class Y: pass
def default(o): return {"d": ["x" * 2000, 1.5]}
def bad_default(o): raise ValueError
docs = [
    (["a" * 100] * 400, {}),
    ({"a" * 16300: [None] * 9000}, {}),
    ([{"a" * 16300: [{"b": "c" * 9000}], "d": [{}]}], {}),
    (["a" * 16300] + [1.5] * 9000, {}),
    ([("\\x00" * 700), "\\u65e5" * 5000, "\\xe9\\U0001f680" * 900], {}),
    ({str(i): {str(j): [i, j] for j in range(30)} for i in range(30)}, {"option": OPT_SORT_KEYS}),
    ({str(i): {str(j): [i, j] for j in range(9)} for i in range(30)}, {"option": OPT_INDENT_2}),
    ([braced.Fragment("\\xe9" * 3000), braced.Fragment(b"1" * 9000)], {}),
    ([Y(), [Y()]], {"default": default}),
    ([Y()], {"default": bad_default}),
    ([Y()], {}),
    ("\\ud800", {}), (2**70, {}), ([1, 2, 3], {}),
    ([[i, i + 0.5, -(2**62)] for i in range(3000)], {}),        # rows without a reference of their own
    ([[7] * 5] * 1360 + [[1, "x" * 40000, 1], [2]], {}),        # grows in a row that ends that: 1360 * 12 bytes fit in 16 KiB, the string does not
    ([[], [1]] * 6000, {}),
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


# What a call needs when it is the first one of its thread, and what is only allocated now and then.
MORE = """
import datetime, uuid
class Offset(datetime.tzinfo):
    def utcoffset(self, dt): return datetime.timedelta(hours=1)
    def dst(self, dt): return None
class C: pass
Long = type("N" * 500, (), {})
import dataclasses
@dataclasses.dataclass
class D:
    a: int
    _b: int = 2
@dataclasses.dataclass(slots=True)
class S:
    a: str
d = D(1); d.extra = 3
def nested(o): return dumps([o.__class__.__name__] * 3000).decode()[:20]
def legacy():       # a str that is only made ready to be read when somebody asks
    api = ctypes.pythonapi
    api.PyUnicode_FromUnicode.restype, api.PyUnicode_FromUnicode.argtypes = ctypes.py_object, [ctypes.c_void_p, ctypes.c_ssize_t]
    api.PyUnicode_AsUnicode.restype, api.PyUnicode_AsUnicode.argtypes = ctypes.c_void_p, [ctypes.py_object]
    s = api.PyUnicode_FromUnicode(None, 3)
    ctypes.memmove(api.PyUnicode_AsUnicode(s), ctypes.create_unicode_buffer("a\\xe9b"), 3 * ctypes.sizeof(ctypes.c_wchar))
    return s
same = lambda doc: lambda: doc
docs = [
    (same([1, 2]), {}), (same(["x" * 100] * 4000), {}), (same([C(), C()]), {"default": nested}),
    (same(C()), {}), (same(Long()), {}), (same(datetime.datetime(2000, 1, 1, tzinfo=Offset())), {}),
    (same([d, D(2), S("x"), S("y")]), {}), (same(uuid.UUID(int=5)), {}),
]
if sys.version_info < (3, 12):
    import enum
    class E(enum.Enum): A = 1
    def key():      # a str that is a key itself has been made ready by its hash
        E.A._value_ = legacy()
        return {E.A: 1}
    docs += [(legacy, {}), (lambda: braced.Fragment(legacy()), {}), (key, {"option": braced.OPT_NON_STR_KEYS}),
             (key, {"option": braced.OPT_NON_STR_KEYS | OPT_SORT_KEYS})]
# The C dumps keeps 128 KiB free, and with musl a thread of older Pythons has no more by default.
size = 0 if dumps.__module__ == "braced._dumps_rs" else 1 << 20
stacks.run(size, dumps, 1)
injected = 0
for make, kwargs in docs:
    try: want = dumps(make(), **kwargs)
    except JSONEncodeError as e: want = str(e)
    for once in (0, 1):
        for k in range(400):
            doc = make()
            got = []
            stacks.run(size, lambda: got.append(lib.oom_call(dumps, (doc,), kwargs, k, once)))
            (result, exc, failures), = got
            if failures == 0:
                assert (result if exc is None else str(exc)) == want, (result, exc)
                break
            injected += 1
            if exc is None: assert result == want, (result, want)
            # what `default` raises is the cause of a JSONEncodeError
            elif "default" in kwargs: assert isinstance(exc, (MemoryError, JSONEncodeError)), repr(exc)
            else: assert type(exc) is MemoryError or str(exc) == want, repr(exc)
        else: raise AssertionError("never ran out of failure points")
assert injected > 2 * len(docs), injected
"""

# The first call of the process, which looks up what is kept from then on. A new process for each step,
# and the parent never calls dumps. On the main thread, whose stack glibc reads from a file.
FIRST = """
import dataclasses, datetime, enum, os, uuid
class E(enum.Enum): A = 5
@dataclasses.dataclass
class D:
    a: int
d = D(1); d.extra = 3
@dataclasses.dataclass(slots=True)
class S:
    a: str
docs = [([[1]], b"[[1]]"), (datetime.date(2000, 1, 2), b'"2000-01-02"'), (E.A, b"5"), (d, b'{"a":1,"extra":3}'),
        (uuid.UUID(int=5), b'"00000000-0000-0000-0000-000000000005"'), (S("x"), b'{"a":"x"}')]
steps = 0
for doc, want in docs:
    for once in (0, 1):
        for k in range(400):
            pid = os.fork()
            if pid == 0:
                status = 99
                try:
                    result, exc, failures = lib.oom_call(dumps, (doc,), {}, k, once)
                    assert type(exc) is MemoryError if result is None else result == want, (repr(exc), result)
                    del exc
                    assert dumps(doc) == want    # nothing wrong has been kept
                    status = 0 if failures else 100
                except BaseException as e: print(doc, k, once, repr(e), flush=True)
                finally: os._exit(status)
            status = os.waitpid(pid, 0)[1]
            assert status in (0, 100 << 8), (doc, k, once, status)
            if status: break
            steps += 1
        else: raise AssertionError("never ran out of failure points")
assert steps > 4 * len(docs), steps
print("steps", steps)
"""

# In a new process for each step, as the module is set up once. It is loaded before, because the loader
# of the system may end the process if there is no memory.
IMPORT = """
import _imp, gc, importlib.util, os, types
ONCE, COLLECT_THEN = 1, 4
package = importlib.util.find_spec("braced")
sys.modules["braced"] = braced = types.ModuleType("braced")     # whose own code would import the module
braced.__path__ = package.submodule_search_locations
import braced._braced
spec = importlib.util.find_spec("braced._dumps_rs")
ctypes.CDLL(spec.origin)
steps = 0
nested = []
def import_again(phase, info):
    if phase == "start" and not nested: nested.append(_imp.create_dynamic(spec))
def with_collection(k):     # before 3.12 it starts when the exception is made, and imports the module as well
    spare = [MemoryError() for _ in range(20)]
    gc.collect()
    gc.disable()
    due = [[] for _ in range(1000)]
    gc.callbacks.append(import_again)
    try: raise KeyError
    except KeyError: return lib.oom_call(_imp.create_dynamic, (spec,), {}, k, ONCE | COLLECT_THEN)
    finally: gc.callbacks.remove(import_again)
for how in (0, ONCE, ONCE | COLLECT_THEN)[:3 if sys.version_info < (3, 12) else 2]:
    for k in range(2000):
        pid = os.fork()
        if pid == 0:
            status = 99
            try:
                error = braced._braced.JSONEncodeError
                before = sys.getrefcount(error)
                result, exc, failures = lib.oom_call(_imp.create_dynamic, (spec,), {}, k, how) if how <= ONCE else with_collection(k)
                assert all(m.dumps([1]) == b"[1]" for m in nested)
                assert type(exc) is MemoryError if result is None else result.dumps([1]) == b"[1]", repr(exc)
                del exc
                if result is None: result = _imp.create_dynamic(spec)
                # a failed import has kept nothing, or all for the next one
                assert sys.getrefcount(error) == before + 1, "a reference is left"
                status = 0 if failures else 100
            except BaseException as e: print(repr(e), flush=True)
            finally: os._exit(status)
        status = os.waitpid(pid, 0)[1]
        assert status in (0, 100 << 8), (k, how, status)
        if status: break
        steps += 1
    else: raise AssertionError("never ran out of failure points")
assert steps > 60, steps     # fewer mean that it had been set up already
# The other import in the middle of one that succeeds. A thread that uses its module already must not notice the rest.
import enum, threading
class E(enum.Enum): A = "a"
started, go = threading.Event(), threading.Event()
def default(o):
    started.set()
    assert go.wait(60)
    return [E.A, {"b": braced._braced.Fragment(b"[]"), "c": E.A}]
def use():
    try: written.append(nested[0].dumps([object()], default))
    except BaseException as e: written.append(e)
def import_and_use(phase, info):
    if phase == "start" and not nested:
        import_again(phase, info)
        gc.callbacks.remove(import_and_use)
        user.start()
        assert started.wait(60)
written = []
used = 0
gc.set_threshold(40)
for wait in range(42):
    pid = os.fork()
    if pid == 0:
        status = 99
        try:
            user = threading.Thread(target=use)     # CPython 3.13.0 cannot start one that was made before the fork
            gc.collect()
            gc.disable()
            due = [[] for _ in range(wait)]
            gc.callbacks.append(import_and_use)
            gc.enable()
            module = _imp.create_dynamic(spec)
            gc.disable()
            go.set()
            if nested: user.join()
            assert written == [b'[["a",{"b":[],"c":"a"}]]'][:len(nested)], written
            assert all(m.dumps([1]) == b"[1]" for m in [module, *nested])
            status = 0 if nested else 100
        except BaseException as e: print(repr(e), flush=True)
        finally: os._exit(status)
    status = os.waitpid(pid, 0)[1]
    assert status in (0, 100 << 8), (wait, status)
    used += status == 0
assert used > 3 or sys.version_info >= (3, 12), used
"""

# Before 3.12 an exception that is made for a failed allocation can start the garbage collector, which calls Python
# code. That must not happen while `dumps` holds references that it has not taken. The collector does start if an
# exception is being handled, no spare MemoryError is left, and enough containers have been made since the last time.
COLLECT = """
ONCE, COLLECT = 1, 2
lib.oom_least.restype, lib.oom_least.argtypes = None, [ctypes.c_size_t]
spare = []
events = []
problems = []
def counts(objects): return [sys.getrefcount(o) for o in objects]
def dumps_without_memory(root, k, how, action, option=0, held=(), collect=True):
    """ + '''"""The collector calls action() when it starts during the call."""''' + """
    def callback(phase, info):
        if phase == "start" and not events:
            events.append(phase)
            # A reference that dumps has given back but not taken yet would be missing here.
            if any(now < was for now, was in zip(counts(held), before)): problems.append("reference missing")
            action()
    gc.disable()
    events.clear()
    spare.extend([MemoryError() for _ in range(20)])
    due = [[] for _ in range(2000)]
    ours = [root, root[0], root[0][0], other, other[0], other[0][0]]
    held = [*ours, *held]       # the caller may drop some of these
    before = counts(held)
    gc.callbacks.append(callback)
    try:
        raise KeyError
    except KeyError:
        try: return lib.oom_call(dumps, (root, None, option), {}, k, how | (COLLECT if collect else 0))
        finally:
            assert gc.isenabled() == collect        # as before the call
            gc.callbacks.remove(callback)
            gc.enable()
            assert counts(ours) == before[:len(ours)]
            assert not problems, problems
def rows(): return [["".join(["x"] * 50), i, 1.5, {"".join(["k", str(i)]): "".join(["v", str(i)])}] for i in range(3000)]
def numbers(): return [[i, 1.5, -(2**62) - i] for i in range(3000)]     # written without a reference to a row
other = [[["".join(["y", str(i)])]] for i in range(200)]
other_want = dumps(other)
junk = []
def empty(part):
    part.clear()
    junk[:] = [bytes([255]) * 70 for _ in range(20000)]      # where the items have been
def nested(part):
    assert dumps(other) == other_want
"""
# The collector runs Python code, which needs some memory, and CPython itself needs it for the exception. So either
# one allocation fails, or all large ones.
BORROWED = COLLECT + """
for make in (rows, numbers):
    failed = 0
    for action in (empty, nested):
        for how, least in ((ONCE, 0), (ONCE, 10000), (0, 10000)):
            lib.oom_least(least)
            for k in range(100):
                part = make()
                root = [[part, "after"]]
                want = dumps(root)
                result, exc, failures = dumps_without_memory(root, k, how, lambda: action(part))
                if exc is None: assert result == want, (k, how, len(result), len(want))
                else: assert failures and type(exc) is MemoryError, repr(exc)
                del exc
                if not failures: break
                failed += 1
            else: raise AssertionError("never ran out of failure points")
            assert dumps(other) == other_want
    assert failed >= 8, failed
lib.oom_least(10000)
for how in (ONCE, 0):       # the collector was off and stays off
    root = [[rows(), "after"]]
    result, exc, failures = dumps_without_memory(root, 0, how, lambda: None, collect=False)
    assert failures and not events and (result == dumps(root) if exc is None else type(exc) is MemoryError)
"""
# The last allocation of a call cuts the result to its size. If it fails, everything has to be in order for Python code.
CUT = COLLECT + """
lib.oom_least(4000)
ran = 0
for option in (OPT_SORT_KEYS, 0):
    for k in range(100):
        keys = ["".join(["k", str(99 - i)]) for i in range(100)]
        values = [["".join(["v", str(i)])] for i in range(100)]
        d = dict(zip(keys, values))
        root = [[d, "x" * 100000]]
        more = [root, root, root, root[0], root[0], root[0], d, d, d]
        want = dumps(root, None, option)
        def action():
            keys.clear(); values.clear()
            junk[:] = [[bytes([255]) * 40] for _ in range(300)]
            nested(None)
        result, exc, failures = dumps_without_memory(root, k, ONCE, action, option, keys + values)
        if exc is None: assert result == want
        else: assert failures and type(exc) is MemoryError, repr(exc)
        ran += exc is not None and len(events)
        del exc
        assert dumps(root, None, option) == want
        if not failures: break
    else: raise AssertionError("never ran out of failure points")
assert ran >= 2 or sys.version_info >= (3, 12), ran
"""
# A str from the old API of CPython gets its final form when it is written. That can fail for lack of memory, or, where
# wchar_t has 32 bits, because of a character that does not exist.
LEGACY = COLLECT + """
def old(*chars):
    api = ctypes.pythonapi
    api.PyUnicode_FromUnicode.restype, api.PyUnicode_FromUnicode.argtypes = ctypes.py_object, [ctypes.c_void_p, ctypes.c_ssize_t]
    api.PyUnicode_AsUnicode.restype, api.PyUnicode_AsUnicode.argtypes = ctypes.c_void_p, [ctypes.py_object]
    s = api.PyUnicode_FromUnicode(None, len(chars))
    size = ctypes.sizeof(ctypes.c_wchar)
    data = b"".join(c.to_bytes(size, sys.byteorder) for c in chars)
    ctypes.memmove(api.PyUnicode_AsUnicode(s), data, len(data))
    return s
def attempt(chars, k, action, collect=True):
    part = rows()[:20] + [["".join(["a", "b"]), old(*chars), "c"]]
    return dumps_without_memory([[part, "after"]], k, ONCE, lambda: action(part), collect=collect)
for action in (empty, nested):
    failed = 0
    while True:
        result, exc, failures = attempt((97, 0xe9, 98), failed, action)
        if not failures: break
        assert type(exc) is MemoryError, (result, repr(exc))
        failed += 1
    assert failed and "\xe9" in result.decode()
    if ctypes.sizeof(ctypes.c_wchar) == 4:
        result, exc, failures = attempt((97, 0x110000, 98), 10**6, action)
        assert result is None and not failures
result, exc, failures = attempt((97, 0xe9, 98), 0, empty, collect=False)
assert type(exc) is MemoryError and failures and not events
assert dumps(other) == other_want
"""

def test_allocation_failures(tmp_path):
    run(BODY % needs.library(os.path.join(ROOT, "fuzz", "alloc_failures.c"), tmp_path))


@pytest.mark.parametrize("body", (BORROWED, CUT, pytest.param(LEGACY, marks=pytest.mark.skipif(
    sys.version_info >= (3, 12), reason="no such strings since 3.12"))), ids=("output", "cut", "legacy strings"))
def test_collection_when_memory_runs_out(body, tmp_path):
    library = needs.library(os.path.join(ROOT, "fuzz", "alloc_failures.c"), tmp_path)
    run(BODY.partition("class Y")[0] % library + body)


@pytest.mark.skipif(sys.platform == "win32", reason="malloc cannot be replaced from outside")
@pytest.mark.skipif(bool(SANITIZER), reason="the sanitizer has replaced malloc")
@pytest.mark.parametrize("name", ("calls", "first", "threads", "import", "threads, C dumps"))
def test_malloc_failures(name, tmp_path):
    """The same for all of malloc, where the allocations of Rust and of the C library come from, too."""
    extra = {}
    if name == "first" and braced.dumps.__module__ != "braced._dumps_rs":
        pytest.skip("the C dumps knows no dates, enums, dataclasses and UUIDs")
    if name == "threads, C dumps":
        if not hasattr(braced._braced, "dumps"):
            pytest.skip("built without the C dumps")
        name, extra = "threads", {"BRACED_DUMPS": "c"}
    library = needs.library(os.path.join(ROOT, "fuzz", "alloc_failures.c"), tmp_path, "-DFAIL_MALLOC")
    setup = BODY.partition("class Y")[0]
    body = {"calls": BODY, "first": setup + FIRST, "threads": setup + MORE, "import": setup + IMPORT}[name]
    prelude = "import sys\n" if name == "import" else PRELUDE
    # Freed memory is overwritten, on macOS and with glibc.
    run(body % library, prelude=prelude, MallocScribble="1", MALLOC_PERTURB_="85", **needs.FROM_MALLOC,
        **needs.preload(library), **extra)
