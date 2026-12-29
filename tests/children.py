"""Programs in child processes that have to end in time.

A thread that waits for ever would otherwise stop the whole run, and nobody could tell which test it was. The child has a
timer of its own: when the time is over, it writes the stacks of all its threads and ends itself.
"""

import os
import re
import signal
import subprocess
import sys
import warnings
from pathlib import Path

import needs

LIMIT = 300
MARGIN = 30     # for the parent, in case the timer of the child is gone, as it is in the last steps of Python's end


class Stuck(AssertionError):
    """The child has not ended in time. `stdout` is what it has written until then, `where` what main_thread returns."""

    def __init__(self, limit, stdout, stderr, where=None):
        super().__init__(f"the child has not ended after {limit} s (main thread: {where or 'not known'})\n"
                         f"{stdout[-2000:]}\n{stderr[-20000:]}")
        self.limit = limit
        self.stdout = stdout
        self.where = where


def run(code, env, limit=LIMIT, cwd=None, native=False):
    """Runs `code` with this Python. Returns what subprocess.run returns, or raises Stuck. native: with the native stack of
    the main thread, where it can be had."""
    if native and needs.FREE_THREADED and os.name == "posix":
        return run_native(code, env, limit, cwd)
    timer = f"import faulthandler; faulthandler.dump_traceback_later({limit}, exit=True)\n"
    try:
        p = subprocess.run([sys.executable, "-c", timer + code], capture_output=True, text=True, errors="replace",
                           timeout=limit + MARGIN, env=env, cwd=cwd)
    except subprocess.TimeoutExpired as e:
        out, err = (x.decode(errors="replace") if isinstance(x, bytes) else x or "" for x in (e.stdout, e.stderr))
        raise Stuck(limit + MARGIN, out, err) from None
    if p.returncode == 1 and "Timeout (" in p.stderr:
        raise Stuck(limit, p.stdout, p.stderr, main_thread(p.stderr))
    return p


# faulthandler writes the native stack when a signal ends the program (from CPython 3.14 on, not on all systems). After that
# the program is to end without a report of a crash, so SIGABRT calls _exit.
NATIVE = """
try:
    import ctypes
    def handle(libc=ctypes.CDLL(None), pointer=ctypes.c_void_p):
        libc.signal.argtypes, libc.signal.restype = (ctypes.c_int, pointer), pointer
        libc.signal(%d, ctypes.cast(libc._exit, pointer))
    handle()
    faulthandler.enable()
    del ctypes, handle
except ImportError:
    pass
""" % signal.SIGABRT
STACK = "Current thread's C stack trace"
NO_STACK = "<cannot get C stack on this system>"        # with musl


def run_native(code, env, limit, cwd):
    # The timer is for the case that this process is gone.
    timer = f"import faulthandler; faulthandler.dump_traceback_later({limit + 2 * MARGIN}, exit=True)\n"
    command = [sys.executable, "-c", timer + NATIVE + code]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", env=env,
                          cwd=cwd) as p:
        try:
            late = False
            try:
                out, err = p.communicate(timeout=limit)
            except subprocess.TimeoutExpired:
                late = True
                p.send_signal(signal.SIGABRT)
                try:
                    out, err = p.communicate(timeout=MARGIN)
                except subprocess.TimeoutExpired as e:      # it stands, or a child of its own has the pipes
                    out, err = (x.decode(errors="replace") if isinstance(x, bytes) else x or "" for x in (e.stdout, e.stderr))
        except BaseException:
            p.kill()
            p.wait()
            raise
        if p.poll() is None:
            p.kill()
            p.wait()
    where = main_thread(err) if late else None
    if late:
        raise Stuck(limit, out, err, where)
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


def main_thread(stderr, windows=os.name == "nt"):
    """Where the main thread stood when its time was over, by what faulthandler wrote:

    - "ours": in a call of braced
    - "python": in Python's own code for the end of a program. No Python code was running, and it did not wait for the other
      threads to stop: they cannot while one of them is in our code and does not come out.
    - "elsewhere": anything else
    - "no frame": the system has no native stacks (Windows, and Linux with musl), and no Python code was running. Python 3.14
      says that there is no frame, 3.15 writes nothing below the thread.
    - None: there is no stack, or only a part of it. In its last steps, Python has already ended faulthandler. It can also be
      that of another thread, if the system chose that one for the signal."""
    before, _, stack = stderr.partition(STACK)
    if "Fatal Python error" in before and "Fatal Python error: Aborted" not in before:
        return "elsewhere"
    calls = re.findall(r'^  Binary file "(.*?)"(?:, at (\w*))?', stack, re.M)
    names = {name for _, name in calls}
    if any(Path(file).name.startswith(("_braced", "_dumps_rs")) for file, _ in calls):
        return "ours"
    if windows or NO_STACK in stack:
        return "no frame" if "(most recent call first):" in before and '  File "' not in before else None
    if not names & {"Py_RunMain", "Py_BytesMain"}:      # some compilers put the first into the second, its only caller here
        return None
    if '  File "' in before or any(re.search("stop_?the_?world|PyEvent_Wait", name, re.I) for name in names):
        return "elsewhere"
    return "python"


# For the end of a program whose daemon threads go on. Python flushes sys.stdout when it has stopped them and before it clears
# the modules, so `late` is then the first of our code that runs. (A finalizer would do for some programs, but not if a stopped
# thread has a list from gc.get_objects().) It has all it needs from before: Python can wait
# for ever when it looks up a method now, and that would look like a call of ours that does not return.
END = """
import os, sys, types
def flush(late=late, ending=sys.is_finalizing, write=os.write, str=str, encode=str.encode):
    if ending():
        write(1, b"late ")
        write(1, encode(str(late())))
sys.stdout = types.SimpleNamespace(flush=flush, write=len)
time.sleep(0.05)
os.write(1, b"end ")
"""


def end_with_threads(child, *late, times=5):
    """Calls `child`, which runs a program with END and native=True, and compares what the last call wrote. late: the results of
    the calls of our code at the end; the program writes " and later " before all but the first.

    A program with daemon threads is not certain to end, whatever these do: Python stops them where they are, and can then
    wait for something that one of them has (PEP 788). So this allows for a few such cases, but only without the GIL, and
    only when the main program was over and the main thread is seen to stand in Python's own code, and not during a call of
    ours: before the first, between two, or after the last. Those that were made must have returned the right result.
    Where the system has no native stacks, for two, and only if no Python code was running. Where the native stack cannot be
    read for another reason, for one.

    This cannot tell whether our code has left an object locked: Python would wait for that in the same way. Then more
    programs would stand than are allowed."""
    allowed = ["end "] + ["end late " + " and later ".join(late[:i + 1]) for i in range(len(late))]
    stood = []
    while times:
        try:
            out = child()
        except Stuck as e:
            stood.append(e.where)
            unknown = stood.count(None)
            if (not needs.FREE_THREADED or e.stdout not in allowed or len(stood) > 3
                    or e.where not in ("python", "no frame", None) or unknown > 1 or unknown + stood.count("no frame") > 2):
                raise
            where = "in Python's own code" if e.where == "python" else "native stack not known"
            calls = f"{allowed.index(e.stdout)} of {len(late)} calls of our code"
            warnings.warn(f"a program did not end within {e.limit} s, after {calls} ({where})", stacklevel=2)
            continue
        assert out == allowed[-1], out
        times -= 1
