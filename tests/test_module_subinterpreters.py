"""The extension works in the main interpreter only and refuses to load in any other.

Its caches and exception classes are shared by the whole process. CPython cannot share a class
written in Python (the base of JSONDecodeError) between interpreters: the bytecode of its methods
caches pointers into the interpreter that ran it last."""

import subprocess
import sys
from pathlib import Path

import pytest

from test_loads_common import child_env

import braced

HOST = r"""
import gc, json, sys
try: import _interpreters as I
except ImportError: import _xxsubinterpreters as I
NEW = hasattr(I, "exec")        # 3.13

def create(kind):
    return I.create(kind) if NEW else I.create(isolated=kind == "isolated")

def run(i, code):
    if NEW:
        e = I.exec(i, code)
        assert e is None, e.errdisplay
    else:
        I.run_string(i, code)   # raises

REFUSED = '''
import importlib.machinery, importlib.util, sys
def refused(f):
    try: r = f()
    except ImportError as e: assert "braced" in str(e) and "not support" in str(e) and "subinterpreters" in str(e), str(e)
    else: raise AssertionError("not refused: %r" % (r,))
    assert not [m for m in sys.modules if m.startswith(("braced", "other"))], sys.modules.keys()
def direct(name):
    # Past the package, and, under another name, past whatever CPython remembers.
    loader = importlib.machinery.ExtensionFileLoader(name, FILE)
    return importlib.util.module_from_spec(importlib.util.spec_from_file_location(name, FILE, loader=loader))
def all_ways():
    refused(lambda: __import__("braced"))
    refused(lambda: importlib.import_module("braced._braced"))
    refused(lambda: direct("braced._braced"))
    refused(lambda: direct("other._braced"))
for _ in range(3): all_ways()
import _imp
import sysconfig
if hasattr(_imp, "_override_multi_interp_extensions_check") and not sysconfig.get_config_var("Py_GIL_DISABLED"):
    # An isolated interpreter can switch off CPython's own check, except in free-threaded Python.
    _imp._override_multi_interp_extensions_check(-1)
    all_ways()
import json                     # the class that must not be shared: this interpreter has its own
for _ in range(50):
    try: json.loads("[1")
    except json.JSONDecodeError: pass
'''.replace("FILE", repr(FILE))

def refuse(kinds=("legacy", "isolated")):
    for kind in kinds:
        i = create(kind)
        run(i, REFUSED)
        I.destroy(i)
    i, j = create("legacy"), create("isolated")     # alive at the same time
    run(i, REFUSED); run(j, REFUSED)
    I.destroy(i); I.destroy(j)

doc = json.dumps([{"a": [i], "b": {"c": i, "k%d" % (i % 40): "v"}} for i in range(500)])
def works():
    import braced
    for _ in range(5): assert braced.loads(doc) == json.loads(doc)
    for _ in range(50):
        try: braced.loads("[1")
        except braced.JSONDecodeError as e: assert isinstance(e, json.JSONDecodeError) and e.pos == 2
        else: raise AssertionError
    gc.collect()
    return braced
"""

ENVS = ({}, {"BRACED_SAFE_OBJECTS": "1"}, {"PYTHONMALLOC": "debug"})


def host(code, **env):
    lib = str(Path(braced.__file__).resolve().parent.parent)
    p = subprocess.run([sys.executable, "-c", "FILE = %r\n" % braced._braced.__file__ + HOST + code],
                       capture_output=True, text=True, timeout=600, env=child_env(PYTHONPATH=lib, **env))
    assert p.returncode == 0, (p.returncode, p.stdout[-1000:], p.stderr[-4000:])


@pytest.mark.parametrize("env", ENVS, ids=("default", "safe", "debug"))
@pytest.mark.parametrize("first", ("legacy", "isolated", "main"))
def test_refused_outside_the_main_interpreter(first, env):
    """Whoever comes first, and again after the main interpreter has the module."""
    host("if %r != 'main': refuse([%r])\n" % (first, first) + """
assert not [m for m in sys.modules if m.startswith("braced")]
for _ in range(3):
    works()
    refuse()
works()
""", **env)


def test_an_interpreter_that_outlives_the_attempt():
    host("""
i = create("legacy")
run(i, REFUSED)
m = works()
run(i, REFUSED)
for _ in range(3):
    run(i, "import gc, json; gc.collect(); assert json.loads('[1]') == [1]")
    works()
I.destroy(i)
works()
""")


def test_main_can_import_it_again():
    """Not from a copy of the old module, but with the same classes, which code that imported it
    earlier (braced._dumps_rs, too) still refers to."""
    host("""
a = works()
for m in [m for m in sys.modules if m.startswith("braced")]: del sys.modules[m]
refuse()
b = works()
assert a is not b
for name in ("JSONDecodeError", "JSONEncodeError", "Fragment"): assert getattr(a, name) is getattr(b, name)
for m in (a, b):
    try: m.loads("[")
    except b.JSONDecodeError: pass
""")


@pytest.mark.skipif(sys.version_info < (3, 14), reason="new in 3.14")
def test_function_sent_to_another_interpreter():
    host("""
from concurrent import interpreters
import braced
i = interpreters.create()
try: r = i.call(braced.loads, "[1]")
except Exception as e: pass
else: raise AssertionError(r)
i.close()
works()
""")
