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
import _imp
if hasattr(_imp, "_override_multi_interp_extensions_check"):
    _imp._override_multi_interp_extensions_check(-1)    # an isolated interpreter can do that
    all_ways()
"""

# Without `import datetime`, which is not supported in a second interpreter on 3.12.
PLAIN = r"""
import enum, braced, sys
assert braced.dumps.__module__ == "braced._dumps_rs" and "datetime" not in sys.modules
class E(enum.Enum): A = "a"
for option in (0, braced.OPT_CACHE_UTF8, braced.OPT_SORT_KEYS):
    assert braced.dumps([E.A, {"b": braced.Fragment(b"[]"), "\xe9": 1.5}], option=option) == '["a",{"b":[],"\xe9":1.5}]'.encode()
for bad in ({1, 2}, [2**64], {1: 2}):
    try: braced.dumps(bad)
    except braced.JSONEncodeError as e: assert isinstance(e, TypeError)
    else: raise AssertionError("no error")
"""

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


HOST = r"""
#include <Python.h>
#include <signal.h>
#include <unistd.h>
static void on_signal(int sig) { _exit(sig); }
int main(int argc, char **argv)
{
    const int signals[] = {SIGSEGV, SIGBUS, SIGABRT, SIGILL, SIGTRAP, SIGFPE};
    for (size_t i = 0; i < sizeof(signals) / sizeof(signals[0]); i++) signal(signals[i], on_signal);
    for (int i = 0; i < 5; i++) {
        Py_Initialize();
        if (PyRun_SimpleString(argv[1]) != 0) return 94;
        if (Py_FinalizeEx() != 0) return 95;
    }
    return 0;
}
"""


@pytest.mark.parametrize("script", ("PLAIN", "USE"))
@pytest.mark.parametrize("malloc", ("", "debug"))
def test_python_ended_and_started_again(tmp_path, malloc, script):
    if script == "USE" and sys.version_info[:2] == (3, 12):
        pytest.skip("importing datetime again is not supported on 3.12")
    cc, embed = needs.compiler(), needs.libpython()
    sanitizer = "asan" in child_env().get("DYLD_INSERT_LIBRARIES", "")
    (tmp_path / "host.c").write_text(HOST)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "LD_PRELOAD"))}
    subprocess.run([cc, "-O1", *(["-fsanitize=address"] if sanitizer else []),
                    str(tmp_path / "host.c"), "-o", str(tmp_path / "host"), *embed], check=True, env=env)
    extra = {"PYTHONMALLOC": malloc} if malloc else {}
    p = subprocess.run([str(tmp_path / "host"), globals()[script]], capture_output=True, text=True, errors="replace", timeout=300,
                       env={**child_env(), "PYTHONHOME": sys.base_prefix, "PYTHONPATH": str(PACKAGE), **extra})
    assert p.returncode == 0, (p.returncode, p.stderr[-3000:])
