"""A Rust panic in the module that is shipped becomes SystemError, and the module keeps working.

braced._dumps_rs._panic_for_tests panics in the wrapper of `dumps`, so these tests show that the panics
of a real bug would unwind, whatever compiler options and linker built the module. Each test runs in a
child process: a panic that does not unwind aborts it. Same runner as test_dumps_hostile."""

import os
import sys

import pytest

import braced
import needs
from test_dumps_hostile import run
from test_loads_common import SANITIZER

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SETUP = """
import json
from braced._dumps_rs import _panic_for_tests as probe
MESSAGE = "braced.dumps: internal error"
def panics():
    e = raises(SystemError, probe)
    assert str(e) == MESSAGE and e.__cause__ is None, repr(e)
def documents():  # small, and larger than what is kept between calls
    yield [1, "a", None, 1.5, {"b": [True]}]
    yield {str(i): ["x" * 100, i, i / 7] for i in range(20000)}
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
panics()
check()
assert "_panic_for_tests" not in dir(braced)
for args, kwargs in (((1,), {}), ((), {"x": 1})):
    e = raises(TypeError, probe, *args, **kwargs)
    assert str(e) == "_panic_for_tests() takes no arguments"
""")


def test_many_panics_keep_no_memory():
    """Each panic frees what it raised with, and the output buffer that it took from the call before. A leak of
    16 bytes per panic would be 780 KiB."""
    run(SETUP + """
import memory
check()
def many(n):
    for _ in range(n):
        assert dumps([1]) == b"[1]"
        panics()
many(5000)
before = memory.now()
many(50000)
grown = memory.now() - before
assert grown < 256, f"{grown} KiB more after 50000 panics"
check()
""")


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
    assert inside.wait(10)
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
