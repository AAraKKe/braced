"""Shared helpers for the loads tests: exact comparison, input variants, generators."""

import ctypes
import json
import sys
import os
import marshal
import random
from pathlib import Path

import braced

ROOT = Path(__file__).resolve().parent.parent
ORJSON_DATA = ROOT / "reference" / "orjson-git" / "data"
FIXTURES = ROOT / "bench" / "data"
FIXTURE_NAMES = ("twitter", "github", "citm_catalog", "canada")

ERR = object()


def _sanitizer_runtime():
    """Path of the loaded ASan runtime, or None. On macOS it removes itself from
    DYLD_INSERT_LIBRARIES, so the environment does not tell."""
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None)
        libc._dyld_get_image_name.restype = ctypes.c_char_p
        for i in range(libc._dyld_image_count()):
            name = os.fsdecode(libc._dyld_get_image_name(i) or b"")
            if "libclang_rt.asan" in name:
                return name
    return os.environ.get("LD_PRELOAD") or None


SANITIZER = _sanitizer_runtime()
# ThreadSanitizer is part of the interpreter instead, see tools/ci/tsan.sh.
THREAD_SANITIZER = os.environ.get("BRACED_SANITIZE") == "thread"


def child_env(**extra):
    """Environment for a child interpreter that must be sanitized if this one is, and that gets
    the C dumps if PYTHONPATH names a build without the Rust one."""
    env = dict(os.environ, **extra)
    lib = Path(extra.get("PYTHONPATH", "").split(os.pathsep)[0], "braced")
    if lib.is_dir() and not any(lib.glob("_dumps_rs*")):
        env["BRACED_DUMPS"] = "c"
    if SANITIZER:
        env["DYLD_INSERT_LIBRARIES" if sys.platform == "darwin" else "LD_PRELOAD"] = SANITIZER
    return env


def exact(obj):
    """Byte string equal only for type-exact, bit-exact, order-exact equal documents.

    marshal format 2 has no back-references or interning flags; it writes floats as
    their 8 bytes and keeps int, bool and float distinct.
    """
    return marshal.dumps(obj, 2)


def std_loads(data):
    """stdlib json with orjson's rule for big ints: beyond 64 bits they become floats."""
    return json.loads(data, parse_int=lambda s: int(s) if -2**63 <= int(s) < 2**64 else float(s))


def outcome(loads, data):
    """(exact bytes, None) or (ERR, (msg, pos)) for a rejected document."""
    try:
        r = loads(data)
    except json.JSONDecodeError as e:
        return ERR, (e.msg, e.pos)
    return exact(r), None


def variants(data: bytes):
    """Every accepted input type carrying the same document."""
    yield "bytes", data
    yield "bytearray", bytearray(data)
    yield "memoryview", memoryview(data)
    try:
        yield "str", data.decode("utf-8")
    except UnicodeDecodeError:
        pass


def check_same(orjson, data: bytes, errors=True):
    """braced and orjson agree on `data` in every input form."""
    want = outcome(orjson.loads, data)
    for kind, v in variants(data):
        got = outcome(braced.loads, v)
        if got[0] is not want[0] and got[0] != want[0]:
            raise AssertionError(f"{kind} {data!r}: braced {got!r} != orjson {want!r}")
        if errors and got[1] != want[1]:
            raise AssertionError(f"{kind} {data!r}: error {got[1]!r} != orjson {want[1]!r}")


# ---- random documents ------------------------------------------------------

WORDS = ["id", "name", "a", "", "user", "created_at", "text", "key_with_exactly_32_characters__",
         "x" * 15, "x" * 16, "x" * 17, "y" * 63, "y" * 64, "y" * 65, "naïve", "ключ", "日本語", "🚀",
         "quote\"d", "back\\slash", "tab\t", "nul\0", "\x7f", "\x80", "߿", "ࠀ", "퟿",
         "", "￿", "\U00010000", "\U0010ffff", "é" * 9, "я" * 20, "한" * 12]
ALPHABETS = ["abcdefghij XYZ0123", "aé", "абвгд ", "日本語テキスト。", "a🚀b🔥", "\"\\/\b\f\n\r\t",
             "ab\"\\\n", "\x00\x01\x1f ~\x7f\x80\xff", "aбは🎉\\\""]


def rand_string(r):
    if r.random() < 0.5:
        return r.choice(WORDS)
    alphabet = r.choice(ALPHABETS)
    n = r.choice((1, 2, 5, 7, 8, 9, 14, 15, 16, 17, 23, 31, 32, 33, 47, 64, 65, 130))
    return "".join(r.choices(alphabet, k=n))


def rand_int(r):
    k = r.random()
    if k < 0.5:
        return r.randrange(-1100, 1100)
    if k < 0.9:
        return r.choice((1, -1)) * r.getrandbits(r.randrange(1, 70))
    return r.choice((2**63 - 1, 2**63, -2**63, -2**63 - 1, 2**64 - 1, 2**64, 10**19, 10**20, 2**53 + 1,
                     -(10**18), 1023, 1024, 0))


def rand_float(r):
    k = r.random()
    if k < 0.4:
        return round(r.uniform(-1000, 1000), r.randrange(0, 5))
    if k < 0.7:
        return r.uniform(-1e6, 1e6)
    return r.uniform(1, 10) * 10.0 ** r.randrange(-320, 308)


def rand_value(r, depth):
    k = r.random()
    if depth > 0 and k < 0.35:
        n = r.choice((0, 1, 2, 2, 3, 5, 6, 8, 9, 12))
        if r.random() < 0.5:
            return [rand_value(r, depth - 1) for _ in range(n)]
        return {rand_string(r): rand_value(r, depth - 1) for _ in range(n)}
    if k < 0.6:
        return rand_string(r)
    if k < 0.75:
        return rand_int(r)
    if k < 0.9:
        return rand_float(r)
    return r.choice((True, False, None))


def _ws(r, pretty):
    if not pretty or r.random() < 0.3:
        return ""
    return r.choice((" ", "\n", "\t", "\r\n", "  ", "\n" + " " * r.randrange(0, 40), " " * 17))


def _enc_string(r, s, style):
    if style == 0:
        return json.dumps(s)
    if style == 1:
        return json.dumps(s, ensure_ascii=False)
    out = ['"']
    for ch in s:
        o = ord(ch)
        if o < 0x20 or ch in "\"\\" or r.random() < 0.2:
            if o > 0xFFFF:
                o -= 0x10000
                e = "\\u%04x\\u%04x" % (0xD800 + (o >> 10), 0xDC00 + (o & 0x3FF))
            elif ch in "\"\\/":
                e = "\\" + ch
            else:
                e = "\\u%04x" % o
            out.append(e if r.random() < 0.5 else e.replace("a", "A").replace("f", "F"))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def encode(r, v, pretty, style):
    """JSON text of v with random whitespace and escape spellings."""
    t = type(v)
    if t is str:
        return _enc_string(r, v, style)
    if t is list:
        body = ",".join(_ws(r, pretty) + encode(r, x, pretty, style) + _ws(r, pretty) for x in v)
        return "[" + (body or _ws(r, pretty)) + "]"
    if t is dict:
        body = ",".join(
            _ws(r, pretty) + _enc_string(r, k, style) + _ws(r, pretty) + ":" + _ws(r, pretty)
            + encode(r, x, pretty, style) + _ws(r, pretty) for k, x in v.items())
        return "{" + (body or _ws(r, pretty)) + "}"
    return json.dumps(v)


def rand_document(r):
    v = rand_value(r, r.randrange(0, 5))
    k = r.random()
    if k < 0.25:
        s = json.dumps(v, ensure_ascii=r.random() < 0.5)
    elif k < 0.5:
        s = json.dumps(v, ensure_ascii=r.random() < 0.5, indent=r.choice((1, 2, 4, "\t")))
    elif k < 0.75:
        s = json.dumps(v, ensure_ascii=r.random() < 0.5, separators=(",", ":"))
    else:
        s = _ws(r, True) + encode(r, v, r.random() < 0.7, r.randrange(3)) + _ws(r, True)
    return s.encode("utf-8")


TOKENS = [b"[", b"]", b"{", b"}", b",", b":", b'"', b"\\", b"\\u", b"\\ud800", b"\\udc00", b"0", b"-",
          b".", b"e", b"E+", b"1e400", b"00", b"true", b"nul", b"\x00", b"\x1f", b" ", b"\n", b"\xff",
          b"\xc0\x80", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"\xe2\x82", b"\xf0\x9f\x9a\x80", b"\x80",
          b"//", b"/**/", b"NaN", b"Infinity", b"'", b"9" * 25, b"\xef\xbb\xbf", b'"a":1,', b"[1,2]"]


def mutate(r, data: bytes) -> bytes:
    b = bytearray(data)
    for _ in range(r.choice((1, 1, 1, 2, 3))):
        i = r.randrange(0, len(b) + 1)
        k = r.randrange(7)
        if k == 0 and i < len(b):
            b[i] = r.randrange(256)
        elif k == 1 and i < len(b):
            b[i] ^= 1 << r.randrange(8)
        elif k == 2:
            del b[i:i + r.choice((1, 1, 2, 5, 20))]
        elif k == 3:
            b[i:i] = r.choice(TOKENS)
        elif k == 4:
            t = r.choice(TOKENS)
            b[i:i + len(t)] = t
        elif k == 5:
            del b[i:]
        else:
            j = r.randrange(0, len(b) + 1)
            b[i:i] = b[j:j + r.randrange(1, 40)]
    return bytes(b)


def fixture_pieces():
    """Real-world sub-documents, small enough to mutate and parse by the million."""
    out = []
    for name in FIXTURE_NAMES:
        obj = json.loads((FIXTURES / f"{name}.json").read_bytes())
        stack, n = [obj], 0
        while stack and n < 400:
            v = stack.pop()
            children = v.values() if type(v) is dict else v if type(v) is list else ()
            if children:
                for indent in (None, 2):
                    s = json.dumps(v, ensure_ascii=False, indent=indent).encode()
                    if len(s) < 4000:
                        out.append(s)
                        n += 1
                stack.extend(list(children)[:40])
    random.Random(1).shuffle(out)
    return out
