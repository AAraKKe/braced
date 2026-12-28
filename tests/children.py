"""Programs in child processes that have to end in time.

A thread that waits for ever would otherwise stop the whole run, and nobody could tell which test it was. The child has a
timer of its own: when the time is over, it writes the stacks of all its threads and ends itself.
"""

import subprocess
import sys
import warnings

import needs

LIMIT = 300
MARGIN = 30     # for the parent, in case the timer of the child is gone, as it is in the last steps of Python's end


class Stuck(AssertionError):
    """The child has not ended in time. `stdout` is what it has written until then."""

    def __init__(self, limit, stdout, stderr):
        super().__init__(f"the child has not ended after {limit} s\n{stdout[-2000:]}\n{stderr[-20000:]}")
        self.stdout = stdout


def run(code, env, limit=LIMIT, cwd=None):
    """Runs `code` with this Python. Returns what subprocess.run returns, or raises Stuck."""
    timer = f"import faulthandler; faulthandler.dump_traceback_later({limit}, exit=True)\n"
    try:
        p = subprocess.run([sys.executable, "-c", timer + code], capture_output=True, text=True, errors="replace",
                           timeout=limit + MARGIN, env=env, cwd=cwd)
    except subprocess.TimeoutExpired as e:
        out, err = (x.decode(errors="replace") if isinstance(x, bytes) else x or "" for x in (e.stdout, e.stderr))
        raise Stuck(limit + MARGIN, out, err) from None
    if p.returncode == 1 and "Timeout (" in p.stderr:
        raise Stuck(limit, p.stdout, p.stderr)
    return p


# For the end of a program whose daemon threads go on. Python flushes sys.stdout when it has stopped them and before it clears
# the modules, so `late` is then the first of our code that runs. (A finalizer would do for some programs, but not if a stopped
# thread has a list from gc.get_objects().)
END = """
import os, sys, types
def flush(late=late, ending=sys.is_finalizing, write=os.write, str=str):
    if ending():
        write(1, b"late ")
        write(1, str(late()).encode())
sys.stdout = types.SimpleNamespace(flush=flush, write=len)
time.sleep(0.05)
os.write(1, b"end ")
"""


def end_with_threads(child, late, times=5):
    """Calls `child`, which runs a program with END, and compares what the last call wrote.

    A program with daemon threads is not certain to end, whatever these do: Python stops them where they are, and can then
    wait for something that one of them has (PEP 788). So this allows for one such case, but only without the GIL, and
    only when the main program was over and none of our code had run since. Anything else is a mistake of ours."""
    allowed = 1 if needs.FREE_THREADED else 0
    while times:
        try:
            out = child()
        except Stuck as e:
            if not allowed or e.stdout != "end ":
                raise
            allowed -= 1
            warnings.warn(f"Python did not end, before any of our code ran: {e}", stacklevel=2)
            continue
        assert out == "end late " + late, out
        times -= 1
