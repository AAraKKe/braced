"""What the Rust `dumps` supports beyond the C one, checked against fixed output and, where the
two agree by design, against orjson."""

import collections
import dataclasses
import datetime
import enum
import json
import random
import sys
import typing
import uuid
import zoneinfo

import pytest

import needs

import braced
from braced import dumps

pytestmark = pytest.mark.skipif(dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

UTC = datetime.timezone.utc
tz = lambda **k: datetime.timezone(datetime.timedelta(**k))  # noqa: E731
dt = datetime.datetime


def test_module_shares_its_types():
    from braced import _braced

    assert braced.JSONEncodeError is _braced.JSONEncodeError
    with pytest.raises(_braced.JSONEncodeError):
        dumps(object())
    assert dumps(_braced.Fragment(b"[1]")) == b"[1]"


@pytest.mark.parametrize("obj, option, want", [
    (dt(1, 2, 3, 4, 5, 6, 7), 0, "0001-02-03T04:05:06.000007"),
    (dt(2020, 1, 2, 3, 4, 5), braced.OPT_NAIVE_UTC, "2020-01-02T03:04:05+00:00"),
    (dt(2020, 1, 2, 3, 4, 5), braced.OPT_NAIVE_UTC | braced.OPT_UTC_Z, "2020-01-02T03:04:05Z"),
    (dt(2020, 1, 2, 3, 4, 5, 999999), braced.OPT_OMIT_MICROSECONDS, "2020-01-02T03:04:05"),
    (dt(2020, 1, 2, tzinfo=UTC), 0, "2020-01-02T00:00:00+00:00"),
    (dt(2020, 1, 2, tzinfo=UTC), braced.OPT_UTC_Z, "2020-01-02T00:00:00Z"),
    (dt(2020, 1, 2, tzinfo=tz(hours=-3, minutes=-30)), braced.OPT_UTC_Z, "2020-01-02T00:00:00-03:30"),
    (dt(2020, 7, 2, tzinfo=zoneinfo.ZoneInfo("Europe/Madrid")), 0, "2020-07-02T00:00:00+02:00"),
    (dt(1800, 7, 2, tzinfo=zoneinfo.ZoneInfo("Europe/Madrid")), 0, "1800-07-02T00:00:00-00:15"),
    (dt(2020, 1, 2, tzinfo=tz(seconds=59)), 0, "2020-01-02T00:00:00+00:01"),
    (dt(2020, 1, 2, tzinfo=tz(seconds=29)), 0, "2020-01-02T00:00:00+00:00"),
    # rounding carries into the hour, but never past 23:59
    (dt(2020, 1, 2, tzinfo=tz(minutes=59, seconds=30)), 0, "2020-01-02T00:00:00+01:00"),
    (dt(2020, 1, 2, tzinfo=tz(hours=23, minutes=59, seconds=59)), 0, "2020-01-02T00:00:00+23:59"),
    (datetime.date(1, 1, 1), 0, "0001-01-01"),
    (datetime.date(9999, 12, 31), 0, "9999-12-31"),
    (datetime.time(1, 2, 3), 0, "01:02:03"),
    (datetime.time(1, 2, 3, 4), 0, "01:02:03.000004"),
    (datetime.time(1, 2, 3, 4), braced.OPT_OMIT_MICROSECONDS, "01:02:03"),
    # microseconds keep their leading zero
    (datetime.time(1, 2, 3, 12345), 0, "01:02:03.012345"),
    (uuid.UUID(int=0), 0, "00000000-0000-0000-0000-000000000000"),
    (uuid.UUID("a1b2c3d4-e5f6-4789-abcd-ef0123456789"), 0, "a1b2c3d4-e5f6-4789-abcd-ef0123456789"),
])
def test_text_types(obj, option, want):
    want = want.encode()
    assert dumps(obj, option=option) == b'"%s"' % want
    assert dumps([obj, {"k": obj}], option=option) == b'["%s",{"k":"%s"}]' % (want, want)
    for sort in (0, braced.OPT_SORT_KEYS):
        out = dumps({obj: 1}, option=option | braced.OPT_NON_STR_KEYS | sort)
        assert out == b'{"%s":1}' % want


def test_third_party_timezones():
    pytz = needs.module("pytz")
    tzmod = needs.module("dateutil.tz")
    for zone in ("Europe/Madrid", "America/New_York", "Asia/Kolkata", "Australia/Lord_Howe"):
        for month in (1, 7):
            naive = dt(2021, month, 3, 4, 5, 6)
            want = b'"%s"' % naive.replace(tzinfo=zoneinfo.ZoneInfo(zone)).isoformat().encode()
            assert dumps(naive.replace(tzinfo=tzmod.gettz(zone))) == want
            assert dumps(pytz.timezone(zone).localize(naive)) == want


def test_passthrough():
    moments = [dt(2020, 1, 1), datetime.date(2020, 1, 1), datetime.time(1)]
    for o in moments:
        with pytest.raises(braced.JSONEncodeError, match="Type is not JSON serializable: "):
            dumps(o, option=braced.OPT_PASSTHROUGH_DATETIME)
        assert dumps(o, option=braced.OPT_PASSTHROUGH_DATETIME, default=repr) == dumps(repr(o))
    for base in (str, int, list, dict):
        sub = type("Sub", (base,), {})()
        assert dumps(sub) == dumps(base())
        with pytest.raises(braced.JSONEncodeError, match="Sub"):
            dumps(sub, option=braced.OPT_PASSTHROUGH_SUBCLASS)
    d = dataclasses.make_dataclass("D", ["a"])(1)
    assert dumps(d) == b'{"a":1}'
    with pytest.raises(braced.JSONEncodeError, match="D"):
        dumps(d, option=braced.OPT_PASSTHROUGH_DATACLASS)
    # not for keys
    every = braced.OPT_PASSTHROUGH_DATETIME | braced.OPT_PASSTHROUGH_SUBCLASS
    assert dumps({dt(2020, 1, 1): 1}, option=every | braced.OPT_NON_STR_KEYS) == b'{"2020-01-01T00:00:00":1}'


def test_types_that_stay_unsupported():
    for o in (type("F", (float,), {})(1.5), type("T", (tuple,), {})(), type("DT", (dt,), {})(2020, 1, 1), {1}, b"x",
              collections.namedtuple("N", "a")(1), datetime.timedelta(1), 1j, dt, uuid.UUID):
        with pytest.raises(braced.JSONEncodeError, match="Type is not JSON serializable"):
            dumps(o)
        with pytest.raises(braced.JSONEncodeError, match="Type is not JSON serializable"):
            dumps(o, option=braced.OPT_SERIALIZE_NUMPY)


def test_enum():
    class E(enum.Enum):
        A = 1
        B = "é"
        C = (1, {"a": dt(2020, 1, 1)})

    class I(enum.IntEnum):
        A = 5

    class N(enum.Enum):
        A = E.A

    assert dumps([*E, I.A, N.A]) == '[1,"é",[1,{"a":"2020-01-01T00:00:00"}],5,1]'.encode()
    assert dumps({E.A: 1, E.B: 2, I.A: 3, N.A: 4}, option=braced.OPT_NON_STR_KEYS) == \
        '{"1":1,"é":2,"5":3,"1":4}'.encode()
    with pytest.raises(braced.JSONEncodeError, match="Dict key must a type serializable"):
        dumps({N: 1}, option=braced.OPT_NON_STR_KEYS)


def test_dataclass():
    @dataclasses.dataclass
    class A:
        b: int
        a: str
        _hidden: int = 3
        c: object = None
        K: typing.ClassVar[int] = 9

    @dataclasses.dataclass
    class S:
        __slots__ = ("b", "a", "_h")
        b: int
        a: object
        _h: int

    @dataclasses.dataclass
    class Child(A):
        d: int = 4

    a = A(1, "x", c=[S(2, {"k": 1}, 0)])
    want = b'{"b":1,"a":"x","c":[{"b":2,"a":{"k":1}}]}'
    for option in (0, braced.OPT_SORT_KEYS, braced.OPT_NON_STR_KEYS):
        assert dumps(a, option=option) == want
    assert dumps(Child(1, "x")) == b'{"b":1,"a":"x","c":null,"d":4}'
    a.extra = True
    assert dumps(a).endswith(b',"extra":true}')
    assert dumps(S(1, [], 2), option=braced.OPT_INDENT_2) == b'{\n  "b": 1,\n  "a": []\n}'


def test_non_str_keys():
    opt = braced.OPT_NON_STR_KEYS
    assert dumps({None: 1, True: 2, False: 3, 10: 4, 1.5: 5, "s": 6, -(1 << 63): 7, (1 << 64) - 1: 8,
                  float("nan"): 9, float("inf"): 10, 1e300: 11}, option=opt) == (
        b'{"null":1,"true":2,"false":3,"10":4,"1.5":5,"s":6,"-9223372036854775808":7,'
        b'"18446744073709551615":8,"null":9,"null":10,"1e300":11}'.replace(b"1e300", dumps(1e300)))
    for bad in ((1,), b"x", object(), frozenset()):
        with pytest.raises(braced.JSONEncodeError, match="^Dict key must a type serializable with OPT_NON_STR_KEYS$"):
            dumps({bad: 1}, option=opt)
    with pytest.raises(braced.JSONEncodeError, match="^Dict integer key must be within 64-bit range$"):
        dumps({1 << 64: 1}, option=opt)
    assert dumps({1 << 60: 1 << 50}, option=opt | braced.OPT_STRICT_INTEGER) == b'{"1152921504606846976":1125899906842624}'
    # equal texts keep their order
    assert dumps({"1": "a", 1: "b", "0": "c"}, option=opt | braced.OPT_SORT_KEYS) == b'{"0":"c","1":"a","1":"b"}'


def test_sort_by_code_point():
    words = ["", "a", "a\0", "a\0b", "ab", "é", "ê", "\xff", "Ā", "퟿", "", "￿", "\U00010000",
             "z" * 8, "z" * 9, "z" * 8 + "é", "z" * 8 + "日", "z" * 7 + "é", "日本語日本語", "日本語日本語a", "😀" * 3]
    rng = random.Random(1)
    for option in (braced.OPT_SORT_KEYS, braced.OPT_SORT_KEYS | braced.OPT_NON_STR_KEYS):
        for _ in range(50):
            rng.shuffle(words)
            out = dumps(dict.fromkeys(words), option=option)
            assert list(braced.loads(out)) == sorted(words)


def test_sort_large_dicts():
    # more keys than an insertion sort handles, with and without a common beginning, of which some
    # are the beginning of others, contain NULs, or only differ far into the text
    rng = random.Random(3)
    for common in ("", "k", "key_", "a long beginning, longer than any prefix ", "é", "日本"):
        for tail in ("ab", "\0a", "aé日😀", "0123456789"):
            for n in (2, 8, 9, 16, 17, 100, 1000):
                keys = list({common + "".join(rng.choices(tail, k=rng.randrange(24))) for _ in range(n)})
                rng.shuffle(keys)
                for order in (keys, sorted(keys), sorted(keys, reverse=True)):
                    d = {k: {"b": i, "a": [k]} for i, k in enumerate(order)}
                    want = {k: {"a": [k], "b": d[k]["b"]} for k in sorted(keys)}
                    assert dumps(d, option=braced.OPT_SORT_KEYS) == dumps(want)


def test_indent_at_any_depth():
    for n in range(1, 60):
        for make in (lambda v: [v, 1], lambda v: (v, 1), lambda v: {"a": v, "b": 1}):
            v = 0
            for _ in range(n):
                v = make(v)
            assert dumps(v, option=braced.OPT_INDENT_2).decode() == json.dumps(v, indent=2)


def test_text_of_every_width_everywhere():
    # values, keys, sorted keys and fragments take different ways
    rng = random.Random(4)
    for chars in ("aé", "é", "a日", "é日", "aé日😀", "😀", "a\n\"\\é", "\x1f日"):
        for n in list(range(40)) + [100, 1000]:
            s = "".join(rng.choices(chars, k=n))
            want = json.dumps(s, ensure_ascii=False).encode()
            for o in (0, braced.OPT_SORT_KEYS, braced.OPT_NON_STR_KEYS, braced.OPT_CACHE_UTF8):
                assert dumps({s: [s]}, option=o) == b"{" + want + b":[" + want + b"]}"
            assert dumps(braced.Fragment(s)) == s.encode()
    for s in ("\ud800", "ab\udfffé", "日" * 40 + "\ud800"):
        for v in (s, {s: 1}, braced.Fragment(s)):
            for o in (0, braced.OPT_SORT_KEYS):
                with pytest.raises(braced.JSONEncodeError, match="surrogates"):
                    dumps(v, option=o)


def test_escapes_everywhere():
    """Escapes are written 16 bytes at a time and clean text 64, so every length, position and neighbour counts."""
    def check(s):
        want = json.dumps(s, ensure_ascii=False).encode()
        assert dumps({s: s}) == b"{" + want + b":" + want + b"}", s
        assert dumps([s]) == b"[" + want + b"]", s

    special = [chr(c) for c in range(32)] + ['"', "\\"]
    for n in [*range(1, 40), *range(60, 70), *range(76, 84), *range(124, 148)]:
        text = "".join(chr(ord("a") + i % 26) for i in range(n))
        for i in range(n):
            # one, of a kind that depends on the position; with two characters, with six, and at both ends
            check(text[:i] + special[(n + i) % 34] + text[i + 1:])
            check(text[:i] + "\n" + text[i + 1:])
            check(text[:i] + "\x01" + text[i + 1:])
            check('"' + text[:i] + "\\" + text[i:] + "\t")
        check("\n" * n)
        check("\x1f" * n)
    for c in special:
        for d in special:
            check("ab" + c + d + "c")
            check("0123456789abcd" + c + d + "c")
    rng = random.Random(5)
    for k in range(20000):
        check("".join(rng.choices('a\n"\\\x00\x7f ', weights=[rng.choice([1, 10, 100]), 1, 1, 1, rng.choice([0, 0, 1]), 1, 5],
                                  k=rng.randrange(300))))


def test_escapes_among_stored_utf8():
    """Strings with a stored UTF-8 form are written from that, with the code for long and short ASCII strings."""
    rng = random.Random(6)
    special = [chr(c) for c in range(32)] + ['"', "\\"]
    for n in [*range(1, 70), *range(120, 150)] * 12:
        chars = rng.choices("a\x7f\u00e9\u07ff\u0800\uffff\U00010000\U0010ffff", weights=[rng.choice([2, 60])] + [1] * 7, k=n)
        for i in rng.sample(range(n), min(n, rng.choice([0, 1, 1, 2, 9]))):
            chars[i] = rng.choice(special)
        s = "".join(chars)
        want = json.dumps(s, ensure_ascii=False).encode()
        doc = [s, {s: s}]
        for _ in range(2):  # the second time, the form is there
            assert dumps(doc, option=braced.OPT_CACHE_UTF8) == b"[" + want + b",{" + want + b":" + want + b"}]"
            assert dumps(s) == want


@pytest.mark.parametrize("extra", ["", "\u00e9"])
def test_escapes_in_strings_larger_than_a_segment(extra):
    """The space for a long string is made for the text without escapes, so it has to grow in the middle."""
    n = 200_000
    for s in ("\n\n" + "a" * n, "a" * n + "\n\x01", "\x01" * n, "\n" * n, ("a" * 20 + "\x01") * (n // 20), ("a" * 99 + "\n") * (n // 99)):
        s += extra
        want = json.dumps(s, ensure_ascii=False).encode()
        for _ in range(2):
            assert dumps([s, s], option=braced.OPT_CACHE_UTF8) == b"[" + want + b"," + want + b"]"


def test_escapes_at_the_end_of_the_output_segment():
    """Every write checks its space: the first segment has 16 KB, and an escape makes the text up to six times as long."""
    texts = ["\n" * 5, "a" * 11 + '"', "\x01" * 16, "\x01" * 100, "b" * 70 + "\n" + "c" * 90, "\\" * 100, "d" * 40 + "\x02" * 40]
    wants = [json.dumps(t).encode() for t in texts]
    for t, want in zip(texts, wants):
        for free in range(len(want) + 130):
            fill = "x" * (16 * 1024 - free - 5)
            assert dumps([fill, t, 1]) == b'["' + fill.encode() + b'",' + want + b",1]"
            # UTF-8 that was stored in the string takes another way
            t8 = t + "\u00e9"
            assert dumps([fill, t8], option=braced.OPT_CACHE_UTF8) == dumps([fill, t8]) == json.dumps(
                [fill, t8], ensure_ascii=False, separators=(",", ":")).encode()


def test_strict_integer():
    top = (1 << 53) - 1
    assert dumps([top, -top], option=braced.OPT_STRICT_INTEGER) == b"[%d,%d]" % (top, -top)
    for v in (top + 1, -top - 1, 1 << 63, 1 << 64):
        with pytest.raises(braced.JSONEncodeError, match="^Integer exceeds 53-bit range$"):
            dumps([v], option=braced.OPT_STRICT_INTEGER)


def test_does_not_store_utf8_in_any_string():
    class S(str):
        pass

    for text in ("é" * 50, "日" * 50, "😀" * 50):
        words = [text[:49], S(text)]
        for w in words:
            size = sys.getsizeof(w)
            doc = {w: [w], "f": braced.Fragment('"%s"' % text)}
            for option in (0, braced.OPT_SORT_KEYS, braced.OPT_INDENT_2):
                dumps(doc, option=option | braced.OPT_NON_STR_KEYS)
            assert sys.getsizeof(w) == size


CACHE = braced.OPT_CACHE_UTF8


def _stored(s):
    """Size of the UTF-8 form inside a str (which is what makes it grow), 0 if there is none."""
    copy = "".join([s[:1], s[1:]])
    return sys.getsizeof(s) - sys.getsizeof(type(s)(copy) if type(s) is not str else copy)


def test_cache_utf8_stores_it_in_every_string():
    class S(str):
        pass

    def new(s):
        return "".join(list(s))

    def documents():
        yield lambda s: s
        yield lambda s: [1, s, 2]
        yield lambda s: (s, [s])
        yield lambda s: {"k": s}
        yield lambda s: {s: 1}
        yield lambda s: {s: [s], "z": s}
        yield lambda s: dataclasses.make_dataclass("D", ["a"])(s)
        yield lambda s: enum.Enum("E", {"A": s}).A
        yield lambda s: {enum.Enum("E", {"A": s}).A: 1}
        yield lambda s: {"x": braced.Fragment(s)}

    for text in ("éü", "ÿ" * 50, "日本語 text", "🚀" * 40, 'ż"\\\n' * 30):
        for make in documents():
            for option in (0, braced.OPT_SORT_KEYS, braced.OPT_NON_STR_KEYS, braced.OPT_INDENT_2,
                           braced.OPT_SORT_KEYS | braced.OPT_NON_STR_KEYS):
                s = new(text)
                doc = make(s)
                if isinstance(doc, dict) and type(next(iter(doc))) is not str:
                    option |= braced.OPT_NON_STR_KEYS
                want = dumps(doc, option=option)
                assert _stored(s) == 0
                assert dumps(doc, option=option | CACHE) == want
                assert _stored(s) == len(text.encode()) + 1, (text, doc, option)
                assert dumps(doc, option=option | CACHE) == want == dumps(doc, option=option)
        sub = S(text)
        assert dumps([sub, {sub: 1}], option=CACHE | braced.OPT_NON_STR_KEYS) == dumps([text, {text: 1}])
        assert _stored(sub) == len(text.encode()) + 1


def test_cache_utf8_leaves_ascii_alone():
    ascii = "".join(["plain", "x" * 30])
    sub = type("S", (str,), {})("ascii in a subclass")
    size = sys.getsizeof(ascii), sys.getsizeof(sub)
    for _ in range(3):
        dumps([ascii, {ascii: sub}], option=CACHE)
    assert size == (sys.getsizeof(ascii), sys.getsizeof(sub))


def test_cache_utf8_with_surrogates():
    import codecs

    for text in ("\ud800", "a\udfff" * 20, "🚀\udc00", "🚀" * 33 + "\udbff"):
        for doc in (text, [text], {text: 1}, {"a": text}):
            for option in (CACHE, CACHE | braced.OPT_SORT_KEYS):
                with pytest.raises(braced.JSONEncodeError, match="surrogates not allowed"):
                    dumps(doc, option=option)
                assert _stored(text) == 0
    # A replaced handler could make CPython store anything, even invalid UTF-8.
    called = []
    strict = codecs.lookup_error("strict")
    codecs.register_error("strict", lambda e: called.append(e) or (b"\xff", e.end))
    try:
        for doc in ("\ud800", ["🚀\udc00"], {"\ud800": 1}):
            with pytest.raises(braced.JSONEncodeError, match="surrogates not allowed"):
                dumps(doc, option=CACHE)
    finally:
        codecs.register_error("strict", strict)
    assert not called


@pytest.mark.skipif(sys.version_info < (3, 15), reason="frozendict is new in 3.15")
def test_frozendict():
    f = frozendict({"b": 1, "a": [2]})  # noqa: F821
    assert dumps([f, frozendict()]) == b'[{"b":1,"a":[2]},{}]'  # noqa: F821
    assert dumps(f, option=braced.OPT_SORT_KEYS) == b'{"a":[2],"b":1}'


# ---- against orjson --------------------------------------------------------------------------


def _random_document(rng, depth=0):
    def moment():
        zone = rng.choice([None, UTC, tz(minutes=rng.randrange(-1439, 1440)), zoneinfo.ZoneInfo("Asia/Kolkata")])
        return dt(rng.randrange(1, 10000), rng.randrange(1, 13), rng.randrange(1, 29), rng.randrange(24),
                  rng.randrange(60), rng.randrange(60), rng.choice([0, 1, 999999, rng.randrange(1000000)]), zone)

    class Sub(str):
        pass

    class Colour(enum.Enum):
        RED = rng.choice([1, "r", None, 2.5])

    leaves = [
        moment, lambda: moment().date(), lambda: moment().time().replace(microsecond=rng.choice([0, 1, 999999])),
        lambda: uuid.UUID(int=rng.getrandbits(128)), lambda: Sub("".join([rng.choice(["", "a", "é" * 9]), ""])), lambda: Colour.RED,
        lambda: rng.randrange(-10**6, 10**6), lambda: rng.random(), lambda: None, lambda: True,
        lambda: "".join([rng.choice(["", "key", "é", "日本語", "😀", '"\\\n', "x" * 40]), ""]),  # a new one each time
    ]
    kind = rng.randrange(10) if depth < 4 else 9
    if kind < 2:
        return [_random_document(rng, depth + 1) for _ in range(rng.randrange(5))]
    if kind == 2:
        return tuple(_random_document(rng, depth + 1) for _ in range(rng.randrange(5)))
    if kind < 5:
        return {rng.choice(leaves)(): _random_document(rng, depth + 1) for _ in range(rng.randrange(6))}
    if kind == 5:
        names = rng.sample(["a", "b", "_c", "dd", "e" * 20], rng.randrange(5))
        cls = dataclasses.make_dataclass("D", names)
        return cls(*[_random_document(rng, depth + 1) for _ in names])
    return rng.choice(leaves)()


def test_random_documents_like_orjson():
    orjson = needs.module("orjson")
    rng = random.Random(20261212)
    bits = [braced.OPT_INDENT_2, braced.OPT_NAIVE_UTC, braced.OPT_UTC_Z, braced.OPT_OMIT_MICROSECONDS,
            braced.OPT_STRICT_INTEGER, braced.OPT_APPEND_NEWLINE, braced.OPT_PASSTHROUGH_DATETIME,
            braced.OPT_PASSTHROUGH_SUBCLASS, braced.OPT_PASSTHROUGH_DATACLASS]
    for _ in range(4000):
        doc = _random_document(rng)
        option = braced.OPT_NON_STR_KEYS | sum(b for b in bits if rng.random() < 0.2)
        default = lambda o: type(o).__name__  # noqa: E731
        ours = dumps(doc, option=option, default=default)
        assert dumps(doc, option=option | CACHE, default=default) == ours
        assert dumps(doc, option=option, default=default) == ours
        assert orjson.dumps(doc, option=option, default=default) == ours
