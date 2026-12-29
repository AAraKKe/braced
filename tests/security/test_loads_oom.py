"""Allocation failure at every allocation of a parse, and leak checks."""

import os
from pathlib import Path

import pytest

import needs
from test_loads_common import SANITIZER
from test_loads_hostile import run_child
from test_loads_keycache import build_variant, run_variant

import braced

ROOT = Path(__file__).resolve().parent.parent.parent
TESTS = str(ROOT / "tests")

OOM = r"""
import ctypes, gc, random, sys
sys.path.insert(0, TESTS)
import braced
from test_loads_common import exact, rand_document, std_loads
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
r = random.Random(5)
bs = chr(92)
docs = [
    b'{"a":{"b":[1.5,[2.5,"' + b"x" * 300 + b'"]],"c":{}},"d":[[],{}]}',
    b"[" + b"1," * 140_000 + b"1]",     # its value stack grows many times, and is too large to be kept
    ("[" + ",".join(str(1.5 * i) for i in range(700)) + "]").encode(),
    ("[" + ",".join('"%d%s"' % (i, "e" * 30) for i in range(300)) + "]").encode(),
    ("{" + ",".join('"key%d":{"v%d":[%d]}' % (i, i, i + 5000) for i in range(120)) + "}").encode(),
    ('["' + (bs + "u00e9" + bs + "n") * 400 + '","' + "日" * 2000 + '","' + "\U0001f680é" * 300 + '"]').encode(),
    ('["' + "a" * 900 + bs + "n" + "b" * 900 + '"]').encode(),
    b"[" * 600 + b"]" * 600, b'{"k":' * 300 + b"1" + b"}" * 300,
    ("[0." + "123456789" * 100 + "," + "7" * 300 + "e-200]").encode(),
    b"[" + b"[1,2],[3.5,4.5]," * 100 + b"0]", b"[" + b"300,7," * 900 + b"x]",
    b"[" + b"true,null," * 450 + b"x]",
    b'{"a":[1.5,"zzzzzzzzzzzzzzzzzzzzzz",{"b":[[],x]}]}', b'["\xff"]', b'["' + b"q" * 600 + b"\\", b"", b"[1" * 1025,
] + [rand_document(r) for _ in range(60)]
# The interpreter does some work for a function only once, after a number of calls. Its allocations are not the
# subject here, so let that be over for the code of the exception.
for _ in range(2000): braced.JSONDecodeError("", "", 0)
injected = 0
def sweep(doc, conv):
    global injected
    data = conv(doc)
    try: want, fails = exact(std_loads(doc.decode())), False
    except ValueError: want, fails = None, True
    for once in (0, 1):
        for k in range(STEPS):
            refs = sys.getrefcount(data)
            result, exc, failures = lib.oom_call(braced.loads, (data,), {}, k, once)
            if exc is None: assert not fails and exact(result) == want
            elif not failures or type(exc) is not MemoryError:
                assert fails and isinstance(exc, braced.JSONDecodeError), (doc[:80], repr(exc))
            del result, exc
            assert sys.getrefcount(data) == refs
            if isinstance(data, bytearray):
                data.append(32); data.pop()      # BufferError if still exported
            if not failures: break
            injected += 1
def all_docs():
    for doc in docs:
        for conv in (bytes, bytearray, memoryview) + ((bytes.decode,) if b"\xff" not in doc else ()):
            sweep(doc, conv)
for _ in range(4): all_docs(); gc.collect()      # the caches fill up slowly when most inserts fail
seen = []
for _ in range(16):     # how soon the caches are full depends on the seed of the hashes
    all_docs(); gc.collect(); seen.append(sys.getallocatedblocks())
    if len(seen) >= 3 and max(seen[-3:]) - min(seen[-3:]) < 200: break
else: raise AssertionError(seen)                 # tens of thousands of failures in each round, no trend
assert injected > 20000, injected
for doc in docs[:10]: assert exact(braced.loads(doc)) == exact(std_loads(doc))
print("injected", injected, seen)
"""


def test_allocation_failures(tmp_path):
    so = build_hook(tmp_path)
    print(run_child(OOM.replace("HOOK", repr(str(so))).replace("TESTS", repr(TESTS)).replace("STEPS", "3000")))


def test_no_memory_for_a_list_at_the_end(tmp_path):
    """CPython before 3.14.11 and 3.15.3, without the GIL, must not be asked for a list of n items, unless the list itself
    comes from the ones that it keeps for the next request. When the last thread is cleared, it stops keeping any, and a
    finalizer can still call loads."""
    out = run_child(r"""
import codecs, ctypes, os, sys
import braced
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
class Late:         # everything it needs is an argument: nothing else is left when it runs
    def __call__(self, name): return None
    def __del__(self, call=lib.oom_call, loads=braced.loads, write=os.write, ending=sys.is_finalizing, hash=hash,
                range=range, type=type, MemoryError=MemoryError, want=[[1, 2, 3, 4, 5, 6], [7, 8], [9]]):
        held = []
        for _ in range(4):
            # Each is as large as a list, and its hash is where a list has the pointer to its items. New lists get that
            # memory once those that CPython has kept are in use.
            old = [(i,) for i in range(20000)]
            for t in old: hash(t)
            old = t = None
            held.append([[] for _ in range(300)])
            k = 0
            while True:
                result, exc, failures = call(loads, (b"[[1,2,3,4,5,6],[7,8],[9]]",), {}, k, 1)
                if not failures: break
                if type(exc) is not MemoryError: write(1, b"wrong exception")
                result = exc = None
                k += 1
            if result == want and k and ending(): write(1, b"right ")
codecs.register(Late())     # released after the thread
""".replace("HOOK", repr(str(build_hook(tmp_path)))))
    assert out == "right " * 4


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork")
def test_no_memory_for_a_list_after_a_fork(tmp_path):
    """The same releases. After a fork the new process clears the states of the threads that it does not have, and CPython
    then stops keeping lists for the thread that is left."""
    out = run_child(r"""
import ctypes, os, sys, threading, traceback, warnings
import braced
warnings.simplefilter("ignore", DeprecationWarning)     # a fork with several threads
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
def sweep():
    held = []
    for _ in range(4):
        old = [(i,) for i in range(20000)]      # see the test before this one
        for t in old: hash(t)
        old = t = None
        held.append([[] for _ in range(300)])
        k = 0
        while True:
            result, exc, failures = lib.oom_call(braced.loads, (b"[[1,2,3,4,5,6],[7,8],[9]]",), {}, k, 1)
            if not failures: break
            assert type(exc) is MemoryError, exc
            result = exc = None
            k += 1
        assert result == [[1, 2, 3, 4, 5, 6], [7, 8], [9]] and k
started, done = threading.Event(), threading.Event()
other = threading.Thread(target=lambda: (started.set(), done.wait()))
other.start()
started.wait()
pid = os.fork()
if pid == 0:
    status = 1
    try:
        sweep()
        status = 0
    except BaseException:
        traceback.print_exc(file=sys.stdout)
    finally:
        sys.stdout.flush()
        os._exit(status)
print(os.waitpid(pid, 0)[1])
done.set()
other.join()
""".replace("HOOK", repr(str(build_hook(tmp_path)))))
    assert out == "0\n"


def test_spare_value_stack_keeps_its_size(tmp_path):
    """A call that takes it over allocates nothing but its result, and does not grow the stack again."""
    run_child("""
import ctypes, braced
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
doc = "[" + ",".join(["1"] * 50_000) + "]"
def allocations():      # which one is the first that can fail without consequences: the one after the last
    for k in range(100):
        result, exc, failures = lib.oom_call(braced.loads, (doc,), {}, k, 1)
        if not failures: return k
        assert type(exc) is MemoryError
for _ in range(3):
    braced.loads(doc)
    n = allocations()
    assert 1 <= n <= 3, n       # growing the stack from 512 entries to 65536 takes 7 more
""".replace("HOOK", repr(str(build_hook(tmp_path)))))


def build_hook(tmp_path):
    return needs.library(ROOT / "fuzz" / "alloc_failures.c", tmp_path)


# Before 3.12 the garbage collector can start in the middle of a parse, also when the exception for a failed allocation
# is made, if one is being handled and no spare MemoryError is left. The Python code that it calls can call `loads`.
COLLECT = r"""
import ctypes, gc, json, sys
import braced
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
ONCE, COLLECT = 1, 2
def text(name, n):      # strings, keys, ints, floats, objects of one shape and of others, long lists
    return json.dumps([{name: i, "%s%d" % (name, i % 7): [1.5 * i, i * 1000, [i, 2.5], "%s value %d" % (name, i)],
                        "\u00e9" * 3: {name: {"b": -i}}, "k": {name + "z" * 40: "a\n\u65e5" * i}} for i in range(n)]
                      + [list(range(5000, 5600))]).encode()
inner = [text("a", 5), text("b", 9), b'{"a":1,"x"', b'["a value 1",5001,' + b"1," * 700 + b"5002]"]
inner_want = [json.loads(t) if t[-1:] in b"}]" else None for t in inner]
starts = 0
def callback(phase, info):
    global starts
    if phase != "start": return
    starts += 1
    for t, want in zip(inner, inner_want):
        try: got = braced.loads(t)
        except braced.JSONDecodeError: got = None
        assert got == want
gc.callbacks.append(callback)
in_callback = []        # the allocation that fails can be one of the callback, if the collection came before it
problems = []
def unraisable(u): (in_callback if type(u.exc_value) is MemoryError else problems).append(repr(u.exc_value))
sys.unraisablehook = unraisable
spare = []
failed = 0
def loads_without_memory(doc, k, lists=50):
    gc.disable()
    spare.extend([MemoryError() for _ in range(3)])
    due = [[] for _ in range(lists)]
    try: raise KeyError
    except KeyError: return lib.oom_call(braced.loads, (doc,), {}, k, ONCE | COLLECT)
spare.extend([MemoryError() for _ in range(20)])
for doc in (text("a", 6), text("c", 12), b"[5001,5001,5002,123456789012,[1,2],{}]"):
    want = json.loads(doc)
    for threshold in (1, 30):
        gc.set_threshold(threshold)
        for k in range(100000):
            if k % 3 == 0: braced.loads(text("other%d" % k, 20))       # so that the caches hold something else
            result, exc, failures = loads_without_memory(doc, k)
            assert result == want if exc is None else failures and type(exc) is MemoryError, repr(exc)
            assert not in_callback or exc is None and failures == len(in_callback) == 1, (exc, failures, in_callback)
            in_callback.clear()
            del exc
            assert braced.loads(doc) == want
            assert not in_callback
            if not failures: break
            failed += 1
assert not problems, problems[:3]
# An int that a nested call puts into the cache stays there, and is not leaked, when the call around it fails.
fresh = 3000000001
got = []
def lookup(phase, info):
    if phase == "start" and not got: got.append(braced.loads(b"[%d]" % fresh)[0])
def forget():           # other ints in every slot of the cache
    for i in range(400): braced.loads(b"[" + b",".join(b"%d" % (2000 + 100 * i + j) for j in range(100)) + b"]")
nested = 0
for k in range(100000):
    gc.callbacks.clear()
    forget()
    gc.callbacks.append(lookup)
    result, exc, failures = loads_without_memory(b"[%d,%d]" % (fresh, fresh), k, 200)  # more than CPython has to reuse
    del result, exc
    gc.callbacks.clear()
    forget()
    assert not got or sys.getrefcount(got[0]) == 2, (k, sys.getrefcount(got[0]))
    nested += len(got)
    got.clear()
    if not failures: break
assert nested > 1 or sys.version_info >= (3, 12), nested
assert failed > 150 and (starts > failed or sys.version_info >= (3, 12)), (failed, starts)
"""


def test_collection_when_memory_runs_out(tmp_path):
    run_child(COLLECT.replace("HOOK", repr(str(build_hook(tmp_path)))))


FAST = r"""
import ctypes, gc, json, sys
import braced
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
# Dicts of every kind (shared keys, copied table, too big, repeated key), containers in
# containers, pairs; > 2 KiB so that the hand-off to the garbage collector is in play.
def rec(i):
    return {"a": [1, 2.5, "x" * 20], "b": {"c": 70000 + i % 3, "d": "\u00e9" * 9, "e": [[]]}, "p": [1.5, i],
            **{"f%d" % j: 5000 + j for j in range((0, 3, 28, 40)[i % 4])}}
docs = [json.dumps([rec(i) for i in range(24)], ensure_ascii=False).encode(),
        json.dumps([{"n%d" % j: [j] for j in range(90)}] * 3).encode(),
        b"[" + b'{"q":1,"r":{"s":2},"q":[3]},' * 120 + b"0]"]
assert all(len(d) >= 2048 for d in docs)
filler = [json.dumps({"z%d_%d" % (k, i): i for i in range(80)}).encode() for k in range(4)]
def cold():
    # Fill the trie (this build has 256 nodes), so that the next parse starts empty.
    for f in filler: braced.loads(f)
injected = 0
def sweep(doc, warm, once, step):
    global injected
    want = json.loads(doc)
    for k in range(0, 100000, step):
        cold()
        for _ in range(warm): braced.loads(doc)
        result, exc, failures = lib.oom_call(braced.loads, (doc,), {}, k, once)
        if exc is None: assert result == want and [list(d) for d in result if type(d) is dict] == \
                               [list(d) for d in want if type(d) is dict]
        else: assert failures and type(exc) is MemoryError, repr(exc)
        del result, exc
        assert braced.loads(doc) == want       # whatever was half learned is usable
        if not failures: return
        injected += 1
def everything():
    for doc in docs:
        for warm in (0, 1, 3):
            for once in (0, 1): sweep(doc, warm, once, STEP)
    cold(); braced.loads(b"1"); gc.collect()
    return sys.getallocatedblocks()
for threshold in (1, 2000):                      # 1: a collection is due in every parse
    gc.set_threshold(threshold)
    everything()
    a, b = everything(), everything()
    assert abs(b - a) < 100, (a, b)
assert injected > 2000, injected
print("injected", injected, "blocks", a, b, braced._braced.fast_objects)
"""


def test_allocation_failures_while_learning_shapes(tmp_path):
    lib = build_variant("nodes256", "BR_SHAPE_NODES=256 BR_SHAPE_MAX_PAUSE=0")
    step = os.environ.get("BRACED_OOM_STEP", "7")
    print(run_variant(lib, ["-c", FAST.replace("HOOK", repr(str(build_hook(tmp_path)))).replace("STEP", step)]))


INIT = r"""
import _imp, ctypes, gc, importlib.machinery, importlib.util, json, sys
import braced
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
j = braced._braced
loader = importlib.machinery.ExtensionFileLoader("braced._braced", j.__file__)
spec = importlib.util.spec_from_file_location("braced._braced", j.__file__, loader=loader)
doc = json.dumps([{"a": [i], "b": {"c": i}} for i in range(60)])
want = json.loads(doc)
injected = partial = 0
for enabled, thresholds in ((True, (700, 10, 10)), (False, (1234, 7, 10))):
    (gc.enable if enabled else gc.disable)()
    gc.set_threshold(*thresholds)
    thresholds, callbacks = gc.get_threshold(), len(gc.callbacks)
    for once in (1, 0):
        for k in range(100000):
            m, exc, failures = lib.oom_call(_imp.create_dynamic, (spec,), {}, k, once)
            assert exc is None or (failures and type(exc) is MemoryError), repr(exc)
            assert (gc.isenabled(), gc.get_threshold()) == (enabled, thresholds), k
            assert len(gc.callbacks) == callbacks, k
            partial += m is not None and m.fast_objects != j.fast_objects
            assert braced.loads(doc) == want
            del m, exc
            if not failures: break
            injected += 1
print("injected", injected, "imports with a feature off", partial)
assert injected > 4 * 20        # every allocation; few if the self-tests do not run
"""

# With an exception set, nothing may be called that allocates: it could fail, too, or run code.
LATE = r"""
import _imp, ctypes, gc, importlib.machinery, importlib.util, os, sys, traceback, types
import json                             # which _braced imports, and for which CPython also raises other exceptions
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
lib.oom_late.restype = ctypes.c_long
for f in lib.oom_tolerated, lib.oom_new_exception: f.restype, f.argtypes = ctypes.py_object, [ctypes.py_object]
ONCE, STRICT = 1, 8
sys.unraisablehook = lambda info: lib.oom_forget_late()     # CPython allocates to report an exception that it ignores
def step(f, args, k):
    gc.collect()                        # which empties the free lists: otherwise some calls allocate only now and then
    m, exc, failures = lib.oom_call(f, args, {}, k, ONCE | STRICT)
    assert exc is None or failures and type(exc) is MemoryError, repr(exc)
    return failures, bool(lib.oom_late())
def steps_and_late(f, *args):
    late, k = [], 0
    while True:
        failures, is_late = step(f, args, k)
        if not failures: return k, late
        if is_late: late.append(k)
        k += 1
def in_children(f, *args):              # each step in a process of its own, as if it were the first call
    def some(k, late):                  # every WORKERS-th step
        while True:
            pid = os.fork()
            if pid == 0:
                r = 1
                try:
                    failures, is_late = step(f, args, k)
                    r = 100 if not failures else 2 if is_late else 0
                finally: os._exit(r)
            r = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
            if r == 100: return k, late
            assert r in (0, 2), (k, r)
            if r == 2: late.append(k)
            k += WORKERS
    workers = []
    for first in range(WORKERS):
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            status = 1
            try:
                with open(w, "w") as out: json.dump(some(first, []), out)
                status = 0
            except BaseException: traceback.print_exc(); sys.stderr.flush()
            finally: os._exit(status)
        os.close(w)
        workers.append((pid, open(r)))
    parts = []
    for pid, results in workers:
        text = results.read()
        assert os.waitpid(pid, 0)[1] == 0
        parts.append(json.loads(text))
    ends = sorted(end for end, _ in parts)
    assert ends == [*range(ends[0], ends[0] + WORKERS)], ends       # the same number of steps for all
    return ends[0], sorted(k for _, late in parts for k in late)
def spec(name):
    loader = importlib.machinery.ExtensionFileLoader("braced." + name, FILES[name])
    return importlib.util.spec_from_file_location("braced." + name, FILES[name], loader=loader)
# If CPython cannot make one of the objects for a tuple of arguments or results, it goes on with the next, at least up to
# 3.15. These of its functions do that during an import. Our own calls after them still count.
for name in "get_threshold", "get_count":       # the test of the garbage collector
    setattr(gc, name, lib.oom_tolerated(getattr(gc, name)))
# `least`: what the import makes in any case, so that a count without the steps of the import is noticed. The rest depends
# on the version and the build: _braced makes integers up to 1023, for example, but 3.15 has those itself.
def check(what, least, expected, result):
    print(what, *result, "more than", least, "expected", expected)
    assert result[0] > least and len(result[1]) == expected, (what, result, least, expected)
braced = sys.modules["braced"] = types.ModuleType("braced")     # whose own code would import _dumps_rs
braced.__path__ = [os.path.dirname(FILES["_braced"])]
if hasattr(os, "fork"):                 # also makes the exception classes and what else stays for the whole process
    classes = [in_children(lib.oom_new_exception(base)) for base in (TypeError, json.JSONDecodeError)]
    first = in_children(_imp.create_dynamic, spec("_braced"))
import braced._braced
names = sum(not name.startswith("__") for name in vars(braced._braced))     # a string for each, made by every import
if hasattr(os, "fork"):
    check("_braced, first import", names + sum(steps for steps, _ in classes), sum(len(late) for _, late in classes), first)
if "_dumps_rs" in FILES:                # keeps more than 20 strings; tests CPython's dicts in the first import only
    check("_dumps_rs", 20, 0, in_children(_imp.create_dynamic, spec("_dumps_rs")))
check("_braced, again", names, 0, steps_and_late(_imp.create_dynamic, spec("_braced")))
"""

# The first import in a process also creates the exception classes: one process per step.
FIRST = r"""
import _imp, ctypes, gc, importlib.machinery, importlib.util, json, os, subprocess, sys, traceback
lib = ctypes.PyDLL(HOOK)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
loader = importlib.machinery.ExtensionFileLoader("braced._braced", FILE)
spec = importlib.util.spec_from_file_location("braced._braced", FILE, loader=loader)
ONCE, COLLECT_THEN = 1, 4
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
    finally:
        gc.callbacks.remove(import_again)
        gc.enable()
def step(k, how):
    settings = gc.isenabled(), gc.get_threshold(), len(gc.callbacks)
    m, exc, failures = lib.oom_call(_imp.create_dynamic, (spec,), {}, k, how) if how < 2 else with_collection(k)
    assert exc is None or (failures and type(exc) is MemoryError), repr(exc)
    assert settings == (gc.isenabled(), gc.get_threshold(), len(gc.callbacks))
    for module in nested:
        assert module.loads(str([*range(1100)])) == [*range(1100)]
        try: module.loads("[1")
        except ValueError as e: assert type(e) is module.JSONDecodeError
        else: raise AssertionError
    import braced                              # works now
    for _ in range(4): assert braced.loads('[{"a":1,"b":[2]}]') == [{"a": 1, "b": [2]}]
    for module in (braced, m or braced, *nested):
        assert module.loads(str([*range(1100)])) == [*range(1100)]
        try: module.loads("[1")
        except braced.JSONDecodeError as e: assert isinstance(e, json.JSONDecodeError) and e.pos == 2
        else: raise AssertionError
    gc.collect()
    return 0 if failures else 100
def guarded_step(k, once):
    try: r = step(k, once)
    except BaseException: traceback.print_exc(); r = 1
    sys.stderr.flush(); os._exit(r)
def in_child(k, once):
    if not hasattr(os, "fork"):     # on Windows: this program again, with arguments
        return subprocess.run([*sys.orig_argv[:3], str(k), str(once)]).returncode
    pid = os.fork()
    if pid == 0: guarded_step(k, once)
    status = os.waitpid(pid, 0)[1]
    return os.WEXITSTATUS(status) if os.WIFEXITED(status) else -status
if sys.argv[1:]: guarded_step(*map(int, sys.argv[1:]))
injected = 0
for once in (1, 0, 2)[:3 if sys.version_info < (3, 12) else 2]:
    for k in range(0, 100000, STEP):
        status = in_child(k, once)
        if status == 100: break
        assert status == 0, (k, once, status)
        injected += 1
print("injected", injected, "in first imports")
assert injected * STEP > 2 * 50
"""


@pytest.mark.parametrize("safe", ["0", "1"])
def test_no_calls_after_an_allocation_failure_during_import(tmp_path, monkeypatch, safe):
    """Every allocation of the import, with the self-tests of the fast objects and without."""
    monkeypatch.setenv("BRACED_SAFE_OBJECTS", safe)
    files = {"_braced": braced._braced.__file__}
    if braced.dumps.__module__ == "braced._dumps_rs" and hasattr(os, "fork"):
        files = {"_dumps_rs": braced._dumps_rs.__file__, **files}
    code = LATE.replace("HOOK", repr(str(build_hook(tmp_path)))).replace("FILES", repr(files)).replace("WORKERS", "3")
    print(run_child(code))


def test_allocation_failures_during_import(tmp_path):
    """The self-tests change settings of the garbage collector for a moment; they must be back
    to what the user chose even if an allocation in between fails."""
    hook = repr(str(build_hook(tmp_path)))
    print(run_child(INIT.replace("HOOK", hook)))
    step = os.environ.get("BRACED_OOM_STEP", "7")
    print(run_child(FIRST.replace("HOOK", hook).replace("FILE", repr(braced._braced.__file__)).replace("STEP", step)))


LEAK = r"""
import gc, sys
sys.path.insert(0, TESTS)
import braced
from memory import now as rss
from test_loads_common import FIXTURES, variants
def total():
    gc.collect()
    return sys.getallocatedblocks()
def bad(v):
    try: braced.loads(v)
    except braced.JSONDecodeError: return
    raise AssertionError
fixtures = [p.read_bytes() for p in sorted(FIXTURES.glob("*.json"))]
work = [(braced.loads, v) for raw in fixtures for _, v in variants(raw)]
broken = []
for raw in fixtures:
    for cut in range(1, 14):
        at = len(raw) * cut // 14
        broken += [raw[:at], raw[:at] + b"\x01" + raw[at + 1:], raw[:at] + b"\xff" + raw[at + 1:]]
work += [(bad, v) for b in broken for _, v in variants(b) if len(b) and not is_ok(b)]
def once():
    for f, v in work: f(v)
once(); once(); total(); rss()      # rss() imports things on first use
gc.collect()                         # its leftovers refer to None, True, ...
refs = [(o, sys.getrefcount(o)) for o in (None, True, False, "", 0, 1, 1000)]  # not a dict: 0 == False
a, ra = total(), rss()
for _ in range(ROUNDS): once()
b, rb = total(), rss()
print("docs", len(work), "blocks", a, b, "rss KB", ra, rb)
assert abs(b - a) < 100
assert not RSS or rb - ra < 20000
gc.collect()
for o, n in refs: assert abs(sys.getrefcount(o) - n) < 50, (o, n, sys.getrefcount(o))
""".replace("def total", "def is_ok(b):\n    try: braced.loads(b)\n    except braced.JSONDecodeError: return False\n    return True\ndef total")


def leak_check(rounds, rss):
    needs.data()
    print(run_child(LEAK.replace("TESTS", repr(TESTS)).replace("ROUNDS", str(rounds)).replace("RSS", str(rss))))


def test_no_leaks():
    leak_check(3, False)


@pytest.mark.slow
@pytest.mark.skipif(SANITIZER is not None, reason="the sanitizer keeps freed memory")
def test_memory_use_does_not_grow():
    leak_check(os.environ.get("BRACED_LEAK_ROUNDS", "10"), True)
