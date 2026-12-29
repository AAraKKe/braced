"""A daemon thread in the middle of a call when Python ends. CPython does not give it the GIL again. It ends the thread, up to
3.12 and in the first releases of 3.13, or lets it wait for ever. Neither may change how the process ends."""
import platform
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import braced
import needs
from test_dumps_hostile import child_env

START = r"""
import datetime, functools, gc, os, sys, threading, time, types
import braced
r, w = os.pipe()
def wait(read=os.read, ready=threading.Event()):        # gives up the GIL until Python ends
    if threading.current_thread() is thread:
        ready.set()
        read(r, 1)
        os.write(1, b"the thread went on ")
ready = wait.__defaults__[1]
def flush(fin=sys.is_finalizing, write=os.write, sleep=time.sleep, w=w):
    if fin():                   # one of the first steps of the end
        write(w, b"x")
        sleep(0.3)              # the thread wants the GIL now
        write(1, b"end ")
sys.stdout = types.SimpleNamespace(flush=flush, write=len)
def start(f):
    global thread
    thread = threading.Thread(target=f, daemon=True)
    thread.start()
    assert ready.wait(60)
"""

SCRIPTS = {
    "default": """
def default(o): wait(); return 1
start(lambda: braced.dumps([1, object()], default=default))
""",
    # with memory for the output and references that have to be given back
    "nested": """
def default(o): wait(); return 1
doc = [["x" * 40000, {"b": [1.5, {"c": object()}], "a": "text"}]]
start(lambda: braced.dumps(["y" * 40000, object()], default=lambda o: braced.dumps(doc, default=default, option=braced.OPT_SORT_KEYS)))
""",
    # C code that waits for the GIL, without a frame of Python code
    "c": """
class Size:
    def __index__(self): ready.set(); return 1
start(lambda: (braced.dumps([Size()], default=functools.partial(os.read, r)), os.write(1, b"the thread went on ")))
""",
    "tzinfo": """
class TZ(datetime.tzinfo):
    def utcoffset(self, d): wait(); return datetime.timedelta(0)
start(lambda: braced.dumps([datetime.datetime(2020, 1, 1, tzinfo=TZ())]))
""",
    "finalizer": """
class X:
    def __del__(self): wait()
start(lambda: braced.dumps([1, object()], default=lambda o: {"a": X()} if type(o) is object else 1))
""",
    "collection": """
def default(o):
    gc.callbacks.append(lambda *args: wait())
    gc.collect()
start(lambda: braced.dumps([1, object()], default=default))
""",
    # Started by the exception that dumps raises, before 3.12. Python must not switch to the main thread before that: any
    # object made there could start the collection, and then this thread would not wait inside dumps.
    "exception": """
sys.setswitchinterval(60)
def f(dumps=braced.dumps, o=object()):
    gc.disable()
    junk = [[] for _ in range(5000)]
    gc.callbacks.append(lambda *args: wait())
    try: 1 / 0
    except ZeroDivisionError:
        gc.enable()
        dumps(o)
start(f)
""",
    "loads": """
class Input:
    def __buffer__(self, flags): wait(); return memoryview(b"[1]")
if sys.version_info >= (3, 12): start(lambda: braced.loads(Input()))
else:
    text = "[" + ",".join(["[[1]]"] * 1000) + "]"
    def f():
        gc.collect()
        gc.callbacks.append(lambda *args: wait())
        gc.set_threshold(10)
        braced.loads(text)
    start(f)
""",
}


@pytest.mark.parametrize("script", SCRIPTS)
def test_python_ends_during_a_call(script):
    if script == "tzinfo" and braced.dumps.__module__ != "braced._dumps_rs":
        pytest.skip("the dumps in C does not write datetime")
    if script == "exception" and needs.FREE_THREADED:
        pytest.skip("an exception does not start the collector")
    for _ in range(3):
        p = subprocess.run([sys.executable, "-c", START + SCRIPTS[script]], capture_output=True, text=True, timeout=120, env=child_env())
        assert (p.returncode, p.stdout, p.stderr) == (0, "end ", "")


ARM32 = sys.maxsize < 2**32 and platform.machine().startswith(("arm", "aarch64"))
FATAL = "FATAL: braced.dumps: something other than CPython has unwound the stack\n"
stops_threads = pytest.mark.skipif(
    sys.platform != "linux" or platform.libc_ver()[0] != "glibc" or sys.version_info >= (3, 14),
    reason="only builds for glibc and Python before 3.14 stop threads")
guarded = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="the C dumps has no guard")


def first_line(text):
    """QEMU adds one when a program is ended by a signal."""
    return "".join(text.splitlines(True)[:1])


@stops_threads
@guarded
def test_a_thread_that_ends_itself_during_a_call():
    """Python is not ending, so this is a bug of the called code. Stopping the thread could block the others."""
    code = """
import ctypes, sys, threading, braced
end = ctypes.CDLL(None).pthread_exit
t = threading.Thread(target=lambda: braced.dumps([object()], default=lambda o: end(None)), daemon=True)
t.start()
t.join(float(sys.argv[1]))
print(braced.dumps(["went on"]))
"""
    p = subprocess.run([sys.executable, "-c", code, "5" if ARM32 else "60"], capture_output=True, text=True, timeout=120, env=child_env())
    if ARM32 and p.returncode == 0:
        # The functions of CPython have no unwind tables there, unless it was built with them. Then the unwinding ends before
        # it gets to the module, and the thread is gone without having run anything there.
        assert (p.stdout, p.stderr) == ("b'[\"went on\"]'\n", "")
        return
    assert (p.returncode, p.stdout) == (-signal.SIGABRT, "")
    assert first_line(p.stderr) == FATAL


@stops_threads
@guarded
def test_the_process_goes_on_after_the_end_of_python(tmp_path):
    """The thread stops for good, also if Python has been started again when the unwinding gets to `dumps`."""
    host = needs.host(needs.ROOT / "tests" / "embed" / "daemon.c", tmp_path / "daemon", "-Wall", "-fexceptions", "-pthread")
    env = needs.host_env(dict(child_env(), PYTHONPATH=str(Path(braced.__file__).resolve().parent.parent)))
    for mode, want in (("alone", (0, "alone\n", "")), ("again", (0, "again\n", "")), ("other", (-signal.SIGABRT, "again\n", FATAL))):
        p = subprocess.run([host, mode], capture_output=True, text=True, timeout=120, env=env)
        if (sys.version_info >= (3, 13) or ARM32) and p.stdout == "the thread waits\n":
            pytest.skip("this release does not end threads, or has no unwind tables")
        assert (mode, p.returncode, p.stdout, first_line(p.stderr)) == (mode, *want)
