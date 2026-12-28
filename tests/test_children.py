"""tests/children.py: a child that does not end makes its test fail, and the message says where it is."""
import os
import platform
import sys
import time
import warnings
from pathlib import Path

import pytest

import braced
import children
import needs
from test_loads_common import child_env

# The time limit in seconds includes the start of Python, which can take more than one on a busy machine.
SOON = 5
FOREVER = "import threading\ndef forever(): threading.Event().wait()\n"


def test_a_child_that_does_not_end():
    code = FOREVER + "print('before', flush=True)\nthreading.Thread(target=forever, name='other').start()\nthreading.Event().wait()"
    with pytest.raises(children.Stuck) as e:
        children.run(code, dict(os.environ), SOON)
    assert e.value.stdout == "before\n"
    assert " in forever\n" in str(e.value) and " in <module>" in str(e.value)       # both threads


def test_the_parent_has_a_limit_too(monkeypatch):
    monkeypatch.setattr(children, "MARGIN", 0)
    with pytest.raises(children.Stuck, match="before"):
        children.run("faulthandler.cancel_dump_traceback_later()\nprint('before', flush=True)\n" + FOREVER + "forever()", dict(os.environ), SOON)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork")
def test_a_child_of_the_child_has_the_pipes(monkeypatch):
    monkeypatch.setattr(children, "MARGIN", 1)
    begin = time.monotonic()
    with pytest.raises(children.Stuck) as e:
        children.run("import os, time\nprint('before', flush=True)\nos.fork()\ntime.sleep(60)", dict(os.environ), SOON, native=True)
    assert e.value.stdout == "before\n" and time.monotonic() - begin < 40


def test_other_ends_are_returned():
    p = children.run("import sys\nprint(1)\nsys.exit('no')", dict(os.environ))
    assert (p.returncode, p.stdout, p.stderr) == (1, "1\n", "no\n")


def written(*calls, error="Aborted", frame="<no Python frame>"):
    """What faulthandler writes."""
    lines = "".join(f'  Binary file "/x/{file}", at {name}+0x1c [0xffff9a6302fc]\n' for file, name in calls)
    return (f"Fatal Python error: {error}\n\nStack (most recent call first):\n  {frame}\n\n"
            f"{children.STACK} (most recent call first):\n{lines}\nExtension modules: braced._braced (total: 1)\n")


LIBC = "libc.so.6", ""
PYTHON = "libpython3.14t.so.1.0", "PyThread_acquire_lock"
MAIN = "libpython3.14t.so.1.0", "Py_RunMain"
MAIN_INLINED = "libpython3.14t.so.1.0", "Py_BytesMain"
MUSL = ("Fatal Python error: Aborted\n\n<Cannot show all threads while the GIL is disabled>\nStack (most recent call first):\n%s\n"
        f"{children.STACK} (most recent call first):\n  {children.NO_STACK}\n")
FRAME = '  File "<string>", line 15 in late\n'


@pytest.mark.parametrize("stderr, where", (
    (written(LIBC, PYTHON, MAIN), "python"),
    (written(LIBC, PYTHON, MAIN_INLINED), "python"),
    (written(LIBC, ("libpython3.14t.so.1.0", "PyEvent_WaitTimed"), MAIN_INLINED), "elsewhere"),
    (written(LIBC, PYTHON, MAIN, error="Segmentation fault"), "elsewhere"),
    (written(LIBC, PYTHON, MAIN, frame='File "<string>", line 3 in late'), "elsewhere"),
    (written(LIBC, ("libpython3.14t.so.1.0", "PyEvent_WaitTimed"), MAIN), "elsewhere"),
    (written(LIBC, ("python3.14t", "stop_the_world"), ("python3.14t", "Py_RunMain")), "elsewhere"),
    (written(LIBC, ("python3.14t", "_PyEval_StopTheWorldAll"), ("python3.14t", "Py_RunMain")), "elsewhere"),
    (written(("_braced.cpython-314t-darwin.so", "br_import"), PYTHON, MAIN), "ours"),
    (written(LIBC, ("_dumps_rs.cpython-314t-x86_64-linux-gnu.so", ""), PYTHON, MAIN), "ours"),
    (written(LIBC, ("_dumps_rs.cpython-314t-x86_64-linux-gnu.so", "")), "ours"),
    (written(LIBC, PYTHON), None),
    (written(), None),
    (written().partition(children.STACK)[0], None),
    (MUSL % "  <no Python frame>\n", "no frame"), (MUSL % "", "no frame"), (MUSL % FRAME, None),
    ("", None)))
def test_main_thread(stderr, where):
    assert children.main_thread(stderr, windows=False) == where


@pytest.mark.parametrize("stderr, where", (
    ("Timeout (0:01:00)!\nThread 0x000019a4 (most recent call first):\n  <no Python frame>\n", "no frame"),
    ("Timeout (0:01:00)!\nThread 0x000019a4 (most recent call first):\n", "no frame"),
    ("Timeout (0:01:00)!\nThread 0x000019a4 (most recent call first):\n" + FRAME, None),
    ("Timeout (0:01:00)!\nThread 0x1 (most recent call first):\n\nThread 0x2 (most recent call first):\n" + FRAME, None),
    ("Timeout (0:01:00)!\n", None),
    ("", None)))
def test_main_thread_on_windows(stderr, where):
    assert children.main_thread(stderr, windows=True) == where


@pytest.mark.parametrize("free_threaded", (True, False))
@pytest.mark.parametrize("wrote, where, passes", (
    ("end ", [None], True), ("end ", [None] * 2, False),
    ("end ", ["python"] * 3, True), ("end ", ["python"] * 4, False),
    ("end ", ["python", None, "python"], True), ("end ", ["python", None, "python", "python"], False),
    ("end ", ["no frame"] * 2, True), ("end ", ["no frame"] * 3, False), ("end ", [None, "no frame"], True),
    ("end ", [None, "no frame", "no frame"], False), ("end late ", ["no frame"], False),
    ("end ", ["ours"], False), ("end ", ["elsewhere"], False), ("", ["python"], False), ("end late ", ["python"], False),
    ("end late x", ["python"] * 3, True), ("end late x", ["python"] * 4, False),
    ("end late x", ["no frame"] * 2, True), ("end late x", ["no frame"] * 3, False),
    ("end late x", [None], True), ("end late x", [None] * 2, False),
    ("end late x", ["ours"], False), ("end late x", ["elsewhere"], False),
    ("end late x and later y", ["python"] * 3, True), ("end late x and later y", ["python"] * 4, False),
    ("end late x and later y", ["no frame"] * 2, True), ("end late x and later y", [None] * 2, False),
    ("end late x and later y", ["ours"], False), ("end late x and later y", ["elsewhere"], False),
    ("end late y", ["python"], False), ("end late x and later ", ["python"], False),
    ("end late x and later x", ["python"], False)))
def test_which_ends_are_allowed(monkeypatch, free_threaded, wrote, where, passes):
    """A few, and only before, between and after the calls of our code."""
    monkeypatch.setattr(needs, "FREE_THREADED", free_threaded)
    results = [None] * 5 + [children.Stuck(1, wrote, "", w) for w in where]

    def child():
        result = results.pop()
        if result:
            raise result
        return "end late x and later y"
    calls = {"end ": 0, "end late x": 1}.get(wrote, 2)
    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter("always")
        if passes and free_threaded:
            children.end_with_threads(child, "x", "y")
            assert not results and len(warned) == len(where)
            assert all(f"after {calls} of 2 calls" in str(w.message) for w in warned)
        else:
            with pytest.raises(children.Stuck):
                children.end_with_threads(child, "x", "y")


@pytest.mark.skipif(not needs.FREE_THREADED, reason="only without the GIL")
@pytest.mark.parametrize("last, where", (
    ("pass", "ended"),
    ("atexit.register(time.sleep, 60)", "python"),
    ("atexit.register(lambda: time.sleep(60))", "elsewhere"),       # Python code
    pytest.param("threading.Thread(target=ctypes.PyDLL(None).pause, daemon=True).start()", "elsewhere",     # nobody can stop it
                 marks=pytest.mark.skipif(sys.platform == "win32", reason="no pause()")),
    ("atexit.register(lambda: braced.dumps(1j, default=lambda x: time.sleep(60)))", "ours")))
def test_native_stacks(last, where):
    """The main thread really stands there, and the report has its native stack."""
    env = child_env(PYTHONPATH=str(Path(braced.__file__).resolve().parent.parent), PYTHON_GIL="0")
    code = f"import atexit, braced, ctypes, threading, time\nlate = int\n{last}\n" + children.END
    try:
        assert (children.run(code, env, SOON, native=True).stdout, where) == ("end late 0", "ended")
    except children.Stuck as e:
        text, stdout, found = str(e), e.stdout, e.where
    else:
        return
    assert stdout == "end "
    no_native = sys.platform == "win32" or sys.platform == "linux" and platform.libc_ver()[0] != "glibc"
    assert ("Binary file" in text) != no_native
    if no_native:
        where = None if "lambda" in last else "no frame"
    assert found == where


def test_a_wrong_end():
    with pytest.raises(AssertionError):
        children.end_with_threads(lambda: "end late y", "x")
    with pytest.raises(AssertionError):
        children.end_with_threads(lambda: "end late x", "x", "y")
    children.end_with_threads(lambda: "end late x", "x")


def test_a_program_that_stops_in_our_code():
    """Not allowed, although Python is ending."""
    code = "import time\ndef late(sleep=time.sleep): sleep(60)\n" + children.END
    with pytest.raises(children.Stuck) as e:
        children.end_with_threads(lambda: children.run(code, dict(os.environ), SOON, native=True).stdout, "x")
    assert e.value.stdout == "end late " and " in late\n" in str(e.value)
