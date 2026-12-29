# Compatibility

braced implements the Python interface of [orjson](https://github.com/ijl/orjson) 3.13.0: the same functions,
the same options with the same values, the same exception types and, for the supported types, the same output.

"Compatible" means three things here:

1. Code that uses the interface listed below works after replacing `import orjson` with `import braced`,
   unless it relies on something listed under [Differences](#differences).
2. orjson's own test suite passes with braced in its place, with the exceptions listed under
   [How compatibility is checked](#how-compatibility-is-checked).
3. Where Python's `json` and the JSON standard (RFC 8259) define a result, they take precedence over
   compatibility.

It does not mean that braced is a drop-in binary replacement, or that a package called `orjson` is
installed. Libraries that import `orjson` by name go on using orjson.

## Interface

```python
braced.dumps(obj, default=None, option=None) -> bytes
braced.loads(data) -> Any
braced.Fragment(contents)
braced.JSONEncodeError      # subclass of TypeError
braced.JSONDecodeError      # subclass of json.JSONDecodeError, hence of ValueError
braced.OPT_...
```

The first argument of both functions is positional only. The package has type annotations (`py.typed`).

### `loads`

Accepts `bytes`, `bytearray`, `memoryview` and `str`. Other objects that offer a contiguous buffer, for example
`mmap`, work as well. Subclasses of `str` are rejected.

The input must be one JSON document in valid UTF-8. `NaN`, `Infinity`, comments, trailing commas, a byte order
mark, lone surrogate escapes and empty input are errors. The exception has `msg`, `doc`, `pos`, `lineno` and
`colno`, with positions counted in characters.

### `dumps`

| Type | Output |
|---|---|
| `str` | string; text with lone surrogates is an error |
| `int` | number from -2^63 to 2^64-1, with `OPT_STRICT_INTEGER` from -(2^53 - 1) to 2^53 - 1; others are an error |
| `float` | shortest form that reads back as the same value; `nan` and infinities become `null` |
| `bool`, `None` | `true`, `false`, `null` |
| `list`, `tuple` | array |
| `dict` | object; keys must be `str` unless `OPT_NON_STR_KEYS` is set |
| `frozendict` (Python 3.15) | object |
| dataclass instances | object, without attributes whose name begins with an underscore |
| `datetime.datetime`, `date`, `time` | RFC 3339 string; a `time` must not have a time zone |
| `uuid.UUID` | string |
| `enum.Enum` members | their value |
| subclasses of `str`, `int`, `list`, `dict` | like the base type; as keys of dicts, subclasses of `str` need `OPT_NON_STR_KEYS` |
| `Fragment` | its contents, unchanged and not checked as JSON; they must be `bytes` or `str`, and a `str` must not contain lone surrogates |
| NumPy arrays and scalars, with `OPT_SERIALIZE_NUMPY` | see [NumPy](#numpy) |

Everything else goes to `default`, or raises `JSONEncodeError` without one. That includes named tuples and
other subclasses of `tuple`, subclasses of `float`, `set`, `bytes` and `decimal.Decimal`.

The UTC offset of a `datetime` is asked for in one of three ways. The first that fits the time zone object is used:

| The time zone has an attribute | Call | Meant for |
|---|---|---|
| `convert` | `utcoffset()` of the `datetime` | pendulum |
| `normalize` | `normalize(datetime)` of the time zone, then `utcoffset()` of the result | pytz |
| `dst` | `utcoffset(datetime)` of the time zone | `zoneinfo`, `datetime.timezone`, dateutil |

`datetime.timezone.utc` needs no call. An object with none of these attributes is an error.

### Exceptions

| Function | Exception | When |
|---|---|---|
| `dumps` | `JSONEncodeError` | anything that cannot be serialized, wrong arguments and options |
| | `RuntimeError` | a dict changed its size during the call |
| | `RecursionError` | too little stack is left, or Python's recursion limit is reached |
| `loads` | `JSONDecodeError` | an invalid document, or an object that cannot be read |
| | `TypeError` | a wrong number of arguments |
| | what the `__buffer__` method of the input raised | if it is not derived from `Exception`, for example `KeyboardInterrupt` |
| both | `MemoryError` | an allocation failed |
| `import braced` | `ImportError` | [platforms](#platforms), and a [check](architecture.md#checking-cpythons-layouts) that failed |

`dumps` turns every exception of a `default` function, a property or a time zone into a `JSONEncodeError` with the original as
its `__cause__`. That includes `KeyboardInterrupt` and `SystemExit`, so a program that is interrupted during such a call sees a
`JSONEncodeError`. The exception to that is `MemoryError`: wherever memory runs out during a call, also in a property or a time
zone, `dumps` raises it as it is, and the process goes on. Only one that comes from a `default` function is the cause of a
`JSONEncodeError` like any other. A `SystemError` would be a bug in braced: see [security.md](security.md).

### Options

Combine options with `|`.

| Option | Effect |
|---|---|
| `OPT_APPEND_NEWLINE` | ends the output with a newline |
| `OPT_INDENT_2` | indents by two spaces |
| `OPT_NAIVE_UTC` | treats a `datetime` without a time zone as UTC |
| `OPT_NON_STR_KEYS` | allows keys of other types, for example `int`, `float`, `bool`, `None`, dates, `UUID` and enums |
| `OPT_OMIT_MICROSECONDS` | leaves out fractions of seconds |
| `OPT_PASSTHROUGH_DATACLASS` | gives dataclass instances to `default` |
| `OPT_PASSTHROUGH_DATETIME` | gives `datetime`, `date` and `time` objects to `default` |
| `OPT_PASSTHROUGH_SUBCLASS` | gives subclasses of built-in types to `default` |
| `OPT_SORT_KEYS` | sorts the keys of dicts |
| `OPT_STRICT_INTEGER` | limits integers to 53 bits, except in keys |
| `OPT_UTC_Z` | writes `Z` instead of `+00:00` |
| `OPT_SERIALIZE_DATACLASS`, `OPT_SERIALIZE_UUID` | accepted, no effect: both are always on |
| `OPT_SERIALIZE_NUMPY` | writes NumPy arrays and scalars, see [NumPy](#numpy) |
| `OPT_CACHE_UTF8` | only in braced, see below |

An unknown option bit raises `JSONEncodeError`.

### `OPT_CACHE_UTF8`

CPython can store the UTF-8 form of a non-ASCII `str` inside the object. Serializing the same object again is
then faster. The copy costs the length of the UTF-8 text plus one byte, and stays for as long as the string
does.

orjson stores it on every call. braced does not by default, because:

- The strings belong to the caller. Their memory use should not grow because they were serialized.
- The gain exists only if the same objects are serialized again. Most programs build a result, serialize it
  once and drop it.

Set `OPT_CACHE_UTF8` if you serialize the same non-ASCII strings repeatedly. The output is the same with and
without it. If another caller has already stored the UTF-8 form, braced uses it in either case. The first call
with the option is slower, since it has to create the copies, and copies are only stored if the call succeeds.

ASCII strings are not affected; for them both forms are the same memory.

### NumPy

With `OPT_SERIALIZE_NUMPY`, `dumps` writes these objects of NumPy 1 and 2. Without it, they go to `default`.

| NumPy object | Output |
|---|---|
| `numpy.ndarray` | array, nested once for each dimension |
| `bool` | `true`, `false` |
| `int8` to `int64`, `uint8` to `uint64` | number; `OPT_STRICT_INTEGER` limits it to 53 bits |
| `float64` | like a Python `float` |
| `float32`, `float16` | shortest form that reads back as the same `float32`; `nan` and infinities become `null` |
| `datetime64` | RFC 3339 string |

The types below the first are supported as scalars and as the data type of an array. `numpy.intp`, `numpy.intc` and similar
names are mostly other names for them. Where NumPy has a separate type, for example `numpy.longlong` next to a `numpy.int64` of the same
size, arrays of it are supported, and scalars go to `default`.

- **Arrays** must be C contiguous, have at least one dimension and the byte order of the machine. braced reads their memory
  directly and makes no Python objects of the elements.
- **Other arrays** go to `default`: those that are not contiguous, those without dimensions, those of another data type
  (strings, objects, records, complex numbers, `timedelta64`, `longdouble` where it is larger than a `float64`), and subclasses of
  `ndarray`. `default=lambda o: o.tolist()` writes many of them. Arrays in the other byte order are an error in any
  case.
- **`datetime64`** has no time zone. `OPT_NAIVE_UTC`, `OPT_UTC_Z` and `OPT_OMIT_MICROSECONDS` apply as they do to a
  `datetime.datetime`. Digits after the microseconds are dropped. Units from years to nanoseconds work, with multiples such as
  `datetime64[15m]`; smaller units are an error. Years 0 to 9999 can be written, in single nanoseconds only 1677 to 2262, the range of 64 bits. `NaT` and
  values outside of these are an error, also if there is a `default`.
- **Keys** of dicts cannot be NumPy scalars, not even with `OPT_NON_STR_KEYS`.
- **Arrays without elements** are written as the lists that they correspond to. One whose empty brackets would
  take more than 64 MiB is an error: an array of shape `(10**9, 0)` has no data but a text of 3 GB.

On [free-threaded builds](#platforms), arrays need NumPy 2.4.2 or newer. Those of older versions go to `default`.

NumPy is not a dependency. braced never imports it, and recognizes its types when it meets them. NumPy has no
wheels for 32-bit Linux. braced is tested there with one built from source, for Python 3.14 on i686, and on 32-bit Arm when
the machine runs that code itself (see [verification](verification.md#where-each-check-runs)).

## Differences

| Subject | braced |
|---|---|
| NumPy integers | `OPT_STRICT_INTEGER` applies to them, in arrays as well |
| NumPy arrays | their dimensions count towards the nesting limit; the size of those without elements is limited; error messages say what is not supported |
| UTF-8 forms of strings | not stored by `dumps` unless requested, see above. `loads` of a `str` that is not ASCII stores the form in it, as [CPython does](architecture.md#input) |
| Names | `repr()` and the error text about `Fragment` say `braced`, and `__module__` begins with it |
| `Fragment` | has a read-only attribute `contents`; the type annotations do not call it a tuple |
| `JSONEncodeError` | a class of its own, derived from `TypeError`. In orjson it is another name for `TypeError`, so an `except` clause with it catches more there |
| Input of `loads` | subclasses of `bytes` and other objects with a contiguous buffer are accepted as well |
| Options | `OPT_CACHE_UTF8` exists only in braced; orjson does not know its value. A value with a bit that stands for no option is an error, where orjson may ignore it |
| Nesting limit | tuples count towards the 254 levels of `dumps` like all other containers. orjson writes tuples that are nested more deeply |
| Dicts that change | if a dict changes its size during the call, for example in `default`, `dumps` raises `RuntimeError`, which `except TypeError` does not catch |

### Details that braced defines

Code should not depend on how another library handles these cases. braced does the following:

- Every container counts towards the nesting limit of `dumps` (254), tuples and dataclasses included.
- UTC offsets are rounded to the nearest minute and carried into the hour, up to `±23:59`.
- Fractions of seconds always have six digits. They are left out if they are zero.
- With `OPT_SORT_KEYS`, keys are ordered by their UTF-8 bytes. Keys that are equal after conversion with
  `OPT_NON_STR_KEYS` keep the order they had in the dict.
- Duplicate keys in the input of `loads`: the last value wins.
- Integers outside the range from -2^63 to 2^64-1 become the nearest `float` in `loads`. A number too large for a
  `float` is an error.
- If a dict changes its size while it is serialized, `dumps` raises `RuntimeError`. If a list gets shorter, the
  output ends there; elements added to it during the call are not written.
- An exception in `utcoffset()`, in a property or in an enum's `value` becomes a `JSONEncodeError` with the
  original exception as its cause. `MemoryError` is raised as it is, except when it comes from `default`.

## Platforms

braced is an early version. This is what it is built for and tested on.

| | Works | Does not work |
|---|---|---|
| Python | CPython 3.11 to 3.15; experimental: free-threaded builds of 3.14.1 and later, and of 3.15 | free-threaded builds of 3.13 and 3.14.0 and for 32-bit systems, PyPy, GraalPy; CPython 3.10, for which braced 0.0.2 is the last version |
| Interpreters | the main interpreter, also after the host has ended and restarted Python | subinterpreters: the import raises `ImportError` |
| Wheels, 64-bit | Linux (glibc 2.17 and musl 1.2), macOS and Windows, each for x86-64 and 64-bit Arm; also for free-threaded builds of 3.14 and 3.15 | other systems: `pip` builds braced from source |
| Wheels, 32-bit | Linux with glibc: i686 from 2.17, ARMv7 with hardware floating point (armv7l) from 2.31 | musl, Windows, free-threaded builds |
| Processors | x86-64 with SSE4.2 and POPCNT (x86-64-v2), i686 with SSSE3 and SSE4.1; every 64-bit Arm; ARMv7 with VFPv3-D16 | older x86 ones: the import raises `ImportError` |

Subinterpreters are excluded because caches and exception classes are shared by the whole process.

On free-threaded builds `loads` and `dumps` run in several threads at the same time, and importing braced leaves the GIL off. Two
things are different there:

- `dumps` raises `RuntimeError` if another thread adds or removes keys of a dict while it writes something in that dict. Other changes by other
  threads end up in the output or not. Each container is written as it was at one moment or another.
- NumPy arrays need NumPy 2.4.2 or newer; those of older versions go to `default`. While an array is serialized, other threads may write to
  its elements, but must not [resize it, set its `shape`, `strides` or `dtype`, or call its `__setstate__`](security.md#limits).

CPython patch releases that braced does not list as tested work, more slowly: unless both the release that braced was
built with and the one it runs on are listed, `loads` builds lists and dicts, and `dumps` reads the entries of dicts, through
CPython's public functions. See [fast objects](architecture.md#fast-objects) and [building.md](building.md#cpython-releases).

On a 32-bit system the results are the same, for integers of up to 64 bits as well. Two things differ: the
[fast objects](architecture.md#fast-objects) are off, so lists and dicts are built and dicts are read with CPython's
functions, and a document can have at most 2 GiB, the limit of CPython for any object there. The address space usually runs
out before that.

## How compatibility is checked

### orjson's test suite

[`tools/run_orjson_suite.py`](../tools/run_orjson_suite.py) runs the tests of orjson 3.13.0, unmodified, with
braced in place of the `orjson` module:

```sh
python tools/fetch_test_data.py          # once: orjson's sources, at a pinned commit
python tools/run_orjson_suite.py -q
python tools/run_orjson_suite.py --lib orjson -q   # for comparison: orjson itself
```

The tests are not part of this repository. CI runs the suite on each supported Python version, and against each
wheel.

The script leaves out three tests that compare a name with the string `orjson`: `test_dumps_module_str` and
`test_loads_module_str` in `test_api.py`, and `test_fragment_repr` in `test_fragment.py`. On free-threaded Python it also
leaves out two that expect `loads` to refuse a `memoryview` and a `BytesIO` buffer
there; braced accepts both.

**12 tests are skipped** by conditions in the suite itself (4 on Python 3.15), when all packages of the dependency group
`test` are installed:

| Reason | Tests |
|---|---|
| `frozendict` needs Python 3.15 | 8 |
| the suite turns the test off (`test_numpy.py`) | 1 |
| only for a library without `memoryview` or `bytearray` support | 2 |
| needs `ORJSON_RUNNER_MEMORY_GIB` to be set | 1 |

### braced's own tests

- [`test_dumps_differential.py`](../tests/test_dumps_differential.py) and
  [`test_loads_differential.py`](../tests/test_loads_differential.py) compare results and errors with orjson on
  random documents.
- [`test_dumps_rs.py`](../tests/test_dumps_rs.py) checks every supported type against fixed output.
- [`test_loads_numbers.py`](../tests/test_loads_numbers.py) compares numbers bit by bit with Python's `float()`
  and `int()`.
