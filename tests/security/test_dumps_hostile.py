"""Hostile objects and callbacks against braced.dumps.

Each case runs in its own interpreter. Whatever the callback does, the outcome must be a normal
result or a Python exception. An exit status that is the number of a fatal signal counts as a fault,
too, for environments with a signal handler that exits like that, and so does a sanitizer report."""

import ctypes
import os
import subprocess
import sys

import pytest

import needs

TESTS = str(needs.ROOT / "tests")

PRELUDE = f"FREE_THREADED = {needs.FREE_THREADED}" + """
import functools, gc, sys, threading, time
import braced, stacks
from braced import dumps, JSONEncodeError, OPT_SORT_KEYS, OPT_INDENT_2
class X: pass
def raises(exc, f, *a, **k):
    try:
        f(*a, **k)
    except exc as e:
        return e
    raise AssertionError("did not raise %r" % (exc,))
"""


def child_env():
    """The ASan runtime removes itself from DYLD_INSERT_LIBRARIES; put it back for children."""
    env = dict(os.environ)
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None)
        libc._dyld_get_image_name.restype = ctypes.c_char_p
        for i in range(libc._dyld_image_count()):
            name = os.fsdecode(libc._dyld_get_image_name(i) or b"")
            if "libclang_rt.asan" in name:
                env["DYLD_INSERT_LIBRARIES"] = name
    return env


def run(body, timeout=600, prelude=PRELUDE, **extra):
    """extra: environment variables. Returns what the case printed."""
    code = prelude + body + "\nprint('completed')\n"
    env = dict(child_env(), **extra)
    env["PYTHONPATH"] = os.pathsep.join([*filter(None, [env.get("PYTHONPATH")]), TESTS])
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=timeout, env=env)
    detail = f"exit status {p.returncode}\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}"
    assert not needs.memory_fault(p.returncode), "memory fault: " + detail
    assert "Sanitizer" not in p.stderr and "runtime error:" not in p.stderr, detail
    assert p.returncode == 0 and p.stdout.endswith("completed\n"), detail
    return p.stdout


CASES = {
    # a default callback that empties, shrinks or replaces the container being written
    "list_clear": """
lst = [X()] + list(range(1000))
def default(o): lst.clear(); return None
assert dumps(lst, default=default) == b"[null]"
""",
    "list_shrink": """
lst = [X()] + [str(i) * 50 for i in range(1000)]
def default(o): del lst[1:]; return None
assert dumps(lst, default=default) == b"[null]"
""",
    "dict_clear": """
d = {("k%d" % i) * 20: ("v%d" % i) * 30 for i in range(200)}
d = {"first": X(), **d}
def default(o): d.clear(); return None
raises(RuntimeError, dumps, d, default=default)
""",
    # other mutations
    "argument_freed": """
lst = [X()]
def default(o):
    lst.clear()
    del o
    gc.collect()
    return [str(i) * 100 for i in range(100)]
assert len(braced.dumps(lst, default=default)) > 1000
""",
    "list_grows_forever": """
lst = [X()]
def default(o): lst.append(X()); return 1
assert dumps(lst, default=default) == b"[1]"
""",
    "list_items_replaced": """
lst = [X() for _ in range(500)]
def default(o): lst[:] = [X() for _ in range(500)]; return "x" * 100
assert dumps(lst, default=default).count(b"x" * 100) == 500
""",
    "dict_grows": """
d = {"a": X(), "b": 1}
def default(o): d.update((str(i), i) for i in range(1000)); return None
e = raises(RuntimeError, dumps, d, default=default)
assert "changed size" in str(e)
""",
    "dict_entries_replaced_same_size": """
d = {str(i) * 30: X() for i in range(100)}
n = 0
def default(o):
    global n
    n += 1
    k = next(iter(d))
    del d[k]
    d["new%d" % n] = X()
    return "v" * 50
try:
    dumps(d, default=default)
except RuntimeError:
    pass
assert n <= 100
""",
    "dict_rebuilt_same_size": """
d = {str(i) * 30: X() for i in range(100)}
def default(o):
    items = [(k + "'", X()) for k in d]
    d.clear()
    gc.collect()
    d.update(items)
    return None
try:
    dumps(d, default=default)
except RuntimeError:
    pass
""",
    "ancestors_cleared": """
inner = {"x": [X(), "tail" * 10], "y": "z" * 100}
mid = [inner, "after" * 10]
outer = {"mid": mid, "end": "e" * 100}
def default(o):
    inner.clear(); mid.clear(); outer.clear()
    gc.collect()
    return "d" * 5000
raises(RuntimeError, dumps, outer, default=default)
""",
    "finalizer_mutates_parent": """
class Bomb:
    def __init__(self, f): self.f = f
    def __del__(self): self.f()
lst = []
lst.extend([[Bomb(lst.clear), X()], *("s%d" % i for i in range(1000))])
def default(o):
    if type(o) is X: lst[0] = None   # our reference to the inner list is now the last one
    return None
out = dumps(lst, default=default)
assert out == b"[[null,null]]", out[:50]
d = {}
d.update({"a": [Bomb(d.clear), X()], **{"k%d" % i: "v" * i for i in range(300)}})
def default(o):
    if type(o) is X: d["a"] = None
    return None
raises(RuntimeError, dumps, d, default=default)
""",
    "default_result_mutated_later": """
shared = [X(), X(), *range(500)]
calls = 0
def default(o):
    global calls
    calls += 1
    if calls == 1: return shared
    shared.clear()
    return calls
assert dumps(X(), default=default) == b"[2]"
""",
    "sorted_dict_cleared": """
d = {("k%d" % i) * 20: X() for i in range(200)}
def default(o): d.clear(); gc.collect(); return None
assert dumps(d, default=default, option=OPT_SORT_KEYS).count(b"null") == 200
""",
    "sorted_nested_mutation_and_error": """
n = 0
def default(o):
    global n
    n += 1
    d.pop(str(n % 40), None)
    if n == 700: raise ValueError("stop")
    return [n]
for option in (OPT_SORT_KEYS, OPT_SORT_KEYS | OPT_INDENT_2):
    n = 0
    d = {str(i): {str(j): X() for j in range(40)} for i in range(40)}
    e = raises(JSONEncodeError, dumps, d, default=default, option=option)
    assert type(e.__cause__) is ValueError
""",
    "indent_mutations": """
lst = [X(), *("s" * 60 for _ in range(1000))]
d = {"a": X(), **{str(i): i for i in range(100)}}
def default(o): lst.clear(); d.clear(); return {"k": []}
assert dumps(lst, default=default, option=OPT_INDENT_2).endswith(b"}\\n]")
d["a"] = X()
d["b"] = 1
raises(RuntimeError, dumps, d, default=default, option=OPT_INDENT_2)
""",
    # results, errors and recursion
    "default_returns_itself": """
e = raises(JSONEncodeError, dumps, X(), default=lambda o: o)
assert str(e) == "default serializer exceeds recursion limit"
""",
    "default_returns_wrapped_self": """
e = raises(JSONEncodeError, dumps, X(), default=lambda o: [o])
assert "recursion limit" in str(e).lower()
e = raises(JSONEncodeError, dumps, X(), default=lambda o: {"k": (o,)})
assert "recursion limit" in str(e).lower()
""",
    "default_raises": """
def default(o): raise ValueError("boom")
for doc in (X(), [X()], {"a": [1, {"b": X()}]}, (X(),)):
    e = raises(JSONEncodeError, dumps, doc, default=default)
    assert str(e) == "Type is not JSON serializable: X"
    assert type(e.__cause__) is ValueError and str(e.__cause__) == "boom"
    assert e.__cause__.__traceback__ is not None
""",
    "default_raises_base_exception": """
def default(o): raise KeyboardInterrupt
e = raises(JSONEncodeError, dumps, [X()], default=default)
assert type(e.__cause__) is KeyboardInterrupt
""",
    "default_not_callable": """
e = raises(JSONEncodeError, dumps, [X()], default=1)
assert type(e.__cause__) is TypeError
""",
    "reentrant": """
def default(o):
    return braced.Fragment(dumps({"again": [1.5, "x" * 5000]}))
doc = {"a" * 3000: X(), "b": [X(), X()]}
out = dumps(doc, default=default)
inner = b'{"again":[1.5,"' + b"x" * 5000 + b'"]}'
assert out == b'{"' + b"a" * 3000 + b'":' + inner + b',"b":[' + inner + b"," + inner + b"]}"
""",
    "reentrant_same_document": """
depth = 0
doc = {"a": [X(), "s" * 4000]}
def default(o):
    global depth
    depth += 1
    if depth > 20: doc.clear(); return None
    return braced.Fragment(dumps(doc, default=default))
try:
    dumps(doc, default=default)
except (RuntimeError, JSONEncodeError):
    pass
""",
    "reentrant_unbounded": """
doc = X()
for _ in range(250): doc = [doc]
def default(o): return dumps(doc, default=default)
raises((JSONEncodeError, RecursionError), dumps, doc, default=default)
""",
    "reentrant_unbounded_without_python_frames": """
doc = X()
for _ in range(250): doc = {"k": doc}
f = functools.partial(dumps, doc)
class D:
    pass
def make():
    cell = []
    default = functools.partial(lambda c, o: dumps(doc, default=c[0]), cell)
    cell.append(default)
    return default
raises((JSONEncodeError, RecursionError), dumps, doc, default=make())
""",
    "reentrant_unbounded_in_thread": """
doc = X()
for _ in range(250): doc = (doc,)
def default(o): return dumps(doc, default=default)
def work(): raises((JSONEncodeError, RecursionError), dumps, doc, default=default)
for size in (256 * 1024, 1024 * 1024):
    stacks.run(size, work)
""",
    "reentrant_on_a_stack_at_the_end_of_memory": """
import ctypes
class X: pass
# The C `dumps` wants to leave 128 KiB. That far above the start of each of these stacks there is no memory any more.
size, reserve, got = 64 << 10, 128 << 10, 0
if sys.platform == "linux" and sys.maxsize < 2**32:     # elsewhere no stack is there
    libc = ctypes.CDLL(None)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    for end in range(2**32 - 4096, 2**32 + size - reserve, -4096):
        got = libc.mmap(end - size, size, 3, 0x22 | 0x100000, -1, 0)    # private, anonymous, MAP_FIXED_NOREPLACE
        if got == end - size: break
        if got != 2**32 - 1: libc.munmap(ctypes.c_void_p(got), ctypes.c_size_t(size))
        got = 0
if not got: print("skip: no stack can be at the end of memory")     # on a 32-bit system that part is the kernel's, too
else:
    doc = X()
    for _ in range(100): doc = [doc]
    def default(o): return dumps(doc, default=default)
    ended = []
    @ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)
    def work(_):
        try: dumps(doc, default=default)
        except (JSONEncodeError, RecursionError) as e: ended.append(e)
    attr, thread = ctypes.create_string_buffer(256), ctypes.c_ulong()
    assert libc.pthread_attr_init(attr) == 0
    assert libc.pthread_attr_setstack(attr, ctypes.c_void_p(got), ctypes.c_size_t(size)) == 0
    assert libc.pthread_create(ctypes.byref(thread), attr, work, None) == 0
    assert libc.pthread_join(thread, None) == 0
    assert ended
""",
    "other_threads_mutate": """
import random
lst = []; d = {}
stop = False
def refill():
    r = random.Random(1)
    while not stop:
        k = r.randrange(4)
        if k == 0: lst.clear()
        elif k == 1: lst.extend([X(), "s" * r.randrange(100), [X()], {"q": X()}])
        elif k == 2: d.clear()
        else: d.update({str(r.random()): X() for _ in range(5)})
        if r.random() < 0.2: time.sleep(0)
sys.setswitchinterval(1e-6)
threads = [threading.Thread(target=refill) for _ in range(3)]
for t in threads: t.start()
def default(o): time.sleep(0); return "r" * 30
end = time.monotonic() + 3
while time.monotonic() < end:
    for doc in (lst, d, [lst, d]):
        for option in (0, OPT_SORT_KEYS, OPT_INDENT_2):
            try: dumps(doc, default=default, option=option)
            except (RuntimeError, JSONEncodeError): pass
stop = True
for t in threads: t.join()
""",
    # limits
    "depth": """
def nest(wrap, n):
    doc = 1
    for _ in range(n): doc = wrap(doc)
    return doc
for option in (0, OPT_INDENT_2, OPT_SORT_KEYS):
    for wrap in (lambda v: [v], lambda v: (v,), lambda v: {"k": v}, lambda v: [{"k": (v,)}]):
        if wrap(1) != [{"k": (1,)}]:
            dumps(nest(wrap, 254), option=option)
            for n in (255, 256, 100000):
                e = raises(JSONEncodeError, dumps, nest(wrap, n), option=option)
                assert str(e) == "Recursion limit reached"
        else:
            dumps(nest(wrap, 84), option=option)
            raises(JSONEncodeError, dumps, nest(wrap, 85), option=option)
""",
    "circular": """
l = []; l.append(l)
d = {}; d["d"] = d
t = ([],); t[0].append(t)
for doc in (l, d, t):
    for option in (0, OPT_SORT_KEYS, OPT_INDENT_2):
        raises(JSONEncodeError, dumps, doc, option=option)
""",
    "default_chain_limit": """
def default(o):
    global n
    n += 1
    return "done" if n == limit else X()
for limit in (1, 254, 255):
    n = 0
    assert dumps(X(), default=default) == b'"done"'
n, limit = 0, 256
raises(JSONEncodeError, dumps, X(), default=default)
n, limit = 0, 1   # the counter is per nesting level, not per document
assert dumps([X() for _ in range(1000)], default=lambda o: 1).count(b"1") == 1000
""",
    # sizes
    "huge_strings": """
n = 40_000_000
for unit, width in (("\\0", 6), ("a", 1), ('"', 2), ("\\xe9", 2), ("\\u65e5", 3), ("\\U0001f680", 4)):
    s = unit * n
    out = dumps(s)
    assert len(out) == n * width + 2, unit
    assert out[:1] == out[-1:] == b'"'
    del out
    k = dumps({s: s})
    assert len(k) == 2 * (n * width + 2) + 3
    del k, s
""",
    "closing_brackets_at_every_buffer_offset": """
deep = "x"
for _ in range(250): deep = [deep]
for n in range(3000, 3700):
    assert dumps(["s" * n, deep]).endswith(b"]" * 251)
for n in range(0, 600):
    for doc in (["\\x01" * n] * 8, ["a" * n, *range(300), 1.5, None, True], {"k" * n: -1.7976931348623157e308}):
        dumps(doc); dumps(doc, option=OPT_INDENT_2)
""",
    "long_string_before_numbers": """
# one long escape-dense string eats what a naive per-item budget set aside for its siblings
for n in (1, 10, 100, 1000, 5000):
    doc = ["\\x00" * n] + [1.7976931348623157e308] * 500
    assert dumps(doc).count(b"e+308") == 500
    assert dumps(tuple(doc)).count(b"e+308") == 500
    assert dumps([doc] * 20).count(b"e+308") == 10000
""",
    "fragments": """
for bad in (None, 1, bytearray(b"1"), X(), type("B", (bytes,), {})(b"1"), type("S", (str,), {})("1")):
    e = raises(JSONEncodeError, dumps, [braced.Fragment(bad)])
    assert "Fragment's content is not of type bytes or str" in str(e)
raises(JSONEncodeError, dumps, braced.Fragment("\\ud800"))
big = braced.Fragment(b"9" * 10_000_000)
assert len(dumps([big, big])) == 20_000_003
""",
}


SLOW = ("other_threads_mutate", "huge_strings")


@pytest.mark.parametrize("name", [pytest.param(n, marks=pytest.mark.slow) if n in SLOW else n for n in CASES])
def test_hostile(name):
    out = run(CASES[name])
    if out.startswith("skip: "):
        pytest.skip(out.splitlines()[0][6:])
