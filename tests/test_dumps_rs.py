"""What the Rust `dumps` supports beyond the C one, checked against fixed output and, where the
two agree by design, against orjson."""

import collections
import dataclasses
import datetime
import enum
import json
import os
import random
import subprocess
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


def _dicts():
    """Dicts in all forms that CPython stores them in."""
    class Plain:
        pass

    class Str(str):
        pass

    class Sub(dict):
        pass

    for n in (1, 2, 5, 6, 10, 11, 127, 128, 129, 300, 70_000):
        yield {"key %d" % i: i for i in range(n)}
        yield Sub({"key %d" % i: i for i in range(n)})
        # with entries deleted: the first, the last, some, all but one
        for keep in (lambda i: i, lambda i: i < n - 1, lambda i: i % 3, lambda i: i == n // 2):
            d = {"key %d" % i: i for i in range(n)}
            for i in range(n):
                if not keep(i):
                    del d["key %d" % i]
            yield d
            yield dict(d)
            yield {**d, "more": None}
    # keys that are not exactly str, which change the form of the table, and stay no longer
    yield {Str("a"): 1, "b": 2}
    d = {"a": 1, "b": 2, 3: 4}
    del d[3]
    yield d
    # attributes of instances share their keys, also in another order and with some missing
    for names in ("abc", "cab", "ab", "b", "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"):
        o = Plain()
        for name in names:
            setattr(o, name, name)
        yield vars(o)
        yield dict(vars(o))
        delattr(o, names[0])
        yield vars(o)
    # what loads builds, and dicts that were something else before
    yield from braced.loads(b'[{"a":1,"b":[2]},{"a":1,"b":[2]},{"a":1,"b":[2]},{"a":{"a":1,"b":{}}}]')
    for n in (1, 30, 31, 85, 86, 300):  # it has several ways to build them, depending on the size
        for _ in range(3):
            yield from braced.loads(json.dumps([{"key %d" % i: [i] for i in range(n)}] * 3))
    d = {"key %d" % i: i for i in range(100)}
    d.clear()
    yield d
    d["a"] = 1
    yield d
    del d["a"]
    yield d
    d = {"key %d" % i: i for i in range(100)}
    for i in range(100):
        del d["key %d" % i]
    yield d
    yield collections.OrderedDict(b=1, a=2)
    yield collections.defaultdict(int, a=1)
    yield vars(braced)["__builtins__"] and {k: None for k in vars(braced)}
    if sys.version_info >= (3, 15):
        yield frozendict(a=1, b=[2])  # noqa: F821
        yield frozendict()  # noqa: F821
        yield frozendict({1: 2})  # noqa: F821
        yield frozendict({"key %d" % i: [i] for i in range(70_000)})  # noqa: F821


def test_dicts_in_all_forms():
    for d in _dicts():
        for option in (0, braced.OPT_INDENT_2, braced.OPT_SORT_KEYS, braced.OPT_NON_STR_KEYS):
            if any(type(k) is not str for k in d) and option != braced.OPT_NON_STR_KEYS:
                with pytest.raises(braced.JSONEncodeError, match="^Dict key must be str$"):
                    dumps(d, option=option)
                continue
            style = {"indent": 2} if option == braced.OPT_INDENT_2 else {"separators": (",", ":")}
            # `json` does not know frozendict
            want = json.dumps(dict(d), ensure_ascii=False, sort_keys=option == braced.OPT_SORT_KEYS, **style).encode()
            assert dumps(d, option=option) == want
            if option != braced.OPT_INDENT_2:
                assert dumps([d, {"x": d, "y": 1}], option=option) == b"[" + want + b',{"x":' + want + b',"y":1}]'


def test_order_of_ordered_dicts():
    """As in orjson: the order of the dict itself, which `move_to_end` does not change."""
    d = collections.OrderedDict(a=1, b=2, c=3)
    d.move_to_end("a")
    assert dumps(d) == b'{"a":1,"b":2,"c":3}'


def test_dataclass_with_a_dict_of_its_own():
    """Usually the instances of a class share the keys of their dicts."""
    Data = dataclasses.make_dataclass("Data", ["a", "_b", "c"])
    d = Data(1, 2, 3)
    assert dumps(d) == b'{"a":1,"c":3}'
    d.__dict__ = {"_b": 0, "a": [1], "_x": 0, "c": {"d": d.c}, "_y": 0}
    for option in (0, braced.OPT_SORT_KEYS, braced.OPT_NON_STR_KEYS):
        assert dumps([d, d], option=option) == b'[{"a":[1],"c":{"d":3}},{"a":[1],"c":{"d":3}}]'


def test_dataclasses_with_shared_keys():
    """The dict of an instance has only values; keys and their order are somewhere else."""
    for n in (0, 1, 2, 5, 28, 29, 30, 31, 40):  # more than 30 are not shared
        names = [f"{'_' if i % 7 == 3 else ''}field{i}" for i in range(n)]
        Data = dataclasses.make_dataclass("Data", names)
        first = Data(*range(n))
        for change in ("nothing", "other order", "deleted", "added", "values", "general",
                       "again", "copied", "detached", "all private"):
            d = Data(*range(n))
            if change == "other order":
                d = Data.__new__(Data)
                for name in reversed(names):
                    setattr(d, name, [name])
            elif change == "deleted":
                for name in names[::3]:
                    delattr(d, name)
            elif change == "added":
                for i in range(3):
                    setattr(d, f"extra{i}", {"é": i})
                    setattr(d, f"_extra{i}", i)
            elif change == "values":
                for name in names:
                    setattr(d, name, vars(first))
            elif change == "general":
                vars(d)[1.5] = 1
                del vars(d)[1.5]
            elif change == "again":
                for name in names[::2]:
                    value = getattr(d, name)
                    delattr(d, name)
                    setattr(d, name, [value])
            elif change == "copied":
                d.__dict__ = vars(d).copy()
            elif change == "detached":
                values = vars(d)
                d = Data.__new__(Data)
                d.__dict__ = values
                del values
            elif change == "all private":
                for name in names:
                    delattr(d, name)
                    setattr(d, f"_{name}", 1)
            for option in (0, braced.OPT_NON_STR_KEYS, braced.OPT_INDENT_2, braced.OPT_STRICT_INTEGER,
                           braced.OPT_SORT_KEYS):
                def in_order(value):  # OPT_SORT_KEYS is for dicts only: fields keep their order
                    if option != braced.OPT_SORT_KEYS or not isinstance(value, dict):
                        return value
                    return {k: in_order(value[k]) for k in sorted(value)}

                def fields(instance):
                    return {k: in_order(v) for k, v in vars(instance).items() if not k.startswith("_")}

                style = {"indent": 2} if option == braced.OPT_INDENT_2 else {"separators": (",", ":")}
                for doc, like in ((d, fields(d)), ([d, first, vars(d)], [fields(d), fields(first), in_order(vars(d))])):
                    got = dumps(doc, option=option)
                    if option == braced.OPT_INDENT_2 and names and not fields(d):  # has a line for no fields
                        assert json.loads(got) == json.loads(json.dumps(like))
                    else:
                        assert got == json.dumps(like, ensure_ascii=False, **style).encode()


def classes_with_fields():
    """Dataclasses whose instances are written in different ways, with a function that makes an instance."""
    Plain = dataclasses.make_dataclass("Plain", ["a", "_b", "c"])
    Slots = dataclasses.make_dataclass("Slots", ["a", "_b", "c"], slots=True)
    Empty = dataclasses.make_dataclass("Empty", [], slots=True)

    @dataclasses.dataclass
    class Mixed:
        __slots__ = ("a", "c")
        a: object
        kind: typing.ClassVar[int] = 5
        given: dataclasses.InitVar[int]
        c: object

        def __post_init__(self, given):
            pass

    @dataclasses.dataclass
    class SlotsAndDict(Plain):
        __slots__ = ("d",)
        d: object

    @dataclasses.dataclass
    class Property:
        __slots__ = ("a", "c")
        a: object
        c: object

        @property
        def __dict__(self):
            if self.a == "no dict":
                raise AttributeError
            return {"a": 1, "_b": 2}

    @dataclasses.dataclass
    class Getattr:
        __slots__ = ("a", "c")
        a: object
        c: object

        def __getattr__(self, name):
            if name == "__dict__" and self.a == "no dict":
                return {"from": "getattr"}
            raise AttributeError(name)

    # Without `__slots__` in the class, the attribute `__dict__` decides.
    del Property.__slots__, Getattr.__slots__
    three = lambda cls: lambda v: cls(v, 2, v)
    two = lambda cls: lambda v: cls(v, v)
    return [
        three(Plain), three(Slots), lambda v: Empty(), three(Mixed), lambda v: SlotsAndDict(v, 2, v, v),
        two(Property), two(Getattr), three(dataclasses.make_dataclass("Other", ["a", "_b", "e"], slots=True)),
    ]  # fmt: skip


def test_what_is_known_about_a_class_is_not_used_for_another():
    """`dumps` remembers how it wrote the instances of a class. Alone in a call, nothing is remembered yet."""
    makers = classes_with_fields()
    values = [1, "no dict", None, *(make(1) for make in makers), [make("no dict") for make in makers]]
    r = random.Random(5)
    for n in (1, 2, 3, 5, 8):
        for _ in range(40):
            some = r.sample(makers, n)
            docs = [r.choice(some)(r.choice(values)) for _ in range(12)]
            assert dumps(docs) == b"[%s]" % b",".join(map(dumps, docs))
            kept = [dumps(d, option=braced.OPT_PASSTHROUGH_DATACLASS, default=lambda o: 7) for d in docs]
            assert dumps(docs, option=braced.OPT_PASSTHROUGH_DATACLASS, default=lambda o: 7) == b"[%s]" % b",".join(kept)
    assert [dumps(make(1)) for make in makers] == [
        b'{"a":1,"c":1}', b'{"a":1,"c":1}', b"{}", b'{"a":1,"c":1}', b'{"a":1,"c":1,"d":1}',
        b'{"a":1}', b'{"a":1,"c":1}', b'{"a":1,"e":1}',
    ]  # fmt: skip
    assert dumps([make("no dict") for make in makers[5:7]]) == b'[{"a":"no dict","c":"no dict"},{"from":"getattr"}]'


@pytest.mark.parametrize("slots", [False, True])
@pytest.mark.parametrize("where", ["class", "base"])
def test_class_that_changes_during_the_call(slots, where):
    other = dataclasses.fields(dataclasses.make_dataclass("O", ["b"]))[0]

    def remove(cls):
        del cls.__dataclass_fields__

    def by_field(cls):  # the fields decide as soon as the class itself has `__slots__`
        cls.__slots__ = ()
        cls.__dataclass_fields__ = {"b": other}

    def no_field(cls):
        cls.__slots__ = ()
        cls.__dataclass_fields__ = {"a": dataclasses.make_dataclass("O", [("a", typing.ClassVar[int])]).__dataclass_fields__["a"]}

    def with_dict(cls):
        if "__slots__" in vars(cls):
            del cls.__slots__
        cls.__getattribute__ = lambda self, name: {"new": 1} if name == "__dict__" else object.__getattribute__(self, name)

    for change in (remove, by_field, no_field, with_dict):
        for before in (1, 3):

            def make():
                Base = dataclasses.make_dataclass("Base", ["a", "b"], slots=slots)
                return Base if where == "class" else dataclasses.make_dataclass("Data", [], bases=(Base,), slots=slots)

            def default(o):
                if type(o) is object:
                    change(Data.__mro__[0 if where == "class" else 1])
                    return None
                return "default"

            Data = make()
            docs = [Data(1, 2) for _ in range(before)] + [object()] + [Data(1, 2), Data(3, 4)]
            got = json.loads(dumps(docs, default=default))
            # The class has changed by now, and a new call knows nothing about it.
            assert got[before + 1 :] == [json.loads(dumps(d, default=default)) for d in docs[before + 1 :]], change
            Data = make()
            docs = [Data(1, 2) for _ in range(before)]
            assert got[:before] == [json.loads(dumps(d, default=default)) for d in docs]


@pytest.mark.parametrize("error", [AttributeError, ValueError])
def test_dataclass_with_a_dict_that_cannot_be_read(error):
    def fail(self):
        raise error

    Data = dataclasses.make_dataclass("Data", ["a"], namespace={"__dict__": property(fail)})
    d = Data(1)
    assert dumps([d, 2, d, d]) == b'[{"a":1},2,{"a":1},{"a":1}]'


def test_dataclass_without_dict_whose_attribute_fails():
    """Like no `__dict__`, and nobody is told about the exception."""

    @dataclasses.dataclass
    class Data:
        __slots__ = ("a",)
        a: int

        @property
        def __dict__(self):
            calls.append(self.a)
            raise ValueError

    calls, reported = [], []
    hook, sys.unraisablehook = sys.unraisablehook, reported.append
    try:
        assert dumps([Data(1), Data(2)]) == b'[{"a":1},{"a":2}]'
    finally:
        sys.unraisablehook = hook
    assert (calls, reported) == ([1, 2], [])


@pytest.mark.parametrize("slots", [False, True])
def test_dataclass_that_becomes_an_enum(slots):
    """Another metaclass is the one change of a class that its version does not show."""

    class Meta(type):
        pass

    def make():
        ns = {"__annotations__": {"a": int, "value": int}, **({"__slots__": ("a", "value")} if slots else {})}
        return dataclasses.dataclass(Meta("Data", (), ns))

    def default(o):
        Data.__class__ = enum.EnumMeta
        return None

    Data = make()
    try:
        Data.__class__ = enum.EnumMeta
    except TypeError:
        pytest.skip("not possible in this Python version")
    Data = make()
    docs = [Data(1, 2), Data(3, 4), object(), Data(5, 6), Data(7, 8)]
    assert dumps(docs, default=default) == b'[{"a":1,"value":2},{"a":3,"value":4},null,6,8]'


def test_fields_that_differ_between_instances():
    """Only the class can say that an object is a dataclass instance, but the fields are looked up in the instance."""
    regular = dataclasses.make_dataclass("O", ["a"]).__dataclass_fields__["a"]
    other = dataclasses.make_dataclass("O", [("a", typing.ClassVar[int])]).__dataclass_fields__["a"]

    class Fields:
        def __get__(self, instance, owner):
            return {"a": instance.kind} if instance else {}

    @dataclasses.dataclass
    class Data:
        __slots__ = ("a", "kind")
        a: int
        kind: object

    Data.__dataclass_fields__ = Fields()
    docs = [Data(1, regular), Data(2, other), Data(3, regular), Data(4, regular), Data(5, other)]
    for some in (docs, docs[1:], docs[2:]):
        assert dumps(some) == b"[%s]" % b",".join(b"{}" if d.kind is other else b'{"a":%d}' % d.a for d in some)


def test_field_whose_type_changes_during_the_call():
    Data = dataclasses.make_dataclass("Data", ["a", "b"], slots=True)
    class_var = dataclasses.make_dataclass("O", [("a", typing.ClassVar[int])]).__dataclass_fields__["a"]._field_type

    def default(o):
        Data.__dataclass_fields__["a"]._field_type = class_var

    docs = [Data(1, 2), Data(1, 2), object(), Data(1, 2)]
    assert dumps(docs, default=default) == b'[{"a":1,"b":2},{"a":1,"b":2},null,{"b":2}]'


def test_class_that_changed_often():
    """CPython gives a class only a limited number of versions, and then none."""
    for slots in (False, True):
        Data = dataclasses.make_dataclass("Data", ["a"], slots=slots)
        d = Data(1)
        for i in range(3000):
            Data.x = i
            d.x
        assert dumps([d, d, d]) == b'[{"a":1},{"a":1},{"a":1}]'
        fields = Data.__dataclass_fields__
        del Data.__dataclass_fields__
        assert dumps([d, d], default=lambda o: 1) == b"[1,1]"
        Data.__dataclass_fields__ = fields
        docs = [d, d, object(), d]

        def default(o):
            if type(o) is object:
                del Data.__dataclass_fields__
            return 1

        assert dumps(docs, default=default) == b'[{"a":1},{"a":1},1,1]'


def test_class_that_changes_while_its_fields_are_looked_up():
    """The instance is still written as a dataclass, the next one is not."""

    @dataclasses.dataclass
    class Data:
        a: int

        @property
        def __dict__(self):
            if "__dataclass_fields__" in vars(Data):
                del Data.__dataclass_fields__
                self.a  # gives the changed class a version
            return {"b": 1}

    Data.a = 5
    d = Data.__new__(Data)
    assert dumps([d, d, d], default=lambda o: "default") == b'[{"b":1},"default","default"]'


@pytest.mark.parametrize("base,value,key", [(str, "k", b'"k"'), (int, 7, b'"7"')])
def test_dataclass_that_is_a_subclass_of_a_json_type(base, value, key):
    """With OPT_PASSTHROUGH_SUBCLASS an instance is a dataclass as a value, but a str or an int as a key."""

    @dataclasses.dataclass(eq=False)
    class Data(base):
        a: int = 1

        def __new__(cls, *args):
            return super().__new__(cls, value)

    d = Data()
    as_value, as_key = b'{"a":1}', b"{" + key + b":0}"
    for option in (braced.OPT_PASSTHROUGH_SUBCLASS, braced.OPT_PASSTHROUGH_SUBCLASS | braced.OPT_INDENT_2):
        for doc, parts in [([d, {d: 0}, d, {d: 0}], [as_value, as_key] * 2), ([{d: 0}, d, {d: 0}], [as_key, as_value, as_key])]:
            out = dumps(doc, option=option | braced.OPT_NON_STR_KEYS)
            assert json.loads(out) == json.loads(b"[" + b",".join(parts) + b"]")
    plain = json.dumps(value).encode()
    assert dumps([d, {d: 0}, d], option=braced.OPT_NON_STR_KEYS) == b"[" + b",".join([plain, as_key, plain]) + b"]"


def test_dicts_in_all_forms_without_private_structures():
    code = "import test_dumps_rs as t; t.test_dicts_in_all_forms(); t.test_dataclasses_with_shared_keys()"
    env = {**os.environ, "BRACED_SAFE_OBJECTS": "1", "PYTHONPATH": os.pathsep.join(sys.path)}
    subprocess.run([sys.executable, "-c", code], env=env, check=True)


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
