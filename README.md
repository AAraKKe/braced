<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/wordmark.svg">
    <img alt="braced" src="assets/wordmark.svg">
  </picture>
</p>

<p align="center">
  A JSON library for CPython 3.10 to 3.15 with the interface of <code>orjson</code>.
</p>

<p align="center">
  <a href="https://github.com/AAraKKe/braced/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/AAraKKe/braced/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT Licence" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <a href="#supported-platforms"><img alt="Python 3.10 to 3.15" src="https://img.shields.io/badge/python-3.10--3.15-blue"></a>
</p>

> [!WARNING]
> **Status:** `braced` is an early prerelease and proof of concept, with no promises about stability or support. It is not recommended for production, and its API and behaviour may still change. See the [documentation](docs/) for design, verification, and limits.

`braced` implements [`orjson`](https://github.com/ijl/orjson) 3.13.0's interface with `loads` in C, `dumps` in Rust, and no runtime dependencies. It handles JSON's types along with `datetime`, `date`, `time`, `UUID`, `Enum`, dataclasses, and NumPy arrays, and is written so that hostile input or objects end in a correct result or a Python exception rather than a crash.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/charts/speedup-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/charts/speedup.svg">
    <img alt="braced speedup compared to orjson 3.13.0" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>Speed relative to orjson 3.13.0 on GitHub CI (CPython 3.15, all test documents, geometric mean with error bars).</sub>
</p>

## Installation

```sh
pip install braced
```

Wheels are on PyPI for the [supported platforms](#supported-platforms). Building from source needs a C compiler and Rust 1.89 or newer; see [docs/building.md](docs/building.md).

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

## Compatibility with `orjson`

Replace `import orjson` with `import braced as orjson`; libraries importing `orjson` by name still use it. `braced` supports `OPT_SERIALIZE_NUMPY` without importing NumPy and passes `orjson`'s test suite aside from three tests that check the module name.

Differences that can affect existing code:

- **`JSONEncodeError`:** `except TypeError` still works, but `except braced.JSONEncodeError` no longer catches every other `TypeError`.
- **Non-ASCII strings:** `dumps` does not cache UTF-8 inside non-ASCII `str` objects by default, saving memory at the cost of speed when the same strings are written again and again; pass `braced.OPT_CACHE_UTF8` to opt in.
- **NumPy:** `dumps` accepts at most 254 nested levels, as `orjson` does, and array dimensions count towards that limit; `OPT_STRICT_INTEGER` also applies to NumPy integers.
- **Names:** `repr()`, `__module__`, and `Fragment` errors use `braced`.

See [docs/compatibility.md](docs/compatibility.md) for all types, options, and differences.

## Supported platforms

`braced` supports 64-bit CPython 3.10 to 3.15 with no runtime dependencies. Free-threaded builds of Python (3.13t and later) are not supported: there are no wheels for them and building from source stops with an error. Wheels cover Linux (glibc 2.17 or newer and musl 1.2 or newer), macOS, and Windows on x86-64 and 64-bit Arm; x86-64 needs SSE4.2 and POPCNT or import raises `ImportError`.

On a CPython patch release not on the tested list in [docs/inventory.md](docs/inventory.md), `braced` still works, with slower paths for `loads` and for `dumps` of dicts. Subinterpreters, 32-bit systems, PyPy, and GraalPy are not supported.

## Benchmarks

These tables come from the last published CI run against `orjson` 3.13.0 on CPython 3.15 and may reflect an earlier commit than `main`. They do not yet include NumPy, Windows, or Alpine Linux.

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

See [docs/benchmarks.md](docs/benchmarks.md) for the method, per-document results, error bars, and CPython 3.10 averages and slower cases.

### Wheel sizes

This table compares CPython 3.15 wheels with `orjson` 3.13.0 on PyPI, showing download and unpacked sizes without `.pyc` files; see [docs/building.md](docs/building.md).

<!-- sizes:start -->
| Wheel | Download | orjson | Installed | orjson |
| --- | --: | --: | --: | --: |
| macOS, Apple Silicon | 193 KB | 124 KB | 456 KB | 351 KB |
| Linux, Arm | 197 KB | 129 KB | 563 KB | 338 KB |
| Linux, x86-64 | 205 KB | 130 KB | 423 KB | 337 KB |
| macOS, Intel | 205 KB | 223 KB | 412 KB | 646 KB |
| Windows, x86-64 | 199 KB | 121 KB | 396 KB | 323 KB |
| Windows, Arm | 191 KB | 126 KB | 367 KB | 329 KB |
| Alpine Linux, Arm | 214 KB | 135 KB | 561 KB | 363 KB |
| Alpine Linux, x86-64 | 223 KB | 127 KB | 459 KB | 335 KB |
<!-- sizes:end -->

## Where it is slower

In the last published CPython 3.15 CI run (1 = as fast as `orjson` 3.13.0, below 1 is slower; error bars are in [docs/benchmarks.md](docs/benchmarks.md)):

| Case | Machine | Speed |
| --- | --- | --: |
| `dumps`, repeated non-ASCII strings | all four | 0.36 to 0.49 |
| `dumps`, `github` (real GitHub API document) | Intel Mac | 0.56 |
| `dumps`, escaped strings | Intel Mac / Linux x86-64 | 0.73 / 0.83 |
| `dumps`, deeply nested objects | Intel Mac / Linux Arm / Linux x86-64 | 0.78 / 0.90 / 0.94 |
| `dumps`, `true`/`false`/`null`, new objects | Intel Mac | 0.88 |
| `loads`, escaped strings | Linux Arm | 0.92 |
| `loads`, large integers | Linux Arm | 0.95 |
| `loads`, one object with 20,000 keys | Linux Arm | 0.95 |

- **Repeated non-ASCII `dumps`:** Writing the same non-ASCII strings again takes 2 to 2.8 times as long because `braced` does not cache UTF-8 inside strings by default; pass `braced.OPT_CACHE_UTF8` to opt in.
- **Unbenchmarked features:** `OPT_SORT_KEYS`, `OPT_INDENT_2`, `OPT_NON_STR_KEYS`, `default`, `UUID`, `Enum`, dataclasses, `datetime`, `date`, `time`, and `Fragment` are not benchmarked, so measure your workload.

## Safety

`braced` aims to turn any input or object into a correct result or a Python exception, never a crash or corrupted data; [docs/security.md](docs/security.md) explains how and describes the limits.

- **`dumps` is Rust with no `unsafe` code in its core.** Every output write checks its space, and every `unsafe` block elsewhere is listed in [docs/inventory.md](docs/inventory.md).
- **`loads` is C with strict safety rules.** It checks bounds against reading past the input, checks full key text so hash collisions cannot substitute keys, and guards against freed or changing buffers.
- **CI tests both modules for correctness and memory errors.** It runs `orjson`'s suite, hostile-object and out-of-memory tests, fuzzing, and tools that look for memory errors; see [docs/verification.md](docs/verification.md).
- **Limits:** `loads` is C without compiler-enforced memory safety, `braced` reads internal CPython structures and on tested releases `loads` also writes to them, `Fragment` is not validated as JSON, and there has been no independent audit.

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
