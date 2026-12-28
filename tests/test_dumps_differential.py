"""Differential test: braced.dumps against orjson.dumps on random documents.

Quick mode runs in the normal suite. Environment variables:
  BRACED_DIFF_DOCS=N      number of random documents (default 4000)
  BRACED_DIFF_FLOATS=N    number of random doubles (default 200000)
  BRACED_DIFF_SECONDS=S   keep generating documents for S seconds instead
  BRACED_DIFF_SEED=N      base seed (default 1)

The same entry points are available as a script: python tests/test_dumps_differential.py
"""

import importlib.util
import json as stdlib_json
import os
import random
import struct
import sys
import time

import pytest

import needs

import braced

orjson = needs.module("orjson")

DOCS = int(os.environ.get("BRACED_DIFF_DOCS", "4000"))
FLOATS = int(os.environ.get("BRACED_DIFF_FLOATS", "200000"))
SECONDS = float(os.environ.get("BRACED_DIFF_SECONDS", "0"))
SEED = int(os.environ.get("BRACED_DIFF_SEED", "1"))

I, S, N = braced.OPT_INDENT_2, braced.OPT_SORT_KEYS, braced.OPT_APPEND_NEWLINE
OPTIONS = [0, I, S, N, I | S, I | N, S | N, I | S | N]

INT_EDGES = sorted(
    {
        s * (b + d)
        for b in [0, *(10**k for k in range(20)), *(2**k for k in range(65))]
        for d in (-2, -1, 0, 1, 2)
        for s in (1, -1)
        if -(2**63) <= s * (b + d) < 2**64
    }
)
FLOAT_EDGES = [
    0.0, -0.0, 5e-324, -5e-324, 2.2250738585072014e-308, 2.225073858507201e-308,
    1.7976931348623157e308, float("nan"), float("inf"), float("-inf"), 0.1, 0.5, 1.0, 100.0,
    9007199254740991.0, 9007199254740992.0, 9007199254740993.0, 2.5, 1 / 3, 5e-5,
    *(float("%d.%de%d" % (m, f, e)) for m in (1, 9) for f in (0, 5, 99) for e in range(-30, 31)),
    *(2.0**e for e in range(-1074, 1024, 7)),
    *(float("1e%d" % e) for e in range(-323, 309)),
]

ASCII = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-./:,{}[]'<>\x7f"
DIRTY = '"\\\n\t\r\b\f\x00\x01\x1f\x1b'
LATIN = "éüñßÿ\x80\xa0\xff"
BMP2 = "абвгЖλΩאبā߿"
BMP3 = "日本語한글ࠀ ퟿￿"
ASTRAL = "🚀🔥\U00010000\U0010ffff"
SURROGATE = "\ud800􏰀\udfff"
ALPHABETS = [
    ASCII, ASCII + DIRTY, DIRTY, ASCII * 4 + DIRTY, ASCII + LATIN, LATIN, LATIN + DIRTY,
    ASCII + BMP2, BMP2, BMP2 + BMP3, BMP3, ASCII + BMP3 + DIRTY, ASTRAL, ASCII + ASTRAL,
    ASCII + DIRTY + LATIN + BMP2 + BMP3 + ASTRAL,
]


class Unsupported:
    pass


def rand_str(r):
    k = r.random()
    if k < 0.55:
        n = r.randrange(0, 20)
    elif k < 0.95:
        n = r.randrange(0, 140)
    else:
        n = r.choice([1000, 1023, 1024, 1025, 1040, 2048, 2049, r.randrange(0, 6000)])
    alphabet = r.choice(ALPHABETS)
    if r.random() < 0.3:  # one odd character at a random position of a plain string
        body = [r.choice(ASCII)] * n
        if n:
            body[r.randrange(n)] = r.choice(alphabet)
        return "".join(body)
    return "".join(r.choices(alphabet, k=n))


def rand_float(r):
    k = r.random()
    if k < 0.2:
        return r.choice(FLOAT_EDGES)
    if k < 0.5:
        return struct.unpack("d", r.randbytes(8))[0]
    if k < 0.75:
        return round(r.uniform(-1000, 1000), r.randrange(0, 8))
    return r.uniform(-1, 1) * 10.0 ** r.randrange(-25, 25)


def rand_int(r):
    if r.random() < 0.3:
        return r.choice(INT_EDGES)
    v = r.getrandbits(r.randrange(1, 64))
    return -v if r.random() < 0.5 else v


def rand_leaf(r):
    k = r.random()
    if k < 0.4:
        return rand_str(r)
    if k < 0.65:
        return rand_int(r)
    if k < 0.85:
        return rand_float(r)
    if k < 0.97:
        return r.choice([None, True, False])
    return r.choice([b'{"raw":1}', '"frag"', '"é🚀"', b""])  # wrapped as Fragment per library


def rand_doc(r, depth=0):
    k = r.random()
    if depth > 6 or k < 0.3 + 0.1 * depth:
        return rand_leaf(r)
    n = r.choice([0, 1, 2, 3, 5, 8, r.randrange(0, 40)])
    if k < 0.65:
        return {rand_str(r): rand_doc(r, depth + 1) for _ in range(n)}
    items = [rand_doc(r, depth + 1) for _ in range(n)]
    if r.random() < 0.1:  # homogeneous run, long enough to leave the inline buffer
        items = [rand_leaf(r)] * r.randrange(1, 700)
    return tuple(items) if k > 0.93 else items


def poison(r, doc):
    """Bury one unserializable value in the document."""
    bad = r.choice([
        Unsupported(), 2**64, -(2**63) - 1, 10**40, r.choice(SURROGATE),
        "x" * r.randrange(0, 40) + r.choice(SURROGATE) + "🚀" * r.randrange(0, 20),
        {1: 2}, {None: 1}, {"\ud800": 1}, {1, 2}, object(), 1j, range(3),
    ])
    for _ in range(r.randrange(0, 4)):
        bad = r.choice([[bad], (1, bad), {"k": bad}, [doc, bad, doc]])
    return bad


def wrap_fragments(doc, lib):
    if type(doc) is bytes:
        return lib.Fragment(doc)
    if type(doc) is list:
        return [wrap_fragments(v, lib) for v in doc]
    if type(doc) is tuple:
        return tuple(wrap_fragments(v, lib) for v in doc)
    if type(doc) is dict:
        return {k: wrap_fragments(v, lib) for k, v in doc.items()}
    return doc


def outcome(lib, doc, option, substitute=None):
    """`substitute` is what default() returns, or None for no default."""
    default = None if substitute is None else lambda o: wrap_fragments(substitute, lib)
    try:
        return lib.dumps(wrap_fragments(doc, lib), default, option)
    except Exception as e:  # noqa: BLE001
        # orjson.JSONEncodeError is TypeError itself; braced's is a subclass of it
        assert type(e) is lib.JSONEncodeError, repr(e)
        return "JSONEncodeError", str(e)


def check(doc, option, substitute=None):
    # braced goes first: it has to transcode strs orjson would otherwise have cached as UTF-8
    ours = outcome(braced, doc, option, substitute)
    caching = outcome(braced, doc, option | braced.OPT_CACHE_UTF8, substitute)  # stores the UTF-8 form ...
    assert caching == ours
    theirs = outcome(orjson, doc, option, substitute)
    if ours != theirs:
        raise AssertionError(f"option={option}\ndoc={doc!r}\nours  ={ours!r}\norjson={theirs!r}"[:20000])
    again = outcome(braced, doc, option, substitute)  # ... and uses it
    assert again == ours


def run_docs(seed, docs=None, seconds=0.0):
    r = random.Random(seed)
    stop = time.monotonic() + seconds
    done = 0
    while done < docs if docs is not None else time.monotonic() < stop:
        doc = rand_doc(r)
        check(doc, r.choice(OPTIONS))
        if done % 10 == 0:
            check(poison(r, doc), r.choice(OPTIONS))
        if done % 10 == 5:
            check([Unsupported(), doc, Unsupported()], r.choice(OPTIONS), [doc, 1])
        done += 1
    return done


def run_floats(seed, count):
    """Byte-identical to orjson, and round-trips, for random bit patterns and nearby shapes."""
    r = random.Random(seed)
    block = 100_000
    done = 0
    while done < count:
        kind = (done // block) % 4
        if kind < 2:
            vals = list(struct.unpack("%dd" % block, r.randbytes(8 * block)))
        elif kind == 2:
            vals = [round(r.uniform(-1e5, 1e5), r.randrange(0, 12)) for _ in range(block)]
        else:
            vals = [r.uniform(-10, 10) * 10.0 ** r.randrange(-12, 20) for _ in range(block)]
        ours = braced.dumps(vals)
        if ours != orjson.dumps(vals):
            for v in vals:
                assert braced.dumps(v) == orjson.dumps(v), (v, v.hex())
            raise AssertionError("list output differs but elements do not")
        for text, v in zip(ours[1:-1].split(b","), vals):
            if v - v != 0:
                assert text == b"null"
            else:
                assert float(text) == v, (text, v.hex())
        done += block
    return done


def test_random_documents():
    run_docs(SEED, None if SECONDS else DOCS, SECONDS)


def test_random_floats():
    run_floats(SEED, FLOATS)


@pytest.mark.parametrize("option", OPTIONS)
def test_edges(option):
    for v in INT_EDGES + FLOAT_EDGES:
        check(v, option)
        check([v, {"k": v}], option)


def test_every_code_point():
    for start in range(0, 0x110000, 997):
        text = "".join(map(chr, range(start, min(start + 997, 0x110000))))
        for doc in (text, text[:5], text[:17], {text[:40]: 1}):
            check(doc, 0)


def test_special_character_at_every_position():
    for ch in '"\\\n\x00\x1f\x7f\x80߿ࠀ\ud800\U0001f680':
        for n in [*range(1, 70), 127, 128, 129, 1023, 1024, 1025, 1026, 2050]:
            for i in {*range(min(n, 70)), n // 2, n - 2, n - 1} & set(range(n)):
                check("a" * i + ch + "b" * (n - i - 1), 0)


def _bench_fixtures(monkeypatch):
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench")
    monkeypatch.syspath_prepend(folder)     # bench.py imports the files next to it
    spec = importlib.util.spec_from_file_location("braced_bench", os.path.join(folder, "bench.py"))
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    return bench.load_fixtures()


@pytest.mark.parametrize("option", OPTIONS)
def test_bench_fixtures(option, monkeypatch):
    """Byte-identical, with strs both without and with a cached UTF-8 form."""
    needs.data()
    fixtures = _bench_fixtures(monkeypatch)
    assert fixtures
    for name, (raw, obj) in fixtures.items():
        for doc in (stdlib_json.loads(raw), obj):
            ours = braced.dumps(doc, None, option)
            assert ours == braced.dumps(doc, None, option | braced.OPT_CACHE_UTF8), name
            assert ours == orjson.dumps(doc, None, option), name
            assert ours == braced.dumps(doc, None, option), name


if __name__ == "__main__":
    t0 = time.time()
    n = run_docs(SEED, None if SECONDS else DOCS, SECONDS)
    print(f"{n} documents identical, seed {SEED}, {time.time() - t0:.0f}s", flush=True)
    n = run_floats(SEED, FLOATS)
    print(f"{n} doubles identical and round-tripping, {time.time() - t0:.0f}s")
    sys.exit(0)
