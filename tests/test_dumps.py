"""braced.dumps: API, options, error messages, output format, reference counts."""

import codecs
import datetime
import gc
import json
import sys

import pytest

import memory
from test_loads_common import SANITIZER

import braced
from braced import JSONEncodeError, dumps


class X:
    pass


@pytest.mark.parametrize(
    "obj, want",
    [
        (None, b"null"), (True, b"true"), (False, b"false"),
        (0, b"0"), (-1, b"-1"), (2**64 - 1, b"18446744073709551615"),
        (-(2**63), b"-9223372036854775808"),
        (1.0, b"1.0"), (-0.0, b"-0.0"), (1e15, b"1000000000000000.0"), (1e16, b"1e+16"),
        (0.00001, b"0.00001"), (0.000001, b"1e-6"), (1.5e300, b"1.5e+300"), (5e-324, b"5e-324"),
        (float("nan"), b"null"), (float("inf"), b"null"), (float("-inf"), b"null"),
        ("", b'""'), ('a"b\\c\n\x01', b'"a\\"b\\\\c\\n\\u0001"'), ("é日🚀", '"é日🚀"'.encode()),
        ([], b"[]"), ((), b"[]"), ({}, b"{}"), ([1, (2, [3])], b"[1,[2,[3]]]"),
        ({"a": [], "b": {"c": None}}, b'{"a":[],"b":{"c":null}}'),
        (braced.Fragment(b"raw"), b"raw"), ([braced.Fragment("é")], "[é]".encode()),
    ],
)
def test_values(obj, want):
    out = dumps(obj)
    assert type(out) is bytes
    assert out == want


def test_integers_of_every_length():
    """Next to every power of ten and of two, alone, in lists, in rows and in dicts."""
    limits = [f**n + d for f, last in ((10, 19), (2, 64)) for n in range(last + 1) for d in (-1, 0, 1)]
    values = [v for x in limits for v in (x, -x) if -(2**63) <= v < 2**64]
    values += [int("1234567890123456789"[:n]) * sign for n in range(1, 20) for sign in (1, -1)]
    for v in values:
        text = str(v).encode()
        for obj, want in ((v, b"%s"), ([v], b"[%s]"), ([None, None, v, v], b"[null,null,%s,%s]"),
                          ([[v], [0.5, v, v]], b"[[%s],[0.5,%s,%s]]"), ({"a": v}, b'{"a":%s}'),
                          ([{"a": v, "b": v}], b'[{"a":%s,"b":%s}]')):
            assert dumps(obj) == want.replace(b"%s", text)
        assert dumps([v, [v]], option=braced.OPT_INDENT_2) == b"[\n  %s,\n  [\n    %s\n  ]\n]" % (text, text)


def test_options():
    assert dumps({"b": 1, "a": [1, {}]}, option=braced.OPT_INDENT_2) == (
        b'{\n  "b": 1,\n  "a": [\n    1,\n    {}\n  ]\n}'
    )
    assert dumps({"b": 1, "a": 2, "": 3, "é": 4, "ab": 5}, option=braced.OPT_SORT_KEYS) == (
        '{"":3,"a":2,"ab":5,"b":1,"é":4}'.encode()
    )
    assert dumps([], option=braced.OPT_APPEND_NEWLINE) == b"[]\n"
    strict = braced.OPT_STRICT_INTEGER
    assert dumps([2**53 - 1, -(2**53) + 1], option=strict) == b"[9007199254740991,-9007199254740991]"
    for v in (2**53, -(2**53), 2**64 - 1):
        with pytest.raises(JSONEncodeError, match="^Integer exceeds 53-bit range$"):
            dumps(v, option=strict)


def test_sort_keys_by_code_point():
    keys = ["a", "aa", "a\x00", "abcdefgh", "abcdefgh\x00", "abcdefghi", "abcdefgz", "é", "日本",
            "日", "￿", "\U00010000", "🚀a", "🚀", "", "\x7f", "\x80", "߿", "ࠀ"]
    keys += [p + str(i) for p in ("same-long-prefix-", "é-same-prefix-") for i in range(40)]
    out = dumps(dict.fromkeys(keys, braced.Fragment(b"0")), option=braced.OPT_SORT_KEYS)
    want = sorted(keys, key=lambda k: k.encode())
    assert out == b"{" + b",".join(dumps(k) + b":0" for k in want) + b"}"


CACHE = braced.OPT_CACHE_UTF8


@pytest.mark.parametrize("option", [True, 1.0, "1", -1, 1 << 12, 2**32, 2**64, -(2**64), 1 << 25, CACHE << 8, -CACHE,
                                    CACHE | 1 << 12, CACHE | 1 << 23, CACHE | 1 << 25, CACHE | 2**32, 2 * CACHE - 1,
                                    float(CACHE), str(CACHE)])
def test_invalid_option(option):
    with pytest.raises(JSONEncodeError, match="^Invalid opts$"):
        dumps(1, option=option)


def test_which_bits_are_options():
    for bit in range(70):
        for option in (1 << bit, 1 << bit | CACHE):
            if bit < 12 or bit == 24:
                assert dumps(1, option=option) in (b"1", b"1\n")
            else:
                with pytest.raises(JSONEncodeError, match="^Invalid opts$"):
                    dumps(1, option=option)


TEXTS = ("éü", "é" * 15, "ÿ\x80" * 9, "a" * 40 + "é\n\"", "日本語" * 7, "ab日\x00" * 400, "🚀", "x" * 1023 + "🚀" * 3)


def fresh(text):
    """The same text in a new str without a cached UTF-8 form."""
    return "".join(list(text)) if len(text) > 1 else chr(ord(text))


def test_cache_utf8():
    """With the flag, and only then, a non-ASCII str keeps its UTF-8 form; keys too. Same bytes."""
    for text in TEXTS:
        size = len(fresh(text).encode()) + 1
        for wrap in (lambda s: s, lambda s: [s], lambda s: {s: 1}, lambda s: {"k": (s,)}, lambda s: {"z": 1, s: s}):
            for option in (0, braced.OPT_INDENT_2, braced.OPT_SORT_KEYS):
                s = fresh(text)
                before = sys.getsizeof(s)
                want = dumps(wrap(s), option=option)
                assert sys.getsizeof(s) == before
                assert dumps(wrap(s), option=option | CACHE) == want
                assert sys.getsizeof(s) == before + size
                for again in (option, option | CACHE):
                    assert dumps(wrap(s), option=again) == want
                assert sys.getsizeof(s) == before + size
                assert json.loads(want) == json.loads(json.dumps(wrap(s)))
    s = "ascii" * 9
    before = sys.getsizeof(s)
    dumps([s, {s: s}], option=CACHE)
    assert sys.getsizeof(s) == before


def test_cache_utf8_result_of_default():
    """The str may be freed right after it was written."""
    default = lambda o: [fresh("é日" * 50), {fresh("日k"): fresh("🚀x")}]  # noqa: E731
    want = dumps([X(), X()], default)
    assert dumps([X(), X()], default, CACHE) == want == ("[" + ",".join(['["%s",{"日k":"🚀x"}]' % ("é日" * 50)] * 2) + "]").encode()


@pytest.mark.parametrize("text", ["\ud800", "é\udfff", "日本\ud83d", "🚀\ud800" * 50])
def test_cache_utf8_surrogates(text):
    """The error is the same, and no replacement for the "strict" handler gets to run."""
    original = codecs.lookup_error("strict")
    calls = []

    def handler(e):
        calls.append(e)
        doc.clear()
        return "?", e.end
    doc = [text, "x"]
    codecs.register_error("strict", handler)
    try:
        for d in (doc, text, {text: 1}, {"a": 1, text: 2}):
            for option in (CACHE, CACHE | braced.OPT_SORT_KEYS, CACHE | braced.OPT_INDENT_2):
                with pytest.raises(JSONEncodeError, match="^str is not valid UTF-8: surrogates not allowed$"):
                    dumps(d, option=option)
    finally:
        codecs.register_error("strict", original)
    assert calls == [] and len(doc) == 2


def test_arguments():
    assert dumps([X()], lambda o: 1) == dumps([X()], default=lambda o: 1) == b"[1]"
    assert dumps(1, None, None) == dumps(1, default=None, option=None) == b"1"
    for args, kwargs, msg in [
        ((), {}, "dumps() missing 1 required positional argument: 'obj'"),
        ((), {"obj": 1}, "dumps() missing 1 required positional argument: 'obj'"),
        ((1, None), {"default": None}, "dumps() got multiple values for argument: 'default'"),
        ((1, None, 0), {"option": 0}, "dumps() got multiple values for argument: 'option'"),
        ((1,), {"nope": 1}, "dumps() got an unexpected keyword argument"),
        ((1, None, None, None), {}, "dumps() takes at most 3 positional arguments"),
    ]:
        with pytest.raises(TypeError) as e:
            dumps(*args, **kwargs)
        assert str(e.value) == msg
    assert dumps([X()], **{"".join(["def", "ault"]): lambda o: 2}) == b"[2]"  # not interned


@pytest.mark.parametrize(
    "obj, msg",
    [
        (X(), "Type is not JSON serializable: X"),
        ([{"a": X()}], "Type is not JSON serializable: X"),
        ({1, 2}, "Type is not JSON serializable: set"),
        (2**64, "Integer exceeds 64-bit range"),
        (-(2**63) - 1, "Integer exceeds 64-bit range"),
        ("\ud800", "str is not valid UTF-8: surrogates not allowed"),
        ({"\udfff": 1}, "str is not valid UTF-8: surrogates not allowed"),
        ({1: 1}, "Dict key must be str"),
    ],
)
def test_errors(obj, msg):
    for option in (0, braced.OPT_INDENT_2, braced.OPT_SORT_KEYS):
        with pytest.raises(JSONEncodeError) as e:
            dumps(obj, option=option)
        assert str(e.value) == msg
        assert e.value.__cause__ is None


def test_does_not_attach_utf8_to_the_callers_strings():
    s = "日本語" * 1000
    before = sys.getsizeof(s)
    dumps([s, {s: s}])
    assert sys.getsizeof(s) == before


def test_result_is_exactly_sized():
    for n in (10, 3000, 3583, 3584, 5000, 100_000):
        out = dumps("x" * n)
        assert sys.getsizeof(out) == sys.getsizeof(b"") + n + 2
        assert out == b'"' + b"x" * n + b'"'


def _leak_cases():
    big, shared, frag = 2**60, ["shared"], braced.Fragment(b"[1]")
    strings = ["ascii-value", "é" * 20, "日本" * 20, "🚀" * 20, '"\n' * 900]
    frags = [braced.Fragment("é" * 50), frag, braced.Fragment(3)]
    obj, default = X(), lambda o: [shared, big]

    def failing(o):
        raise ValueError

    doc = {"k" * 30: strings, "n": [1, big, 1.5e300, None, True], "t": (shared, {}, []), "é": frag}
    deep = shared
    for _ in range(250):
        deep = [deep]
    objects = [big, shared, frag, obj, default, failing, doc, deep, *strings, *frags, *doc]
    calls = []
    for option in (0, braced.OPT_INDENT_2, braced.OPT_SORT_KEYS, braced.OPT_APPEND_NEWLINE):
        calls += [
            (doc, None, option), (deep, None, option), ([deep] * 2, None, option),
            ([obj, {"a": obj}], default, option), ({"a": [obj], "b": doc}, failing, option),
            ({"z": doc, "a": obj}, None, option), ([doc] * 60, None, option),
            ({"b": shared, "a": "\ud800"}, None, option), ({"b": shared, 1: shared}, None, option),
            ([shared, 2**70], None, option), (frags, None, option), ([[deep]] * 2, None, option),
            (obj, lambda o: o, option), ([deep, [[[[[[deep]]]]]]], None, option),
        ]
    calls.append((doc, None, -1))
    objects += [c[0] for c in calls]
    return objects, calls


def _spinner(calls):
    def spin(n):
        for _ in range(n):
            for obj, default, option in calls:
                try:
                    dumps(obj, default, option)
                except TypeError:
                    pass
    return spin


def test_no_leaked_references_or_blocks():
    objects, calls = _leak_cases()
    spin = _spinner(calls)

    def counts():
        return [sys.getrefcount(o) for o in objects]

    spin(3)
    gc.collect()
    before = counts()
    # The interpreter and pytest allocate something now and then, once. What leaks does so each time.
    changes = []
    while not changes or abs(changes[-1]) >= 50:
        assert len(changes) < 3, changes
        blocks = sys.getallocatedblocks()
        spin(100)
        gc.collect()
        assert counts() == before
        changes.append(sys.getallocatedblocks() - blocks)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="there are no immortal objects before 3.12")
def test_counts_of_immortal_objects_do_not_change():
    objects = [None, True, False, 0, 1, 255, "", "a", (), b"", int, str, dict]

    def counts():
        return [sys.getrefcount(o) for o in objects]

    before = counts()
    held = [None, True, False, 0, 1, 255, "", "a", {"a": None}, (), datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)]
    # `default` runs while the writer owes references to what it is in, and gives an immortal object back.
    for default in (lambda o: None, lambda o: "a", lambda o: [None, o.real] if isinstance(o, complex) and o else 1):
        for _ in range(100):
            dumps([held, {"a": 1j, "": held}, [0j, None]], default)
    assert counts() == before


@pytest.mark.slow
@pytest.mark.skipif(SANITIZER is not None, reason="the sanitizer keeps freed memory")
def test_memory_use_does_not_grow():
    spin = _spinner(_leak_cases()[1])
    spin(23)
    before = memory.peak()
    spin(60)
    assert memory.peak() - before < 16 << 10
