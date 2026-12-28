"""`braced._dumps_rs` in programs with more than one interpreter: refused in subinterpreters, like
`_braced`, and fresh after the host has ended Python and started it again."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import needs
from test_dumps_hostile import child_env

import braced

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

PACKAGE = Path(braced.__file__).resolve().parent.parent

REFUSED = r"""
import importlib.machinery, importlib.util, sys
def direct(name):
    loader = importlib.machinery.ExtensionFileLoader(name, FILE)
    # Not executed: there must be no module object at all.
    return importlib.util.module_from_spec(importlib.util.spec_from_file_location(name, FILE, loader=loader))
def refused(f):
    try: r = f()
    except ImportError as e: assert "support" in str(e) and "subinterpreters" in str(e), str(e)
    else: raise AssertionError("not refused: %r" % (r,))
def all_ways():
    refused(lambda: __import__("braced"))
    for name in ("braced._dumps_rs", "other._dumps_rs"): refused(lambda: direct(name))
    assert not [m for m in sys.modules if m.startswith(("braced", "other"))], sys.modules.keys()
for _ in range(3): all_ways()
import _imp, sysconfig
if hasattr(_imp, "_override_multi_interp_extensions_check") and not sysconfig.get_config_var("Py_GIL_DISABLED"):
    _imp._override_multi_interp_extensions_check(-1)    # an isolated interpreter can do that, except in free-threaded Python
    all_ways()
"""

# Without `import datetime`, which is not supported in a second interpreter on 3.12.
PLAIN = r"""
import enum, json, braced, sys
assert issubclass(braced.JSONDecodeError, json.JSONDecodeError)     # nothing is left from an earlier interpreter
assert braced.dumps.__module__ == "braced._dumps_rs" and "datetime" not in sys.modules
class E(enum.Enum): A = "a"
for option in (0, braced.OPT_CACHE_UTF8, braced.OPT_SORT_KEYS):
    assert braced.dumps([E.A, {"b": braced.Fragment(b"[]"), "\xe9": 1.5}], option=option) == '["a",{"b":[],"\xe9":1.5}]'.encode()
for bad in ({1, 2}, [2**64], {1: 2}):
    try: braced.dumps(bad)
    except braced.JSONEncodeError as e: assert isinstance(e, TypeError)
    else: raise AssertionError("no error")
"""

# gc.get_objects() finds the dict of the interpreter, in which the modules have put what tells them its end: always since
# 3.13, before if there is something in it that the collector knows, here from "another extension" (see HOST). What is
# taken out does not come back in that interpreter.
DICT = PLAIN + r"""
import gc
def ours(d, str=str, type=type): return [k for k in d if type(k) is str and k.startswith("braced.")]
found, = [d for d in gc.get_objects() if type(d) is dict and d.get("another.extension") == []]
entries = len(ours(found))
assert entries >= 2
def take_out(found=found, ours=ours): return [found.pop(k) for k in ours(found)]
class X: pass
junk = []
taken = []
def default(o):
    taken.append(len(take_out()))
    junk.append([bytes([255]) * 2**i for i in range(5, 14) for _ in range(200)])
    return {"k": [1.5, "s"]}
doc = [X(), {"a": [1, 2, 3]}, X(), "tail" * 50]
want = '[{"k":[1.5,"s"]},{"a":[1,2,3]},{"k":[1.5,"s"]},"%s"]' % ("tail" * 50)
def use():
    assert braced.dumps(doc, default=default).decode() == want
    assert braced.loads(want) == [{"k": [1.5, "s"]}, {"a": [1, 2, 3]}, {"k": [1.5, "s"]}, "tail" * 50]
    for bad in ("[1", b"\xff", "\ud800"):
        try: braced.loads(bad)
        except braced.JSONDecodeError: pass
        else: raise AssertionError("no error")
"""

TAKEN = DICT + r"""
for _ in range(3): use()
assert taken == [entries, 0, 0, 0, 0, 0]
"""

# The same by a finalizer at the end of the interpreter.
TAKEN_LATE = "late = None     # the first global to go\n" + DICT + r"""
import os
class Late:
    def __del__(self, dumps=braced.dumps, default=default, taken=taken, entries=entries, doc=doc, want=want, sys=sys, os=os):
        ok = sys.is_finalizing()
        for _ in range(3): ok = ok and dumps(doc, default=default).decode() == want
        os.write(1, b"late %d\n" % (ok and taken == [entries, 0, 0, 0, 0, 0]))
late = Late()
"""

AGAIN = r"""
import _imp, importlib.machinery, importlib.util
def spec(name, path=None):
    path = path or getattr(braced, name).__file__
    return importlib.util.spec_from_file_location("braced." + name, path, loader=importlib.machinery.ExtensionFileLoader("braced." + name, path))
def import_again(*args): return _imp.create_dynamic(spec(*args))
"""

# What is taken out is kept, the module is imported again, and then the first one goes.
KEPT = DICT + AGAIN + r"""
kept = take_out()
found.update((k, 1) for k in ("braced.loads", "braced.module"))
for i in range(4):
    for m in (import_again("_braced"), import_again("_dumps_rs")): assert m
    use()
    if kept: kept.pop()
"""

ERRORS = r"""
def text_of(s, loads=braced.loads, V=ValueError, getattr=getattr):      # at the end it is a plain ValueError
    try: loads(s)
    except V as e: return getattr(e, "msg", e.args[0])
errors = {s: text_of(s) for s in ("[1", b"[1", b"\xff", b"[1\xff", b'"\xc3\xa9', b'"\xff"', '"\ud800"', '"\xe9')}
assert None not in errors.values()
"""

# Threads that CPython stops for good in the middle of a call, in every other interpreter. One has the capsules, so that
# nobody calls their destructors: the caches are there to the end. The next interpreter has caches of its own and releases
# them: in the last collection they are there for one call only. Errors are what they always are in both.
# Before 3.12 the thread is stopped in a collection, so that there is no last one.
STOPPED = DICT + ERRORS + r"""
import _thread, codecs, os, time
round = int(os.environ.get("ROUND", 0))
os.environ["ROUND"] = str(round + 1)
inside = []
def wait(*args):
    kept = take_out()
    inside.append(len(kept))
    while True: time.sleep(1000)
def in_dumps(): braced.dumps([1, X()], default=wait)
def in_loads():
    if sys.version_info >= (3, 12):
        class Input: __buffer__ = wait
        braced.loads(Input())
    text = json.dumps([[[i]] for i in range(1000)])
    gc.collect()
    gc.callbacks.append(wait)
    gc.set_threshold(10)        # reached in the parse
    braced.loads(text)
if round % 2 == 0:
    for f in (in_dumps, in_loads):
        n = len(inside)         # before the start: the thread can be faster
        _thread.start_new_thread(f, ())
        while len(inside) == n: time.sleep(0.001)
        gc.callbacks.clear()
    assert sum(inside) == entries, inside
    use()
else:
    a, b, c, d = [braced.loads("[70000]")[0] for _ in range(4)]
    assert c is d
class Last:
    def __init__(self): self.me = self
    def __del__(self, loads=braced.loads, errors=errors, text_of=text_of, kept=round % 2 == 0, write=os.write, range=range, all=all):
        a, b, c, d = [loads("[70000]")[0] for _ in range(4)]
        good = all([text_of(bad) == text for bad, text in errors.items()])
        write(1, b"last %d\n" % (good and a == b == c == d and (c is d) == kept))
codecs.register(lambda name, keep=Last(): None)
"""

# Capsules that other code has put in their place.
FOREIGN = DICT + r"""
for k in ours(found): found[k] = another_capsule(k.startswith("braced._dumps_rs"))
assert braced.dumps([E.A]) == b'["a"]' and braced.loads("[1]") == [1]
"""

# A second copy of the library, which has static data of its own.
COPY = PLAIN + AGAIN + r"""
import os
for _ in range(2):
    copy = import_again("_braced", os.environ["COPY"])
    assert copy.loads('{"a":[1]}') == {"a": [1]} and copy.JSONDecodeError is not braced.JSONDecodeError
    try: copy.loads("[1")
    except json.JSONDecodeError: pass
"""

# Finalizers of the last collection, which comes after the end of the modules.
LAST = PLAIN + AGAIN + ERRORS + r"""
import codecs, os
class Last:
    def __init__(self): self.me = self
    def __del__(self, loads=braced.loads, dumps=braced.dumps, errors=errors, text_of=text_of, R=RuntimeError, E=ImportError,
                spec=spec("_braced"), create=_imp.create_dynamic, old=sys.version_info < (3, 13), write=os.write):
        good = loads('[1,{"a":"b"}]') == [1, {"a": "b"}]
        for bad, text in errors.items(): good = good and text_of(bad) == text
        try: dumps([1]); good = False
        except R: pass
        if old:             # later versions do not get as far as this module
            try: create(spec); good = False
            except E: pass
        write(1, b"last %d\n" % good)
codecs.register(lambda name, keep=Last(): None)
"""

# At the end C code calls the functions, without a frame of Python code. What they call takes the entries out into a
# local variable, which goes when its frame is no longer the current one.
NO_FRAME = DICT + r"""
import itertools, os, types
def take_at_end(take_out=take_out, fin=sys.is_finalizing, write=os.write, len=len):
    taken = take_out() if fin() else []
    if taken: write(1, b"taken ")
    return taken
def default(o, take_out=take_at_end, dumps=braced.dumps, E=RuntimeError, F=braced.Fragment, junk=[], bytes=bytes, range=range):
    taken = take_out()
    junk.append([bytes([255]) * 2**i for i in range(5, 14) for _ in range(20)])
    try: dumps([1])
    except E: pass
    return {"b": [4, 0.5, F(b"5")]}
class Input:
    def __buffer__(self, flags, take_out=take_at_end, view=lambda: memoryview(text.encode())):
        taken = take_out()
        return view()
def flushed(results): return types.SimpleNamespace(flush=map(os.write, itertools.repeat(1), results).__next__, write=len)
"""
NO_FRAME_DUMPS = NO_FRAME + """
X = type("X", (), {})
sys.stdout = flushed(itertools.chain(map(braced.dumps, [[X(), X(), X()]], [default]), itertools.repeat(b"")))
"""
NO_FRAME_LOADS = NO_FRAME + r"""
import functools, operator
text = json.dumps([{"a%d" % (i % 9): [i, "s%d" % i, 1000 + i % 5], "b": {"c": [[1.5]]}} for i in range(300)])
want = json.loads(text)
if sys.version_info >= (3, 12): doc = Input()
else:       # the first collection of the parse
    doc = text
    def callback(phase, info, take_out=take_at_end): taken = take_out()
    gc.callbacks.append(callback)
    gc.set_threshold(50)
sys.stdout = flushed(itertools.chain(map(str.encode, map(repr, map(functools.partial(operator.eq, want), map(braced.loads, [doc])))), itertools.repeat(b"")))
"""
OUTPUT = {
    "TAKEN_LATE": "late 1\n" * 5,
    "LAST": "last 1\n" * 5,
    "NO_FRAME_DUMPS": 'taken [{"b":[4,0.5,5]},{"b":[4,0.5,5]},{"b":[4,0.5,5]}]' * 5,
    "NO_FRAME_LOADS": "taken True" * 5,
    "STOPPED": "last 1\n" * (5 if sys.version_info >= (3, 12) else 2),
}

USE = r"""
import dataclasses, datetime, enum, uuid
import braced
assert braced.dumps.__module__ == "braced._dumps_rs"
class E(enum.Enum): A = "a"
@dataclasses.dataclass
class D: x: int
@dataclasses.dataclass
class S:
    __slots__ = ("x",)
    x: int
class TZ(datetime.tzinfo):
    def utcoffset(self, dt): return datetime.timedelta(hours=1)
doc = [E.A, D(1), S(2), uuid.UUID(int=0), datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
       datetime.datetime(2020, 1, 1, tzinfo=TZ()), datetime.date(2020, 1, 1), braced.Fragment(b"[]"), "\xe9"]
want = ('["a",{"x":1},{"x":2},"00000000-0000-0000-0000-000000000000","2020-01-01T00:00:00+00:00",'
        '"2020-01-01T00:00:00+01:00","2020-01-01",[],"\xe9"]').encode()
def use():
    for option in (0, braced.OPT_CACHE_UTF8):
        assert braced.dumps(doc, option=option) == want
    for bad in ({1, 2}, [2**64], {1: 2}):
        try: braced.dumps(bad)
        except braced.JSONEncodeError as e: assert isinstance(e, TypeError)
        else: raise AssertionError("no error")
for _ in range(3): use()
"""


@pytest.mark.parametrize("malloc", ("", "debug"))
@pytest.mark.parametrize("first", (True, False))
def test_refused_in_subinterpreters(first, malloc):
    """Before and after the main interpreter has it, with and without the package."""
    extra = {"PYTHONMALLOC": malloc} if malloc else {}
    code = f"FIRST = {first}\n" + "REFUSED = %r\nUSE = %r\n" % ("FILE = %r\n" % braced._dumps_rs.__file__ + REFUSED, USE) + """
try: import _interpreters as I
except ImportError: import _xxsubinterpreters as I
NEW = hasattr(I, "exec")
def refuse():
    for kind in ("legacy", "isolated"):
        i = I.create(kind) if NEW else I.create(isolated=kind == "isolated")
        if NEW:
            e = I.exec(i, REFUSED)
            assert e is None, e.errdisplay
        else: I.run_string(i, REFUSED)
        I.destroy(i)
if FIRST: refuse()
exec(USE)
for _ in range(3): refuse(); use()
keep = I.create("legacy") if NEW else I.create(isolated=False)     # asks, and lives on for a while
(I.exec if NEW else I.run_string)(keep, REFUSED)
use(); refuse(); use()
I.destroy(keep)                           # before 3.13, none may be left at exit
use()
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                       env={**child_env(), "PYTHONPATH": str(PACKAGE), **extra})
    assert p.returncode == 0, (p.returncode, p.stderr[-3000:])


def test_several_copies_in_one_process(tmp_path):
    shutil.copy(braced._dumps_rs.__file__, tmp_path)
    code = USE + f"""
import importlib.machinery, importlib.util
file = {str(tmp_path / Path(braced._dumps_rs.__file__).name)!r}
loader = importlib.machinery.ExtensionFileLoader("braced._dumps_rs", file)
copy = importlib.util.module_from_spec(importlib.util.spec_from_file_location("braced._dumps_rs", file, loader=loader))
assert copy.dumps(doc) == want == braced.dumps(doc)
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                       env={**child_env(), "PYTHONPATH": str(PACKAGE)})
    assert p.returncode == 0, (p.returncode, p.stderr[-3000:])


def test_imported_again():
    """Functions from before keep working next to the new ones."""
    code = USE + """
import sys
old, new = braced, None
for _ in range(5):
    for m in [m for m in sys.modules if m.startswith("braced")]: del sys.modules[m]
    import braced as new
    assert new is not old and new.dumps is not old.dumps
    for braced in (old, new, old): use()
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                       env={**child_env(), "PYTHONPATH": str(PACKAGE)})
    assert p.returncode == 0, (p.returncode, p.stderr[-3000:])


@pytest.mark.parametrize("left", (0, 1))
def test_no_room_for_an_exit_function(left):
    """CPython has 32 places. `_braced` takes one, `_dumps_rs` the next."""
    code = f"left = {left}" + """
import ctypes, sys
register = ctypes.pythonapi.Py_AtExit
register.argtypes = [ctypes.c_void_p]
library = ctypes.CDLL(None) if sys.platform != "win32" else ctypes.WinDLL("kernel32")
harmless = ctypes.cast(library.getpid if sys.platform != "win32" else library.GetCurrentProcessId, ctypes.c_void_p)
for _ in range(32 - left): assert register(harmless) == 0
for _ in range(3):
    try: import braced
    except ImportError as e: assert "Py_AtExit" in str(e), e
    else: raise AssertionError("imported")
    assert ("braced._braced" in sys.modules) == left
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                       env={**child_env(), "PYTHONPATH": str(PACKAGE)})
    assert p.returncode == 0, (p.returncode, p.stderr[-3000:])


HOST = r"""
#include <Python.h>
#include <signal.h>
#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif
static void on_signal(int sig) { _exit(sig); }
static PyObject *another_capsule(PyObject *self, PyObject *nameless)
{
    static int something;
    return PyCapsule_New(&something, nameless == Py_True ? NULL : "another", NULL);
}
static PyMethodDef functions[] = {{"another_capsule", another_capsule, METH_O, NULL}, {NULL, NULL, 0, NULL}};
/* What other extension modules could have done. */
static int prepare(void)
{
    PyObject *module = PyImport_AddModule("__main__"), *list = PyList_New(0);
    PyObject *dict = PyInterpreterState_GetDict(PyInterpreterState_Main());
    if (!module || !list || !dict || PyModule_AddFunctions(module, functions)) return -1;
    if (PyDict_SetItemString(dict, "another.extension", list)) return -1;
    Py_DECREF(list);
    return 0;
}
int main(int argc, char **argv)
{
    const int signals[] = {SIGSEGV, SIGABRT, SIGILL, SIGFPE,
#ifndef _WIN32
                           SIGBUS, SIGTRAP
#endif
    };
    for (size_t i = 0; i < sizeof(signals) / sizeof(signals[0]); i++) signal(signals[i], on_signal);
    for (int i = 0; i < 5; i++) {
        Py_Initialize();
        if (prepare() != 0) return 93;
        if (PyRun_SimpleString(argv[1]) != 0) return 94;
        if (Py_FinalizeEx() != 0) return 95;
    }
    return 0;
}
"""


@pytest.mark.parametrize("script", ("PLAIN", "TAKEN", "TAKEN_LATE", "KEPT", "STOPPED", "FOREIGN", "COPY", "LAST", "NO_FRAME_DUMPS", "NO_FRAME_LOADS", "USE"))
@pytest.mark.parametrize("malloc", ("", "debug"))
def test_python_ended_and_started_again(tmp_path, malloc, script):
    if script == "USE" and sys.version_info[:2] == (3, 12):
        pytest.skip("importing datetime again is not supported on 3.12")
    sanitizer = "asan" in child_env().get("DYLD_INSERT_LIBRARIES", "")
    (tmp_path / "host.c").write_text(HOST)
    host = needs.host(tmp_path / "host.c", tmp_path / "host", *(["-fsanitize=address"] if sanitizer else []))
    extra = {"MallocScribble": "1", "MALLOC_PERTURB_": "85"}        # freed memory is overwritten
    if malloc:
        extra["PYTHONMALLOC"] = malloc
    if script == "COPY":
        extra["COPY"] = shutil.copy(braced._braced.__file__, tmp_path)
    p = subprocess.run([host, globals()[script]], capture_output=True, text=True, errors="replace", timeout=300,
                       env=needs.host_env({**child_env(), "PYTHONPATH": str(PACKAGE), **extra}))
    assert p.returncode == 0, (p.returncode, p.stderr[-3000:])
    assert p.stdout == OUTPUT.get(script, ""), (p.stdout, p.stderr[-3000:])
