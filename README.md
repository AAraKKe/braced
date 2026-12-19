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
> `braced` is a proof of concept and is not ready for use. It explores how much faster and safer an `orjson`-compatible JSON library can be, so do not use it in production. Nothing is on PyPI, and the API and behaviour may still change.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/charts/speedup-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/charts/speedup.svg">
    <img alt="braced speedup compared to orjson 3.13.0" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>Speed relative to orjson 3.13.0 on GitHub's CI machines (CPython 3.15, 18 test documents, geometric mean: Apple Silicon Mac 1.79x <code>loads</code> / 1.84x <code>dumps</code>, Linux Arm 1.52x / 1.34x, Linux x86-64 1.65x / 1.13x, Intel Mac 1.53x / 1.30x).</sub>
</p>

## Why braced

`braced` started as an experiment after memory-safety bugs were published in `orjson` 3.13.0 without a fixed release. The goal was to see how much faster and safer an `orjson`-compatible JSON library could be.

It implements `braced.loads` in C and `braced.dumps` in Rust, with the serialiser's core logic written in safe Rust. On CPython 3.15 across four CI machines, `braced` averages **1.52x to 1.79x** the speed of `orjson` 3.13.0 for `loads` and **1.13x to 1.84x** for `dumps`, while passing `orjson`'s test suite (excluding NumPy) alongside its own tests.

The API and option flags match `orjson`; intentional differences are listed in [docs/compatibility.md](docs/compatibility.md). The name means both "what sits between braces" and "braced with C and Rust".

## Trying it from source

`braced` is not on PyPI. To try it, build from Git with a C compiler and Rust 1.89 or newer (see [docs/building.md](docs/building.md) for build options and development setup):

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

Benchmarks compare `braced` against `orjson` 3.13.0 on GitHub's CI machines across 18 test documents (geometric mean). On CPython 3.15:

<!-- bench:start -->
| Machine | Processor | `loads` | `dumps` |
| --- | --- | --: | --: |
| macOS, Apple Silicon | Apple M1 (Virtual) | 1.79x | 1.84x |
| Linux, Arm | Neoverse-N2 | 1.52x | 1.34x |
| Linux, x86-64 | INTEL(R) XEON(R) PLATINUM 8573C | 1.65x | 1.13x |
| macOS, Intel | Intel(R) Core(TM) i7-8700B CPU @ 3.20GHz | 1.53x | 1.30x |
<!-- bench:end -->

A few details behind the averages:

- **Real documents:** Across `twitter`, `github`, `citm_catalog`, and `canada` on all four machines, `loads` is **1.22x to 2.52x**. `dumps` is **0.94x to 2.14x**, except for `github` on the Intel Mac, which is slower at **0.57x**.
- **Linux x86-64 variance:** The `dumps` figure depends on the processor GitHub assigns; the same code gave **1.13x**, **1.15x** and **1.33x** in three runs. Single documents vary more than the average.
- **Older Python versions:** Gains are smaller on CPython 3.10, averaging **1.25x to 1.46x** for `loads` and **1.10x to 1.47x** for `dumps`.
- **One run:** Every figure comes from a single CI run of one commit, and each machine was measured once. Differences of a few percent are within the variation between runs.

Download sizes are slightly larger than `orjson`'s on every platform except Intel Macs, where `braced` is smaller (140 KB against 223 KB). Installed size is smaller everywhere except Linux Arm (489 KB against 338 KB), where much of the difference is empty alignment padding for systems with 64 KB memory pages; that padding uses disk space, not memory.

<!-- sizes:start -->
| Wheel | Download | orjson | Installed | orjson |
| --- | --: | --: | --: | --: |
| macOS, Apple Silicon | 132 KB | 124 KB | 289 KB | 351 KB |
| Linux, Arm | 137 KB | 129 KB | 489 KB | 338 KB |
| Linux, x86-64 | 141 KB | 130 KB | 273 KB | 337 KB |
| macOS, Intel | 140 KB | 223 KB | 270 KB | 646 KB |
| Alpine Linux, Arm | 153 KB | 135 KB | 357 KB | 363 KB |
| Alpine Linux, x86-64 | 158 KB | 127 KB | 316 KB | 335 KB |
<!-- sizes:end -->

See [docs/benchmarks.md](docs/benchmarks.md) for the benchmark method, fixtures, and full per-document numbers.

## Where it is slower

These are the clearest cases where `orjson` 3.13.0 is still faster. Below 1x means `braced` is slower; [docs/benchmarks.md](docs/benchmarks.md) has every document.

| Case | Where | Speed |
|---|---|--:|
| `dumps` of the same non-ASCII strings again and again | all machines | 0.33x to 0.49x |
| `dumps` of the `github` document | macOS Intel | 0.57x to 0.59x |
| `dumps` of strings full of characters that need escaping | Linux x86-64, macOS Intel | 0.72x to 0.90x |
| `dumps` of deeply nested objects | Linux Arm, macOS Intel | 0.79x to 0.87x |
| `dumps` of floats | Linux x86-64 | 0.81x to 0.95x |
| `dumps` of long ASCII strings | Linux x86-64 | 0.89x |
| `loads` of large integers, escaped strings, or one object with 20,000 keys | Linux Arm | 0.92x to 0.95x |
| `loads` on **Python 3.10** of deeply nested data, floats or many short lists of numbers | depends on the machine | 0.57x to 0.74x |

The first row is a deliberate choice. `orjson` leaves a UTF-8 copy inside each Python string it writes, which makes the next time faster but holds memory for as long as the string lives. `braced` only does that if you pass `braced.OPT_CACHE_UTF8`. The first time a non-ASCII string is written, `braced` is **2.1x to 2.7x faster**.

## Safety

Five memory-safety problems in `orjson` 3.13.0 have been published: `CVE-2026-111186`, `CVE-2026-111182`, `CVE-2026-111189`, and the two in CERT/CC note [VU#691395](https://kb.cert.org/vuls/id/691395). `braced` is designed to exclude these classes of bug; [docs/security.md](docs/security.md) explains how for each one and describes the limits of the design.

- **Confined `unsafe` in `dumps`:** `braced-core`, which holds the serialiser's logic, forbids `unsafe` Rust at compile time. `unsafe` blocks are confined to two other crates: the one that talks to CPython, and the vector instructions. `loads` is written in C.
- **Compatibility and unit tests:** `orjson`'s own test suite passes (aside from NumPy and three name checks; see [docs/compatibility.md](docs/compatibility.md)), alongside `braced`'s own unit, differential, and allocation-failure tests.
- **Hostile inputs and fuzzing:** Dedicated suites test hostile inputs and hostile objects, such as callbacks that mutate containers during serialisation. A four-suite fuzzing harness runs in CI on every change and in a longer weekly job, treating crashes, hangs, and wrong results as failures.
- **Sanitizers and Miri:** The C module is tested with AddressSanitizer and UBSan. The `unsafe` Rust code that talks to CPython is tested under Miri against a simulated CPython (using the portable path rather than SIMD).

See [docs/security.md](docs/security.md) for the threat model, verification details, and limits, and [docs/architecture.md](docs/architecture.md) for how the C and Rust halves fit together.

## Status

**What works**

- CPython 3.10 to 3.15 (64-bit, with the GIL) with no runtime dependencies.
- Built and tested in CI on Linux (glibc and musl, x86-64 and Arm) and macOS (Apple Silicon and Intel).
- On x86-64, requires a processor with SSE4.2 and POPCNT (2009 or later); otherwise importing fails with a clear error.

**Missing before a first release**

- **Windows:** the main missing piece. There will be no release without it.
- **Wheels on PyPI:** installation is from Git source only.

**Not planned for the first release**

- **Free-threaded Python** (`t` builds) and **subinterpreters** (importing outside the main interpreter raises `ImportError`).
- **NumPy array serialisation** (`OPT_SERIALIZE_NUMPY` is accepted for API compatibility, with no effect; see [docs/compatibility.md](docs/compatibility.md)).

## Documentation

| Document | Topic |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Split between the C parser and Rust serialiser |
| [docs/compatibility.md](docs/compatibility.md) | API coverage and differences from `orjson` |
| [docs/security.md](docs/security.md) | Threat model, unsafe boundaries, and verification |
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
