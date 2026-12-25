<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/wordmark.svg">
    <img alt="braced" src="assets/wordmark.svg">
  </picture>
</p>

<p align="center">
  A JSON library for CPython 3.10 to 3.15 with the interface of <code>orjson</code>: <code>loads</code> in C, <code>dumps</code> in Rust, no runtime dependencies.
</p>

<p align="center">
  <a href="https://github.com/AAraKKe/braced/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/AAraKKe/braced/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT Licence" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <a href="#supported-platforms"><img alt="Python 3.10 to 3.15" src="https://img.shields.io/badge/python-3.10--3.15-blue"></a>
</p>

> [!WARNING]
> **Status:** `braced` is an early prerelease and proof of concept, with no promises about stability or support. Its interface follows `orjson` ([differences](docs/compatibility.md)) and may change. It is not recommended for production. See the [documentation](docs/) for design, verification, and limits.

## Installation

Install from PyPI (wheels for the [supported platforms](#supported-platforms); checksums and attestations are on GitHub, see [docs/releases.md](docs/releases.md)):

```sh
pip install braced
```

Building from Git needs CPython 3.10–3.15 headers, Clang or GCC (`clang-cl` with Visual Studio or Build Tools on Windows), and Rust 1.89+ (`cargo` runs offline; [docs/building.md](docs/building.md)):

```sh
pip install git+https://github.com/AAraKKe/braced
```

## Usage

`dumps` returns UTF-8 `bytes`; `loads` parses UTF-8 `bytes`, `bytearray`, `memoryview`, `str`, or other contiguous buffers.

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

`import braced as orjson` covers the shared API; libraries importing `orjson` by name still use `orjson`.

## Compatibility with `orjson`

`braced` implements [`orjson`](https://github.com/ijl/orjson) 3.13.0's interface (`dumps`, `loads`, `Fragment`, `JSONEncodeError`, `JSONDecodeError`, `OPT_*`, `py.typed`), including `datetime`, `UUID`, `Enum`, dataclasses, `frozendict` (3.15), and supported NumPy 1/2 arrays and scalars via `OPT_SERIALIZE_NUMPY` without importing NumPy. `orjson`'s test suite passes aside from three name checks and suite-skipped tests.

Key differences ([docs/compatibility.md](docs/compatibility.md)):

- **`OPT_CACHE_UTF8`:** `braced`-only flag to cache UTF-8 inside non-ASCII `str` objects (off by default).
- **`JSONEncodeError`:** Subclass of `TypeError`, not an alias.
- **NumPy:** `OPT_STRICT_INTEGER` applies to NumPy integers; array dimensions count towards the 254-level limit; empty arrays cap at 64 MiB.
- **`loads`, `Fragment`, names:** `loads` accepts `bytes` subclasses and contiguous buffers (`mmap`); `Fragment.contents` is read-only; names say `braced`.

## Supported platforms

- **Python:** CPython 3.10–3.15 (64-bit, GIL), no runtime dependencies.
- **Wheels:** Linux (`manylinux2014` / glibc 2.17, `musllinux_1_2` / musl 1.2), macOS, Windows — x86-64 and 64-bit Arm.
- **x86-64:** Needs SSE4.2 and POPCNT (`x86-64-v2`), or import raises `ImportError`.
- **CPython patch releases:** Fast list/dict construction in `loads` and direct dict reading in `dumps` activate only when both build and runtime releases are listed as tested and an import self-test passes (on 3.10, `dumps` checks dict tables at import). Otherwise `loads` uses CPython's exported functions and `dumps` uses `PyDict_Next`, which is slower ([docs/architecture.md](docs/architecture.md)).
- **Not supported:** Free-threaded builds (`t`), subinterpreters (`ImportError`), 32-bit, PyPy, GraalPy.

## Benchmarks

Wheels compared against `orjson` 3.13.0 on GitHub CI (geometric mean, 3 jobs × 12 processes, CPython 3.15). The chart and tables come from the last published CI run and may measure an earlier commit than `main`.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/charts/speedup-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/charts/speedup.svg">
    <img alt="braced speedup compared to orjson 3.13.0" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>Speed relative to orjson 3.13.0 on GitHub CI (CPython 3.15, 18 documents, geometric mean with error bars).</sub>
</p>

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

Method, per-document results, error bars, older Python versions, and local `bench/bench.py` runs: [docs/benchmarks.md](docs/benchmarks.md).

### Wheel sizes

CPython 3.15 CI wheels (`BRACED_RUST_STD=private`; [docs/building.md](docs/building.md)) vs `orjson` 3.13.0 on PyPI. Download = `.whl`; Installed = unpacked files without `.pyc` (Linux Arm adds 64 KiB segment padding on disk).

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

- **Repeated non-ASCII `dumps`:** `orjson` caches UTF-8 inside each non-ASCII `str` it writes (keys included), trading memory for speed. `braced` does not by default (slower on repeated calls, faster on fresh strings); `braced.OPT_CACHE_UTF8` opts in (first call slower).
- **Published CPython 3.15 run:** Against `orjson` 3.13.0 on the machines above, `orjson` is also measurably faster on several documents — notably `dumps` of `github` (a real document) on Intel Macs, escaped strings, deep nesting, and some `loads` cases on Linux Arm ([docs/benchmarks.md](docs/benchmarks.md)).
- **Other cases:** Unlisted CPython releases or `BRACED_SAFE_OBJECTS=1`, and unbenchmarked paths (`OPT_SORT_KEYS`, `OPT_INDENT_2`, `OPT_NON_STR_KEYS`, `default`, `UUID`, `Enum`, dataclasses, `datetime`).

## Safety and verification

- **Safe Rust core (`dumps`):** `braced-core` compiles with `#![forbid(unsafe_code)]`. Per-token space checks are designed to exclude the output-buffer overflows published for `orjson` 3.13.0 (`CVE-2026-111186`; `CVE-2026-120505` and `CVE-2026-120506` in CERT/CC [VU#691395](https://kb.cert.org/vuls/id/691395)). `Host` methods that may run Python code take `&mut self`, rejecting borrowed refs after calls at compile time; whether a `braced-py` method can run Python code is checked by review and tests. `unsafe` Rust is confined to `braced-py`, `braced-simd`, and two attributes in `braced-tables`.
- **`loads` in C:** Reads follow explicit margin rules (`csrc/loads/reader.h`). Cache hits compare length and bytes (designed to exclude key confusion like `CVE-2026-111182` in `orjson`). Buffer inputs use CPython's buffer protocol — refusing released views (designed to exclude use-after-free reads like `CVE-2026-111189` in `orjson`) — and are copied before parsing.
- **Internals and limits:** `BRACED_SAFE_OBJECTS=1` disables fast list/dict construction and direct dict reading, but `dumps` still reads `int`, `str`, `list`, `float`, and `datetime` layouts on every version (checked against headers at build time and partly at import, with no fallback). `loads` is C without compiler-enforced memory safety and retains caches plus up to 1 MiB of value stack until exit. `unsafe` Rust is reviewed and tested, not proven; `Fragment` contents are not checked as JSON; there is no independent audit ([docs/security.md](docs/security.md)).
- **Verification:** [docs/inventory.md](docs/inventory.md) (`python tools/inventory.py --check`) lists every `unsafe` block and CPython internal use. Tests cover unit, differential, OOM, hostile inputs/objects, `orjson`'s suite, Rust `compile_fail` tests, Miri (portable path), ASan/UBSan on C code only (`loads` and test-only C `dumps`, not Rust), Linux Valgrind on both modules, and a four-suite fuzzer in CI on Linux and Windows plus a weekly 45-minute workflow (with sanitizers on Linux). See [docs/verification.md](docs/verification.md).

## Documentation

| Document | Contents |
|---|---|
| [docs/compatibility.md](docs/compatibility.md) | Types, options, exceptions, differences from `orjson` |
| [docs/building.md](docs/building.md) | Source builds, Windows, switches, wheels |
| [docs/benchmarks.md](docs/benchmarks.md) | Method, fixtures, error bars, full results |
| [docs/security.md](docs/security.md) | Threat model, safety rules, limits |
| [docs/verification.md](docs/verification.md) | Checks, CI matrix, gaps |
| [docs/inventory.md](docs/inventory.md) | `unsafe` blocks and CPython internals |
| [docs/architecture.md](docs/architecture.md) | C parser and Rust serialiser design |
| [docs/releases.md](docs/releases.md) | Versioning, releases, verifying downloads |
| [docs/provenance.md](docs/provenance.md) | Algorithms, build tools, licences |

## Contributing and security

Issues and pull requests are welcome ([CONTRIBUTING.md](CONTRIBUTING.md), [docs/building.md](docs/building.md)). Report security bugs (crashes, hangs, wrong results, out-of-bounds accesses) privately per [SECURITY.md](SECURITY.md).

## Licence and acknowledgements

[MIT Licence](LICENSE). Third-party notices: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md); origins: [docs/provenance.md](docs/provenance.md).

- **[orjson](https://github.com/ijl/orjson)** — API design and test suite.
- **[zmij](https://github.com/dtolnay/zmij)** (David Tolnay's Rust port of Victor Zverovich's zmij, based on Schubfach) — shortest round-trip float formatting in `dumps`.
- **[fast_float](https://github.com/fastfloat/fast_float)** (Eisel-Lemire) and **[simdjson](https://github.com/simdjson/simdjson)** — decimal-to-float parsing and digit checking in `loads`.
- **[yyjson](https://github.com/ibireme/yyjson)** — most of the `loads` error message texts.
