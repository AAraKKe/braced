"""loads in several threads at once. Without the GIL they really run at the same time, with it these tests are quick and easy.

Every parse then has a set of caches of its own (csrc/loads/pool.h), and the containers it makes can be found by other
threads before it is done (csrc/loads/parser.c). Each test is a program for a child process, with more threads than the
pool has slots in one of the builds. BRACED_THREAD_SECONDS is the time that each of the longer ones takes.
"""

import os
import sys
import sysconfig
from pathlib import Path

import pytest

from test_loads_common import SANITIZER
from test_loads_keycache import build_variant, run_variant

import braced

SECONDS = float(os.environ.get("BRACED_THREAD_SECONDS", "1.5"))
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))

# Builds in which threads get in each other's way more often: caches where all strings share a slot, a trie that is
# emptied all the time, and fewer slots than threads. And one in which a parse stops at each container that it begins, so
# that others run, look at all objects or collect garbage in the middle of it.
VARIANTS = {
    "usual": None,
    "crowded": "BRACED_TEST_HASH=0 BR_SHAPE_NODES=16 BR_SHAPE_MAX_PAUSE=0 BR_POOL_SLOTS=4",
}
if FREE_THREADED:
    VARIANTS["stopping"] = "BRACED_TEST_STOPS=1 BR_SHAPE_NODES=16 BR_POOL_SLOTS=4"

START = """
import gc, json, os, random, sys, threading, time
if FREE_THREADED:
    assert not sys._is_gil_enabled()
import braced
if FREE_THREADED:
    assert not sys._is_gil_enabled()    # or nothing below tests anything
N = 8
failures = []
stop = threading.Event()

def run(*functions, seconds=SECONDS):
    '''Each function in a loop, in a thread of its own, until the time is over or one has failed.'''
    gate = threading.Barrier(len(functions))
    def loop(f, i):
        try:
            r = random.Random(i)
            gate.wait()
            while not stop.is_set():
                f(r)
        except BaseException as e:
            failures.append(e)
            stop.set()
            raise
    threads = [threading.Thread(target=loop, args=(f, i)) for i, f in enumerate(functions)]
    for t in threads: t.start()
    stop.wait(seconds)
    stop.set()
    for t in threads: t.join()
    assert not failures, failures

def value(r, depth=0):
    '''Something with the same keys, numbers and strings again and again, and some new ones.'''
    k = r.randrange(12 if depth < 4 else 7)
    if k == 0: return r.choice([True, False, None])
    if k == 1: return r.randrange(2000)
    if k == 2: return r.choice([10**9 + r.randrange(50), r.getrandbits(62), -r.getrandbits(40)])
    if k == 3: return r.choice([0.5, 1.25e100, r.random()])
    if k == 4: return r.choice(["", "red", "green", "blue", "a longer one than fits", "\\xe9t\\xe9", "\\u65e5\\u672c"])
    if k == 5: return "%x" % r.getrandbits(40)
    if k == 6: return [r.randrange(300) for _ in range(r.randrange(6))]
    if k < 9: return [value(r, depth + 1) for _ in range(r.randrange(5))]
    if k == 9: return {"%x" % r.getrandbits(20): value(r, depth + 1) for _ in range(r.randrange(4))}
    keys = r.choice([("id",), ("id", "name"), ("x", "y", "z"), ("id", "name", "tags", "parent", "a key of more than 16 bytes"),
                     tuple("k%d" % i for i in range(40))])
    return {key: value(r, depth + 1) for key in keys}
"""


def child(code, lib=None, **env):
    lib = lib or str(Path(braced.__file__).resolve().parent.parent)
    start = START.replace("FREE_THREADED", str(FREE_THREADED)).replace("SECONDS", str(SECONDS))
    if FREE_THREADED:
        env["PYTHON_GIL"] = "0"         # also for a build with the C dumps, which asks for the GIL
    return run_variant(lib, ["-c", start + code], **env)


@pytest.fixture(scope="module", params=VARIANTS)
def lib(request):
    defines = VARIANTS[request.param]
    return build_variant("threads-" + request.param, defines) if defines else None


def test_results(lib):
    """Each thread gets its own document, and what it does with it changes nobody else's."""
    child("""
docs = [[value(random.Random(1000 * i + j), 0) for j in range(6)] for i in range(40)]
raw = [json.dumps(d, ensure_ascii=i % 2 == 0).encode() for i, d in enumerate(docs)]
def spoil(x):
    if isinstance(x, list):
        for y in x: spoil(y)
        x.append("spoiled")
        x.reverse()
    elif isinstance(x, dict):
        for y in list(x.values()): spoil(y)
        x["spoiled"] = 1
        x.pop("id", None)
def parse(r):
    for _ in range(50):
        i = r.randrange(len(docs))
        got = braced.loads(raw[i])
        assert got == docs[i], i
        spoil(got)
run(*[parse] * N)
""", lib)


def test_threads_that_end(lib):
    """The strings in the caches belong to threads that are gone, and the memory of the caches is used again."""
    child("""
sys.path.insert(0, "tests")
import memory
doc = [value(random.Random(i), 0) for i in range(30)]
raw = json.dumps(doc).encode()
def work():
    for _ in range(3):
        assert braced.loads(raw) == doc
def several(rounds):
    for _ in range(rounds):
        threads = [threading.Thread(target=work) for _ in range(N)]
        for t in threads: t.start()
        for t in threads: t.join()
several(20)
grown = memory.kept(lambda: (several(100), gc.collect()), 16 << 10)
print(grown)
assert grown[-1] < 16 << 10, grown      # 800 threads with caches of their own would be more than 350 MiB
""", lib)


def test_containers_found_by_other_threads(lib):
    """gc.get_objects() gives other threads every container, also those of a parse that is not done."""
    child("""
raw = [json.dumps([{"mark": 1, "v": [value(random.Random(i), 0)], "w": [[1, 2], [3.5], {"mark": 2, "v": []}]} for i in range(j, j + 60)]).encode()
       for j in range(20)]
def parse(r):
    for _ in range(10):
        got = braced.loads(r.choice(raw))
        assert type(got) is list and len(got) >= 60
found = [0]
def meddle(r):
    for x in gc.get_objects():
        if type(x) is dict and "mark" in x and ("v" in x or "w" in x):
            found[0] += 1
            v = x.get("v")
            if type(v) is list:
                v.append(r.random())
                if r.random() < 0.3: v.clear()
            x["new"] = r.random()
            x.pop("v", None)
            if r.random() < 0.3: x.clear()
run(*[parse] * (N - 2), meddle, meddle)
print(found)
""", lib)


@pytest.mark.skipif(not FREE_THREADED, reason="with the GIL, containers are made before what is in them")
def test_no_container_is_found_before_it_is_filled(lib):
    """Otherwise the thread that found it could change it while the parser fills it without a lock."""
    child("""
raw = json.dumps(["mark", ["mark", [1, 2], {"mark": 1, "v": ["mark", {"mark": {"mark": 2}}], "w": list(range(40))}]] * 30).encode()
def parse(r):
    for _ in range(20): braced.loads(raw)
rounds, found = [0], [0]
def look(r):
    empty = [x for x in gc.get_objects() if type(x) in (list, dict) and not x]
    found[0] += any(type(x) is list and x and x[0] == "mark" for x in gc.get_objects())
    time.sleep(0.002)
    for x in empty:
        assert not (x and (x[0] == "mark" if type(x) is list else "mark" in x)), x
    rounds[0] += 1
run(*[parse] * (N - 1), look)
assert rounds[0] > 5 and found[0] > 5, (rounds, found)
""", lib)


def test_dicts_with_the_same_keys(lib):
    """Dicts from one template are read without a lock while others with the same keys are changed and freed."""
    child("""
raw = json.dumps([{"a": i, "b": "x", "c": [i]} for i in range(200)]).encode()
for _ in range(3): braced.loads(raw)
shared = [braced.loads(raw) for _ in range(4)]
def read(r):
    for d in list(r.choice(shared)):
        x = d.get("a")
        assert x is None or type(x) is int, x
        assert d.get("b", "x") == "x"
        d.get("missing")
        for k in list(d): assert type(k) is str
def change(r):
    for d in list(r.choice(shared)):
        k = r.randrange(4)
        if k == 0: d["new"] = 1
        elif k == 1: d.pop("a", None)
        elif k == 2: d["b"] = "x"
        else: d.clear(); d["a"] = 2
def replace(r):
    shared[r.randrange(len(shared))] = braced.loads(raw)
    # others, to have the template thrown away
    braced.loads(json.dumps([{"%x" % r.getrandbits(48): 1} for _ in range(150)]))
run(*[read] * 3, *[change] * 3, *[replace] * 2)
""", lib)


def test_lists_are_read_and_grown_by_others(lib):
    """Other threads read a list without a lock, with the capacity that is noted in front of its items."""
    child("""
raw = json.dumps([list(range(n)) for n in (1, 2, 3, 8, 9, 100, 1000)] * 5).encode()
shared = [braced.loads(raw)]
def read(r):
    for l in shared[0]:
        for i in (0, len(l) - 1):
            try: assert type(l[i]) is int
            except IndexError: pass
        assert all(type(x) is int for x in l)
def change(r):
    for l in shared[0]:
        k = r.randrange(5)
        if k == 0: l.append(1)
        elif k == 1: l.extend(range(40))
        elif k == 2 and l: del l[: len(l) // 2]
        elif k == 3: l.sort()
        else: l.insert(0, 7)
    if len(shared[0][-1]) > 5000: shared[0] = braced.loads(raw)
def replace(r):
    shared[0] = braced.loads(raw)
    time.sleep(0.001)
run(*[read] * 4, *[change] * 3, replace)
""", lib)


def test_errors(lib):
    child("""
bad = [b"[1,", b'{"a":1,}', b'["\\\\ud800"]', b"[1] 2", b'{"a":[{"b":nul}]}', b"[" * 2000, b'["\\xff"]', b""]
good = json.dumps([value(random.Random(i), 0) for i in range(5)]).encode()
want = json.loads(good)
def parse(r):
    for _ in range(100):
        try: braced.loads(r.choice(bad))
        except braced.JSONDecodeError as e: assert e.msg
        else: raise AssertionError
        assert braced.loads(good) == want
run(*[parse] * N)
""", lib)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.skipif(bool(SANITIZER), reason="the sanitizer does not allow for a fork of several threads")
def test_fork(lib):
    """The child has only the thread that forked. The caches of the others may be in use for ever.

    So are the locks of the objects that others were comparing at that moment. The child must not touch those: it has a
    document of its own to compare with."""
    child("""
import warnings
warnings.simplefilter("ignore", DeprecationWarning)     # says that this can end in a deadlock
doc = [value(random.Random(i), 0) for i in range(20)]
raw = json.dumps(doc).encode()
own = json.loads(raw)
assert own == doc
def parse(r):
    assert braced.loads(raw) == doc
def fork(r):
    pid = os.fork()
    if pid == 0:
        ok = False
        try: ok = all(braced.loads(raw) == own for _ in range(3))
        finally: os._exit(0 if ok else 1)
    end = time.monotonic() + 60
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done: break
        if time.monotonic() > end:
            os.kill(pid, 9); os.waitpid(pid, 0)
            raise AssertionError("the child hangs")
        time.sleep(0.001)
    assert status == 0, status
run(*[parse] * (N - 1), fork)
""", lib)


def test_threads_that_never_end(lib):
    """Daemon threads are in the middle of a parse, or of an import, when Python ends."""
    for _ in range(5):
        out = child("""
raw = json.dumps([value(random.Random(i), 0) for i in range(200)]).encode()
class Late:
    def __del__(self, loads=braced.loads, write=os.write, str=str): write(1, str(loads(b'{"late":[1,{"a":2}]}')).encode())
def parse():
    while True: braced.loads(raw)
for _ in range(N): threading.Thread(target=parse, daemon=True).start()
sys.late = Late()
time.sleep(0.05)
""", lib)
        assert out == "{'late': [1, {'a': 2}]}"


def test_import_in_several_threads(lib):
    """Not through an import statement, which would let only one of them do it."""
    child("""
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_file_location
path = braced._braced.__file__
def load(r):
    spec = spec_from_file_location("braced._braced", path, loader=ExtensionFileLoader("braced._braced", path))
    m = module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.JSONDecodeError is braced.JSONDecodeError and m.JSONEncodeError is braced.JSONEncodeError
    assert m.Fragment is braced.Fragment and m.fast_objects == braced._braced.fast_objects
    assert m.loads(b'[{"a":1}]') == [{"a": 1}]
def parse(r):
    assert braced.loads(b'[{"a":1,"b":[1,2]},{"a":2,"b":[]}]') == [{"a": 1, "b": [1, 2]}, {"a": 2, "b": []}]
run(*[load] * (N - 2), parse, parse)
""", lib)


def test_first_import_in_several_threads(lib):
    """The same when there is nothing yet: only one of each class may be made."""
    package = lib or str(Path(braced.__file__).resolve().parent.parent)
    code = """
import glob, sys, threading, warnings
warnings.simplefilter("ignore")
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_file_location
path, = glob.glob(%r + "/braced/_braced*%s")
gate, got = threading.Barrier(8), []
def load():
    spec = spec_from_file_location("braced._braced", path, loader=ExtensionFileLoader("braced._braced", path))
    gate.wait()
    got.append(module_from_spec(spec))
threads = [threading.Thread(target=load) for _ in range(8)]
for t in threads: t.start()
for t in threads: t.join()
assert len(got) == 8
for name in ("JSONDecodeError", "JSONEncodeError", "Fragment"):
    assert len({id(getattr(m, name)) for m in got}) == 1, name
for m in got:
    assert m.loads(b"[1]") == [1]
    try: m.loads(b"[")
    except m.JSONDecodeError: pass
    assert m.Fragment(b"1").contents == b"1"
""" % (package, sysconfig.get_config_var("EXT_SUFFIX"))
    env = {"PYTHON_GIL": "0"} if FREE_THREADED else {}
    for _ in range(10):
        run_variant(package, ["-c", code], **env)
