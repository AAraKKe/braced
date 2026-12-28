"""Memory safety and resource limits of loads against hostile input.

Crash-prone cases run in a child process: a memory fault there is an exit status,
not a dead test run. Over-read checks only mean
something in the sanitizer build (`make test-asan`): bytearray and memoryview
inputs are parsed from a heap copy of exactly their size, so one byte too many is a
report.
"""

import json
import mmap
import os
import random
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import needs
from test_loads_common import FIXTURES, child_env, exact, rand_document, std_loads, variants

import braced

def run_child(code, **kw):
    """Run code in a child interpreter with the same braced; fail on any fault."""
    env = child_env(PYTHONPATH=os.pathsep.join(
        [str(Path(braced.__file__).resolve().parent.parent), str(Path(__file__).resolve().parent.parent)]))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                       timeout=600, **kw)
    assert not needs.memory_fault(p.returncode), (p.returncode, p.stderr[-4000:])
    assert "Sanitizer" not in p.stderr and "runtime error:" not in p.stderr, p.stderr[-4000:]
    assert p.returncode == 0, p.stderr[-4000:]
    return p.stdout


def rejects(data):
    with pytest.raises(braced.JSONDecodeError):
        braced.loads(data)


# ---- buffers ---------------------------------------------------------------

def test_released_memoryview():
    """The buffer of a released view may be gone and must not be read."""
    m = memoryview(bytearray(b"[1,2,3]"))
    m.release()
    with pytest.raises(ValueError) as e:
        braced.loads(m)
    assert isinstance(e.value, braced.JSONDecodeError)
    assert "released" in str(e.value.__cause__)


def test_export_is_released_after_success_and_failure():
    for doc in (b"[1,2,3]", b"[1,2,", b"", b"\xff"):
        b = bytearray(doc)
        try:
            braced.loads(b)
        except braced.JSONDecodeError:
            pass
        b.extend(b"x" * 100)  # BufferError if an export leaked
        m = memoryview(doc)
        try:
            braced.loads(m)
        except braced.JSONDecodeError:
            pass
        m.release()


def test_result_does_not_alias_the_buffer():
    b = bytearray(b'{"key":"value","long":"' + b"v" * 100 + b'"}')
    r = braced.loads(b)
    b[:] = b"\0" * len(b)
    del b
    assert r == {"key": "value", "long": "v" * 100}


def test_noncontiguous_and_odd_views():
    rejects(memoryview(b"[1,2]")[::2])
    assert braced.loads(memoryview(b"xx[1,2]xx")[2:7]) == [1, 2]
    assert braced.loads(memoryview(b"[1,2,33]").cast("i")) == [1, 2, 33]
    m = mmap.mmap(-1, 4096)
    m.write(b"[1]" + b" " * 4093)
    assert braced.loads(m) == [1]
    m.close()


@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 688")
def test_python_level_exporter():
    """__buffer__ runs Python code, but only before and after the parse."""
    class Evil:
        def __init__(self):
            self.b = bytearray(b'{"a":[1,2,3]}')

        def __buffer__(self, flags):
            return memoryview(self.b)

        def __release_buffer__(self, view):
            view.release()
            self.b.clear()

    e = Evil()
    assert braced.loads(e) == {"a": [1, 2, 3]}
    assert e.b == b""

    class Raises:
        def __buffer__(self, flags):
            raise RuntimeError("no")

    with pytest.raises(braced.JSONDecodeError):
        braced.loads(Raises())


def test_bytearray_mutated_by_another_thread():
    """Resizing and rewriting a bytearray that other threads are parsing: every call sees
    one consistent, complete document."""
    docs = [json.dumps({"k": [i] * n, "s": "é" * n}).encode() for i, n in ((1, 10), (2, 500), (3, 3000))]
    want = {exact(json.loads(d)) for d in docs}
    shared = bytearray(docs[0])
    stop = threading.Event()
    bad = []

    def writer():
        r = random.Random(1)
        while not stop.is_set():
            try:
                shared[:] = r.choice(docs)
            except BufferError:
                pass

    def reader():
        for _ in range(3000):
            got = exact(braced.loads(shared))
            if got not in want:
                bad.append(got)

    w = threading.Thread(target=writer)
    rs = [threading.Thread(target=reader) for _ in range(3)]
    w.start()
    [t.start() for t in rs]
    [t.join() for t in rs]
    stop.set()
    w.join()
    assert not bad


def test_contents_changing_without_the_gil():
    """A writer that does not hold the GIL (os.readv into the buffer) races the parser.
    Any outcome is fine except a fault: sizes computed in one scan must still hold in
    the next, which is why loads parses a private copy of mutable buffers."""
    run_child("""
import os, threading, braced
n = 1 << 16
a = ('["' + 'a' * (n - 4) + '"]').encode()
b = ('["' + '\\u00e9' * ((n - 4) // 2) + '"]').encode()
assert len(a) == len(b) == n
buf = bytearray(a)
paths = []
for i, d in enumerate((a, b)):
    import tempfile
    f = tempfile.TemporaryFile(); f.write(d); f.flush(); paths.append(f)
stop = False
def writer():
    while not stop:
        for f in paths:
            os.preadv(f.fileno(), [buf], 0)
t = threading.Thread(target=writer); t.start()
for _ in range(20000):
    try: braced.loads(buf)
    except braced.JSONDecodeError: pass
stop = True; t.join()
""")


# ---- truncation and over-reads --------------------------------------------

DOCS = [
    b'{"a":[1,-2.5,3e10,true,false,null],"b":{"c":"\\u00e9\\ud83d\\ude80","d":"\xc3\xa9\xe6\x97\xa5\xf0\x9f\x9a\x80"}}',
    b'  [ 1.25 , "x" , { "k" : [ ] , "l" : { } } ]  ',
    b'{"key_with_exactly_32_characters__":12345678901234567890,"' + b"y" * 64 + b'":"' + b"z" * 70 + b'"}',
    b"[" + b",".join(b"-65.613616999999977" for _ in range(20)) + b"]",
    b"[" + b",".join(b"[-65.6136169,43.4202730]" for _ in range(12)) + b"]",
    b'["' + "日本語テキスト".encode() * 20 + b'","' + "привет".encode() * 20 + b'","'
    + "a\\n\\t".encode() * 40 + b'"]',
    b"[\n" + b" " * 70 + b"1,\n" + b" " * 70 + b"true\n" + b" " * 70 + b"]",
    b"1234567890123456789012345678901234567890.1234567890123456789012345678901234567890e-12",
]


@pytest.mark.parametrize("doc", DOCS, ids=range(len(DOCS)))
def test_truncation_at_every_offset(doc):
    want = exact(std_loads(doc))
    for _, v in variants(doc):
        assert exact(braced.loads(v)) == want
    for cut in range(len(doc)):
        part = doc[:cut]
        try:
            ok = exact(std_loads(part))
        except ValueError:  # includes invalid UTF-8
            ok = None
        for kind, v in variants(part):
            if ok is None:
                rejects(v)
            else:
                assert exact(braced.loads(v)) == ok, (kind, part)


def test_truncated_fixtures_around_block_sizes():
    """Cut real documents at offsets around every internal block size."""
    needs.data()
    r = random.Random(5)
    for name in ("twitter", "github", "citm_catalog", "canada"):
        raw = (FIXTURES / f"{name}.json").read_bytes()
        cuts = [r.randrange(1, min(len(raw), 60_000)) for _ in range(40)]
        cuts += [1, 2, 15, 16, 17, 63, 64, 65, 127, 128, 129, 255, 256, 257]
        for cut in cuts:
            rejects(bytearray(raw[:cut]))


@pytest.mark.parametrize("pad", list(range(0, 140)))
def test_every_alignment_against_the_end(pad):
    """Each kind of token ends exactly at, or is cut at, the end of the buffer."""
    for tok in (b'"abcdefghijklmnopqrstuvwxyz"', b"123456789012345678", b"-65.613616999999977", b"true",
                b'"\\ud83d\\ude80"', '"日本語テ"'.encode(), b'{"' + b"k" * 60 + b'":1}', b"[1,2]", b"[1.5,2.5]"):
        doc = bytearray(b" " * pad + tok)
        assert exact(braced.loads(doc)) == exact(json.loads(doc))
        for cut in range(1, len(tok)):
            part = bytearray(b" " * pad + tok[:cut])
            try:
                want = exact(json.loads(part))
            except ValueError:
                rejects(part)
            else:
                assert exact(braced.loads(part)) == want


# ---- nesting ---------------------------------------------------------------

@pytest.mark.parametrize("open_,close", [(b"[", b"]"), (b'{"a":', b"}"), (b'[{"a":', b"}]"), (b" [\n", b"\t]")])
def test_depth_limit(open_, close):
    per = open_.count(b"[") + open_.count(b"{")
    n = 1024 // per
    for outer, inner, want in ((n, b"1", 1), (n - 1, b"[" * per + b"]" * per, [[]] if per == 2 else [])):
        v = braced.loads(open_ * outer + inner + close * outer)
        for _ in range(outer * per):
            v = v[0] if type(v) is list else v["a"]
        assert v == want
    doc = open_ * n + b"[1]" + close * n
    with pytest.raises(braced.JSONDecodeError, match="depth limit exceeded"):
        braced.loads(doc)
    with pytest.raises(braced.JSONDecodeError, match="depth limit exceeded"):
        braced.loads(open_ * n + b"{}" + close * n)


@pytest.mark.slow
def test_hundred_megabytes_of_brackets():
    run_child("""
import braced, stacks
def go():
    for doc in (b'[' * 100_000_000, b'{"a":' * 20_000_000, b'[{"a":' * 16_000_000):
        try: braced.loads(doc)
        except braced.JSONDecodeError as e: assert 'depth limit' in e.msg, e.msg
        else: raise SystemExit('accepted')
go()
stacks.run(256 * 1024, go)      # well under the default: no recursion on input depth
""")


# ---- UTF-8 -----------------------------------------------------------------

BAD_UTF8 = [
    b"\x80", b"\xbf", b"\xc0\x80", b"\xc1\xbf", b"\xc2", b"\xc2\x20", b"\xdf\xc0", b"\xe0\x80\x80",
    b"\xe0\x9f\xbf", b"\xe1\x80", b"\xe1\x80\x20", b"\xed\xa0\x80", b"\xed\xbf\xbf", b"\xef\xbf",
    b"\xf0\x80\x80\x80", b"\xf0\x8f\xbf\xbf", b"\xf0\x9f\x9a", b"\xf1\x80\x80\x20", b"\xf4\x90\x80\x80",
    b"\xf5\x80\x80\x80", b"\xf8\x88\x80\x80\x80", b"\xfe", b"\xff",
]
FILL = [b"", b"a", b"\xc3\xa9", b"\xe6\x97\xa5", b"\xf0\x9f\x9a\x80", b"\\n", b"\\u00e9", b"\\ud83d\\ude80"]


@pytest.mark.parametrize("bad", BAD_UTF8, ids=lambda b: b.hex())
def test_invalid_utf8_everywhere(bad):
    for fill in FILL:
        for before in (0, 1, 7, 8, 9, 15, 16, 17, 40):
            for after in (0, 1, 8, 24):
                body = fill * before + bad + fill * after
                rejects(b'"' + body + b'"')
                rejects(bytearray(b'["' + body + b'"]'))
                rejects(b'{"' + body + b'":1}')
                rejects(b'{"k":"' + body + b'"}')
    rejects(bad)
    rejects(b"[1]" + bad)
    rejects(b"[" + bad + b"1]")


MIXED_TEXT = {
    "latin1": "naïve cafés à ", "latin1-only": "éàüöñçßø", "greek": "Ελληνικά κεί ", "cyrillic-only": "абвгдежз",
    "japanese": "日本語 text, テキスト ", "cjk-only": "日本語漢字中文", "cjk-after-two-bytes": "é" + "日本語漢字中文" * 3, "all": "aé日🚀 ж", "emoji-only": "😀😁\U0010ffff\U00010000",
    "limits": "\x7f\x80\xffĀ߿ࠀ\ud7ff\ue000\uffff\U00010000\U0010ffff",
}


@pytest.mark.parametrize("phrase", MIXED_TEXT.values(), ids=MIXED_TEXT)
def test_damaged_text_at_every_place(phrase):
    """Long text is decoded in blocks. Python's own decoder says what is right."""
    text = (phrase * 60)[:60].encode()
    docs = [text[start:end] for start in range(20) for end in (*range(start + 1, start + 72), len(text)) if end <= len(text)]
    for at in {*range(min(len(text), 70)), *range(len(text) - 36, len(text))}:
        docs += [text[:at] + text[at + 1:]]
        docs += [text[:at] + bytes((b,)) + text[at + skip:] for skip in (0, 1)
                 for b in (0x41, 0x80, 0x8F, 0x90, 0x9F, 0xA0, 0xBF, 0xC0, 0xC1, 0xC2, 0xDF, 0xE0, 0xED, 0xEF, 0xF0, 0xF4, 0xF5, 0xF8, 0xFF)]
    # far fewer characters than bytes
    docs += [start + b"\x80" * n + end for start in (b"", b"a", phrase.encode()) for end in (b"", b"a", phrase.encode())
             for n in (24, 31, 40, 48, 100)]
    for i, body in enumerate(docs):
        doc = (bytes, bytearray)[i % 2](b'"' + body + b'"')
        try:
            want = body.decode()
        except UnicodeDecodeError:
            rejects(doc)
        else:
            got = braced.loads(doc)
            assert got == want and got.isascii() == want.isascii(), body
            if len(want) > 1:       # Python shares the shorter ones, and they may have more in them
                assert sys.getsizeof(got) == sys.getsizeof(want), body


def test_all_two_byte_sequences_and_code_points():
    for hi in range(0x80, 0x100):
        for lo in range(0, 0x100):
            body = bytes((hi, lo))
            for fill in (b"", b"\xd0\xb0" * 9):
                doc = b'"' + fill + body + fill + b'"'
                try:
                    want = json.loads(doc.decode("utf-8"))
                except ValueError:
                    rejects(doc)
                else:
                    assert braced.loads(doc) == want
    for base in range(0x20, 0x110000, 61):
        cps = [c for c in range(base, min(base + 61, 0x110000)) if not 0xD800 <= c < 0xE000 and c not in (34, 92)]
        s = "".join(map(chr, cps))
        assert braced.loads(b'"' + s.encode() + b'"') == s
        assert braced.loads(json.dumps(s)) == s


def test_result_strings_are_canonical():
    """A str with a too-wide representation or wrong cached state breaks CPython's
    equality and hashing; compare against strings CPython built itself."""
    for s in ("a", "é", "ÿ", "Ā", "abĀ", "日", "￿", "\U00010000", "a" * 40 + "é", "é" * 40, "x" * 15 + "🚀"):
        for doc in (json.dumps(s), json.dumps(s, ensure_ascii=False)):
            got = braced.loads(doc)
            assert got == s and hash(got) == hash(s)
            if len(s) > 1:
                assert sys.getsizeof(got) == sys.getsizeof("".join(list(s)))
            assert {s: 1}[got] == 1
            key = next(iter(braced.loads("{%s:1}" % doc)))
            assert key == s and {s: 1}[key] == 1


# ---- sizes and complexity --------------------------------------------------

def test_very_long_strings_and_keys():
    for n in (63, 64, 65, 1000, 10_000_000):
        for unit in ("k", "é", "日", "🚀"):
            s = unit * (n // len(unit.encode()))
            doc = '{"%s":"%s"}' % (s, s)
            assert braced.loads(doc) == {s: s}
    s = "\\n" * 3_000_000
    assert braced.loads('"' + s + '"') == "\n" * 3_000_000


@pytest.mark.slow
@pytest.mark.parametrize("make", [
    lambda n: b"9" * n,
    lambda n: b"0." + b"1" * n,
    lambda n: b"1" + b"0" * n + b"e-" + str(n).encode(),
    lambda n: b"1e" + b"0" * n + b"1",
    lambda n: b"[" + b" " * n + b"]",
    lambda n: b'"' + b"\\u00e9" * (n // 6) + b'"',
    lambda n: b'"' + b"a" * n,
    lambda n: b"[" + b"0," * (n // 2),
    lambda n: b'{' + b'"a":0,' * (n // 6) + b'"a":0}',
    lambda n: b'[' + b'"\\n",' * (n // 5) + b'0]',
])
def test_linear_time(make):
    """Four times the input must not cost much more than four times the time."""
    import time

    def cost(n):
        doc, best = make(n), 1e9
        for _ in range(5):
            t = time.perf_counter()
            try:
                braced.loads(doc)
            except braced.JSONDecodeError:
                pass
            best = min(best, time.perf_counter() - t)
        return best

    assert cost(4_000_000) < 12 * cost(1_000_000) + 0.01


def test_random_garbage():
    r = random.Random(3)
    for _ in range(20000):
        n = r.choice((1, 3, 16, 64, 130, 300))
        data = bytearray(r.choices(b'[]{},:"\\ue0123456789.-+tfn \n\xff\xc3\xa9', k=n))
        try:
            want = exact(std_loads(data))
        except ValueError:
            rejects(data)
        else:
            assert exact(braced.loads(data)) == want


def test_child_really_detects_faults():
    """Guards the guard: a fault in a child must surface as a test failure."""
    with pytest.raises(AssertionError):
        run_child("import ctypes; ctypes.string_at(1)")


def test_failed_documents_do_not_leak_into_later_ones():
    r = random.Random(9)
    for _ in range(3000):
        doc = rand_document(r)
        want = exact(braced.loads(doc))
        for _ in range(3):
            try:
                braced.loads(doc[:r.randrange(len(doc))])
            except braced.JSONDecodeError:
                pass
        assert exact(braced.loads(doc)) == want


@pytest.mark.skipif(sys.version_info < (3, 14), reason="concurrent.interpreters")
def test_isolated_interpreters_cannot_share_the_caches():
    """The caches are process-global and rely on one GIL. CPython must refuse to load the
    module into an interpreter with its own GIL; if that changes, so must the caches."""
    run_child("""
import braced
from concurrent import interpreters
assert braced.loads('{"a":1}') == {"a": 1}
i = interpreters.create()
try:
    i.exec("import braced")
except interpreters.ExecutionFailed as e:
    assert "ImportError" in str(e), e
else:
    raise SystemExit("loaded into an isolated interpreter")
i.close()
assert braced.loads('{"a":1}') == {"a": 1}
""")


# ---- the stack that is kept between calls ------------------------------------

def test_value_stack_is_kept_up_to_a_limit():
    run_child("""
import struct, sys, tracemalloc, braced
def memory(doc):    # that a call takes beyond its result, and that it keeps
    tracemalloc.reset_peak()
    before = tracemalloc.get_traced_memory()[0]
    result = braced.loads(doc)
    peak = tracemalloc.get_traced_memory()[1] - sys.getsizeof(result)
    del result
    return peak - before, tracemalloc.get_traced_memory()[0] - before
small, middle, large = ("[" + ",".join(["1"] * n) + "]" for n in (10, 50_000, 1_000_000))
tracemalloc.start()
braced.loads(small)
first, kept = memory(middle)
values = 50_000 * struct.calcsize("P")      # a pointer for each
assert first >= values and values <= kept <= 1_100_000, (first, kept)
again, more = memory(middle)
assert again < 50_000 and abs(more) < 50_000, (again, more)     # the same one
for bad in (middle[:-1], middle[:-1] + "x", middle + "x"):      # and after an error
    try: braced.loads(bad)
    except braced.JSONDecodeError: pass
    assert memory(middle)[0] < 50_000
more = memory(large)[1]
assert abs(more) < 1_100_000, more      # too large to keep
assert braced.loads(middle) == [1] * 50_000
""")


def test_calls_inside_a_call_have_their_own_value_stack():
    """Before CPython 3.12, creating a container can run the garbage collector, and with it Python
    code that calls loads while the stack is in use. Later versions run it between the calls."""
    run_child("""
import braced, gc, sys, sysconfig
def make(n, what): return "[" + ",".join(what % (i, i) for i in range(n)) + "]"
def want(n, pair): return [pair(i) for i in range(n)]
inner = [(make(n, '[%d,%d]'), want(n, lambda i: [i, i])) for n in (10, 1500, 9000)]
outer = [(make(n, '{"a":%d,"b":[[%d]]}'), want(n, lambda i: {"a": i, "b": [[i]]})) for n in (300, 2000, 30_000)]
calls, inside = 0, False
def collected(phase, info):
    global calls, inside
    if inside or phase != "stop": return
    inside = True
    doc, result = inner[calls % len(inner)]
    assert braced.loads(doc) == result
    try: braced.loads(doc[:-1])
    except braced.JSONDecodeError: pass
    calls += 1
    inside = False
failures = []
sys.unraisablehook = failures.append
gc.callbacks.append(collected)
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
for threshold in (50, 700):
    gc.set_threshold(threshold)
    for _ in range(3):
        for doc, result in outer:
            assert braced.loads(doc) == result
            if FREE_THREADED: gc.collect()      # by itself it seldom runs there
assert calls > 10 and not failures, (calls, failures)
""")


DROPPED_INPUT = r"""
import functools, gc, sys
import braced
N = 3000
def text(n): return b"[" + b",".join([b"[%d]" % n] * N) + b"]"
def wide(n): return (chr(0x65e5) + chr(48 + n)) * N
forms = [text, lambda n: text(n).decode(), lambda n: bytearray(text(n)), lambda n: memoryview(text(n)),
         lambda n: '["%s",%s]' % (wide(n), text(n).decode()),
         lambda n: text(n) + b"x", lambda n: text(n).decode() + "x", lambda n: wide(n).join(('["', '",%s,x]' % text(n).decode()))]
def outcome(f):
    try: return f()
    except braced.JSONDecodeError as e: return str(e), e.doc, e.pos
ran = 0
for form in forms:
    want = outcome(lambda: braced.loads(form(1)))
    for wait in range(3):
        starts = 0
        junk = []
        def callback(phase, info):
            global starts, ran
            if phase != "start": return
            starts += 1
            if starts == wait + 1:
                ran += 1
                p.__setstate__((braced.loads, (), {}, None))      # with it goes the only reference to the input
                junk.extend(form(7) for _ in range(50))           # which may take its place
        p = functools.partial(braced.loads, form(1))
        gc.collect()
        gc.callbacks.append(callback)
        try: got = outcome(p)
        finally: gc.callbacks.remove(callback)
        assert got == want, (forms.index(form), wait)
assert ran or sys.version_info >= (3, 12)
"""


def test_input_dropped_during_the_call():
    """The caller can have a borrowed reference only. Before 3.12 a collection can start in the middle of a parse."""
    run_child(DROPPED_INPUT)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="no __buffer__")
@pytest.mark.parametrize("caller", ("partial", "C"))
def test_input_dropped_by_its_own_buffer_method(caller):
    run_child(f"caller = {caller!r}" + """
import ctypes, functools, braced
junk = []
class Input:
    def __init__(self): self.pad = [0] * 8
    def __buffer__(self, flags):
        drop()                      # the only reference to the input
        return memoryview(b"[1,2,3]" if good else b"[1,2")
    def __release_buffer__(self, view): junk.append(type(self).__name__)
if caller == "partial":
    p = functools.partial(braced.loads)
    def call(owner): p.__setstate__((braced.loads, (owner.pop(),), {}, None)); return p()
    def drop(): p.__setstate__((braced.loads, (), {}, None))
else:                               # C code that lends what is in a list
    vectorcall = ctypes.pythonapi.PyObject_Vectorcall
    vectorcall.restype = ctypes.py_object
    vectorcall.argtypes = [ctypes.py_object, ctypes.c_void_p * 1, ctypes.c_size_t, ctypes.c_void_p]
    def call(owner): return vectorcall(braced.loads, (ctypes.c_void_p * 1)(id(owner[0])), 1, None)
    def drop(): owner.clear()
for i in range(2000):
    good = i % 2
    owner = [Input()]
    try: assert call(owner) == [1, 2, 3]
    except braced.JSONDecodeError: assert not good
    junk.extend([[i] * 8 for _ in range(4)])
""")


# Code that the collector calls in the middle of a parse, before 3.12, at each of its allocations in turn.
IN_THE_MIDDLE = r"""
import _imp, gc, importlib.machinery, importlib.util, json, os, sys, sysconfig
import braced
native = braced._braced
loader = importlib.machinery.ExtensionFileLoader("braced._braced", native.__file__)
def again(): return _imp.create_dynamic(importlib.util.spec_from_file_location("braced._braced", native.__file__, loader=loader))
ran = 0
def loads(doc, wait, action):
    first = True
    def callback(phase, info):
        nonlocal first
        global ran
        if first and phase == "start":
            first = False
            ran += 1
            action()
    gc.collect()
    gc.disable()
    gc.set_threshold(60)
    due = [[] for _ in range(wait)]
    old.clear()
    old.update(map(id, gc.get_objects()))
    gc.callbacks.append(callback)
    gc.enable()
    try: return braced.loads(doc)
    finally:
        gc.callbacks.remove(callback)
        gc.set_threshold(700, 10, 10)
old = set()     # what was there before the call
"""


def test_imported_again_during_the_call():
    """The second import can find other settings, which then apply to the parse that is going on.

    Without the GIL the first import decides, because others may be reading the settings."""
    run_child(IN_THE_MIDDLE + """
doc = "[" + ",".join(["[1,2,3]"] * 20 + ['{"a":[1,[2]],"b":{"c":3}}'] * 5) + "]"
want = json.loads(doc)
first = native.fast_objects if sysconfig.get_config_var("Py_GIL_DISABLED") else None
def without():
    os.environ["BRACED_SAFE_OBJECTS"] = "1"
    try: assert again().fast_objects == (() if first is None else first)
    finally: del os.environ["BRACED_SAFE_OBJECTS"]
for before, during in ((again, without), (without, again)):
    for wait in range(62):
        before()
        assert loads(doc, wait, during) == want
assert ran > 60 or sys.version_info >= (3, 12), ran
""")


def test_unfinished_dicts_changed_during_the_call():
    """gc.get_objects() finds them. What is put into one may show up in it, but nowhere else."""
    run_child(IN_THE_MIDDLE + """
for i in range(400):
    a, b = "a%d" % i, "b%d" % i
    def change():
        for o in gc.get_objects():
            if id(o) in old or o: pass
            elif type(o) is dict: o[b] = [0]
            elif type(o) is list: o.append([0])
    doc = '[{"%s":[1],"%s":[2]},{"%s":[3],"%s":[4]},{"%s":[5],"%s":[6]}]' % ((a, b) * 3)
    assert len(loads(doc, 40 + i % 22, change)) >= 3
    for _ in range(2):
        later = braced.loads(doc)
        assert later == json.loads(doc) and [list(d) for d in later] == [[a, b]] * 3, later
assert ran > 200 or sys.version_info >= (3, 12), ran
""")


def test_unfinished_dicts_filled_from_a_template():
    """Something is put into an empty dict for which a table of these keys exists already."""
    run_child(IN_THE_MIDDLE + """
doc = '[{"a":[1],"b":[2]},{"a":[3],"b":[4]},{"a":[5],"b":[6]}]'
for _ in range(3): braced.loads(doc)
changed, kept = 0, []
for i in range(400):
    def change():
        global changed
        for o in gc.get_objects():
            if id(o) in old or o or type(o) is not dict: continue
            if i % 2: o["b"] = [0]
            else: o.update((str(j), [j]) for j in range(i))
            changed += bool(o)
            kept.append((o, iter(o), o.items()))
    assert len(loads(doc, 40 + i % 22, change)) == 3
    assert braced.loads(doc) == json.loads(doc)
for o, keys, items in kept:         # what CPython does with them must be possible
    try: list(keys)
    except RuntimeError: pass
    assert len(items) == len(o) == len(list(o))
# The collector knows an empty dict of a parse on 3.11 only, and only if it is to be filled from a template.
assert changed > 5 or sys.version_info[:2] != (3, 11) or "dict" not in native.fast_objects, changed
""")


def test_unfinished_dicts_with_a_larger_table():
    """The same keys in the same order, but in the table of a dict that was to get more."""
    run_child(IN_THE_MIDDLE + """
class Stop:
    def __del__(self): large["another"] = 1         # ends the update below after two keys
stopped = 0
for i in range(200):
    a, b = "a%d" % i, "b%d" % i
    doc = '[{"%s":[1],"%s":[2]}]' % (a, b)
    first, second = braced.loads(doc)[0]            # the objects that braced uses for these keys
    large = {first: 1, second: 2, **{"x%d" % j: j for j in range(1000)}}
    def change():
        global stopped
        for o in gc.get_objects():
            if id(o) in old or o or type(o) is not dict: continue
            o[first] = 0; o[second] = Stop()
            try: o.update(large)
            except RuntimeError: stopped += 1
    loads(doc, 40 + i % 22, change)
    for _ in range(3):
        later = braced.loads(doc)
        assert later == json.loads(doc) and sys.getsizeof(later[0]) < 1000, sys.getsizeof(later[0])
# The collector knows an empty dict of a parse on 3.11 only, and only if it is to be filled from a template.
assert stopped > 5 or sys.version_info[:2] != (3, 11) or "dict" not in native.fast_objects, stopped
""")
