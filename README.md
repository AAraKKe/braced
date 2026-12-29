<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/wordmark.svg">
    <img alt="braced" src="assets/wordmark.svg">
  </picture>
</p>

<p align="center">
  Fast JSON for Python, with <code>orjson</code>'s interface and experimental support for free-threaded Python.
</p>

<p align="center">
  <a href="https://github.com/AAraKKe/braced/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/AAraKKe/braced/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT Licence" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <a href="#supported-platforms"><img alt="Python 3.11 to 3.15" src="https://img.shields.io/badge/python-3.11--3.15-blue"></a>
</p>

> [!WARNING]
> **Status:** `braced` is an early prerelease and proof of concept, with no promises about stability or support. It is not recommended for production, and its API and behaviour may still change. See the [documentation](docs/) for design, verification, and limits.

`braced` implements [`orjson`](https://github.com/ijl/orjson) 3.13.0's interface with `loads` in C, `dumps` in Rust, and no runtime dependencies. It handles JSON's types along with `datetime`, `date`, `time`, `UUID`, `Enum`, dataclasses, and NumPy arrays, and is written so that hostile input or objects end in a correct result or a Python exception rather than a crash.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/charts/speedup-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/charts/speedup.svg">
    <img alt="braced speed compared with other Python JSON libraries" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>TODO(numbers): caption for the multi-library speed chart on CPython 3.15.</sub>
</p>

## Installation

```sh
pip install braced
```

Prebuilt wheels are on PyPI for the [supported platforms](#supported-platforms). Building from source needs a C compiler and Rust 1.89 or newer; see [docs/building.md](docs/building.md).

## Usage

`dumps` returns UTF-8 `bytes`. `loads` accepts `bytes`, `bytearray`, `memoryview`, and `str`, as well as other objects that hold their bytes in one block of memory, such as `mmap.mmap` or `array.array`.

```python
from datetime import datetime, timezone
import braced

payload = {
    "id": 42,
    "at": datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc),
    "tags": ["json", "python"],
}

raw = braced.dumps(payload, option=braced.OPT_SORT_KEYS | braced.OPT_UTC_Z)
# b'{"at":"2026-12-13T12:00:00Z","id":42,"tags":["json","python"]}'

data = braced.loads(raw)
# {'at': '2026-12-13T12:00:00Z', 'id': 42, 'tags': ['json', 'python']}
```

## Benchmarks

Benchmarks compare `braced` with `ssrJSON`, `orjson`, `msgspec`, `jiter`, `pydantic-core`, `ujson`, `python-rapidjson`, `simplejson`, and Python's `json` on GitHub CI. They measure plain Python objects only: `msgspec` and `pydantic-core` are built for more than plain JSON, including typed decoding and validation, so programs that validate data should compare the whole task.

TODO(numbers): one-sentence summary of the CPython 3.15 multi-library results and whether braced is fastest on every machine, plus a note on any platforms or operations not in the tables below.

<!-- bench:start -->
All 18 documents:

| Machine | Processor | `loads` | `dumps` | `dumps`, new objects |
| --- | --- | --: | --: | --: |
| macOS, Apple Silicon | Apple M1 (Virtual) | ▲ 1.74 (1.70–1.80) | ▲ 1.72 (1.67–1.78) | ▲ 1.87 (1.81–1.92) |
| Linux, Arm | Neoverse-N2 | ▲ 1.52 (1.51–1.53) | ▲ 1.26 (1.25–1.27) | ▲ 1.38 (1.36–1.39) |
| Linux, x86-64 | AMD EPYC 7763 64-Core Processor / Intel(R) Xeon(R) 6975P-C | ▲ 1.64 (1.56–1.69) | ▲ 1.12 (1.04–1.25) | ▲ 1.25 (1.18–1.38) |
| macOS, Intel | Intel(R) Core(TM) i7-8700B CPU @ 3.20GHz | ▲ 1.53 (1.51–1.54) | ▲ 1.23 (1.21–1.24) | ▲ 1.32 (1.30–1.33) |

The four real documents among them:

| Machine | Processor | `loads` | `dumps` | `dumps`, new objects |
| --- | --- | --: | --: | --: |
| macOS, Apple Silicon | Apple M1 (Virtual) | ▲ 2.00 (1.93–2.14) | ▲ 1.45 (1.34–1.57) | ▲ 1.55 (1.40–1.65) |
| Linux, Arm | Neoverse-N2 | ▲ 1.72 (1.70–1.74) | ▲ 1.23 (1.22–1.25) | ▲ 1.28 (1.26–1.30) |
| Linux, x86-64 | AMD EPYC 7763 64-Core Processor / Intel(R) Xeon(R) 6975P-C | ▲ 1.82 (1.72–1.89) | = 1.09 (0.99–1.30) | ▲ 1.16 (1.06–1.34) |
| macOS, Intel | Intel(R) Core(TM) i7-8700B CPU @ 3.20GHz | ▲ 1.72 (1.68–1.76) | = 0.971 (0.939–1.002) | ▲ 1.06 (1.02–1.10) |

▲ faster, ▼ slower, = no measurable difference (the interval contains 1). In brackets: the error bar.
<!-- bench:end -->

See [docs/benchmarks.md](docs/benchmarks.md) for the method, per-document results, error bars, and CPython 3.11 results.

### Where it is slower

TODO(numbers): table and summary of the CPython 3.15 cases where another library is measurably faster than braced, including the repeated non-ASCII `dumps` ratio.

- **Repeated non-ASCII `dumps`:** `braced` does not cache UTF-8 inside non-ASCII `str` objects by default, which saves memory but is slower when the same strings are written again and again; pass `braced.OPT_CACHE_UTF8` to opt in.
- **Unbenchmarked features:** `OPT_SORT_KEYS`, `OPT_INDENT_2`, `OPT_NON_STR_KEYS`, `default`, `UUID`, `Enum`, dataclasses, `datetime`, `date`, `time`, and `Fragment` are not in the main benchmark, so measure your own workload.

## Free-threaded Python

`braced` has experimental support for 64-bit free-threaded CPython 3.14.1t and later and 3.15t, with prebuilt wheels for all 64-bit platforms; 3.13t, 3.14.0t, and 32-bit free-threaded builds are not supported. Importing `braced` leaves the GIL off, so `loads` and `dumps` run concurrently across threads. Free-threaded behaviour can change in any release while experimental; see [docs/releases.md](docs/releases.md).

Two things differ without the GIL. First, `dumps` raises `RuntimeError` if another thread adds or removes keys of a dict while values inside it are being written, and each container is written as it was at one moment rather than as a whole-document snapshot. Second, NumPy arrays require NumPy 2.4.2 or newer, and while an array is serialised other threads may write to its elements, but must not resize it, set its `shape`, `strides`, or `dtype`, or call `__setstate__`; see [docs/compatibility.md](docs/compatibility.md) and [docs/security.md](docs/security.md).

## Switching from `orjson`

Replace `import orjson` with `import braced as orjson`; libraries that import `orjson` by name still use it. `braced` supports `OPT_SERIALIZE_NUMPY` without importing NumPy and passes `orjson`'s test suite aside from three tests that check the module name, plus two on free-threaded builds where `braced` accepts `memoryview` and `BytesIO` buffers.

Differences that can affect existing code:

- **`JSONEncodeError`:** `except TypeError` still works, but `except braced.JSONEncodeError` no longer catches every other `TypeError`.
- **Non-ASCII strings:** `dumps` does not cache UTF-8 inside non-ASCII `str` objects by default, saving memory at the cost of speed on repeated writes; pass `braced.OPT_CACHE_UTF8` to opt in.
- **Nesting and NumPy:** `dumps` accepts at most 254 nested levels for all containers, including tuples and NumPy array dimensions; `OPT_STRICT_INTEGER` also applies to NumPy integers.
- **Dicts, options, and names:** Changing a dict's size during `dumps` raises `RuntimeError`, unknown option bits raise `JSONEncodeError`, and `repr()`, `__module__`, and `Fragment` errors use `braced`.

See [docs/compatibility.md](docs/compatibility.md) for all types, options, and differences.

## Supported platforms

`braced` supports CPython 3.11 to 3.15 with no runtime dependencies, plus experimental 64-bit free-threaded CPython 3.14.1t and later and 3.15t. Prebuilt wheels cover 64-bit Linux (glibc 2.17 or newer and musl 1.2 or newer), macOS, and Windows on x86-64 and Arm. For 32-bit Linux with glibc, wheels cover `i686` from glibc 2.17 and `armv7l` from glibc 2.31. On x86-64 a processor with SSE4.2 and POPCNT is required, and on `i686` SSSE3 and SSE4.1, or import raises `ImportError`.

On a CPython patch release not on the tested list in [docs/inventory.md](docs/inventory.md), `braced` still works, with slower paths for `loads` and for `dumps` of dicts. Subinterpreters, PyPy, and GraalPy are not supported.

## Safety

`braced` aims to turn any input or object into a correct result or a Python exception, never a crash or corrupted data; [docs/security.md](docs/security.md) explains how and describes the limits.

- **`dumps` is Rust with no `unsafe` code in its core.** Every output write checks its space, and every `unsafe` block elsewhere is listed in [docs/inventory.md](docs/inventory.md).
- **`loads` is C with strict safety rules.** It checks bounds against reading past the input, checks full key text so hash collisions cannot substitute keys, and guards against freed or changing buffers.
- **CI tests both modules for correctness and memory errors.** It runs `orjson`'s suite, hostile-object, out-of-memory, and multi-threaded tests, fuzzing, and tools that look for memory errors and data races; see [docs/verification.md](docs/verification.md).
- **Limits:** `loads` is C without compiler-enforced memory safety, `braced` reads internal CPython structures and on tested releases `loads` also writes to them, free-threaded support is experimental, `Fragment` is not validated as JSON, and there has been no independent audit.

## Documentation

| Document | Contents |
|---|---|
| [docs/compatibility.md](docs/compatibility.md) | Types, options, differences |
| [docs/building.md](docs/building.md) | Source builds and wheels |
| [docs/benchmarks.md](docs/benchmarks.md) | Method, error bars, results |
| [docs/security.md](docs/security.md) | Threat model, design, limits |
| [docs/verification.md](docs/verification.md) | Tests, fuzzing, gaps |
| [docs/inventory.md](docs/inventory.md) | `unsafe` blocks, CPython internals |
| [docs/architecture.md](docs/architecture.md) | C parser and Rust serialiser |
| [docs/releases.md](docs/releases.md) | Versioning, verifying downloads |
| [docs/provenance.md](docs/provenance.md) | Algorithms, tools, licences |

## Contributing and security

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Report security issues privately by following [SECURITY.md](SECURITY.md), not in public.

## Licence and acknowledgements

`braced` uses the [MIT Licence](LICENSE). Third-party notices are in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md); origins are in [docs/provenance.md](docs/provenance.md).

- **[orjson](https://github.com/ijl/orjson)** provides the API design and test suite.
- **[zmij](https://github.com/dtolnay/zmij)** (David Tolnay's Rust port of Victor Zverovich's zmij, based on Schubfach): `dumps` float formatting is derived from it.
- **[fast_float](https://github.com/fastfloat/fast_float)** (Eisel-Lemire) and **[simdjson](https://github.com/simdjson/simdjson)**: `loads` float parsing and digit checks are derived from them.
- **[yyjson](https://github.com/ibireme/yyjson)** provides most `loads` error messages.
