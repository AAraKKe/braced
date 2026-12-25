"""An import while Python ends. Code that runs during it can find the dict of the interpreter and take out the capsule
whose destructor releases the static data of the module, at each point where Python code gets to run."""
import shutil
import sys
from pathlib import Path

import pytest

import braced
from test_loads_hostile import run_child

RUST = braced.dumps.__module__ == "braced._dumps_rs"
ATTEMPTS = 24       # in one process: each copy of a module needs one of the 32 places of Py_AtExit

CODE = r"""
import _imp, ctypes, dataclasses, datetime, enum, gc, importlib.machinery, importlib.util, json, os, sys, types, uuid, zoneinfo
import braced             # which a copy of _dumps_rs looks up
name, files, repeated, nested, patched, start = SETTINGS
state = ctypes.pythonapi.PyInterpreterState_Main
get = ctypes.pythonapi.PyInterpreterState_GetDict
state.restype, get.argtypes, get.restype = ctypes.c_void_p, [ctypes.c_void_p], ctypes.c_void_p
capsules = ctypes.cast(get(state()), ctypes.py_object).value
def create(file):
    loader = importlib.machinery.ExtensionFileLoader("braced." + name, file)
    return _imp.create_dynamic(importlib.util.spec_from_file_location("braced." + name, file, loader=loader))
def ours(): return {k for k in capsules if type(k) is str and k.startswith("braced." + name + " ")}
text = json.dumps([[i, {"a": [i], "b": "x"}] for i in range(400)])
def use(module):
    if name == "_dumps_rs":
        try: assert module.dumps([1, {"a": [2.5]}]) == b'[1,{"a":[2.5]}]'
        except RuntimeError as e: assert "after the end" in str(e)
        return
    for _ in range(2):
        assert module.loads(text) == json.loads(text)
        try: module.loads("[1")
        except ValueError: pass
        else: raise AssertionError

waiting = False
def event(*args):               # Python code runs
    global waiting, seen, taken
    if not waiting: return
    waiting = False
    new = ours() & mine if repeated else ours() - before
    if new:
        seen += 1
        if seen == target:
            if nested: other.append(create(file))
            for k in new: del capsules[k]
            taken = True
            return
    waiting = True
def patch(f):
    def call(*args):
        event()
        return f(*args)
    return call
if patched:                     # the functions of gc that the import calls, too
    for f in ("get_threshold", "isenabled", "set_threshold", "enable", "disable", "collect", "get_objects"): setattr(gc, f, patch(getattr(gc, f)))
def at_the_end():
    global waiting, seen, taken, target, file, mine, before, other
    gc.callbacks.append(event)
    if sys.version_info < (3, 12): gc.set_threshold(1)          # at each allocation of the import
    for i, file in enumerate(files):
        target, seen, taken, other, before, mine = start + i, 0, False, [], ours(), keys.get(file)
        error = module = None
        waiting = True
        try: module = create(file)
        except ImportError as e: error = e
        finally: waiting = False
        if name == "_braced":           # before 3.12 the capsule can also go when the module is complete
            assert error is None or taken and "at the end of the interpreter" in str(error), error
            assert error or module.JSONDecodeError is not ValueError and module.JSONEncodeError is not TypeError
        else: assert error is None, error
        for m in (module, first.get(file), *other):
            if m is not None: use(m)
        if not taken:
            os.write(1, b"complete %d\n" % seen)
            return
    os.write(1, b"more\n")
first, keys = {}, {}
if repeated:
    for f in files:
        before = ours()
        first[f] = create(f)
        keys[f] = ours() - before
        assert len(keys[f]) == 1
        use(first[f])
def flush(done=[]):
    if sys.is_finalizing() and not done:
        done.append(1)
        try: at_the_end()
        except BaseException as e:
            import traceback
            os.write(2, "".join(traceback.format_exception(type(e), e, e.__traceback__)).encode())
            os._exit(1)
sys.addaudithook(lambda *args: event())
sys.stdout = types.SimpleNamespace(flush=flush, write=len)
"""


@pytest.fixture(scope="module")
def copies(tmp_path_factory):
    """Made once, because macOS checks each new one for a while."""
    made = {}
    def of(name):
        if name not in made:
            module, made[name] = Path(getattr(braced, name).__file__), []
            for _ in range(ATTEMPTS):
                made[name].append(shutil.copy(module, tmp_path_factory.mktemp("copy")))
        return made[name]
    return of


@pytest.mark.parametrize("patched", (False, True), ids=("", "patched"))
@pytest.mark.parametrize("nested", (False, True), ids=("", "nested"))
@pytest.mark.parametrize("repeated", (False, True), ids=("first", "repeated"))
@pytest.mark.parametrize("name", ("_braced", pytest.param("_dumps_rs", marks=pytest.mark.skipif(not RUST, reason="Rust dumps not in use"))))
def test_capsule_taken_during_an_import(copies, name, repeated, nested, patched):
    start = 1
    while (out := run_child(CODE.replace("SETTINGS", repr((name, copies(name), repeated, nested, patched, start))))) == "more\n":
        start += ATTEMPTS
    assert out.startswith("complete "), out
    if name == "_braced" and (sys.version_info < (3, 12) or "gc" in braced._braced.fast_objects):
        assert int(out.split()[1]) >= (10 if patched else 3)        # json, gc and a collection; seven more functions of gc
