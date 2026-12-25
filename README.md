<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/wordmark.svg">
    <img alt="braced" src="assets/wordmark.svg">
  </picture>
</p>

<p align="center">
  A fast JSON library for CPython with an orjson-compatible API, written in C and Rust.
</p>

<p align="center">
  <a href="https://github.com/AAraKKe/braced/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/AAraKKe/braced/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT Licence" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <a href="#status"><img alt="Python 3.10 to 3.15" src="https://img.shields.io/badge/python-3.10--3.15-blue"></a>
</p>

> [!WARNING]
> **Status:** `braced` is an early version. Its interface follows `orjson`, with the differences listed in [docs/compatibility.md](docs/compatibility.md), and may still change. It is not yet recommended for production. The [documentation](docs/) describes the design, how it is tested, and its limits.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/charts/speedup-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/charts/speedup.svg">
    <img alt="braced speedup compared to orjson 3.13.0" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>Speed relative to orjson 3.13.0 on GitHub's CI machines (CPython 3.15, all test documents, geometric mean with error bars). The numbers are in the table below.</sub>
</p>

## Why braced

`braced` started as an experiment after memory-safety bugs were published in `orjson` 3.13.0 without a fixed release. The goal was to see how much faster and safer an `orjson`-compatible JSON library could be.

It implements `braced.loads` in C and `braced.dumps` in Rust, with the serialiser's core logic written in safe Rust. On CPython 3.15 across four CI machines, `braced` averages **1.52 (1.51–1.53) to 1.74 (1.70–1.80)** times the speed of `orjson` 3.13.0 for `loads` and **1.12 (1.04–1.25) to 1.72 (1.67–1.78)** times for `dumps`, while passing `orjson`'s test suite alongside its own tests.

The API and option flags match `orjson`; intentional differences are listed in [docs/compatibility.md](docs/compatibility.md). The name means both "what sits between braces" and "braced with C and Rust".

## Installing

Wheels for the platforms under [Status](#status) are on PyPI:

```bash
pip install braced
```

To build from Git instead, you need a C compiler and Rust 1.89 or newer (see [docs/building.md](docs/building.md) for build options and development setup):

```bash
pip install git+https://github.com/AAraKKe/braced
```

The API matches `orjson`: `dumps` returns UTF-8 `bytes`, `loads` accepts `bytes`, `bytearray`, `memoryview`, or `str`, and the `OPT_*` flags, `default` callback, `Fragment`, `JSONEncodeError`, and `JSONDecodeError` follow the same signatures.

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
```

Replacing `import orjson` with `import braced as orjson` covers the shared API; review [docs/compatibility.md](docs/compatibility.md) for the exact differences.

## Benchmarks and size

Benchmarks compare `braced` against `orjson` 3.13.0 on GitHub's CI machines across all test documents (geometric mean). On CPython 3.15:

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

A few details behind the averages:

- **Real documents:** `loads` is faster for `twitter`, `github`, `citm_catalog` and `canada` on all four machines, from **1.20 (1.17–1.24)** to **2.41 (2.21–2.72)**. `dumps` is faster on both Arm machines in 7 of 8 cases, and `github` on Apple Silicon shows no measurable difference. On Linux x86-64 only `github` is measurably faster. On the Intel Mac the other three are faster and `github` is slower, at **0.56 (0.51–0.59)**.
- **Linux x86-64:** the `dumps` figure depends on the processor that GitHub assigns, so its error bar is wide.
- **Older Python versions:** on CPython 3.10 the averages are **1.33 (1.32–1.35)** to **1.51 (1.46–1.55)** for `loads` and **1.02 (0.99–1.04)** to **1.39 (1.36–1.43)** for `dumps`; the lowest, on Linux x86-64, is no measurable difference.
- **Error bars:** every figure comes from three jobs for each machine, with 12 processes each. The bar reaches over the 95% intervals of all three.

`braced`'s wheels are larger than `orjson`'s, both to download and installed, on every platform except Intel Macs, where `orjson`'s wheel contains the code for both kinds of Mac. On Linux Arm, much of the installed size is empty padding for systems with 64 KB memory pages; it uses disk space, not memory. The table is for CPython 3.15. The wheels for 32-bit Linux are not in it, see [docs/building.md](docs/building.md).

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

See [docs/benchmarks.md](docs/benchmarks.md) for the benchmark method, fixtures, and full per-document numbers.

## Where it is slower

These are the cases where `orjson` 3.13.0 is measurably faster on CPython 3.15. Below 1 means `braced` is slower; [docs/benchmarks.md](docs/benchmarks.md) has every document, and Python 3.10.

| Case | Where | Speed |
|---|---|--:|
| `dumps` of the same non-ASCII strings again and again | all machines | 0.36 (0.32–0.44) to 0.49 (0.45–0.58) |
| `dumps` of the `github` document | macOS Intel | 0.56 (0.51–0.59) |
| `dumps` of strings full of characters that need escaping | macOS Intel | 0.73 (0.68–0.79) |
| | Linux x86-64 | 0.83 (0.72–0.90) |
| `dumps` of deeply nested objects | macOS Intel | 0.78 (0.72–0.85) |
| | Linux Arm | 0.90 (0.88–0.92) |
| | Linux x86-64 | 0.94 (0.86–0.99) |
| `dumps` of `true`, `false` and `null`, new objects | macOS Intel | 0.88 (0.86–0.91) |
| `loads` of escaped strings | Linux Arm | 0.92 (0.92–0.93) |
| `loads` of large integers | Linux Arm | 0.95 (0.95–0.96) |
| `loads` of one object with 20,000 keys | Linux Arm | 0.95 (0.94–0.96) |

The `dumps` rows are for the same objects again and again, unless they say otherwise. `github`, the strings to escape and the deeply nested objects are measurably slower with new objects as well, on the same machines, at 0.60 (0.55–0.64) to 0.92 (0.81–0.98).

The first row is a deliberate choice. `orjson` leaves a UTF-8 copy inside each Python string it writes, which makes the next time faster but holds memory for as long as the string lives. `braced` only does that if you pass `braced.OPT_CACHE_UTF8`. The first time non-ASCII strings are written, `braced` is **2.01 (1.85–2.17) to 2.66 (2.48–2.85)** times as fast.

## Safety

Five memory-safety problems in `orjson` 3.13.0 have been published: `CVE-2026-111186`, `CVE-2026-111182`, `CVE-2026-111189`, and the two in CERT/CC note [VU#691395](https://kb.cert.org/vuls/id/691395). `braced` is designed to exclude these classes of bug; [docs/security.md](docs/security.md) explains how for each one and describes the limits of the design.

- **Confined `unsafe` in `dumps`:** `braced-core`, which holds the serialiser's logic, forbids `unsafe` Rust at compile time. `unsafe` blocks are confined to two other crates: the one that talks to CPython, and the vector instructions. `loads` is written in C.
- **Compatibility and unit tests:** `orjson`'s own test suite passes (aside from three name checks; see [docs/compatibility.md](docs/compatibility.md)), alongside `braced`'s own unit, differential, and allocation-failure tests.
- **Hostile inputs and fuzzing:** Dedicated suites test hostile inputs and hostile objects, such as callbacks that mutate containers during serialisation. A four-suite fuzzing harness runs in CI on every change and in a longer weekly job, treating crashes, hangs, and wrong results as failures.
- **Sanitizers and Miri:** The C module is tested with AddressSanitizer and UBSan. The `unsafe` Rust code that talks to CPython is tested under Miri against a simulated CPython (using the portable path rather than SIMD).

See [docs/security.md](docs/security.md) for the threat model, verification details, and limits, and [docs/architecture.md](docs/architecture.md) for how the C and Rust halves fit together.

## Status

**What works**

- CPython 3.10 to 3.15 (with the GIL) with no runtime dependencies.
- Built and tested in CI on Linux (glibc and musl, x86-64 and Arm; with glibc also 32-bit x86 and Arm), macOS (Apple Silicon and Intel) and Windows (x86-64 and Arm).
- On x86-64, requires a processor with SSE4.2 and POPCNT (the level x86-64-v2), on 32-bit x86 SSSE3 and SSE4.1; otherwise importing fails with a clear error.

**Not supported yet**

- **Free-threaded Python** (`t` builds) and **subinterpreters** (importing outside the main interpreter raises `ImportError`).

## Documentation

| Document | Topic |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Split between the C parser and Rust serialiser |
| [docs/compatibility.md](docs/compatibility.md) | API coverage and differences from `orjson` |
| [docs/security.md](docs/security.md) | Threat model, safety rules, and limits |
| [docs/inventory.md](docs/inventory.md) | Every `unsafe` block and every use of CPython internals |
| [docs/verification.md](docs/verification.md) | What is tested, where, and what is not |
| [docs/provenance.md](docs/provenance.md) | Origin of the algorithms, and licences |
| [docs/benchmarks.md](docs/benchmarks.md) | Benchmark harness, fixtures, and full numbers |
| [docs/building.md](docs/building.md) | Building from source, options, and running tests |
| [docs/releases.md](docs/releases.md) | Versioning policy, and how to verify a release |

## Contributing and security

Bug reports, platform testing, and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request and [docs/building.md](docs/building.md) to set up a local build.

To report a security issue privately, follow [SECURITY.md](SECURITY.md) rather than opening a public issue.

## Licence and acknowledgements

`braced` is released under the [MIT Licence](LICENSE). Third-party attributions are collected in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

This project builds on prior work from the ecosystem:

- **[orjson](https://github.com/ijl/orjson)** for the API design and its test-suite.
- **zmij** for the shortest round-trip float formatting algorithm ported into `dumps`.
- **Eisel-Lemire** for fast decimal-to-float parsing in `loads`.
