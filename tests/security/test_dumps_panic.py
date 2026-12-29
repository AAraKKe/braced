"""A Rust panic in the module that is shipped becomes SystemError, and the module keeps working.

braced._dumps_rs._panic_for_tests panics in the wrapper of `dumps`, so these tests show that the panics
of a real bug would unwind, whatever compiler options and linker built the module. Each test runs in a
child process: a panic that does not unwind aborts it. Same runner as test_dumps_hostile."""

import os
import platform
import signal
import subprocess
import sys
import sysconfig

import pytest

import braced
import needs
from test_dumps_hostile import run
from test_loads_common import SANITIZER

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PACKAGE = os.path.dirname(os.path.dirname(braced.__file__))   # the braced under test, installed or in src/


def message(code):
    """The message of the SystemError of a panic at the line of rust/braced-py/src/dumps.rs that holds `code`:
    the file as the repository names it, not as the machine that built the module did, and the line."""
    name = "rust/braced-py/src/dumps.rs"
    with open(os.path.join(ROOT, *name.split("/")), encoding="utf-8") as f:
        lines = [n for n, text in enumerate(f, 1) if code in text]
    assert len(lines) == 1, (code, lines)
    return f"braced.dumps: internal error at {name}:{lines[0]}"


MESSAGE = message('panic!("_panic_for_tests")')   # a fixed message
BOUNDS = message("black_box(one[i])")              # a bounds check of `core`, whose message has arguments

SETUP = f"""
import json
from braced._dumps_rs import _panic_for_tests as probe
MESSAGE, BOUNDS = {MESSAGE!r}, {BOUNDS!r}
def panics(bounds=False):
    e = raises(SystemError, probe, *((0,) if bounds else ()))
    assert str(e) == (BOUNDS if bounds else MESSAGE) and e.__cause__ is None, repr(e)
def documents():  # small, and larger than what is kept between calls
    yield [1, "a", None, 1.5, {{"b": [True]}}]
    yield {{str(i): ["x" * 100, i, i / 7] for i in range(20000)}}
    yield ["\\u65e5\\U0001f680" * 1000] * 300
def check():
    for doc in documents():
        assert json.loads(dumps(doc)) == doc
        assert json.loads(dumps(doc, option=OPT_INDENT_2 | OPT_SORT_KEYS)) == doc
"""


def test_panic_becomes_system_error():
    run(SETUP + """
panics()
check()
panics(bounds=True)
check()
panics()
assert "_panic_for_tests" not in dir(braced)
for args, kwargs in (((1, 2), {}), ((), {"x": 1}), ((1,), {"x": 1})):
    e = raises(TypeError, probe, *args, **kwargs)
    assert str(e) == "_panic_for_tests() takes at most one positional argument"
""")


def test_many_panics_keep_no_memory(tmp_path):
    """Each panic frees what it raised with, and the output buffer that it took from the call before. A leak would be
    50000 blocks, of Python's allocator or of malloc, or with 16 bytes per panic 780 KiB.

    Without the GIL the size of the process says little: it can grow by more than the limit in several rounds, although
    nothing is kept. So it is only compared there if malloc cannot tell what it has handed out, as on Windows."""
    env = {}
    if needs.FREE_THREADED and MUSL:
        env = needs.preload(needs.library(os.path.join(ROOT, "fuzz", "malloc_bytes.c"), tmp_path))
    run(SETUP + """
import memory
def many(n):
    for _ in range(n):
        assert dumps([1]) == b"[1]"
        panics()
    gc.collect()        # what `raises` returns is in a cycle, with any exception
many(5000)
before = memory.malloced()      # first, because it makes objects that stay
blocks = sys.getallocatedblocks()
many(50000)
more = sys.getallocatedblocks() - blocks
assert more < 5000, f"{more} of Python's blocks more after 50000 panics"
if before is not None:
    (size, count), after = before, memory.malloced()
    assert after[0] - size < 256, f"{after[0] - size} KiB of malloc more after 50000 panics"
    assert count is None or after[1] - count < 5000, f"{after[1] - count} blocks of malloc more after 50000 panics"
if before is None or not FREE_THREADED:
    grown = memory.kept(lambda: many(50000), 256)
    assert grown[-1] < 256, f"KiB more after each round of 50000 panics: {grown}"
check()
""", **env)


def test_panic_in_one_thread_while_others_call_dumps():
    run(SETUP + """
docs = list(documents())
want = [dumps(d) for d in docs]
stop, errors = threading.Event(), []
def work():
    try:
        while not stop.is_set():
            for d, w in zip(docs, want):
                assert dumps(d) == w
    except BaseException as e:
        errors.append(e)
def panic():
    try:
        for _ in range(2000):
            panics()
    except BaseException as e:
        errors.append(e)
threads = [threading.Thread(target=work) for _ in range(3)] + [threading.Thread(target=panic)]
sys.setswitchinterval(1e-5)
for t in threads: t.start()
threads[-1].join()
stop.set()
for t in threads: t.join()
assert not errors, errors
check()
""")


def test_panic_while_another_thread_is_inside_dumps():
    """One thread waits in `default`, with the output buffer, while another panics and calls dumps."""
    run(SETUP + """
docs = list(documents())
want = [dumps(d) for d in docs]
for _ in range(200):
    inside, done, errors = threading.Event(), threading.Event(), []
    def wait(o):
        inside.set()
        assert done.wait(10)
        return 7
    def first():
        try:
            assert dumps([docs[1], X(), "x" * 5000], default=wait) == dumps([docs[1], 7, "x" * 5000])
        except BaseException as e:
            errors.append(e)
    t = threading.Thread(target=first)
    t.start()
    assert inside.wait(10), errors
    panics()
    for d, w in zip(docs, want):
        assert dumps(d) == w
    panics()
    done.set()
    t.join()
    assert not errors, errors
check()
""")


def test_panic_inside_default():
    """The inner call reports its panic; the outer one reports that exception as it does any other from `default`."""
    run(SETUP + """
def plain(o): raise SystemError(MESSAGE)
def probing(o): probe()
def outcome(default):
    e = raises(Exception, dumps, [1, X(), 2], default=default)
    return type(e), str(e), type(e.__cause__), str(e.__cause__)
want = outcome(plain)
for _ in range(3):
    assert outcome(probing) == want, (outcome(probing), want)
    check()
def nested(o): return dumps([o.__class__.__name__, raises(SystemError, probe).args[0]]).decode()
assert json.loads(json.loads(dumps([X()], default=nested))[0]) == ["X", MESSAGE]
check()
""")


@pytest.mark.skipif(bool(SANITIZER), reason="loads the allocator hook")
def test_allocation_failures_after_a_panic(tmp_path):
    """dumps still works when Python's allocators fail, and so does the panic itself."""
    library = needs.library(os.path.join(ROOT, "fuzz", "alloc_failures.c"), tmp_path)
    run(SETUP + """
import ctypes
lib = ctypes.PyDLL(%r)
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
panics()
for doc in documents():
    want = dumps(doc)
    for k in range(400):
        result, exc, failures = lib.oom_call(dumps, (doc,), {}, k, 1)
        assert (result == want) if exc is None else isinstance(exc, MemoryError), repr(exc)
        del exc, result
        if failures == 0: break
    else: raise AssertionError("never ran out of failure points")
    panics()
for k in range(50):
    result, exc, failures = lib.oom_call(probe, (), {}, k, 1)
    assert result is None and type(exc) in (SystemError, MemoryError), repr(exc)
    if type(exc) is SystemError: assert str(exc) == MESSAGE
    del exc
    if failures == 0: break
check()
""" % library)


FAILING = r"""
import ctypes, sys, threading
lib = ctypes.PyDLL(sys.argv[1])
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
lib.oom_prepare()    # before the thread
lib.oom_failed_size.restype = ctypes.c_size_t
from braced import dumps
from braced._dumps_rs import _panic_for_tests as probe
mode, k, once, MESSAGE = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
args = (0,) if sys.argv[6] == "bounds" else ()
assert dumps([1]) == b"[1]"
if mode == "later":
    try: probe()
    except SystemError: pass
out = []
def call(): out.append((*lib.oom_call(probe, args, {}, k, once), lib.oom_failed_size()))
if mode == "thread":
    t = threading.Thread(target=call)
    t.start()
    t.join()
else:
    call()
result, exc, failures, size = out[0]
assert result is None and type(exc) in (SystemError, MemoryError), repr(exc)
assert type(exc) is MemoryError or str(exc) == MESSAGE, repr(exc)
del exc
assert dumps([1, "a"]) == b'[1,"a"]'
try: probe(*args)
except SystemError as e: assert str(e) == MESSAGE
print(type(out[0][1]).__name__, failures, size)
"""

LIBC, LIBC_VERSION = platform.libc_ver()
GLIBC = LIBC == "glibc"
MUSL = sys.platform == "linux" and "-musl" in sysconfig.get_config_var("EXT_SUFFIX")


def limit(mode, k):
    """How the process ends at this failure point, if it is the limit that docs/security.md describes: the
    first allocation of a thread's first panic is that of the module's thread-local storage on systems that
    allocate it when it is first used. "glibc": it does so with malloc, which was seen with glibc 2.28 on
    x86-64 and i686, and with 2.31 on 32-bit Arm. It is expected of later versions, and on 32-bit Arm from
    2.28 on. "glibc, perhaps": it may, or not: on 64-bit Arm glibc placed the storage at load, and glibc 2.17
    on x86-64 did not take it from malloc."""
    if k or mode == "later":
        return None
    if sys.platform == "darwin":
        return "dyld"
    if GLIBC:
        new = tuple(map(int, LIBC_VERSION.split(".")[:2])) >= (2, 28)
        # A 64-bit kernel may give its own name to a 32-bit process, and setarch a 32-bit name to a 64-bit one.
        machine, small = platform.machine(), sys.maxsize < 2**32
        x86 = machine in ("x86_64", "i386", "i486", "i586", "i686")
        arm32 = small and (machine == "aarch64" or machine.startswith("arm"))
        return "glibc" if new and (x86 or arm32) else "glibc, perhaps"
    return None


def no_core():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


@pytest.mark.skipif(sys.platform == "win32", reason="malloc cannot be replaced from outside")
@pytest.mark.skipif(bool(SANITIZER), reason="the sanitizer has replaced malloc")
@pytest.mark.parametrize("panic", ("fixed", "bounds"))
@pytest.mark.parametrize("mode", ("first", "later", "thread"))
def test_malloc_failures_in_a_panic(mode, panic, tmp_path):
    """Every allocation of a panic fails in turn, those of the standard library, of the unwinder and of
    Python alike, alone or with all after it. The panic becomes SystemError or MemoryError, and the
    module keeps working. "first" is the first panic of the main thread, "later" one after it, and
    "thread" the first of a new thread. A panic through a bounds check allocates the text of its message
    first, which shows that the module's allocator knows that a panic has begun before then. The one
    exception is asserted, too, so that it cannot widen or go away unnoticed; see `limit`."""
    library = needs.library(os.path.join(ROOT, "fuzz", "alloc_failures.c"), tmp_path, "-DFAIL_MALLOC")
    env = dict(os.environ, **needs.FROM_MALLOC, **needs.preload(library))
    env["PYTHONPATH"] = PACKAGE
    unwinder = False
    for once in (1, 0):
        seen = []
        for k in range(100):
            want = BOUNDS if panic == "bounds" else MESSAGE
            p = subprocess.run([sys.executable, "-c", FAILING, library, mode, str(k), str(once), want, panic], env=env,
                               capture_output=True, text=True, timeout=120, preexec_fn=no_core)
            detail = f"k={k} once={once}: exit status {p.returncode}\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}"
            end = limit(mode, k)
            if end == "dyld":
                assert p.returncode in (-signal.SIGSEGV, signal.SIGSEGV), detail
                continue
            if end and end.startswith("glibc") and (p.returncode or end == "glibc"):
                assert p.returncode == 127, detail
                assert "cannot allocate memory for thread-local data" in p.stderr, detail
                continue
            assert p.returncode == 0, detail
            name, failures, size = p.stdout.split()
            seen.append(name)
            if int(failures) == 0:
                assert name == "SystemError", detail
                break
            # Requests larger than a block of the module's reserve come from the C unwinder, not from Rust.
            unwinder |= name == "SystemError" and int(size) > 1024
        else:
            raise AssertionError("never ran out of failure points")
        if mode == "later" and once:
            # The payload and the exception object, which the reserve serves when malloc fails.
            assert seen[:2] == ["SystemError", "SystemError"], seen
    if MUSL and mode == "first":
        # libgcc's unwinder sorts the frame table on its first use, and searches it unsorted if that fails.
        assert unwinder, "no allocation of the unwinder failed"


OUTSIDE = r"""
import ctypes, sys, threading
lib = ctypes.PyDLL(sys.argv[1])
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
lib.oom_prepare()    # before the thread
from braced import dumps, OPT_INDENT_2, OPT_SORT_KEYS
from braced._dumps_rs import _panic_for_tests as probe
doc = {"b": [1, {"d": 2, "c": 3}], "a": "x"}
want = dumps(doc, option=OPT_INDENT_2 | OPT_SORT_KEYS)
if sys.argv[2] == "after":  # the count of panics is back at zero
    try: probe()
    except SystemError: pass
for k in range(1000):
    print(k, flush=True)
    out = []
    t = threading.Thread(target=lambda: out.append(lib.oom_call(dumps, (doc,), {"option": OPT_INDENT_2 | OPT_SORT_KEYS}, k, 0)))
    t.start()
    t.join()
    result, exc, failures = out[0]
    assert (result == want) if exc is None else type(exc) is MemoryError, repr(exc)
    del exc
    if failures == 0: break
else: raise AssertionError("never ran out of failure points")
assert k > 0, "no allocation failed: malloc is not replaced"
assert dumps(doc, option=OPT_INDENT_2 | OPT_SORT_KEYS) == want
print("done")
"""


@pytest.mark.skipif(sys.platform == "win32", reason="malloc cannot be replaced from outside")
@pytest.mark.skipif(bool(SANITIZER), reason="the sanitizer has replaced malloc")
@pytest.mark.parametrize("before", ("none", "after"))
def test_malloc_failures_outside_a_panic(before, tmp_path):
    """The module's allocator asks whether the thread panics when malloc refuses a small request, so it must
    ask without touching the thread's storage, which some systems allocate on first use and end the process
    if they cannot. Here a new thread, whose storage is not there yet, sorts the keys of a small dict, which
    makes small requests of Rust, while every allocation fails from the k-th on, for every k: one of them is
    the first request of Rust. "after": a panic has been caught before, in another thread."""
    library = needs.library(os.path.join(ROOT, "fuzz", "alloc_failures.c"), tmp_path, "-DFAIL_MALLOC")
    env = dict(os.environ, **needs.FROM_MALLOC, **needs.preload(library))
    env["PYTHONPATH"] = PACKAGE
    p = subprocess.run([sys.executable, "-c", OUTSIDE, library, before], env=env, capture_output=True, text=True,
                       timeout=300, preexec_fn=no_core)
    assert p.returncode == 0 and p.stdout.endswith("done\n"), \
        f"exit status {p.returncode} after {p.stdout[-200:]}\n{p.stderr[-4000:]}"


MANY = r"""
import ctypes, sys
lib = ctypes.PyDLL(sys.argv[1])
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
from braced import dumps
from braced._dumps_rs import _panic_for_tests as probe
try: probe()
except SystemError: pass
seen = set()
for _ in range(300):
    for k in range(12):
        for once in (1, 0):
            for args in ((), (0,)):
                result, exc, failures = lib.oom_call(probe, args, {}, k, once)
                assert result is None and type(exc) in (SystemError, MemoryError), repr(exc)
                seen.add(type(exc).__name__)
                del exc
assert seen == {"SystemError", "MemoryError"}, seen
assert dumps([1, "a"]) == b'[1,"a"]'
try: probe(0)
except SystemError: print("done")
"""


@pytest.mark.skipif(sys.platform == "win32", reason="malloc cannot be replaced from outside")
@pytest.mark.skipif(bool(SANITIZER), reason="the sanitizer has replaced malloc")
def test_many_panics_without_memory(tmp_path):
    """Thousands of panics in one process while malloc fails, each from one of the first failure points on:
    each gives back the blocks of the reserve that it took, or after a few the reserve would be empty and a
    panic would end the process."""
    library = needs.library(os.path.join(ROOT, "fuzz", "alloc_failures.c"), tmp_path, "-DFAIL_MALLOC")
    env = dict(os.environ, **needs.FROM_MALLOC, **needs.preload(library))
    env["PYTHONPATH"] = PACKAGE
    p = subprocess.run([sys.executable, "-c", MANY, library], env=env, capture_output=True, text=True,
                       timeout=300, preexec_fn=no_core)
    assert p.returncode == 0 and p.stdout.endswith("done\n"), f"exit status {p.returncode}\n{p.stderr[-4000:]}"
