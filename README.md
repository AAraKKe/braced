<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/wordmark.svg">
    <img alt="braced" src="assets/wordmark.svg">
  </picture>
</p>

<p align="center">
  A fast, compact, hardened JSON library for CPython with an orjson-compatible API.
</p>

<p align="center">
  <a href="https://github.com/AAraKKe/braced/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/AAraKKe/braced/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT Licence" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <a href="#project-status"><img alt="Python 3.10 to 3.15" src="https://img.shields.io/badge/python-3.10--3.15-blue"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/charts/speedup-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/charts/speedup.svg">
    <img alt="braced speedup compared to orjson 3.13.0" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>Throughput relative to orjson 3.13.0 on an Apple Silicon Mac (CPython 3.14, 18 test documents, geometric mean: 1.67x <code>loads</code>, 1.79x <code>dumps</code>).</sub>
</p>

## Why braced

`braced` was started because `orjson` 3.13.0 has published memory-safety problems without a fixed release. It implements `braced.loads` (written in C) and `braced.dumps` (written in Rust) with the same API and option flags as `orjson`, so switching is a change of import; intentional differences are listed in [docs/compatibility.md](docs/compatibility.md). The name means both "what sits between braces" and "braced with C and Rust".

It targets CPython 3.10 to 3.15, has no runtime dependencies, and is currently a **0.1.0 pre-release** (not on PyPI yet).

## Quick start

`braced` is not published to PyPI yet. Install from Git source, which requires a C compiler and Rust 1.89 or newer (see [docs/building.md](docs/building.md) for build options and development setup):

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

If you are migrating from `orjson`, replacing `import orjson` with `import braced as orjson` covers the shared API; review [docs/compatibility.md](docs/compatibility.md) for the exact differences.

## Benchmarks and size

Measured on one machine so far (Apple Silicon Mac, CPython 3.14, compared with `orjson` 3.13.0 and the standard library `json` module in the same run):

| Comparison | `loads` | `dumps` |
|---|---|---|
| vs. `orjson` 3.13.0 (18 test documents, geometric mean) | 1.67x faster | 1.79x faster |
| vs. `orjson` 3.13.0 (`twitter`, `github`, `citm_catalog`, `canada`) | 1.66x to 2.27x | 1.47x to 1.84x |
| vs. standard library `json` (same run) | roughly 4x | roughly 14x |

Multi-platform benchmark numbers are produced by CI across Linux (x86-64 and arm64) and macOS (arm64 and x86-64) on CPython 3.10 and 3.15:

<!-- bench:start -->
Multi-platform CI benchmark results will be inserted here once published.
<!-- bench:end -->

On an Apple Silicon Mac, `braced` is about **267 KB** installed against `orjson`'s **351 KB**, while the compressed wheel is about level with `orjson`'s. Multi-platform wheel sizes from CI:

<!-- sizes:start -->
Multi-platform CI wheel size results will be inserted here once published.
<!-- sizes:end -->

See [docs/benchmarks.md](docs/benchmarks.md) for the benchmark methodology, fixtures, and full results.

## Where it is slower

`braced` makes explicit trade-offs and is not faster on every workload:

- **Non-ASCII strings in `dumps`:** Serialising strings with non-ASCII characters is about **3x slower** than `orjson` by default (**0.33x**). `orjson` stores a UTF-8 copy inside each Python `str` object it serialises, speeding up repeated calls at the cost of holding that memory for the life of the string. `braced` does not cache inside your strings by default; pass the opt-in flag `braced.OPT_CACHE_UTF8` to enable that caching when you serialise the same non-ASCII strings repeatedly.
- **Tiny documents and short floats:** Only slightly faster than `orjson` (**1.04x to 1.15x**).

## Safety

Five memory-safety problems in `orjson` 3.13.0 have been published: `CVE-2026-111186`, `CVE-2026-111182`, `CVE-2026-111189`, and the two in CERT/CC note [VU#691395](https://kb.cert.org/vuls/id/691395). `braced` is designed to exclude these classes of bug; [docs/security.md](docs/security.md) explains how for each one.

- **Confined `unsafe` in `dumps`:** The serialiser's core (`braced-core`) is a Rust crate that forbids `unsafe` code at compile time. The 118 `unsafe` blocks are in two other crates: the layer that talks to CPython, and the vector instructions. `loads` is written in C.
- **Compatibility and unit suites:** `orjson`'s own test-suite (about 1,500 tests) passes on every supported Python version, alongside `braced`'s own suite of about 880 tests.
- **Hostile inputs and fuzzing:** A dedicated suite exercises hostile objects such as callbacks that mutate containers during serialisation. A fuzzing harness has run over two million cases across ten seeds with no crash, hang, or wrong result.
- **Sanitizers and Miri:** The C code is tested with AddressSanitizer and UBSan, the Rust crates under Miri, and both modules under Valgrind.

See [docs/security.md](docs/security.md) for the security model and verification details, and [docs/architecture.md](docs/architecture.md) for how the C and Rust halves fit together.

## Project status

`braced` is a `0.1.0` pre-release.

| Area | Status | Notes |
|---|---|---|
| Release | Pre-release `0.1.0` | Source install only |
| PyPI wheels | Not published yet | Install via `pip install git+https://github.com/AAraKKe/braced` |
| Python versions | CPython 3.10–3.15 | Tested across every supported minor version |
| Linux | Supported | glibc and musl, x86-64 and arm64 |
| macOS | Supported | arm64 and x86-64; Apple Silicon benchmarked so far |
| Windows | Not supported yet | Not ported yet |
| Free-threaded Python | Not supported | Free-threaded (`t`) builds are skipped |
| Subinterpreters | Not supported | Refuses to load with `ImportError` outside the main interpreter |
| Runtime dependencies | None | Self-contained C and Rust extensions |

## When not to use braced yet

Hold off on adopting `braced` if any of these apply to your deployment:

- You need **Windows** support.
- You need **pre-built wheels from PyPI** rather than compiling from source with C and Rust toolchains.
- You run **free-threaded CPython builds** or load JSON libraries inside **subinterpreters**.
- You rely on **native NumPy array serialisation** (`OPT_SERIALIZE_NUMPY` is accepted for API compatibility, not implemented; see [docs/compatibility.md](docs/compatibility.md)).
- You want a mature production release rather than a `0.1.0` pre-release.

## Documentation

| Document | Topic |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Split between the C parser and Rust serialiser |
| [docs/compatibility.md](docs/compatibility.md) | API coverage and differences from `orjson` |
| [docs/security.md](docs/security.md) | Threat model, unsafe boundaries, and verification |
| [docs/benchmarks.md](docs/benchmarks.md) | Benchmark harness, fixtures, and full numbers |
| [docs/building.md](docs/building.md) | Building from source, options, and running tests |

## Contributing and security

Bug reports, platform testing, and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request and [docs/building.md](docs/building.md) to set up a local build.

To report a security issue privately, follow [SECURITY.md](SECURITY.md) rather than opening a public issue.

## Licence and acknowledgements

`braced` is released under the [MIT Licence](LICENSE). Third-party attributions are collected in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

This project builds on prior work from the ecosystem:

- **[orjson](https://github.com/ijl/orjson)** for the API design and its test-suite.
- **zmij** for the shortest round-trip float formatting algorithm ported into `dumps`.
- **Eisel-Lemire** for fast decimal-to-float parsing in `loads`.
