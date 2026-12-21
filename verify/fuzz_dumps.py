#!/usr/bin/env python3
"""Fuzzer for ``dumps``.

Objects:
  - lists and tuples that mix strings with runs of numbers, and deeply nested containers: what a
    wrong calculation of the output's size would show in
  - random trees; strings in every width, full of escapes, with lone surrogates; integers and floats
    at the limits of their types
  - datetime (also in the time zones of zoneinfo, pytz and dateutil), date, time, UUID; enums of every
    base type; dataclasses with a __dict__, with __slots__, with both, derived and nested; subclasses;
    Fragments at any depth; keys of every type that OPT_NON_STR_KEYS allows
  - NumPy arrays and scalars of every supported data type, shape and layout, if NumPy is installed
  - all options that the library has, alone and combined

A finding is
  - a crash, a report of a sanitizer, or no end
  - output that is not valid UTF-8 or JSON, that does not give the object back through ``json``, or
    that is different the second time
  - with ``--ref``: other bytes than those of the other library, or an object that only one accepts
"""

from __future__ import annotations

import dataclasses
import datetime
import enum
import json
import math
import random
import sys
import uuid
from pathlib import Path
from typing import Any, Sequence
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from verify._harness import (
    JsonObject,
    Finding,
    SuiteResult,
    Target,
    Worker,
    expected_roundtrip_value,
    suite_main,
    supervise,
    values_equal_exact,
    write_repro,
)

# ---------------------------------------------------------------------------
# Types other than those of JSON
# ---------------------------------------------------------------------------


class _SampleEnum(enum.Enum):
    A = 1
    B = "hello"
    C = [1, 2]


class _SampleIntEnum(enum.IntEnum):
    X = 42
    Y = -7


class _SampleStrEnum(str, enum.Enum):
    FOO = "foo"
    BAR = "bar\n\"\\"


@dataclasses.dataclass
class _SampleDC:
    a: int
    b: str
    _private: int = 99


@dataclasses.dataclass(slots=True)
class _SampleSlotsDC:
    x: float
    y: list[Any]


class _StrSub(str):
    pass


class _IntSub(int):
    pass


class _ListSub(list):
    pass


class _DictSub(dict):
    pass


class _SampleFlag(enum.Flag):
    R = 1
    W = 2
    X = 4


class _SampleIntFlag(enum.IntFlag):
    R = 1
    W = 2


class _SampleFloatEnum(float, enum.Enum):
    HALF = 0.5
    BIG = 1e300


class _SampleValueEnum(enum.Enum):
    """Members whose values are of other supported types."""

    DATE = datetime.date(2020, 1, 2)
    ID = uuid.UUID(int=7)
    PAIR = (1, "x")
    NONE = None
    OTHER = _SampleEnum.B


if sys.version_info >= (3, 11):
    class _SampleStrEnum2(enum.StrEnum):
        K = "key"
        E = "é"

    _STR_ENUMS: list[Any] = [_SampleStrEnum.FOO, _SampleStrEnum2.K, _SampleStrEnum2.E]
else:
    _STR_ENUMS = [_SampleStrEnum.FOO, _SampleStrEnum.BAR]

_ENUM_MEMBERS: list[Any] = [*_SampleEnum, *_SampleIntEnum, *_SampleStrEnum, *_SampleFlag, *_SampleIntFlag,
                            _SampleFlag.R | _SampleFlag.X, _SampleIntFlag.R | _SampleIntFlag.W, *_SampleFloatEnum,
                            *_SampleValueEnum, *_STR_ENUMS]


@dataclasses.dataclass(frozen=True)
class _FrozenDC:
    a: Any
    b: Any = 2


@dataclasses.dataclass
class _ChildDC(_SampleDC):
    c: Any = None


@dataclasses.dataclass
class _SlotsAndDictDC:
    """Its fields decide what is written, not its `__dict__`."""

    __slots__ = ("a", "b", "__dict__")
    a: Any
    b: Any


@dataclasses.dataclass
class _OuterDC:
    inner: Any
    items: list[Any]
    _skipped: int = 0


@dataclasses.dataclass
class _FragmentSpec:
    """Stands for a Fragment, which every library has its own class for."""

    content: Any


# ---------------------------------------------------------------------------
# Values at the limits
# ---------------------------------------------------------------------------

INT_BOUNDARIES: list[int] = [
    0,
    1,
    -1,
    9,
    10,
    -10,
    127,
    128,
    -128,
    -129,
    255,
    256,
    32767,
    32768,
    -32768,
    -32769,
    65535,
    65536,
    (1 << 31) - 1,
    1 << 31,
    -(1 << 31),
    -(1 << 31) - 1,
    (1 << 32) - 1,
    1 << 32,
    (1 << 53) - 1,
    1 << 53,
    (1 << 53) + 1,
    -((1 << 53) - 1),
    -(1 << 53),
    -(1 << 53) - 1,
    (1 << 63) - 1,
    1 << 63,
    -(1 << 63),
    -(1 << 63) - 1,
    (1 << 64) - 1,
    1 << 64,
    10**18,
    -10**18,
    10**19,
    10**25,
    -10**25,
]

FLOAT_BOUNDARIES: list[float] = [
    0.0,
    -0.0,
    1.0,
    -1.0,
    0.1,
    0.2,
    0.3,
    1.0 / 3.0,
    math.pi,
    -math.e,
    5e-324,
    -5e-324,
    2.225073858507201e-308,  # max subnormal
    sys.float_info.min,
    -sys.float_info.min,
    sys.float_info.max,
    -sys.float_info.max,
    -1.2345678901234567e-308,
    1.7976931348623155e308,
    1e20,
    -1e-20,
    float("nan"),
    float("inf"),
    float("-inf"),
]

ESCAPE_CHARS = ['"', "\\", "\x00", "\x01", "\x08", "\x0c", "\n", "\r", "\t", "\x1f"]
UCS1_CHARS = ["é", "ü", "ÿ", "\xa0", "ß", "ñ", "ç"]
UCS2_CHARS = ["€", "中", "日", "α", "Ω", "\u2028", "\u2029", "\uffff"]
UCS4_CHARS = ["🚀", "𝄞", "😀", "𐐷", "\U0010ffff"]
SURROGATE_CHARS = ["\ud800", "\udbff", "\udc00", "\udfff"]


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------


def gen_string(rng: random.Random, *, max_len: int = 128, allow_surrogate: bool = False) -> str:
    kind = rng.choice(
        [
            "empty",
            "short_ascii",
            "simd_boundary",
            "escape_dense",
            "ucs1",
            "ucs2",
            "ucs4",
            "mixed_unicode",
            "long_ascii",
            "long_escape",
        ]
    )
    if allow_surrogate and rng.random() < 0.08:
        prefix = "a" * rng.randint(0, 20)
        suffix = "b" * rng.randint(0, 20)
        return prefix + rng.choice(SURROGATE_CHARS) + suffix

    if kind == "empty":
        return ""
    if kind == "short_ascii":
        n = rng.randint(1, min(15, max_len))
        return "".join(rng.choices("abcdefghijklmnopqrstuvwxyz0123456789_-/", k=n))
    if kind == "simd_boundary":
        n = rng.choice([1, 7, 8, 15, 16, 17, 31, 32, 33, 47, 48, 63, 64, 65])
        n = min(n, max_len)
        base = list("a" * n)
        if n > 0 and rng.random() < 0.6:
            pos = rng.choice([0, n - 1, n // 2, min(15, n - 1), min(16, n - 1)])
            base[pos] = rng.choice(ESCAPE_CHARS + UCS1_CHARS[:2] + UCS2_CHARS[:2])
        return "".join(base)
    if kind == "escape_dense":
        n = rng.randint(1, min(64, max_len))
        return "".join(rng.choices(ESCAPE_CHARS, k=n))
    if kind == "ucs1":
        n = rng.randint(1, min(48, max_len))
        return "".join(rng.choices(UCS1_CHARS + ["a", "b"], k=n))
    if kind == "ucs2":
        n = rng.randint(1, min(48, max_len))
        return "".join(rng.choices(UCS2_CHARS + ["a", "\n"], k=n))
    if kind == "ucs4":
        n = rng.randint(1, min(32, max_len))
        return "".join(rng.choices(UCS4_CHARS + ["a", '"'], k=n))
    if kind == "mixed_unicode":
        n = rng.randint(1, min(64, max_len))
        pool = ["a", "z"] + ESCAPE_CHARS[:4] + UCS1_CHARS[:3] + UCS2_CHARS[:3] + UCS4_CHARS[:2]
        return "".join(rng.choices(pool, k=n))
    if kind == "long_ascii":
        n = rng.randint(128, max(256, max_len))
        ch = rng.choice(["a", "x", "0"])
        return ch * n
    # long_escape
    n = rng.randint(64, max(128, max_len))
    ch = rng.choice(ESCAPE_CHARS)
    return ch * n


def gen_scalar(rng: random.Random, *, allow_surrogate: bool = False) -> Any:
    r = rng.random()
    if r < 0.25:
        return rng.choice(INT_BOUNDARIES) if rng.random() < 0.6 else rng.randint(-(1 << 62), 1 << 62)
    if r < 0.45:
        if rng.random() < 0.6:
            return rng.choice(FLOAT_BOUNDARIES)
        return rng.uniform(-1e100, 1e100)
    if r < 0.70:
        return gen_string(rng, max_len=128, allow_surrogate=allow_surrogate)
    if r < 0.85:
        return rng.choice([True, False])
    return None


def gen_random_tree(rng: random.Random, depth: int = 0, max_depth: int = 5) -> Any:
    if depth >= max_depth or rng.random() < 0.35:
        return gen_scalar(rng, allow_surrogate=(rng.random() < 0.05))
    kind = rng.choice(["list", "tuple", "dict"])
    n = rng.randint(0, 6)
    if kind == "list":
        return [gen_random_tree(rng, depth + 1, max_depth) for _ in range(n)]
    if kind == "tuple":
        return tuple(gen_random_tree(rng, depth + 1, max_depth) for _ in range(n))
    return {
        gen_string(rng, max_len=48, allow_surrogate=(rng.random() < 0.02)): gen_random_tree(
            rng, depth + 1, max_depth
        )
        for _ in range(n)
    }


def gen_mixed_sequence(rng: random.Random) -> Any:
    """Strings of many lengths and densities of escapes, then a run of numbers: whatever is reserved
    for the numbers must not be used up by the strings (as in CVE-2026-111186)."""
    use_tuple = rng.random() < 0.35
    n_strings = rng.choice([1, 2, 3, 5, 10, 20, rng.randint(1, 30)])
    n_nums = rng.choice([16, 64, 128, 256, 512, 1024, rng.randint(32, 1500)])

    items: list[Any] = []
    # Choose a string profile (plain, escape-dense, or mixed Unicode)
    str_profile = rng.choice(["escape_dense", "plain_long", "mixed", "short_many"])
    for _ in range(n_strings):
        if str_profile == "escape_dense":
            slen = rng.choice([64, 128, 256, 512, 700, 1000, 2000, rng.randint(50, 4000)])
            ch = rng.choice(["\x00", "\x01", "\x1f", '"', "\\", "\n"])
            items.append(ch * slen)
        elif str_profile == "plain_long":
            slen = rng.choice([256, 512, 1000, 2000, 3800, 4096, 8000, rng.randint(100, 8000)])
            items.append("a" * slen)
        elif str_profile == "short_many":
            items.append(gen_string(rng, max_len=256))
        else:
            items.append(gen_string(rng, max_len=2048))

    num_profile = rng.choice(["big_int", "wide_float", "mixed_scalars", "small_int"])
    for _ in range(n_nums):
        if num_profile == "big_int":
            items.append(rng.choice([-(1 << 63), (1 << 63) - 1, (1 << 64) - 1, -1234567890123456789]))
        elif num_profile == "wide_float":
            items.append(rng.choice([-1.2345678901234567e-308, 1.7976931348623157e308, -5e-324, 1.0 / 3.0]))
        elif num_profile == "small_int":
            items.append(rng.randint(-1000, 1000))
        else:
            items.append(rng.choice([-(1 << 63), -1.2345678901234567e-308, True, False, None, 0]))

    if rng.random() < 0.25:
        rng.shuffle(items)

    seq: Any = tuple(items) if use_tuple else items
    if rng.random() < 0.2:
        return {"k": seq}
    return seq


def gen_deep_nested(rng: random.Random) -> tuple[str, Any]:
    """Containers nested up to and beyond the limit, some with a neighbour at each level or a list in
    front: the closing brackets need room as well (as in CVE-2026-120506)."""
    container = rng.choice(["list", "list", "tuple", "dict", "mixed"])
    if container == "list":
        regime = rng.choice(["near_limit", "near_limit", "near_limit", "above_limit", "moderate"])
    elif container == "tuple":
        regime = rng.choice(["near_limit", "above_limit", "very_deep", "very_deep"])
    else:
        regime = rng.choice(["moderate", "near_limit", "above_limit"])

    if regime == "moderate":
        depth = rng.randint(10, 80)
    elif regime == "near_limit":
        depth = rng.randint(200, 253)
    elif regime == "above_limit":
        depth = rng.randint(254, 400)
    else:
        depth = rng.choice([500, 1000, 2000, 3000, rng.randint(400, 3500)])
    depth = min(depth, 3500)

    inner_kind = rng.choice(["empty", "int", "short_str", "escape_str", "short_list", "str_list", "str_list"])
    if inner_kind == "empty":
        cur: Any = [] if container != "tuple" else ()
    elif inner_kind == "int":
        cur = rng.choice([0, 1, -(1 << 63)])
    elif inner_kind == "short_str":
        cur = "a" * rng.randint(0, 64)
    elif inner_kind == "escape_str":
        slen = rng.choice([4, 16, 64, 300, 650])
        cur = rng.choice(["\x00", '"', "\\"]) * slen
    elif inner_kind == "str_list":
        # Leaf list of short/escaped strings whose total serialized size can land near
        # any power-of-2 capacity boundary just before closing brackets are written.
        ch = rng.choice(["a", "\x00", '"'])
        slen = rng.randint(4, 36)
        k = rng.choice([rng.randint(8, 35), rng.randint(15, 60), rng.randint(40, 200)])
        cur = [ch * slen] * k
    else:
        cur = [1, 2, 3]

    # Optionally include a sibling element at each level (cons-cell shape)
    # so opening depth levels organically fills buffer capacity before closing.
    use_sibling = container in ("list", "tuple") and rng.random() < 0.55
    sib_val: Any = None
    if use_sibling:
        sib_kind = rng.choice(["str", "int", "float"])
        if sib_kind == "str":
            sib_val = "a" * rng.randint(1, 32)
        elif sib_kind == "int":
            sib_val = rng.choice([0, 1234567890, -(1 << 62)])
        else:
            sib_val = -1.2345678901234567e-308

    for i in range(depth):
        c = container
        if c == "mixed":
            c = ("list", "tuple", "dict")[i % 3]
        if c == "list":
            cur = [sib_val, cur] if use_sibling else [cur]
        elif c == "tuple":
            cur = (sib_val, cur) if use_sibling else (cur,)
        else:
            cur = {"a": cur}

    # Optionally prepend a run of short siblings before the nested chain
    if not use_sibling and rng.random() < 0.45:
        n_pad = rng.choice([32, 64, 128, 200, 300, 500, rng.randint(10, 600)])
        pad_item = "a" * rng.randint(1, 24)
        if container == "tuple":
            return f"deep_nest_{container}", tuple([pad_item] * n_pad + [cur])
        return f"deep_nest_{container}", [pad_item] * n_pad + [cur]
    return f"deep_nest_{container}", cur


def gen_extended_types(rng: random.Random) -> Any:
    us_bucket = rng.choice(
        [
            0,
            rng.randint(1, 9),
            rng.randint(10, 99),
            rng.randint(100, 999),
            rng.randint(1000, 9999),
            rng.randint(10000, 99999),
            rng.randint(100000, 999999),
        ]
    )
    tz = rng.choice(
        [
            None,
            datetime.timezone.utc,
            datetime.timezone(datetime.timedelta(hours=5, minutes=30)),
            datetime.timezone(datetime.timedelta(hours=-4)),
            ZoneInfo("America/New_York"),
        ]
    )
    year = rng.choice([1, 1970, 2000, 2026, 9999])
    dt = datetime.datetime(year, rng.randint(1, 12), rng.randint(1, 28), 12, 34, 56, us_bucket, tzinfo=tz)
    d = datetime.date(year, rng.randint(1, 12), rng.randint(1, 28))
    t = datetime.time(rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59), us_bucket)
    u = rng.choice(
        [
            uuid.UUID(int=0),
            uuid.UUID(int=(1 << 128) - 1),
            uuid.UUID(int=rng.getrandbits(128)),
        ]
    )

    choice = rng.choice(
        [
            "dt",
            "dt_zones",
            "date",
            "time",
            "uuid",
            "enum",
            "dataclass",
            "slots_dc",
            "dataclass_forms",
            "subclasses",
            "fragment",
            "nested_fragments",
            "non_str_keys",
            "keys_of_every_type",
            "bundle",
        ]
    )
    if choice == "dt":
        return dt
    if choice == "dt_zones":
        return gen_zoned_datetimes(rng)
    if choice == "dataclass_forms":
        return gen_dataclass_forms(rng)
    if choice == "nested_fragments":
        return gen_nested_fragments(rng)
    if choice == "keys_of_every_type":
        return gen_keys_of_every_type(rng, dt, d, t, u)
    if choice == "date":
        return d
    if choice == "time":
        return t
    if choice == "uuid":
        return u
    if choice == "enum":
        return rng.choice(_ENUM_MEMBERS) if rng.random() < 0.5 else rng.sample(_ENUM_MEMBERS, rng.randint(1, 8))
    if choice == "dataclass":
        return _SampleDC(a=rng.choice(INT_BOUNDARIES[:15]), b=gen_string(rng, max_len=64))
    if choice == "slots_dc":
        return _SampleSlotsDC(x=rng.choice(FLOAT_BOUNDARIES[:10]), y=[1, "two", None])
    if choice == "subclasses":
        return {
            _StrSub("k"): [
                _StrSub(gen_string(rng, max_len=32)),
                _IntSub(rng.randint(-1000, 1000)),
                _ListSub([1, 2]),
                _DictSub({"z": 3}),
            ]
        }
    if choice == "fragment":
        frag_val = rng.choice([b'{"raw":1}', '{"raw":2}', b"[]", b"123", 42])
        return {"f": _FragmentSpec(frag_val)}
    if choice == "non_str_keys":
        return {
            1: "int",
            True: "bool",
            None: "none",
            u: "uuid",
            d: "date",
            _SampleIntEnum.Y: "enum",
        }
    return {
        "dt": dt,
        "d": d,
        "t": t,
        "u": u,
        "e": _SampleStrEnum.FOO,
        "dc": _SampleDC(1, "x"),
        "sdc": _SampleSlotsDC(1.5, [True]),
    }


def _third_party_zones() -> list[Any]:
    """Time zones of pytz and dateutil, the libraries that the group `test` installs, if they are there."""
    zones: list[Any] = []
    try:
        import pytz

        zones += [("pytz", pytz.timezone(name)) for name in ("Europe/Madrid", "Asia/Kolkata", "America/St_Johns")]
    except ImportError:
        pass
    try:
        from dateutil import tz as dateutil_tz

        zones += [("dateutil", dateutil_tz.gettz(name)) for name in ("Europe/Madrid", "Australia/Lord_Howe")]
        zones += [("dateutil", dateutil_tz.tzutc()), ("dateutil", dateutil_tz.tzoffset(None, -9000))]
    except ImportError:
        pass
    return zones


_ZONES = _third_party_zones()


def gen_zoned_datetimes(rng: random.Random) -> Any:
    """Datetimes in the time zones of zoneinfo, pytz and dateutil, years from 1970 on: these zones have offsets of whole
    minutes there."""
    out = []
    for _ in range(rng.randint(1, 6)):
        naive = datetime.datetime(rng.randint(1970, 2100), rng.randint(1, 12), rng.randint(1, 28), rng.randint(0, 23),
                                  rng.randint(0, 59), rng.randint(0, 59), rng.choice([0, rng.randint(1, 999999)]))
        r = rng.random()
        if _ZONES and r < 0.5:
            kind, zone = rng.choice(_ZONES)
            out.append(zone.localize(naive) if kind == "pytz" else naive.replace(tzinfo=zone))
        elif r < 0.8:
            out.append(naive.replace(tzinfo=ZoneInfo(rng.choice(["Europe/Madrid", "Asia/Kathmandu", "UTC"]))))
        else:
            minutes = rng.randint(-23 * 60 - 59, 23 * 60 + 59)
            out.append(naive.replace(tzinfo=datetime.timezone(datetime.timedelta(minutes=minutes))))
    return out if rng.random() < 0.7 else {"at": out, "first": out[0]}


def gen_dataclass_forms(rng: random.Random) -> Any:
    """Dataclasses with a `__dict__`, with `__slots__`, with both, frozen, derived and nested; some instances with
    attributes that are not fields, or without one of their fields."""
    out: list[Any] = []
    for _ in range(rng.randint(1, 5)):
        kind = rng.choice(["dict", "extra", "deleted", "frozen", "child", "slots", "slots_and_dict", "nested"])
        if kind == "dict":
            out.append(_SampleDC(rng.randint(-5, 5), gen_string(rng, max_len=16)))
        elif kind == "extra":
            o = _SampleDC(1, "x")
            o.extra = gen_scalar(rng)  # type: ignore[attr-defined]
            o._private_extra = 5  # type: ignore[attr-defined]
            out.append(o)
        elif kind == "deleted":
            o = _ChildDC(1, "x", c=[1])
            del o.b
            out.append(o)
        elif kind == "frozen":
            out.append(_FrozenDC(gen_scalar(rng)))
        elif kind == "child":
            out.append(_ChildDC(2, "y", c={"k": _FrozenDC(None)}))
        elif kind == "slots":
            out.append(_SampleSlotsDC(rng.choice(FLOAT_BOUNDARIES[:10]), [None]))
        elif kind == "slots_and_dict":
            o = _SlotsAndDictDC(rng.choice(_ENUM_MEMBERS), "b")
            o.not_a_field = 1  # type: ignore[attr-defined]
            out.append(o)
        else:
            out.append(_OuterDC(_SampleSlotsDC(1.5, [_SampleDC(3, "z")]), [_FrozenDC(1), {"d": _SampleDC(4, "w")}]))
    return out if rng.random() < 0.6 else {"dcs": out}


def gen_nested_fragments(rng: random.Random) -> Any:
    """Fragments at several depths, next to other values, as the only value of a container, and in a row."""
    contents = [b'{"raw":1,"b":[1,2]}', '{"z":"é"}', b"[]", b"123", "null", b'"text"', b"[[1],[2,{\"a\":{}}]]"]

    def node(depth: int) -> Any:
        if depth > 3 or rng.random() < 0.4:
            return _FragmentSpec(rng.choice(contents))
        if rng.random() < 0.5:
            return [node(depth + 1) for _ in range(rng.randint(1, 4))]
        return {f"k{i}": node(depth + 1) for i in range(rng.randint(1, 4))}

    return [node(0) for _ in range(rng.randint(1, 3))]


def gen_keys_of_every_type(rng: random.Random, dt: Any, d: Any, t: Any, u: Any) -> Any:
    """Dicts whose keys are of every type that OPT_NON_STR_KEYS allows, some of which give the same text; meant to be
    sorted as well. Floats other than the non-finite ones get a dict of their own, as their text is not checked."""
    pool: list[Any] = [
        "", "a", "é", "日本", "\U0001f600", "null", "true", "1", "2020-01-02",
        None, True, False, 0, 1, -1, 10, 2**53, (1 << 64) - 1, -(1 << 63),
        float("nan"), float("inf"), float("-inf"),
        dt, d, t, u, datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
        datetime.datetime(2020, 1, 2, tzinfo=datetime.timezone(datetime.timedelta(hours=-3, minutes=-30))),
        _SampleIntEnum.X, _SampleStrEnum.FOO, _SampleEnum.A, _SampleEnum.B, _SampleIntFlag.W, _SampleValueEnum.DATE,
        *_STR_ENUMS, _StrSub("sub"), _IntSub(7),
    ]
    if rng.random() < 0.15:
        return {rng.choice([0.5, -0.0, 1e20, 1e-7, 0.1, 123.456]): i for i in range(rng.randint(1, 6))}
    keys = rng.sample(pool, rng.randint(1, len(pool)))
    return {k: rng.choice([i, [i], {"n": i}]) for i, k in enumerate(keys)}


try:
    import numpy as np
except ImportError:
    np = None

# The numbers of some options in orjson, which braced has as well (tests/test_module.py). The adapter of the standard
# library does not know them.
NON_STR_KEYS, NUMPY_OPTION, SORT_KEYS, STRICT_INTEGER = 4, 16, 32, 64

_INT_DTYPES = ["int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64"]
_DATETIME_UNITS = ["Y", "M", "W", "D", "h", "m", "s", "ms", "us", "ns"]


def _numpy_values(rng: random.Random, dtype: str, n: int) -> Any:
    if dtype == "bool":
        return np.array([rng.random() < 0.5 for _ in range(n)], dtype=bool)
    if dtype in _INT_DTYPES:
        info = np.iinfo(dtype)
        edges = [int(info.min), int(info.max), 0, 1, -1 if info.min < 0 else 2]
        return np.array([rng.choice(edges) if rng.random() < 0.3 else rng.randint(int(info.min), int(info.max))
                         for _ in range(n)], dtype=dtype)
    if dtype.startswith("float"):
        pool = FLOAT_BOUNDARIES + [rng.uniform(-1e6, 1e6) for _ in range(4)] + [rng.random() for _ in range(4)]
        with np.errstate(over="ignore"):
            return np.array([rng.choice(pool) for _ in range(n)], dtype=dtype)
    # datetime64 in the plain units, from 1970 to 2200; tests/test_dumps_numpy.py has multiples, NaT and the limits
    unit = dtype
    seconds = [rng.randint(0, 7258118400) for _ in range(n)]
    return np.array([np.datetime64(s, "s") for s in seconds]).astype(f"datetime64[{unit}]")


def gen_numpy(rng: random.Random) -> Any:
    """Arrays and scalars of every supported data type, of one to three dimensions, without elements, in other
    layouts, and among other values."""
    dtype = rng.choice(_INT_DTYPES + ["float16", "float32", "float64", "bool"] + _DATETIME_UNITS)
    kind = rng.choice(["1d", "2d", "3d", "empty", "scalars", "layouts", "among_others"])
    if kind == "1d":
        return _numpy_values(rng, dtype, rng.randint(1, 300))
    if kind == "2d":
        a, b = rng.randint(1, 20), rng.randint(1, 20)
        return _numpy_values(rng, dtype, a * b).reshape(a, b)
    if kind == "3d":
        a, b, c = rng.randint(1, 5), rng.randint(1, 5), rng.randint(1, 5)
        return _numpy_values(rng, dtype, a * b * c).reshape(a, b, c)
    if kind == "empty":
        return _numpy_values(rng, dtype, 0).reshape(rng.choice([(0,), (3, 0), (0, 3), (2, 0, 4), (2, 3, 0)]))
    if kind == "scalars":
        return [x for x in _numpy_values(rng, dtype, rng.randint(1, 12))]
    if kind == "layouts":
        a = _numpy_values(rng, dtype, 24).reshape(4, 6)
        # Only the first is C contiguous; the others go to `default`, an error here
        return rng.choice([a[1:3], a.T, a[:, ::2], a[::-1], np.asfortranarray(a)])
    return {"array": _numpy_values(rng, dtype, rng.randint(1, 8)), "list": [1, "x", None],
            "nested": [_numpy_values(rng, dtype, 2), {"s": _numpy_values(rng, dtype, 1)[0]}]}


def gen_numeric_and_str_edges(rng: random.Random) -> Any:
    mode = rng.choice(["ints", "floats", "strs", "keys"])
    if mode == "ints":
        return [rng.choice(INT_BOUNDARIES) for _ in range(rng.randint(1, 64))]
    if mode == "floats":
        return [rng.choice(FLOAT_BOUNDARIES) for _ in range(rng.randint(1, 64))]
    if mode == "strs":
        return [gen_string(rng, max_len=256, allow_surrogate=(rng.random() < 0.1)) for _ in range(rng.randint(1, 32))]
    return {gen_string(rng, max_len=96): i for i in range(rng.randint(1, 64))}


def gen_wide_container(rng: random.Random) -> Any:
    kind = rng.choice(["dict", "list", "tuple"])
    n = rng.randint(50, 400)
    if kind == "dict":
        return {f"key_{i}_{rng.randint(0, 999)}": gen_scalar(rng) for i in range(n)}
    if kind == "list":
        return [gen_scalar(rng) for _ in range(n)]
    return tuple(gen_scalar(rng) for _ in range(n))


def pick_option_mask(rng: random.Random, opt_values: Sequence[int], prefer_compact: bool = False) -> int:
    if not opt_values:
        return 0
    if prefer_compact and rng.random() < 0.72:
        return 0
    if rng.random() < 0.35:
        return 0
    mask = 0
    k = rng.randint(1, min(4, len(opt_values)))
    for v in rng.sample(opt_values, k):
        mask |= v
    return mask


def materialize_fragments(obj: Any, frag_cls: Any, family: str = "", contents: dict[int, Any] | None = None) -> Any:
    """Put Fragments of the library in the place of each _FragmentSpec. `contents` gets the content of each by `id`,
    since orjson's Fragment does not show it."""
    if family and family != "extended_types":
        return obj
    if isinstance(obj, _FragmentSpec):
        if frag_cls is None:
            return obj  # json raises TypeError
        fragment = frag_cls(obj.content)
        if contents is not None:
            contents[id(fragment)] = obj.content
        return fragment
    if type(obj) is list:
        return [materialize_fragments(x, frag_cls, "", contents) for x in obj]
    if type(obj) is tuple:
        return tuple(materialize_fragments(x, frag_cls, "", contents) for x in obj)
    if type(obj) is dict:
        return {k: materialize_fragments(v, frag_cls, "", contents) for k, v in obj.items()}
    return obj


def generate_case(
    seed: int,
    case_id: int,
    opt_values: Sequence[int],
) -> tuple[str, Any, int]:
    """(family, object, options) of one case."""
    rng = random.Random(((seed & 0xFFFFFFFF) << 32) ^ case_id ^ 0x517CC1B727220A95)
    bucket = case_id % 20
    if bucket in (0, 1, 2, 3, 4):
        family = "mixed_seq"
        obj = gen_mixed_sequence(rng)
        opt = pick_option_mask(rng, opt_values, prefer_compact=True)
    elif bucket in (5, 6, 7, 8):
        family, obj = gen_deep_nested(rng)
        opt = pick_option_mask(rng, opt_values, prefer_compact=True)
    elif bucket in (9, 10, 11, 12):
        family = "random_tree"
        obj = gen_random_tree(rng, max_depth=rng.randint(2, 6))
        opt = pick_option_mask(rng, opt_values)
    elif bucket in (13, 14, 15):
        family = "numeric_str_edges"
        obj = gen_numeric_and_str_edges(rng)
        opt = pick_option_mask(rng, opt_values)
    elif bucket == 18 and np is not None:
        family = "numpy"
        obj = gen_numpy(rng)
        opt = pick_option_mask(rng, opt_values)
        # Without the option they all go to `default`. braced limits NumPy integers with OPT_STRICT_INTEGER
        # and orjson does not, as docs/compatibility.md says.
        if NUMPY_OPTION in opt_values:
            if rng.random() < 0.9:
                opt |= NUMPY_OPTION
            opt &= ~STRICT_INTEGER
    elif bucket in (16, 17, 18):
        family = "extended_types"
        obj = gen_extended_types(rng)
        opt = pick_option_mask(rng, opt_values)
        # Only for libraries with the interface of orjson: the adapter of `json` has other numbers.
        if type(obj) is dict and any(type(k) is not str for k in obj) and NUMPY_OPTION in opt_values:
            if rng.random() < 0.8:
                opt |= NON_STR_KEYS
            if rng.random() < 0.5:
                opt |= SORT_KEYS
    else:
        family = "wide_container"
        obj = gen_wide_container(rng)
        opt = pick_option_mask(rng, opt_values)
    return family, obj, opt


# ---------------------------------------------------------------------------
# Running them
# ---------------------------------------------------------------------------


def _has_time(obj: Any) -> bool:
    """Whether there is a `datetime.time` in `obj`, also as a key."""
    if type(obj) is dict:
        return any(_has_time(k) or _has_time(v) for k, v in obj.items())
    if type(obj) in (list, tuple):
        return any(_has_time(v) for v in obj)
    return type(obj) is datetime.time


def _has_repeated_keys(out: bytes) -> bool:
    """Whether an object in the output has a key twice."""
    repeated = False

    def pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal repeated
        repeated = repeated or len({k for k, _ in pairs}) != len(pairs)
        return dict(pairs)

    json.loads(out, object_pairs_hook=pairs_hook)
    return repeated


def _too_deep(obj: Any) -> bool:
    """More levels than `dumps` accepts (docs/compatibility.md)."""
    level = [obj]
    for _ in range(254):
        level = [x for c in level if type(c) in (list, tuple, dict)
                 for x in (c.values() if type(c) is dict else c) if type(x) in (list, tuple, dict)]
        if not level:
            return False
    return True


def check_output(w: Worker, family: str, obj: Any, opt: int, out: Any,
                 fragments: dict[int, Any] | None = None) -> tuple[str, str] | None:
    """(reason, detail) if the output is wrong on its own."""
    if type(out) is not bytes:
        return "no_bytes", f"a {type(out).__name__}"
    # With the first result alive, a write outside of it would hit something that is used here.
    if family == "mixed_seq" or family.startswith("deep_nest"):
        again = w.lib.dumps(obj, option=opt)
        if out != again:
            return "differs_the_second_time", f"{len(out)} and {len(again)} bytes"
    if out.endswith(b"\n") != bool(opt & w.lib.opt("OPT_APPEND_NEWLINE")):
        return "wrong_newline", f"{out[-20:]!r}"
    try:
        parsed = json.loads(out.decode("utf-8"), object_pairs_hook=JsonObject)
    except Exception as exc:
        return "invalid_json", f"{type(exc).__name__}: {exc}; output {out[:200]!r}"
    known, expected = expected_roundtrip_value(obj, w.lib, opt, fragments=fragments)
    if known:
        ok, diff = values_equal_exact(parsed, expected)
        if not ok:
            return "other_value", f"{diff}; output {out[:200]!r}"
    return None


def work(w: Worker) -> None:
    opt_values = tuple(w.lib.options.values())
    for cid in w.cases():
        family, raw_obj, opt = generate_case(w.seed, cid, opt_values)
        fragments: dict[int, Any] = {}
        obj = materialize_fragments(raw_obj, w.lib.Fragment, family, fragments)
        w.mark(f"{family}:lib")
        out = b""
        error: Exception | None = None
        try:
            out = w.lib.dumps(obj, option=opt)
        except Exception as exc:
            error = exc
        else:
            w.accepted += 1
            wrong = check_output(w, family, obj, opt, out, fragments)
            if wrong:
                w.report(family, *wrong)
                continue

        if family.startswith("deep_nest") and not w.lib.is_stdlib and _too_deep(obj):
            if error is None:
                w.report(family, "accepts_any_depth", f"{len(out)} bytes")
            continue
        # isoformat() has the answer for a time, so it needs no second opinion.
        if w.ref is None or family == "extended_types" and _has_time(raw_obj):
            continue
        names = [name for name, bit in w.lib.options.items() if opt & bit]
        if any(name not in w.ref.options for name in names):
            continue
        # The order of sorted keys that are the same text is defined by braced only (docs/compatibility.md).
        if error is None and "OPT_SORT_KEYS" in names and _has_repeated_keys(out):
            continue
        ref_obj = materialize_fragments(raw_obj, w.ref.Fragment, family)
        ref_opt = sum(w.ref.options[name] for name in names)
        ref_out = b""
        ref_error: Exception | None = None
        w.mark(f"{family}:ref")
        try:
            ref_out = w.ref.dumps(ref_obj, option=ref_opt)
        except Exception as exc:
            ref_error = exc
        w.compared += 1
        if (error is None) != (ref_error is None):
            w.report(family, "ref_accepts_other_input", f"{error!r}, reference: {ref_error!r}, options {names}")
        elif out != ref_out:
            at = next((i for i, (x, y) in enumerate(zip(out, ref_out)) if x != y), min(len(out), len(ref_out)))
            near = slice(max(0, at - 40), at + 40)
            w.report(family, "ref_output_differs", f"at byte {at}: {out[near]!r}, reference: {ref_out[near]!r}")


# ---------------------------------------------------------------------------
# Smaller objects with the same effect
# ---------------------------------------------------------------------------


def _obj_to_compact_expr(obj: Any) -> str | None:
    """Short Python source for an object, or None."""
    # Exact types: the repr of a subclass, an enum member or a NumPy scalar is no literal of the object
    if type(obj) in (int, float, bool) or obj is None:
        if type(obj) is float and (math.isnan(obj) or math.isinf(obj)):
            return f"float({str(obj)!r})"
        return repr(obj)
    if type(obj) is str:
        # Detect run-length repetition for compact readable reproducers
        if len(obj) >= 16 and obj == obj[0] * len(obj):
            return f"{obj[0]!r} * {len(obj)}"
        return repr(obj)
    if type(obj) is list:
        # Check for deeply nested single-element lists
        depth = 0
        cur: Any = obj
        while type(cur) is list and len(cur) == 1:
            depth += 1
            cur = cur[0]
        if depth >= 10:
            inner = _obj_to_compact_expr(cur)
            if inner is not None:
                return f"functools.reduce(lambda a, _: [a], range({depth}), {inner})"
        # Check for deeply nested cons-cell lists [sib, [sib, ...]]
        if len(obj) == 2 and type(obj[1]) is list:
            sib = obj[0]
            depth = 0
            cur = obj
            while type(cur) is list and len(cur) == 2 and type(cur[0]) is type(sib) and cur[0] == sib:
                depth += 1
                cur = cur[1]
            if depth >= 10:
                sib_expr = _obj_to_compact_expr(sib)
                inner = _obj_to_compact_expr(cur)
                if sib_expr is not None and inner is not None:
                    return f"functools.reduce(lambda a, _: [{sib_expr}, a], range({depth}), {inner})"
        # Check for alternating 3-level mixed nesting [{'a': (...,)}]
        if len(obj) == 1 and type(obj[0]) is dict and len(obj[0]) == 1:
            k = next(iter(obj[0].keys()))
            depth = 0
            cur = obj
            while (
                type(cur) is list
                and len(cur) == 1
                and type(cur[0]) is dict
                and len(cur[0]) == 1
                and next(iter(cur[0].keys())) == k
                and type(next(iter(cur[0].values()))) is tuple
                and len(next(iter(cur[0].values()))) == 1
            ):
                depth += 1
                cur = next(iter(cur[0].values()))[0]
            if depth >= 10:
                inner = _obj_to_compact_expr(cur)
                if inner is not None:
                    return f"functools.reduce(lambda a, _: [{{{k!r}: (a,)}}], range({depth}), {inner})"
        # Check for repeated runs using flat list unpacking (avoids deep '+' AST nesting)
        if len(obj) >= 10:
            parts: list[str] = []
            i = 0
            while i < len(obj):
                j = i + 1
                while j < len(obj) and type(obj[j]) is type(obj[i]) and obj[j] == obj[i]:
                    j += 1
                sub = _obj_to_compact_expr(obj[i])
                if sub is None:
                    return None
                run = j - i
                if run >= 4:
                    parts.append(f"*([{sub}] * {run})")
                else:
                    parts.extend([sub] * run)
                i = j
            return "[" + ", ".join(parts) + "]"
        elems = [_obj_to_compact_expr(x) for x in obj]
        if any(e is None for e in elems):
            return None
        return "[" + ", ".join(elems) + "]"
    if type(obj) is tuple:
        depth = 0
        cur = obj
        while type(cur) is tuple and len(cur) == 1:
            depth += 1
            cur = cur[0]
        if depth >= 10:
            inner = _obj_to_compact_expr(cur)
            if inner is not None:
                return f"functools.reduce(lambda a, _: (a,), range({depth}), {inner})"
        if len(obj) == 2 and type(obj[1]) is tuple:
            sib = obj[0]
            depth = 0
            cur = obj
            while type(cur) is tuple and len(cur) == 2 and type(cur[0]) is type(sib) and cur[0] == sib:
                depth += 1
                cur = cur[1]
            if depth >= 10:
                sib_expr = _obj_to_compact_expr(sib)
                inner = _obj_to_compact_expr(cur)
                if sib_expr is not None and inner is not None:
                    return f"functools.reduce(lambda a, _: ({sib_expr}, a), range({depth}), {inner})"
        if len(obj) >= 10:
            list_expr = _obj_to_compact_expr(list(obj))
            if list_expr is not None:
                return f"tuple({list_expr})"
        elems = [_obj_to_compact_expr(x) for x in obj]
        if any(e is None for e in elems):
            return None
        if len(elems) == 1:
            return f"({elems[0]},)"
        return "(" + ", ".join(elems) + ")"
    if type(obj) is dict:
        if len(obj) == 1:
            k, v = next(iter(obj.items()))
            depth = 0
            cur = obj
            while type(cur) is dict and len(cur) == 1 and next(iter(cur.keys())) == k:
                depth += 1
                cur = next(iter(cur.values()))
            if depth >= 10:
                inner = _obj_to_compact_expr(cur)
                if inner is not None:
                    return f"functools.reduce(lambda a, _: {{{k!r}: a}}, range({depth}), {inner})"
        items = []
        for k, v in obj.items():
            ke = _obj_to_compact_expr(k)
            ve = _obj_to_compact_expr(v)
            if ke is None or ve is None:
                return None
            items.append(f"{ke}: {ve}")
        return "{" + ", ".join(items) + "}"
    if type(obj) is datetime.time:
        return repr(obj)
    if type(obj) is datetime.date:
        return repr(obj)
    if type(obj) is datetime.datetime and obj.tzinfo is None:
        return repr(obj)
    return None


def _code(lib_name: str, expr: str, opt: int, repeat: int = 1) -> str:
    # `repeat` results at the same time, between blocks of other sizes: more to hit for a wrong write.
    pads = "pads = [bytearray(1 << i) for i in range(12, 18)]\n" if repeat > 1 else ""
    return (f"import datetime\nimport functools\nimport json\nimport {lib_name} as lib\n\n"
            f"obj = {expr}\n{pads}"
            f"results = [lib.dumps(obj, option={opt}) for _ in range({repeat})]\n"
            "assert len(set(results)) == 1, 'the results differ'\n"
            "json.loads(results[0].decode('utf-8'))\n"
            "print(results[0][:1000])\n")


def _minimize(target: Target, obj: Any, opt: int, status: str) -> tuple[Any, int, int] | None:
    """(object, options, repeat), or None if the object does not show the effect in a program of its own."""
    checks = 0

    def triggers(cand: Any, cand_opt: int, repeat: int = 32) -> bool:
        nonlocal checks
        checks += 1
        expr = _obj_to_compact_expr(cand)
        # A command line has a limited length.
        if checks > 40 or expr is None or len(expr) > 30_000:
            return False
        return target.run_code(_code(target.lib, expr, cand_opt, repeat))[0] == status

    if not triggers(obj, opt):
        return None
    if opt and triggers(obj, 0):
        opt = 0
    if type(obj) is dict and len(obj) == 1 and triggers(*obj.values(), opt):
        (obj,) = obj.values()
    if type(obj) in (list, tuple):
        t, items = type(obj), list(obj)
        # Fewer levels: each has the next one as its last item, after the same neighbours.
        before, inner, depth = items[:-1], obj, 0
        while type(inner) is t and len(inner) == len(items) and list(inner[:-1]) == before:
            inner, depth = inner[-1], depth + 1

        def nest(levels: int) -> Any:
            out = inner
            for _ in range(levels):
                out = t([*before, out])
            return out

        low, high = 1, depth
        while low < high:
            middle = (low + high) // 2
            if triggers(nest(middle), opt):
                high = middle
            else:
                low = middle + 1
        obj = nest(high)
        # Fewer items.
        items, chunk = list(obj), len(obj) // 2
        while chunk and checks < 40:
            i = 0
            while i < len(items) and checks < 40:
                cand = items[:i] + items[i + chunk :]
                if cand and triggers(t(cand), opt):
                    items = cand
                else:
                    i += chunk
            chunk //= 2
        obj = t(items)
    checks = 0
    return obj, opt, 1 if all(triggers(obj, opt, 1) for _ in range(2)) else 32


def _environment() -> str:
    """What decides which objects a seed makes, besides the seed: other versions make other objects."""
    def version(name: str) -> str:
        module = sys.modules.get(name)
        return getattr(module, "__version__", "?") if module else "missing"

    return (f"Made with Python {sys.version.split()[0]}, NumPy {version('numpy')}, pytz {version('pytz')}, "
            f"dateutil {version('dateutil')}. Another of these versions may make another object from the same seed.")


def run_suite(target: Target, *, seconds: float = 15.0, seed: int = 1, workers: int = 2) -> SuiteResult:
    result = supervise("dumps", __file__, target, seconds=seconds, seed=seed, workers=workers, batch_size=500)
    for f in result.findings:
        _, obj, opt = generate_case(seed, f.case_id, target.options)
        body = (f"from verify._harness import LibAdapter\nfrom verify.fuzz_dumps import generate_case, materialize_fragments\n\n"
                f"lib = LibAdapter({target.lib!r})\n"
                f"family, obj, opt = generate_case({seed}, {f.case_id}, {target.options!r})\n"
                "print(lib.dumps(materialize_fragments(obj, lib.Fragment, family), option=opt)[:1000])\n")
        summary = f"a {type(obj).__name__}, option {opt}"
        status = {"differs_the_second_time": "error", "invalid_json": "error"}.get(f.reason, f.kind)
        small = _minimize(target, obj, opt, status) if f.shows == "alone" and status != "oracle" else None
        if small:
            expr = _obj_to_compact_expr(small[0]) or ""
            body = _code(target.lib, expr, *small[1:])
            summary = f"dumps({expr[:140]}, option={small[1]})"
        write_repro(__file__, target, f, body, summary, notes=_environment())
    return result


if __name__ == "__main__":
    raise SystemExit(suite_main("Objects for dumps", run_suite, work))
