"""NumPy objects in `dumps`, with OPT_SERIALIZE_NUMPY: fixed output, and random arrays compared with
orjson, with Python's json on `tolist()`, and with NumPy's own texts.

Environment variables:
  BRACED_NUMPY_ARRAYS=N   number of random arrays per dtype (default 60)
  BRACED_NUMPY_SEED=N     base seed (default 1)
"""

import dataclasses
import datetime
import enum
import functools
import json
import math
import os
import subprocess
import sys

import pytest

import modes
import needs

import braced
from braced import OPT_INDENT_2, OPT_NAIVE_UTC, OPT_NON_STR_KEYS, OPT_OMIT_MICROSECONDS, OPT_UTC_Z
from braced import OPT_SERIALIZE_NUMPY as NUMPY

np = needs.numpy()
orjson = needs.module("orjson")

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

ARRAYS = int(os.environ.get("BRACED_NUMPY_ARRAYS", "60"))
SEED = int(os.environ.get("BRACED_NUMPY_SEED", "1"))

INTS = ["int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64"]
FLOATS = ["float16", "float32", "float64"]
SCALARS = [*INTS, "intp", "uintp", *FLOATS]
V2 = np.lib.NumpyVersion(np.__version__) >= "2.0.0"
WIDE = sys.maxsize > 2**32


def dumps(o, option=0, **kw):
    return braced.dumps(o, option=option | NUMPY, **kw)


def both(o, option=0):
    """The output, which is the same for orjson."""
    out = dumps(o, option)
    assert out == orjson.dumps(o, option=option | NUMPY)
    return out


def indented(o, option=0):
    """The output with OPT_INDENT_2. It has the same values as the one without, laid out like lists of them."""
    out = dumps(o, option | OPT_INDENT_2)
    assert out == braced.dumps(braced.loads(dumps(o, option)), option=OPT_INDENT_2)
    return out


def nested(o, depth):
    for _ in range(depth):
        o = [1, o, 2]
    return o


def error(o, option=0, **kw):
    with pytest.raises(braced.JSONEncodeError) as e:
        dumps(o, option, **kw)
    return str(e.value)


# --------------------------------------------------------------------------
# scalars
# --------------------------------------------------------------------------

@pytest.mark.parametrize("name", [*INTS, "intp", "uintp"])
def test_integers(name):
    t = getattr(np, name)
    i = np.iinfo(t)
    values = sorted({v for b in range(i.bits + 1) for v in (2**b - 1, 2**b, 1 - 2**b, -(2**b)) if i.min <= v <= i.max}
                    | {v for d in range(20) for v in (10**d - 1, 10**d, -(10**d)) if i.min <= v <= i.max})
    text = json.dumps(values, separators=(",", ":")).encode()
    assert both([t(v) for v in values]) == text
    assert both(np.array(values, t)) == text
    for v in values:
        assert dumps(t(v)) == str(v).encode()


@pytest.mark.parametrize("name", FLOATS)
def test_floats(name):
    t = getattr(np, name)
    i = np.finfo(t)
    values = [0.0, 1.0, 1.5, 100.0, 1 / 3, math.pi, i.max, i.tiny, i.eps, 0.1, 1e-5, 6e-5, 12345.678]
    values += [2.0**e for e in range(i.minexp - i.nmant, i.maxexp)]
    values = [t(s * v) for v in values for s in (1, -1)]
    out = both(np.array(values))
    assert both(values) == out
    assert [t(v) for v in braced.loads(out)] == values
    assert both(np.array([np.nan, np.inf, -np.inf, 0.0, -0.0], t)) == b"[null,null,null,0.0,-0.0]"
    assert both([t("nan"), t("inf"), t("-inf"), t(-0.0)]) == b"[null,null,null,-0.0]"


def test_float32_is_shortest_for_its_type():
    # not what the same number is as a double
    assert both(np.float32(0.1)) == b"0.1"
    assert both(np.float32(3.4028235e38)) == b"3.4028235e+38"
    assert both(np.float32(1e-45)) == b"1e-45"
    assert both(np.float16(0.1)) == b"0.099975586"
    # fixed notation for exponents from -6 to 12
    values = [f"{d}e{e}" for d in ("1", "1.5", "1.2345678", "9.999999") for e in range(-9, 16)]
    both(np.array(values, "f4"))
    assert both(np.array(["1e-6", "1.5e-6", "1e-7", "1e12", "1e13"], "f4")) == \
        b"[0.000001,0.0000015,1e-7,1000000000000.0,1e+13]"


def test_every_float16():
    a = np.arange(65536, dtype="u2").view("f2")
    out = both(a)
    back = np.array([np.nan if v is None else v for v in braced.loads(out)], "f2")
    finite = np.isfinite(a)
    assert (back[finite].view("u2") == a[finite].view("u2")).all()


@pytest.mark.parametrize("dtype", FLOATS)
def test_special_floats_at_every_place_of_a_row(dtype):
    """Numbers that take another way than most, first, last and next to each other, with and without indentation."""
    values = ["0", "-0", "nan", "inf", "-inf", "1", "-1.5", "1e-7", "0.1", "100", "65504", "-6e-8", "2.5"]
    if dtype != "float16":
        values += ["1e12", "-1e13", "3e38", "1e-45", "1e16", "123456.789"]
    if dtype == "float64":
        values += ["1e308", "-1.7976931348623157e308", "5e-324", "1e15", "1e-5", "0.30000000000000004"]
    values = np.array(values, dtype)
    # each number alone; that these are right is also the subject of `test_floats`
    texts = []
    for v in values:
        texts.append(dumps(v))
        assert texts[-1] == b"null" if not np.isfinite(v) else getattr(np, dtype)(texts[-1].decode()) == v
    for columns in (1, 2, 3, 7, 8, 9, 17, 40):
        for start in range(len(values)):
            place = (np.arange(3 * columns) + start) % len(values)
            rows = [[texts[i] for i in row] for row in place.reshape(3, columns)]
            a = values[place].reshape(3, columns)
            assert dumps(a) == b"[" + b",".join(b"[" + b",".join(row) + b"]" for row in rows) + b"]"
            assert dumps(a, OPT_INDENT_2) == \
                b"[\n" + b",\n".join(b"  [\n    " + b",\n    ".join(row) + b"\n  ]" for row in rows) + b"\n]"


def text_of(o, option, depth=0):
    """What `dumps` should write, put together from the texts of the numbers alone; those are the subject of other tests."""
    if isinstance(o, np.ndarray):
        o = o.tolist()
    if not isinstance(o, list):
        return dumps(o).decode() if isinstance(o, str) else number_alone(repr(o))
    items = [text_of(v, option, depth + 1) for v in o]
    if not option:
        return f"[{','.join(items)}]"
    line = "\n" + "  " * depth
    return f"[{line}  {f',{line}  '.join(items)}{line}]"


@functools.lru_cache(None)
def number_alone(text):
    if text.lstrip("-").isdigit():
        return text
    v = float(text)
    out = dumps(v)
    assert out == b"null" if not math.isfinite(v) else float(out) == v
    return out.decode()


@pytest.mark.parametrize("option", [0, OPT_INDENT_2])
@pytest.mark.parametrize("special", [math.nan, math.inf, -math.inf, 5e-324, 1.7976931348623157e308,
                                     0.30000000000000004, 1e16, -1e-7])
def test_one_special_float_among_others(special, option):
    """At every index around the lengths of the blocks, also at the end of a row, among short numbers and long ones."""
    for others in (0.5, 1234.5678901234):
        array = np.full(65, others)
        for index in range(65):
            array[index] = special
            for a in (*(array.reshape(-1, columns) for columns in (65, 13, 5, 1)), array[:index + 1], array[:index + 2], array):
                assert dumps(a, option).decode() == text_of(a, option), (index, a.shape)
            array[index] = others


@pytest.mark.parametrize("option", [0, OPT_INDENT_2])
@pytest.mark.parametrize("special", [math.nan, -math.inf, 5e-324, -1.7976931348623157e308])
def test_special_floats_where_the_output_grows(special, option):
    """The first segment of the output has 16 KB, and it moves when it grows. It ends at every place around the special number,
    and the number is at every place of a block of 64; at the end of an array, too."""
    line = len(text_of([0.5, 0.5], option)) - len(text_of([0.5], option))
    last = 16 * 1024 // line
    for index in range(last - 90, last - 26):
        array = np.full(last + 70, 0.5)
        array[index] = special
        for arrays in ([array], [array[:index + 1], array[index + 1:]]):
            text = text_of(["", *arrays], option)
            before = text.index(number_alone(repr(special)))
            for free in range(80):
                fill = "x" * (16 * 1024 - free - before)
                assert dumps([fill, *arrays], option).decode() == text.replace('""', f'"{fill}"', 1), (index, free)


@pytest.mark.parametrize("dtype", FLOATS)
def test_floats_at_the_end_of_the_output_segment(dtype):
    """Every write checks its space: the first segment has 16 KB."""
    for text in ("-1e15", "-65504", "0.1", "nan", "-inf") if dtype != "float16" else ("-65504", "0.1", "nan", "-inf"):
        v = np.array([text], dtype)[0]
        number = dumps(v)
        for free in range(80):
            fill = "x" * (16 * 1024 - free)
            assert dumps([fill, np.array([v] * 9)]) == b'["%s",[%s]]' % (fill.encode(), b",".join([number] * 9))
            assert dumps([fill, v, v]) == b'["%s",%s,%s]' % (fill.encode(), number, number)


def test_bool():
    assert both([np.bool_(True), np.bool_(False)]) == b"[true,false]"
    for n in range(20):
        a = np.arange(n) % 3 == 1
        assert both(a) == json.dumps(a.tolist(), separators=(",", ":")).encode()
    # anything but 0 is true
    a = np.frombuffer(bytes([0, 1, 2, 128, 255]), bool)
    assert both(a) == b"[false,true,true,true,true]"
    assert both(a, OPT_INDENT_2) == b"[\n  false,\n  true,\n  true,\n  true,\n  true\n]"
    assert json.loads(both(np.arange(256, dtype="u1").view(bool), OPT_INDENT_2)) == [False] + [True] * 255


def test_names_for_c_types():
    """The integer types of C are more than there are sizes; arrays of all of them work."""
    for c in "bBhHiIlLqQ":
        a = np.array([0, 100], c)
        assert dumps(a) == b"[0,100]"
    for c in "efd":
        assert dumps(np.array([0, 0.5], c)) == b"[0.0,0.5]"
    # long double, where that is a double
    a = np.array([0, 0.5], "g")
    if a.itemsize == 8:
        assert dumps(a) == b"[0.0,0.5]"
    else:
        assert error(a) == "unsupported datatype in numpy array"


# --------------------------------------------------------------------------
# datetime64
# --------------------------------------------------------------------------

UNITS = ["Y", "M", "W", "D", "h", "m", "s", "ms", "us", "ns"]


def isoformat(v):
    """What braced should write for a datetime64 within the range of Python's datetime."""
    d = v.astype("M8[us]").item()
    return d.isoformat()


@pytest.mark.parametrize("unit", UNITS)
def test_datetime_units(unit):
    rng = np.random.default_rng(SEED)
    low = np.datetime64("0001-01-07" if unit != "ns" else "1677-09-22", unit).astype("i8")
    high = np.datetime64("9999-12-31" if unit != "ns" else "2262-04-11", unit).astype("i8")
    ticks = np.concatenate([rng.integers(low, high, 300, endpoint=True), np.arange(-40, 40), [low, high]])
    a = ticks.astype(f"M8[{unit}]")
    want = [isoformat(v) for v in a]
    assert braced.loads(dumps(a)) == want
    assert braced.loads(dumps(list(a))) == want
    assert braced.loads(dumps(a, OPT_NAIVE_UTC | OPT_UTC_Z)) == [w + "Z" for w in want]
    assert braced.loads(indented(a.reshape(-1, 2))) == [want[i:i + 2] for i in range(0, len(want), 2)]


def test_datetime_options():
    v = np.datetime64("2021-01-01T10:20:30.172576789")
    text = b"2021-01-01T10:20:30"
    for option, want in [
        (0, b".172576"), (OPT_UTC_Z, b".172576"), (OPT_OMIT_MICROSECONDS, b""),
        (OPT_NAIVE_UTC, b".172576+00:00"), (OPT_NAIVE_UTC | OPT_UTC_Z, b".172576Z"),
        (OPT_NAIVE_UTC | OPT_UTC_Z | OPT_OMIT_MICROSECONDS, b"Z"), (braced.OPT_PASSTHROUGH_DATETIME, b".172576"),
    ]:
        assert both(v, option) == b'"%s%s"' % (text, want)
        assert both(np.array([v, v]), option) == b'["%s%s","%s%s"]' % (text, want, text, want)
        assert both(np.array([v, v]), option | OPT_INDENT_2) == b'[\n  "%s%s",\n  "%s%s"\n]' % (text, want, text, want)


def test_datetime_multiples():
    """datetime64[7D] counts weeks."""
    for unit, n in [("7D", 3), ("25s", 100), ("15m", -7), ("2Y", 10), ("3M", -5), ("100ns", 12345), ("10ms", -1)]:
        a = np.array([0, n], "i8").astype(f"M8[{unit}]")
        assert braced.loads(dumps(a)) == braced.loads(indented(a)) == [isoformat(v) for v in a]
        assert braced.loads(dumps(list(a))) == [isoformat(v) for v in a]


@pytest.mark.parametrize("multiple", [2, 3, 6, 7, 27, 28, 999, 1000, 1001, 10**6 + 1, 2**31 - 1])
def test_datetime_multiples_of_nanoseconds(multiple):
    """The dates from year 0 to 9999 take more than 64 bits in nanoseconds, but multiples of them can count that far."""
    epoch = datetime.datetime(1970, 1, 1)
    second = 10**9
    first, last = -62_167_219_200 * second, 253_402_300_800 * second - 1
    low, high = max(-(-first // multiple), -2**63 + 1), min(last // multiple, 2**63 - 1)
    rng = np.random.default_rng(SEED)
    ticks = [low, low + 1, high - 1, high, -1, 0, 1, *(v // multiple + d for v in (-2**63, 2**63) for d in (-1, 0, 1)),
             *map(int, rng.integers(low, high, 300, endpoint=True))]
    want = []
    for v in ticks:
        micros = v * multiple // 1000
        if micros < -62_135_596_800 * 10**6:        # year 0, which Python's datetime does not have; 400 years are 146097 days
            want.append("0000" + (epoch + datetime.timedelta(146_097, microseconds=micros)).isoformat()[4:])
        else:
            want.append((epoch + datetime.timedelta(microseconds=micros)).isoformat())
    a = np.array(ticks, "i8").view(f"M8[{multiple}ns]")
    assert braced.loads(dumps(a)) == braced.loads(indented(a)) == want
    assert braced.loads(dumps(list(a))) == want
    for v in (low - 1, high + 1):
        if -2**63 < v < 2**63:
            a = np.array([v], "i8").view(f"M8[{multiple}ns]")
            assert error(a) == error(a, OPT_INDENT_2) == error(a[0]) == f"unrepresentable numpy.datetime64: {v} times {multiple} nanoseconds"


def test_datetime_limits():
    assert both(np.datetime64("0000-01-01")) == b'"0000-01-01T00:00:00"'
    assert dumps(np.array(["9999-12-31T23:59:59.999999"], "M8[us]")) == b'["9999-12-31T23:59:59.999999"]'
    for v, message in [
        (np.datetime64(-1971, "Y"), "unrepresentable numpy.datetime64: -1971 years"),
        (np.datetime64(8030, "Y"), "unrepresentable numpy.datetime64: 8030 years"),
        (np.datetime64(96360, "M"), "unrepresentable numpy.datetime64: 96360 months"),
        (np.datetime64(2**40, "D"), f"unrepresentable numpy.datetime64: {2**40} days"),
        (np.datetime64(2**63 - 1, "s"), f"unrepresentable numpy.datetime64: {2**63 - 1} seconds"),
        (np.datetime64(2**63 - 1, "us"), f"unrepresentable numpy.datetime64: {2**63 - 1} microseconds"),
        (np.datetime64(1, "ps"), "unsupported numpy.datetime64 unit: picoseconds"),
        (np.datetime64(1, "fs"), "unsupported numpy.datetime64 unit: femtoseconds"),
        (np.datetime64(1, "as"), "unsupported numpy.datetime64 unit: attoseconds"),
        (np.datetime64("NaT", "s"), "unrepresentable numpy.datetime64: -9223372036854775808 seconds"),
        (np.datetime64("NaT"), "unsupported numpy.datetime64 unit: NaT"),
    ]:
        for o in (v, np.array([v]), np.array([v] * 100), {"a": [v]}, nested(np.array([v]), 20)):
            assert error(o) == error(o, OPT_INDENT_2) == message
            with pytest.raises(orjson.JSONEncodeError) as e:
                orjson.dumps(o, option=NUMPY)
            assert str(e.value) == message
        # also with a `default`
        assert error(v, default=str) == error([v], default=str) == message
    for unit in UNITS:
        for ticks in (-2**63, -2**63 + 1, 2**63 - 1):  # the first one is NaT
            if unit == "ns" and ticks != -2**63:
                continue  # representable
            a = np.array([0] * 70 + [ticks]).astype(f"M8[{unit}]")
            for o in (a, a[-1:]):
                assert error(o) == error(o, OPT_INDENT_2)
                assert error(o).startswith(f"unrepresentable numpy.datetime64: {ticks} ")


def test_datetime_errors_do_not_go_to_default():
    """`tolist()`, which `default` often is, makes plain numbers of nanoseconds."""
    a = np.array(["2000", "2021", "NaT"] + ["2022"] * 200, "M8[ns]")
    called = []
    for o in (a, [1, a, 2]):
        assert error(o, default=called.append) == "unrepresentable numpy.datetime64: -9223372036854775808 nanoseconds"
    assert error(a[2:3].astype("M8[ps]"), default=called.append) == "unsupported numpy.datetime64 unit: picoseconds"
    # without elements, there is no problem with the unit
    assert both(np.empty((2, 0), "M8[ps]")) == b"[[],[]]"
    assert not called


# --------------------------------------------------------------------------
# arrays
# --------------------------------------------------------------------------

def test_shapes():
    for shape in [(1,), (3,), (64,), (65,), (1, 1), (2, 3), (3, 1), (1, 3), (2, 3, 4), (2, 1, 3, 1), (4,) * 4,
                  (2, 3, 1, 2, 3, 2), (3, 2, 2, 1, 3, 1, 2), (2, 3, 1, 2, 1, 2, 1, 2), (3, 2, 1, 2, 1, 2, 1, 2, 2), (2,) * 10,
                  (2, 3) + (2,) * 8, (0,), (0, 4, 2), (4, 0, 2), (2, 4, 0), (2, 0), (0, 0), (1,) * 32]:
        a = np.arange(math.prod(shape)).reshape(shape)
        for dtype in ("i8", "u1", "f8", "f4", "bool", "M8[D]"):
            b = a.astype(dtype)
            for option in (0, OPT_INDENT_2, braced.OPT_APPEND_NEWLINE):
                out = both(b, option)
                if dtype[0] != "M":
                    assert json.loads(out) == b.tolist()
    if V2:
        assert both(np.zeros((1,) * 64, "i1")) == b"[" * 64 + b"0" + b"]" * 64
        for shape in ((2,) + (1,) * 63, (2,) * 3 + (1,) * 61, (1,) * 63 + (2,), (1,) * 60 + (2, 1, 2, 1)):
            for dtype in ("i1", "bool", "f8", "M8[s]"):
                for option in (0, OPT_INDENT_2):
                    both(np.ones(shape, dtype), option)


def test_indent():
    a = np.arange(4).reshape(2, 2)
    want = {"a": [a.tolist(), 1], "b": {"c": a.tolist()}, "d": [], "e": [[], []]}
    doc = {"a": [a, np.int8(1)], "b": {"c": a}, "d": np.empty(0), "e": np.empty((2, 0))}
    assert both(doc, OPT_INDENT_2) == json.dumps(want, indent=2).encode()
    assert both(doc) == json.dumps(want, separators=(",", ":")).encode()


def test_zero_dimensions():
    a = np.array(5)
    assert error(a) == "numpy array has no dimensions; use ndarray.item() in default"
    assert dumps(a, default=lambda o: o.item()) == b"5"


def test_layouts():
    a = np.arange(24).reshape(4, 6)
    message = "numpy array is not C contiguous; use ndarray.tolist() in default"
    for b in (np.asfortranarray(a), a.T, a[:, ::2], a[::2], a[::-1], a[:, ::-1], np.arange(5)[::-1], np.arange(6)[::2],
              np.broadcast_to(np.arange(3), (2, 3)), np.broadcast_to(np.int64(1), (5,))):
        assert error(b) == message
        assert dumps(b, default=lambda o: o.tolist()) == braced.dumps(b.tolist())
    # strides do not matter in dimensions of 1, and are not used if there are no elements
    for b in (a[1:3], a[1], a[:1], a[:1, :3], np.arange(10)[::10], np.broadcast_to(np.arange(3), (1, 3)), a[:0, ::2],
              np.asfortranarray(np.arange(3)), a[:, :0].T):
        assert both(b) == braced.dumps(b.tolist())


def test_views_and_memory_of_others():
    a = np.arange(1000)
    assert dumps(a[500:].reshape(5, 100)) == braced.dumps(a[500:].reshape(5, 100).tolist())
    a.setflags(write=False)
    assert both(a) == braced.dumps(a.tolist())
    # not aligned: the output is that of the same values in an aligned array
    for dtype in ("i8", "i4", "u2", "f8", "f4", "M8[s]"):
        want = np.arange(100).astype(dtype)
        b = np.frombuffer(b"\0" + want.tobytes(), dtype, offset=1)
        assert want.flags.aligned and not b.flags.aligned and dumps(b) == both(want)


def test_byte_order():
    other = ">" if sys.byteorder == "little" else "<"
    for dtype in ("i2", "u4", "i8", "f2", "f4", "f8", "M8[s]"):
        a = np.array([1, 2]).astype(other + dtype)
        assert error(a) == "numpy array is not native-endianness"
        # also with a default, like orjson
        assert error(a, default=str) == "numpy array is not native-endianness"
        assert dumps(a.astype(dtype)) == dumps(np.array([1, 2]).astype(dtype))
    assert both(np.array([1], other + "i1")) == b"[1]"


@pytest.mark.parametrize("dtype", ["S3", "U3", "O", "V4", "c8", "c16", "m8[s]", [("a", "i4")], [("a", "i4"), ("b", "f8")]])
def test_unsupported_dtypes(dtype):
    a = np.zeros(2, dtype)
    assert error(a) == "unsupported datatype in numpy array"
    assert dumps(a, default=lambda o: type(o).__name__) == b'"ndarray"'
    assert dumps([a, 1], default=lambda o: [2]) == b"[[2],1]"


def test_string_dtype():
    if not V2:
        pytest.skip("NumPy 2")
    assert error(np.array(["a"], np.dtypes.StringDType())) == "unsupported datatype in numpy array"


def test_subclasses_go_to_default():
    class Array(np.ndarray):
        pass

    class Int(np.int64):
        pass

    class Float(np.float64):
        pass

    a = np.arange(3)
    for o, name in [(a.view(Array), "Array"), (np.ma.array([1, 2], mask=[0, 1]), "MaskedArray"),
                    (a.view(np.recarray), "recarray"), (np.asmatrix(a), "matrix"), (Int(1), "Int"), (Float(1), "Float")]:
        for option in (0, braced.OPT_PASSTHROUGH_SUBCLASS):
            assert error(o, option).startswith("Type is not JSON serializable: ") and name in error(o, option)
            assert dumps(o, option, default=lambda o: "d") == b'"d"'


def test_other_scalars_go_to_default():
    for o in (np.complex64(1), np.bytes_(b"a"), np.void(b"abc"), np.timedelta64(1, "s"), np.dtype("i4"), np.int64):
        assert error(o).startswith("Type is not JSON serializable: ")
        assert dumps(o, default=lambda o: "d") == b'"d"'
    # a str, with or without the option
    assert dumps(np.str_("é")) == braced.dumps(np.str_("é")) == '"é"'.encode()


def test_without_the_option():
    for o in [np.arange(3), np.datetime64("2021"), np.bool_(True), *(getattr(np, n)(1) for n in SCALARS)]:
        with pytest.raises(braced.JSONEncodeError, match="^Type is not JSON serializable: numpy\\."):
            braced.dumps(o)
        assert braced.dumps(o, default=lambda o: "d") == b'"d"'


def test_in_other_objects():
    @dataclasses.dataclass
    class D:
        a: object

    class E(enum.Enum):
        A = np.int64(3)
        B = np.float32(0.1)

    a = np.arange(3)
    assert both([D(a), E.A, E.B, (a, [a])]) == b'[{"a":[0,1,2]},3,0.1,[[0,1,2],[[0,1,2]]]]'
    assert dumps(1j, default=lambda o: a) == b"[0,1,2]"
    assert both({"b": a, "a": np.int8(1)}, braced.OPT_SORT_KEYS) == b'{"a":1,"b":[0,1,2]}'
    moments = [datetime.date(2020, 1, 1), datetime.time(1)]
    assert dumps([a, *moments]) == b'[[0,1,2],"2020-01-01","01:00:00"]'


def test_not_as_keys():
    for k in (np.datetime64("2021"), np.bool_(True), *(getattr(np, n)(1) for n in SCALARS)):
        assert error({k: 1}) == "Dict key must be str"
        assert error({k: 1}, OPT_NON_STR_KEYS) == "Dict key must a type serializable with OPT_NON_STR_KEYS"


def test_passthrough_subclass_does_not_apply():
    # float64 is a subclass of float
    assert both([np.float64(1.5), np.int8(1)], braced.OPT_PASSTHROUGH_SUBCLASS) == b"[1.5,1]"


def test_strict_integer():
    strict = braced.OPT_STRICT_INTEGER
    limit = 2**53 - 1
    for t in (np.int64, np.uint64):
        assert dumps(t(limit), strict) == str(limit).encode()
        assert dumps(np.array([1, limit], t), strict) == b"[1,%d]" % limit
        for option in (strict, strict | OPT_INDENT_2):
            assert error(t(limit + 1), option) == "Integer exceeds 53-bit range"
            assert error(np.array([1] * 100 + [limit + 1], t), option) == "Integer exceeds 53-bit range"
    assert dumps(np.int64(-limit), strict) == b"-%d" % limit
    assert error(np.int64(-limit - 1), strict) == error(np.array([-(2**63)]), strict) == "Integer exceeds 53-bit range"
    # only integers have the limit, not the bits of other numbers
    for a in (np.array([1.0, -1e300, math.nan]), np.array([-1.5, 1e30], "f4"), np.array([-1.5, 65504], "f2"),
              np.array(["2021-01-01", "1969-12-31"], "M8[ns]"), np.array([True, False])):
        for option in (0, OPT_INDENT_2):
            assert both(a, option | strict) == dumps(a, option)
    assert both(np.array([-limit, limit]), strict | OPT_INDENT_2) == b"[\n  -%d,\n  %d\n]" % (limit, limit)


def test_depth():
    """Each dimension is a level."""
    a = np.zeros((1,) * 4, "i1")

    def nest(o, n):
        for _ in range(n):
            o = [o]
        return o

    assert dumps(nest(a, 250)) == b"[" * 254 + b"0" + b"]" * 254
    assert dumps(nest(np.int8(0), 254)) == b"[" * 254 + b"0" + b"]" * 254
    for o in (nest(a, 251), nest(np.empty((1, 1, 1, 0)), 251), nest(a, 254)):
        assert error(o) == "Recursion limit reached"


def test_large_arrays():
    """Larger than the first segments of the output, with rows that end anywhere in a block."""
    rng = np.random.default_rng(SEED)
    for columns in (1, 2, 63, 64, 65, 100, 1000):
        a = rng.integers(-2**31, 2**31, (200_000 // columns, columns))
        assert both(a) == json.dumps(a.tolist(), separators=(",", ":")).encode()
        assert both(a > 0) == json.dumps((a > 0).tolist(), separators=(",", ":")).encode()
        both(a / 1000)


@pytest.mark.parametrize("dtype", ["i4", "u4", "i8", "u8"])
def test_small_and_large_integers(dtype):
    """Arrays are written in blocks, and some numbers of a block decide how."""
    info = np.iinfo(dtype)
    edges = {0, info.min, info.max, *(sign * (b + d) for sign in (1, -1) for d in (-1, 0, 1)
             for b in (*(10**k for k in range(20)), 2**31, 2**32, 2**53, 2**63))}
    edges = sorted(v for v in edges if info.min <= v <= info.max)
    edges += edges[:-len(edges) % 60]
    for first in (0, 7, 10**6 - 1, 10**6, -(10**6), 10**10 - 1, 10**10, 2**53 - 1, 2**53, info.min, info.max, 10**16 - 1,
                  10**16, 10**18):
        if not info.min <= first <= info.max:
            continue
        # it stands where the numbers are that decide, and all others follow
        blocks = [[first, *e[:21], first, *e[21:41], first, *e[41:], first] for e in
                  (edges[i:i + 60] for i in range(0, len(edges), 60))]
        values = sum(blocks, [])
        assert len(values) == 64 * len(blocks)
        assert dumps(np.array(values, dtype)) == json.dumps(values, separators=(",", ":")).encode()
        for shape in ((-1,), (-1, 64), (-1, 16), (-1, 4), (-1, 2), (-1, 1)):
            array = np.array(values, dtype).reshape(shape)
            assert both(array, OPT_INDENT_2) == json.dumps(array.tolist(), indent=2).encode()
            assert both(array) == json.dumps(array.tolist(), separators=(",", ":")).encode()


@pytest.mark.parametrize("dtype", ["i4", "u4", "i8", "u8"])
def test_short_blocks_of_large_integers(dtype):
    """The last block may not have all the places that are looked at."""
    for value in (10**7, np.iinfo(dtype).max):
        for size in (*range(1, 10), *range(63, 74), 129):
            for shape in ((-1,), (-1, size), (-1, 3)):
                if size % 3 and shape == (-1, 3):
                    continue
                array = np.full(size, value, dtype).reshape(shape)
                assert both(array) == json.dumps(array.tolist(), separators=(",", ":")).encode()
                assert both(array, OPT_INDENT_2) == json.dumps(array.tolist(), indent=2).encode()


@pytest.mark.parametrize("dtype", ["i8", "u8"])
@pytest.mark.parametrize("option", [0, OPT_INDENT_2])
def test_strict_integer_in_small_arrays(dtype, option):
    for size in range(1, 11):
        for place in range(size):
            values = np.arange(size).astype(dtype)
            for shape in ((-1,), (-1, 1), (1, -1)):
                values[place] = 2**53 - 1
                array = values.reshape(shape)
                assert both(array, option | braced.OPT_STRICT_INTEGER) == both(array, option)
                values[place] = 2**53
                assert "53" in error(values.reshape(shape), option | braced.OPT_STRICT_INTEGER)


@pytest.mark.parametrize("dtype", ["i8", "u8"])
def test_strict_integer_in_large_blocks(dtype):
    """The limit holds in the loop for large numbers, and wherever in a block a number is."""
    limit = 2**53 - 1
    for shape in ((-1,), (-1, 8), (-1, 4), (-1, 3), (-1, 1)):
        for first in (10**6, 10**12, limit):
            values = [first + 1 - k % 2 if first < limit else limit - k for k in range(192)]
            array = np.array(values, dtype)
            assert both(array.reshape(shape), braced.OPT_STRICT_INTEGER) == both(array.reshape(shape))
            for i in (1, 21, 22, 43, 62, 63, 64, 100, 191):
                bad = array.copy()
                bad[i] = limit + 1
                assert "53-bit" in error(bad.reshape(shape), braced.OPT_STRICT_INTEGER)


@pytest.mark.parametrize("dtype", ["i8", "u8"])
@pytest.mark.parametrize("option", [0, OPT_INDENT_2])
def test_largest_integers_in_arrays_of_every_small_size(dtype, option):
    """Up to 8 numbers and more, also inside of many dimensions that have one element."""
    info = np.iinfo(dtype)
    edges = [info.min, info.max, 10**16 - 1, 10**16, 2**53 - 1, 2**53]
    if dtype == "i8":
        edges += [-(10**16 - 1), -(10**16), -(2**53 - 1), -(2**53)]
    for size in (*range(1, 11), 63, 64, 65):
        for others in (7, 10**12):
            for place in {*range(min(size, 10)), size - 1}:
                for edge in edges:
                    flat = np.full(size, others, dtype)
                    flat[place] = edge
                    for shape in ((size,), (1,) * 7 + (size,), (1,) * 8 + (size,), (1,) * 12 + (size, 1), (size,) + (1,) * 9):
                        array = flat.reshape(shape)
                        want = text_of(array, option).encode()
                        assert dumps(array, option) == want, (shape, place, edge)
                        if abs(edge) < 2**53:
                            assert dumps(array, option | braced.OPT_STRICT_INTEGER) == want
                        else:
                            assert "53-bit" in error(array, option | braced.OPT_STRICT_INTEGER)


def test_tables_with_large_and_small_columns():
    rng = np.random.default_rng(SEED)
    for columns in (*range(1, 12), 16, 21, 32, 63, 64, 65):
        for large in ([0], [columns - 1], range(0, columns, 2), range(1, columns), range(columns - 1), range(columns)):
            a = rng.integers(-1000, 1000, (200, columns))
            for column in large:
                a[:, column] = rng.integers(10**11, 10**15, 200)
            for option in (0, OPT_INDENT_2):
                assert json.loads(both(a, option)) == a.tolist()


@pytest.mark.parametrize("dtype", ["bool", *INTS, *FLOATS, "M8[ms]"])
def test_rows_and_blocks(dtype):
    """Elements are read in blocks of 64, which rows begin and end anywhere in."""
    rng = np.random.default_rng(SEED)
    for rows in (1, 2, 3, 63, 64, 65):
        for columns in (1, 2, 3, 4, 5, 31, 32, 33, 63, 64, 65, 127, 128, 129):
            a = rng.integers(0, 100, (rows, columns)).astype(dtype)
            out = both(a)
            if dtype[0] != "M":
                assert json.loads(out) == a.tolist()
            both(a, OPT_INDENT_2)


@pytest.mark.parametrize("columns", [1, 2, 7, 8, 9, 16, 17, 63, 64, 65, 600])
def test_floats_with_few_decimals(columns):
    """There is a loop for blocks that begin with one, in rows that are long enough. Other floats follow."""
    rng = np.random.default_rng(SEED)
    others = [0.1 + 0.2, 1 / 3, 1e-5, 9e-6, 1.5e-7, -0.0, 0.0, 1e9, 999999999.999999, 1e16, -1e300, math.nan, math.inf, -math.inf]
    for decimals in range(8):
        for share in (0, 0.02, 0.5):
            a = np.round(rng.random(4200) * 10.0 ** rng.integers(-3, 11, 4200), decimals) * rng.choice([1, -1], 4200)
            a = np.where(rng.random(4200) < share, rng.choice(others, 4200), a)
            a = a[:4200 // columns * columns].reshape(-1, columns)
            text = both(a)
            assert text == braced.dumps(a.tolist())
            indented = braced.dumps(a, option=NUMPY | braced.OPT_INDENT_2)
            assert indented == braced.dumps(a.tolist(), option=braced.OPT_INDENT_2)


@pytest.mark.skipif(not modes.KNOWN, reason="control register not known")
def test_floats_in_other_modes_of_the_processor():
    """Set by other code in the process. Numbers next to a short one, or to 0, must not be taken for it."""
    modes.run("""
import math, sys
import numpy as np, braced, modes
short = [k / 100 for k in range(1, 2000)]
small = [5e-324, -5e-324, 1e-310, sys.float_info.min, math.nextafter(sys.float_info.min, 0), 0.0, -0.0, 1e-5, 9e-6]
values = short + small + [math.nextafter(v, 99) for v in short] + [math.nextafter(v, 0) for v in short]
# each row, and so each block, begins with a number that is short in all modes
array = np.ones((len(values), 8))
array[:, 1] = values
half = np.arange(1 << 16, dtype="u2").view("f2").reshape(-1, 8)
single = np.concatenate([np.arange(0x2000, dtype="u4"), np.arange(0x2000, dtype="u4") + 0x7FF000]).view("f4")
others = [half, single, np.float64(5e-324), np.float32(1e-45), np.float16(6e-8)]
dump = lambda o: braced.dumps(o, option=braced.OPT_SERIALIZE_NUMPY)
want = braced.dumps(array.tolist()), dump(others)
for name in modes.MODES:
    with modes.mode(name):
        got = dump(array), dump(others)
    assert got == want, name
""")


def test_indentation_of_nested_arrays():
    """Lines that begin with few and with many spaces, which are written differently."""
    for depth in (0, 1, 13, 14, 15, 16, 17, 40, 250):
        for shape in ((3,), (2, 2), (1, 2, 1), (2, 0), (2, 1, 0, 3)):
            for dtype in ("bool", *INTS, *FLOATS, "M8[s]"):
                o = nested(np.ones(shape, dtype), depth)
                both(o, OPT_INDENT_2)
                both(o)


VALUES = {"b": [False, True], "i": [0, -1, 9, -10, 99], "u": [0, 1, 9, 10, 99],
          "f": [0.0, -0.0, 0.1, -1.5, math.nan, math.inf, -math.inf, 65504], "M": [0, -1, 1, 951_782_400, -62_167_219_200]}


@pytest.mark.parametrize("dtype", ["bool", *INTS, *FLOATS, "M8[s]"])
def test_indentation_of_many_values(dtype):
    """More elements than are read at a time, of all kinds, in lines that begin with few and with many spaces."""
    kind = np.dtype(dtype).kind
    values = VALUES[kind]
    if kind in "iu":
        limits = np.iinfo(dtype)
        values = [*values, limits.min, limits.max, limits.max // 2 + 1, limits.max // 10**3]
    elif dtype == "float64":
        values = [*values, -1.7976931348623157e308, 5e-324, 1 / 3, 1e16]
    values = np.array(values, "i8" if kind == "M" else dtype).astype(dtype)
    for shape in ((200,), (64,), (65,), (3, 43), (129, 1), (2, 3, 32)):
        a = np.resize(values, shape)
        for depth in (0, 1, 13, 14, 15, 16, 17, 18, 40):
            out = both(nested(a, depth), OPT_INDENT_2)
            if dtype not in ("float16", "float32"):         # whose texts can differ from those of Python's float
                assert out == indented(nested(a, depth))


def test_indentation_of_floats_with_few_decimals():
    """Rows of eight and more have a loop of their own if a block begins with such a number, up to the first other one."""
    a = np.round(np.random.default_rng(5).normal(scale=1000, size=150), 2)
    for shape in ((8,), (17,), (150,), (3, 40), (15, 10)):
        n = math.prod(shape)
        for at in {None, 1, 7, 16, 64, n - 1} - set(range(n, 200)):
            b = a[:n].copy()
            if at is not None:
                b[at] = 1 / 3
            for depth in (0, 1, 14, 15, 16, 17, 40):
                o = nested(b.reshape(shape), depth)
                assert both(o, OPT_INDENT_2) == indented(o)


# With nine elements, floats with few decimals and large integers are written by their own loops.
@pytest.mark.parametrize("dtype, value", [("float64", -1.7976931348623157e308), ("float64", 0.5), ("float64", -12345678.654321),
                                          ("float32", math.nan), ("int64", -2**63), ("uint64", 2**64 - 1), ("int64", -7),
                                          ("uint8", 7), ("bool", False), ("M8[us]", 1)])
def test_indentation_where_the_output_grows(dtype, value):
    """The first segment of the output has 16 KB. It ends at each place of the first three lines of an array, whose elements are
    written with their indentation if that has up to 32 spaces: in 16 levels."""
    a = np.array([value] * 9, "i8" if dtype[0] == "M" else dtype).astype(dtype)
    for depth in (1, 14, 15, 16, 17, 30):
        o = nested(["", a], depth - 1)
        text = braced.dumps(braced.loads(dumps(o)), option=OPT_INDENT_2)
        before = text.index(b'""') + 2
        for free in range(3 * (2 * depth + 40)):
            fill = b"x" * (16 * 1024 - free - before)
            o = nested([fill.decode(), a], depth - 1)
            assert dumps(o, OPT_INDENT_2) == text.replace(b'""', b'"%s"' % fill, 1), (depth, free)


def test_arrays_without_elements():
    """The text is limited, not the number of elements."""
    message = "numpy array without elements is too large to serialize"
    ones = 63 if V2 else 31
    # NumPy limits the product of the dimensions that are not 0
    large = [(2**40, 0), (2**31, 2**20, 0), (2**50, 0, 5)] if WIDE else [(2**30, 0), (2**10, 2**20, 0), (2**28, 0, 5)]
    for shape in large + [(10**7 * 3, 0), (10**6,) + (1,) * (ones - 1) + (0,)]:
        a = np.empty(shape, "i1")
        for option in (0, OPT_INDENT_2):
            assert error(a, option) == error([a], option) == error(a, option, default=list) == message
    # the limit is 64 MiB and counts the indentation, too
    assert len(dumps(np.empty((2**26 // 3 - 2, 0)))) == 2**26 // 3 * 3 - 5
    assert error(np.empty((2**26 // 3 + 1, 0))) == message
    nested = np.empty((4096, 1, 1, 0))
    for _ in range(250):
        nested = [nested]
    assert len(dumps(nested)) == 4096 * 7 + 1 + 500
    assert len(dumps(np.empty((2, 0, 2**40 if WIDE else 2**26)), OPT_INDENT_2)) == len(json.dumps([[], []], indent=2))
    deep = np.empty((2**16, 1, 1, 0))
    for _ in range(200):
        deep = [deep]
    assert error(deep, OPT_INDENT_2) == message


# --------------------------------------------------------------------------
# random arrays
# --------------------------------------------------------------------------

def random_shape(rng):
    shape = tuple(int(n) for n in rng.integers(1, 9, rng.integers(1, 6)))
    k = rng.random()
    if k < 0.1:
        return shape + (0,) if k < 0.05 else (0,) + shape
    return shape + (int(rng.integers(1, 300)),) if k > 0.7 and len(shape) < 4 else shape


def random_array(rng, dtype, shape):
    dtype = np.dtype(dtype)
    n = math.prod(shape)
    raw = rng.bytes(n * dtype.itemsize)
    a = np.frombuffer(raw, dtype) if dtype.kind != "b" else np.frombuffer(raw, "u1") > 127
    k = rng.random()
    if dtype.kind in "iu" and n:
        i = np.iinfo(dtype)
        if k < 0.6:
            a = a >> rng.integers(0, i.bits, n).astype(dtype)  # all lengths
        edges = np.array([i.min, i.min + 1, 0, 1, 9, 10, 99, 100, i.max - 1, i.max], dtype)
        a = np.where(rng.random(n) < 0.1, rng.choice(edges, n), a)
    elif dtype.kind == "f" and n and k < 0.6:
        a = np.round(rng.uniform(-1000, 1000, n), int(rng.integers(0, 5))).astype(dtype)
    return a.reshape(shape)


@pytest.mark.parametrize("dtype", ["bool", *INTS, *FLOATS])
def test_random_arrays(dtype):
    rng = np.random.default_rng([SEED, *dtype.encode()])
    for _ in range(ARRAYS):
        a = random_array(rng, dtype, random_shape(rng))
        for option in (0, OPT_INDENT_2):
            out = both(a, option)
            if a.dtype.kind != "f":
                assert json.loads(out) == a.tolist()
        if dtype == "float64" and np.isfinite(a).all():
            assert json.loads(out) == a.tolist()
        doc = {"a": a, "b": [a, 1, list(a.ravel()[:50])]}
        both(doc)


def test_random_datetimes():
    rng = np.random.default_rng(SEED)
    for unit, span in [("D", 700_000), ("s", 6 * 10**10), ("ms", 6 * 10**13), ("us", 6 * 10**16), ("ns", 2**63 - 1)]:
        for _ in range(ARRAYS):
            shape = random_shape(rng)
            a = rng.integers(-span, span, shape).astype(f"M8[{unit}]")
            for option in (0, OPT_NAIVE_UTC, OPT_OMIT_MICROSECONDS | OPT_NAIVE_UTC | OPT_UTC_Z, OPT_INDENT_2):
                both(a, option)


# --------------------------------------------------------------------------
# NumPy is not needed
# --------------------------------------------------------------------------

def test_numpy_is_not_imported():
    code = """if True:
        import sys
        sys.modules["numpy"] = None         # makes `import numpy` fail
        import braced, enum
        O = braced.OPT_SERIALIZE_NUMPY
        class C: pass
        class E(enum.Enum): A = 1
        assert braced.dumps([1, "a", 1.5, E.A], option=O) == b'[1,"a",1.5,1]'
        assert braced.dumps(C(), default=lambda o: 1, option=O) == b"1"
        try: braced.dumps(C(), option=O)
        except braced.JSONEncodeError as e: assert str(e) == "Type is not JSON serializable: C"
        assert [m for m in sys.modules if m.startswith("numpy")] == ["numpy"]
        """
    subprocess.run([sys.executable, "-c", code], check=True)
