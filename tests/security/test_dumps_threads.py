"""dumps in several threads at once, while others change what it writes. Without the GIL they really run at the same time, with
it these tests are quick and easy.

dumps then locks each container before it reads it, one inside of the other, and CPython gives up all of these locks whenever
a thread waits (docs/architecture.md). Each test is a program for a child process, which must end in time: two threads
that lock the same containers in another order must not wait for each other for ever. BRACED_THREAD_SECONDS is the time
that each of the longer ones takes.
"""

import os
import shutil
import sys
from pathlib import Path

import pytest

import children
import needs
from test_dumps_hostile import child_env
from test_loads_common import SANITIZER, THREAD_SANITIZER
from test_loads_threads import SECONDS, START

import braced

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

TOOLS = START + r"""
import dataclasses, datetime, enum, itertools, uuid
from braced import *
threading.stack_size(16 << 20)      # musl gives a thread 128 KiB, too little for documents as deep as some here
OPTIONS = (0, OPT_INDENT_2, OPT_SORT_KEYS, OPT_NON_STR_KEYS, OPT_NON_STR_KEYS | OPT_SORT_KEYS | OPT_INDENT_2, OPT_CACHE_UTF8)
# Whatever is found in an output was in the document at some time. New objects each time, so that memory is used again.
TEXTS = ["ab" * 9, "xyz" * 30, "\xe9" * 11, "\u65e5" * 40, "s"]
KEYS = ["k%d" % i for i in range(12)] + ["a key of more than sixteen bytes", "\xfc", "id"]
def leaf(r):
    k = r.randrange(6)
    if k == 0: return 10**6 + r.randrange(10**6)
    if k == 1: return r.randrange(10**6) + 0.5
    if k == 2: return "".join([r.choice(TEXTS)])
    if k == 3: return r.randrange(50)
    if k == 4: return 2**64 - 1 - r.randrange(50)
    return r.choice([None, True, False])
def tree(r, depth=0):
    k = r.randrange(3 if depth < 4 else 1)
    if k == 0: return leaf(r)
    if k == 1: return [tree(r, depth + 1) for _ in range(r.randrange(7))]
    return {r.choice(KEYS): tree(r, depth + 1) for _ in range(r.randrange(7))}
def check(x):
    '''Of a parsed output.'''
    t = type(x)
    if t is list:
        for y in x: check(y)
    elif t is dict:
        for k, y in x.items():
            assert k in KEYS, k
            check(y)
    elif t is str: assert x in TEXTS, x
    elif t is int: assert 0 <= x < 50 or 10**6 <= x < 2 * 10**6 or 2**64 - 51 < x < 2**64, x
    elif t is float: assert x % 1 == 0.5 and x < 10**6, x
    else: assert x in (None, True, False), x
def write(doc, r, **kw):
    '''The output. b"0" if another thread has added or removed keys of a dict while something in that was written.'''
    try: out = braced.dumps(doc, option=r.choice(OPTIONS), **kw)
    except RuntimeError as e:
        assert str(e) == "dictionary changed size during iteration", e
        return b"0"
    check(json.loads(out))
    return out
def change_list(l, r):
    k = r.randrange(11)
    if k == 0: l.append(tree(r, 2))
    elif k == 1: l.extend([leaf(r) for _ in range(40)])
    elif k == 2: del l[: len(l) // 2]
    elif k == 3: l.clear()
    elif k == 4: l.insert(0, tree(r, 2))
    elif k == 5: l.reverse()
    elif k == 6: l[:] = [tree(r, 2) for _ in range(r.randrange(9))]
    elif k == 7: l *= r.randrange(3)
    elif l:
        try:
            if k == 8: l.pop()
            else: l[r.randrange(len(l))] = tree(r, 2)
        except (IndexError, ValueError): pass       # another thread has made it shorter
    if len(l) > 300: del l[20:]
def change_dict(d, r):
    k = r.randrange(9)
    if k == 0: d[r.choice(KEYS)] = tree(r, 2)
    elif k == 1: d.pop(r.choice(KEYS), None)
    elif k == 2: d.clear()
    elif k == 3: d.update((key, leaf(r)) for key in KEYS)
    elif k == 4: d |= {"".join(["k", str(r.randrange(9))]): tree(r, 2)}
    elif k == 5:
        try: d.popitem()
        except KeyError: pass
    elif k == 6: d.setdefault("id", leaf(r))
    else:
        for key in KEYS[:6]:
            if key in d: d[key] = tree(r, 3)        # the same keys, other values
def containers(x, found):
    if type(x) in (list, dict) and len(found) < 400:
        found.append(x)
        for y in list(x.values()) if type(x) is dict else list(x): containers(y, found)
    return found
"""


def child(code, limit=children.LIMIT, native=False, **env):
    lib = str(Path(braced.__file__).resolve().parent.parent)
    start = TOOLS.replace("FREE_THREADED", str(needs.FREE_THREADED)).replace("SECONDS", str(SECONDS))
    start += f"THREAD_SANITIZER = {THREAD_SANITIZER}\n"
    if needs.FREE_THREADED:
        env["PYTHON_GIL"] = "0"         # also for a build with the C dumps, which asks for the GIL
    p = children.run(start + code, dict(child_env(), PYTHONPATH=os.pathsep.join((lib, str(needs.ROOT / "tests"))), **env), limit,
                     native=native)
    detail = f"exit status {p.returncode}\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}"
    assert not needs.memory_fault(p.returncode), "memory fault: " + detail
    assert p.returncode == 0 and "Sanitizer" not in p.stderr, detail
    return p.stdout


def test_results():
    """Documents that nobody changes, shared by all threads. Strings get their UTF-8 form from several at once."""
    child("""
docs = [[tree(random.Random(100 * i + j)) for j in range(6)] for i in range(40)]
want = [[braced.dumps(d, option=o) for o in OPTIONS] for d in docs]
for d, w in zip(docs, want): assert json.loads(w[0]) == d
def work(r):
    for _ in range(50):
        i, j = r.randrange(len(docs)), r.randrange(len(OPTIONS))
        assert braced.dumps(docs[i], option=OPTIONS[j]) == want[i][j]
    # the same new strings for all, one step after the other
    k = r.randrange(20)
    fresh = strings[0]
    out = braced.dumps(fresh, option=r.choice((0, OPT_CACHE_UTF8)))
    assert json.loads(out) == fresh
    if r.random() < 0.1: strings[0] = ["".join([t, chr(0x100 + r.randrange(5000))]) for t in TEXTS]
strings = [list(TEXTS)]
run(*[work] * N)
""")


@pytest.mark.parametrize("kind", ("list", "dict", "both"))
def test_containers_are_changed(kind):
    """The output of a container is what was in it at one moment or another, and never what is not there any more."""
    child(f"""
wanted = {{"list": (list,), "dict": (dict,), "both": (list, dict)}}[{kind!r}]""" + """
def new(r): return [[tree(r) for _ in range(5)], {k: tree(r) for k in KEYS[:5]}, [{"id": leaf(r), "k1": [leaf(r)]} for _ in range(20)]]
doc = new(random.Random(1))
written = [0]
def dump(r):
    written[0] += write(doc, r) != b"0"
def change(r):
    for c in containers(doc, []):
        if r.random() < 0.3 and type(c) in wanted: (change_list if type(c) is list else change_dict)(c, r)
def replace(r):
    doc[:] = new(r)         # the last references go in this thread, or in one that writes
    time.sleep(0.001)
run(*[dump] * (N - 3), change, change, replace)
assert written[0] > 20, written
""")


def test_tuples_and_dicts_in_lists_that_go():
    """What a list holds is written while the list has already let go of it."""
    child("""
doc = []
def refill(r):
    doc[:] = [(leaf(r), [leaf(r)], {"id": (leaf(r), leaf(r))}) for _ in range(30)]
    if r.random() < 0.5: doc.clear()
def dump(r): write(doc, r)
run(*[dump] * (N - 2), refill, refill)
""")


def test_instances_are_changed():
    child("""
FIELDS = KEYS[:6]
def make(**options):
    return dataclasses.make_dataclass("D", [(k, object, None) for k in FIELDS], **options)
@dataclasses.dataclass
class Mixed(make()):
    __slots__ = ()
Plain, Slots = make(), make(slots=True)
Other = make()
class Color(enum.Enum): RED = "s"; BLUE = 7
def new(r):
    x = r.choice((Plain, Slots, Mixed))(*[tree(r, 2) for _ in FIELDS])
    if r.random() < 0.2: x.k0 = Color.BLUE
    if r.random() < 0.3 and type(x) is not Slots: vars(x)        # from now on it has a dict
    return x
doc = [new(random.Random(i)) for i in range(30)]
def dump(r):
    try: out = braced.dumps(doc, option=r.choice(OPTIONS))
    except JSONEncodeError as e:
        assert type(e.__cause__) is AttributeError, e       # that of a class with __slots__ is not set
    except RuntimeError as e: assert str(e) == "dictionary changed size during iteration", e
    else: check(json.loads(out))
def change(r):
    try: change_all(r)
    except TypeError as e:      # Python found __dict__ in the class that the object had before another thread's k == 8
        assert str(e).startswith("descriptor '__dict__' for "), e
def change_all(r):
    for x in list(doc):
        k, name = r.randrange(10), r.choice(FIELDS)
        if k < 5: setattr(x, name, tree(r, 2))
        elif k == 5: setattr(x, name, None)
        elif type(x) is Slots:
            if r.random() < 0.01:
                try: delattr(x, name)
                except AttributeError: pass         # another thread was first
                setattr(x, name, leaf(r))
        elif k in (6, 7) and THREAD_SANITIZER: doc[r.randrange(len(doc))] = new(r)      # see START
        elif k == 6: x.__dict__ = {n: leaf(r) for n in FIELDS}
        elif k == 7: change_dict(x.__dict__, r); [x.__dict__.setdefault(n, None) for n in FIELDS]
        elif k == 8: x.__class__ = r.choice((Plain, Other))
        else: doc[r.randrange(len(doc))] = new(r)
def change_class(r):
    '''Every cache that depends on the version of a type becomes stale.'''
    for cls in (Plain, Slots, Mixed, Other, Color):
        cls.anything = r.random()
    time.sleep(0.001)
run(*[dump] * (N - 4), change, change, change, change_class)
""")


def test_containers_that_contain_each_other():
    """Threads that begin with different ones lock them in a different order, and dumps locks the same one more than once."""
    child("""
sys.setrecursionlimit(5000)
a, b, c, d = [], {}, [], {}
a += [b, 1, c]; b.update(id=c, k1=a); c += [d, a, c]; d.update(k2=d, k3=b, k4=[a])
circles = [a, b, c, d]
ends = [0]
def dump(r):
    try: write(r.choice(circles), r, default=str)
    except JSONEncodeError as e:
        assert str(e) == "Recursion limit reached", e
        ends[0] += 1
def change(r):
    x = r.choice(circles)
    if type(x) is list: x.append(leaf(r)); del x[6:]
    else: x["k5"] = leaf(r)
def turn(r):    # reads all of them in Python, which locks each one, too
    for x in circles: list(x); len(x); x == [r]
run(*[dump] * (N - 2), change, turn)
assert ends[0] > 20, ends
""")


def test_callbacks_that_use_threads():
    """default starts threads, which change and write the containers that the outer call is in the middle of, and waits for them."""
    child("""
class X: pass
def outer(r):
    doc = [1, {"k1": [X(), 5], "k2": "s"}, [X()], "s"]
    def inside():
        s = random.Random(r.random())
        change_list(doc, s)
        for x in list(doc):
            if type(x) is dict: change_dict(x, s)
        write(doc, s, default=lambda o: None)
    def default(o):
        threads = [threading.Thread(target=inside) for _ in range(3)]
        for t in threads: t.start()
        for t in threads: t.join(60)
        assert not any(t.is_alive() for t in threads), "the locks are not given up"
        return leaf(r)
    write(doc, r, default=default)
run(*[outer] * N)
""")


def test_callbacks_that_change_shared_containers():
    """Several calls are in a callback, or in the containers around one, at the same time."""
    child("""
class X:
    def __init__(self, v): self.v = v
class Zone(datetime.tzinfo):
    def utcoffset(self, dt): change_list(doc, random.Random()); return datetime.timedelta(hours=1)
class Text(str): pass
def new(r): return [X(leaf(r)), [X(leaf(r)), leaf(r)], {"k1": X([leaf(r)]), "k2": [leaf(r)]}, (X(1), Text("s"))]
doc = new(random.Random(0))
def dump(r):
    def default(o):
        if r.random() < 0.3: change_list(doc, r)
        if r.random() < 0.1: gc.collect()
        return o.v
    write(doc, r, default=default)
def times(r):
    try: out = braced.dumps([datetime.datetime(2020, 1, 1, tzinfo=Zone()), doc], default=lambda o: o.v)
    except RuntimeError as e: assert str(e) == "dictionary changed size during iteration", e
    else: assert out.startswith(b'["2020-01-01T00:00:00+01:00",[')
def replace(r):
    doc[:] = new(r)
    time.sleep(0.0005)
run(*[dump] * (N - 3), times, replace, replace)
""")


def test_collections():
    """The collector stops all threads, wherever they wait, and frees containers that others have just written."""
    child("""
gc.set_threshold(50)
def dump(r):
    doc = [tree(r) for _ in range(5)]
    doc.append(doc[0:3])
    circle = [doc]; circle.append(circle)
    assert json.loads(braced.dumps(doc)) == doc
    write(shared, r)
shared = [tree(random.Random(i)) for i in range(50)]
def collect(r): gc.collect()
def look(r):
    for x in gc.get_objects():
        if x is shared:
            y = x[r.randrange(50)]
            if type(y) is list: change_list(y, r)
def change(r):
    shared[r.randrange(50)] = tree(r)
run(*[dump] * (N - 4), collect, look, change, change)
""")


def test_with_loads():
    child("""
box = [[tree(random.Random(i)) for i in range(20)]]
def there_and_back(r):
    doc = box[0]
    out = write(doc, r)
    new = braced.loads(out)
    check(new)
    if type(new) is list and r.random() < 0.3: box[0] = new
def change(r):
    for c in containers(box[0], []):
        if r.random() < 0.1: (change_list if type(c) is list else change_dict)(c, r)
    if len(box[0]) < 5: box[0] = [tree(r) for _ in range(20)]
run(*[there_and_back] * (N - 1), change)
""")


def test_errors():
    """Exceptions while containers are locked, and the calls after them."""
    child("""
class X: pass
good = [tree(random.Random(i)) for i in range(5)]
want = braced.dumps(good)
deep = []
for _ in range(2000): deep = [deep]
bad = [([[1, {"k": [X()]}]], {}), ([deep], {}), ([{"k": [2**70]}], {}), ([{"k": ["\\ud800"]}], {}), ([[{1: 2}]], {}),
       ([[X()]], {"default": lambda o: 1 / 0}), ([[X()]], {"default": lambda o: o}), ([Fragment(5)], {})]
def work(r):
    for _ in range(50):
        doc, kw = r.choice(bad)
        try: braced.dumps(doc, **kw)
        except JSONEncodeError as e: assert str(e)
        else: raise AssertionError
        assert braced.dumps(good) == want
    from braced._dumps_rs import _panic_for_tests as panic
    try: panic()
    except SystemError: pass
run(*[work] * N)
""", RUST_BACKTRACE="0")


def test_first_calls():
    """What a process looks up once, by several threads at the same time."""
    for _ in range(10):
        child("""
@dataclasses.dataclass
class D: a: int; b: str = "x"
@dataclasses.dataclass(slots=True)
class S: a: int
class E(enum.Enum): A = 1
class I(int): pass
docs = [([D(1)], b'[{"a":1,"b":"x"}]'), ([S(1), S(2)], b'[{"a":1},{"a":2}]'), (E.A, b"1"), (I(5), b"5"), (Fragment(b"[]"), b"[]"),
        (uuid.UUID(int=0), b'"00000000-0000-0000-0000-000000000000"'), (datetime.date(2020, 1, 2), b'"2020-01-02"'),
        (datetime.datetime(2020, 1, 2, tzinfo=datetime.timezone.utc), b'"2020-01-02T00:00:00+00:00"')]
gate = threading.Barrier(16)
bad = []
def work(i):
    gate.wait()
    for j in range(len(docs)):
        doc, want = docs[(i + j) % len(docs)]
        out = braced.dumps(doc)
        if out != want: bad.append((out, want))
threads = [threading.Thread(target=work, args=(i,)) for i in range(16)]
for t in threads: t.start()
for t in threads: t.join()
assert not bad, bad
""")


def test_threads_that_end():
    """The memory that a thread has used is there for the next one, and does not add up."""
    child("""
import memory
deep = 1
for _ in range(200): deep = [deep, "s" * 2000]
want = braced.dumps(deep)
def work():
    for _ in range(3): assert braced.dumps(deep) == want
def several(rounds):
    for _ in range(rounds):
        threads = [threading.Thread(target=work) for _ in range(N)]
        for t in threads: t.start()
        for t in threads: t.join()
several(20)
grown = memory.kept(lambda: (several(100), gc.collect()), 8 << 10)
print(grown)
assert grown[-1] < 8 << 10, grown
""")


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.skipif(bool(SANITIZER) or THREAD_SANITIZER,
                    reason="the sanitizer does not allow for a fork of several threads")
def test_fork():
    """The child has only the thread that forked, and documents of its own: the others may have had locks on theirs."""
    child("""
import warnings
warnings.simplefilter("ignore", DeprecationWarning)     # says that this can end in a deadlock
docs = [[tree(random.Random(i)) for i in range(20)] for _ in range(2)]
own, want = docs[0], braced.dumps(docs[0])
def dump(r): assert braced.dumps(docs[1]) == want
def fork(r):
    pid = os.fork()
    if pid == 0:
        ok = False
        try: ok = all(braced.dumps(own) == want for _ in range(3))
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
run(*[dump] * (N - 1), fork)
""")


def test_threads_that_never_end():
    """Daemon threads are in the middle of a call when Python ends."""
    code = """
shared = [tree(random.Random(i)) for i in range(100)]
class X: pass
def dump():
    r = random.Random()
    while True: braced.dumps([shared, X()], default=lambda o: [len(gc.get_objects())])
def change():
    r = random.Random()
    while True: change_list(shared, r)
for _ in range(N - 1): threading.Thread(target=dump, daemon=True).start()
threading.Thread(target=change, daemon=True).start()
def late(dumps=braced.dumps): return dumps({"late": [1, {"a": 2}]}).decode()
""" + children.END
    children.end_with_threads(lambda: child(code, 60, native=True), '{"late":[1,{"a":2}]}')


def test_import_in_several_threads():
    """Not through an import statement, which would let only one of them do it."""
    child("""
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_file_location
path = braced._dumps_rs.__file__
def load(r):
    spec = spec_from_file_location("braced._dumps_rs", path, loader=ExtensionFileLoader("braced._dumps_rs", path))
    m = module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.dumps([{"k": 1}]) == b'[{"k":1}]'
    try: m.dumps({1})
    except braced.JSONEncodeError: pass
def dump(r): write(tree(r), r)
run(*[load] * (N - 2), dump, dump)
""")


@pytest.mark.parametrize("name", ("_braced", "_dumps_rs"))
def test_first_import(tmp_path, name):
    """Several threads import a copy of the module at the same time, without the lock that an import statement takes. Each copy
    takes one of the 32 places of Py_AtExit, whoever is first."""
    file = Path(sys.modules["braced." + name].__file__)
    copies = [shutil.copy(file, tmp_path / f"copy{i}{file.suffix}") for i in range(20)]
    code = f"name, copies = 'braced.{name}', {list(map(str, copies))}" + """
import _imp, ctypes, importlib.machinery, importlib.util
def load(file, gate, modules):
    loader = importlib.machinery.ExtensionFileLoader(name, file)
    spec = importlib.util.spec_from_file_location(name, file, loader=loader)
    gate.wait()
    modules.append(_imp.create_dynamic(spec))
free = 32 - 2 - len(copies)         # two for braced itself
for file in copies:
    ctypes.CDLL(file)                   # so that no thread has to wait for the system's loader
    gate, modules = threading.Barrier(N, timeout=60), []
    threads = [threading.Thread(target=load, args=(file, gate, modules)) for _ in range(N)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert len(modules) == N
    for m in modules:
        if name == "braced._dumps_rs": assert m.dumps([1, "x"]) == b'[1,"x"]'
        else: assert m.loads(b'[1,"x"]') == [1, "x"]
register = ctypes.pythonapi.Py_AtExit
register.argtypes = [ctypes.c_void_p]
library = ctypes.CDLL(None) if sys.platform != "win32" else ctypes.WinDLL("kernel32")
harmless = ctypes.cast(library.getpid if sys.platform != "win32" else library.GetCurrentProcessId, ctypes.c_void_p)
found = 0
while register(harmless) == 0: found += 1
assert found == free, (found, free)
"""
    for _ in range(3):
        child(code)
