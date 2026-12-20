<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/wordmark.svg">
    <img alt="braced" src="assets/wordmark.svg">
  </picture>
</p>

<p align="center">
  A JSON library for CPython 3.10 to 3.15 with the interface of <code>orjson</code>: <code>loads</code> in C, <code>dumps</code> in Rust, and no runtime dependencies.
</p>

<p align="center">
  <a href="https://github.com/AAraKKe/braced/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/AAraKKe/braced/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT Licence" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <a href="#supported-platforms"><img alt="Python 3.10 to 3.15" src="https://img.shields.io/badge/python-3.10--3.15-blue"></a>
</p>

> [!WARNING]
> `braced` is a proof of concept and is not ready for use; do not use it in production. It is not on PyPI, and the API and behaviour may still change.

## Installation

`braced` is not on PyPI. Install it from Git source:

```sh
pip install git+https://github.com/AAraKKe/braced
```

Building requires CPython 3.10 to 3.15 (64-bit, with the GIL) with its headers, a C compiler (Clang or GCC on Linux and macOS; `clang-cl` with Visual Studio or its Build Tools on Windows), and Rust 1.89 or newer (`cargo`). The Rust crates have no external dependencies, so `cargo` runs offline during a default build. See [docs/building.md](docs/building.md) for [Windows setup](docs/building.md#windows), build switches, and development builds.

## Usage

`dumps` returns UTF-8 `bytes`. `loads` parses UTF-8 `bytes`, `bytearray`, `memoryview`, `str`, or other contiguous buffers.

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

For code that uses the shared interface, `import braced as orjson` replaces `import orjson`. Libraries that import `orjson` by name continue to use `orjson`.

## Compatibility with `orjson`

`braced` implements the Python interface of [`orjson`](https://github.com/ijl/orjson) 3.13.0 (`dumps`, `loads`, `Fragment`, `JSONEncodeError`, `JSONDecodeError`, and the `OPT_*` option flags) and ships type annotations (`py.typed`). It is tested against `orjson`'s own test suite, which passes aside from three tests that assert the name `orjson` and tests skipped by the suite's own conditions ([docs/compatibility.md#how-compatibility-is-checked](docs/compatibility.md#how-compatibility-is-checked)).

`dumps` serialises `str`, `int` (−2⁶³ to 2⁶⁴−1, or 53-bit with `OPT_STRICT_INTEGER`), `float` (`NaN` and infinities as `null`), `bool`, `None`, `list`, `tuple`, `dict`, `frozendict` (Python 3.15), dataclass instances, `datetime`, `date`, `time`, `uuid.UUID`, `enum.Enum`, subclasses of `str`/`int`/`list`/`dict`, and `Fragment`. With `OPT_SERIALIZE_NUMPY`, it serialises supported NumPy 1 and 2 arrays and scalars without requiring or importing NumPy. Other types are passed to `default`, or raise `JSONEncodeError`.

Key differences from `orjson` 3.13.0:

- **`OPT_CACHE_UTF8` and string memory:** By default, `dumps` does not store a UTF-8 copy inside non-ASCII `str` objects, so serialising strings does not increase their memory use. Pass `braced.OPT_CACHE_UTF8` (specific to `braced`) to opt in when serialising the same non-ASCII strings repeatedly.
- **`JSONEncodeError`:** A distinct subclass of `TypeError`, rather than an alias for `TypeError`.
- **NumPy (`OPT_SERIALIZE_NUMPY`):** `OPT_STRICT_INTEGER` also applies to NumPy integers (including inside arrays), array dimensions count towards the 254-level nesting limit, and empty-array output is limited to 64 MiB.
- **`loads` inputs and `Fragment`:** `loads` also accepts subclasses of `bytes` and other contiguous buffer objects (such as `mmap`). `Fragment` exposes a read-only `contents` attribute.
- **Names:** `repr()`, `__module__`, and `Fragment` error messages refer to `braced`.

See [docs/compatibility.md](docs/compatibility.md) for the complete list of supported types, options, exceptions, and differences.

## Supported platforms

- **Python:** CPython 3.10 to 3.15 (64-bit, with the GIL), with no runtime dependencies (no external Python packages or Rust crates).
- **Operating systems and architectures:** Built and tested in CI on Linux (`manylinux_2_28` glibc and `musllinux_1_2` musl), macOS, and Windows, each on x86-64 and 64-bit Arm (`arm64` / `aarch64`).
- **x86-64 processors:** Requires SSE4.2 and POPCNT (`x86-64-v2`, 2009 or later); importing on an older processor raises `ImportError`.
- **CPython patch releases:** Direct container construction in `loads` and direct dict reading in `dumps` activate only on listed, tested patch releases after an import-time self-test. Unlisted patch releases still work through CPython's public C API, with slower `loads` and dict reads ([docs/architecture.md#fast-objects](docs/architecture.md#fast-objects)).
- **Not supported:** Free-threaded CPython (`t` builds, rejected at build time), subinterpreters (importing outside the main interpreter raises `ImportError`), 32-bit platforms, PyPy, and GraalPy.

## Benchmarks

Benchmarks compare `braced` wheels against `orjson` 3.13.0 on GitHub's CI machines across 18 documents (4 real documents — `twitter`, `github`, `citm_catalog`, and `canada` — and 14 synthetic documents), reporting geometric means for `loads`, `dumps` (reusing the same objects), and `dumps`, new objects (freshly created objects serialised once).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/charts/speedup-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/charts/speedup.svg">
    <img alt="braced speedup compared to orjson 3.13.0" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>Speed of braced relative to orjson 3.13.0 on GitHub's CI machines (CPython 3.15, 18 test documents, geometric mean with error bars).</sub>
</p>

Each value combines three CI jobs per machine (12 fresh processes per job). The error bar in brackets spans the 95% confidence intervals of all three jobs. GitHub may assign different processor models across jobs on the same platform; the Processor column lists every processor that ran. On CPython 3.15:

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

See [docs/benchmarks.md](docs/benchmarks.md) for the measurement method, self-comparison controls, per-document ratios and error bars, CPython 3.10 results, and instructions for running `bench/bench.py` locally.

### Wheel sizes

Sizes below compare CPython 3.15 CI wheels (built with `BRACED_RUST_STD=private`; see [docs/building.md#small-build](docs/building.md#small-build)) against `orjson` 3.13.0 wheels from PyPI. Download is the compressed `.whl` size; Installed is the sum of the unpacked file sizes in the wheel (excluding `.pyc` files).

<!-- sizes:start -->
| Wheel | Download | orjson | Installed | orjson |
| --- | --: | --: | --: | --: |
| macOS, Apple Silicon | 132 KB | 124 KB | 289 KB | 351 KB |
| Linux, Arm | 137 KB | 129 KB | 490 KB | 338 KB |
| Linux, x86-64 | 141 KB | 130 KB | 274 KB | 337 KB |
| macOS, Intel | 140 KB | 223 KB | 271 KB | 646 KB |
| Alpine Linux, Arm | 153 KB | 135 KB | 357 KB | 363 KB |
| Alpine Linux, x86-64 | 158 KB | 127 KB | 316 KB | 335 KB |
<!-- sizes:end -->

## Where it is slower

Compared with `orjson` 3.13.0 on CPython 3.15 across the four benchmarked CI machines (full per-document ratios, error bars, and CPython 3.10 results are in [docs/benchmarks.md](docs/benchmarks.md)):

- **Repeated `dumps` of the same non-ASCII strings (`str_nonascii`):** `orjson` caches a UTF-8 copy inside each `str` it writes, making subsequent calls faster while retaining that memory for the string's lifetime. `braced` does not cache UTF-8 by default, so repeated calls are slower at **0.36 (0.32–0.44) to 0.49 (0.45–0.58)**, whereas first-time serialisation of newly created non-ASCII strings (`dumps`, new objects) is faster at **2.01 (1.85–2.17) to 2.66 (2.48–2.85)**. Pass `braced.OPT_CACHE_UTF8` to enable caching; the first call with that flag is slower because it creates the copies.
- **Other measurably slower cases in the CPython 3.15 CI benchmarks:**
  - `dumps` of `github` on macOS Intel (repeated and new objects)
  - `dumps` of strings with many characters requiring escapes (`str_escapes`) on macOS Intel and Linux x86-64 (repeated and new objects)
  - `dumps` of deeply nested containers (`deep_nesting`) on macOS Intel, Linux Arm, and Linux x86-64 (repeated and new objects)
  - `dumps` of `true`, `false`, and `null` (`bools_nulls`) with new objects on macOS Intel
  - `loads` of escaped strings (`str_escapes`), large integers (`ints_large`), and a single 20,000-key object (`wide_dict`) on Linux Arm
- **Without fast objects:** On CPython patch releases not listed as tested, or when `BRACED_SAFE_OBJECTS=1` is set, `loads` builds containers through CPython's public C API and `dumps` reads dicts through `PyDict_Next`, which is slower.
- **Unbenchmarked paths:** The benchmark suite does not cover `OPT_SORT_KEYS` (which copies entries and prepares sort keys even when a dict is already ordered), `OPT_INDENT_2`, `OPT_NON_STR_KEYS`, `default` callbacks, `UUID`, `Enum`, dataclasses, or `datetime`/`date`/`time` ([docs/benchmarks.md#where-braced-is-slower](docs/benchmarks.md#where-braced-is-slower)).

## Safety and verification

`braced` splits parsing and serialisation into two extension modules: `loads`, `Fragment`, exceptions, and options in C (`braced._braced`), and `dumps` in Rust (`braced._dumps_rs`).

- **Safe Rust core in `dumps`:** `braced-core` (traversal, formatting for strings, numbers, dates, and NumPy arrays, and the output buffer) compiles with `#![forbid(unsafe_code)]`. Every output token checks its own space before writing, excluding output-buffer overflow bugs such as `CVE-2026-111186` and the two issues in CERT/CC [VU#691395](https://kb.cert.org/vuls/id/691395) (`CVE-2026-120505`, `CVE-2026-120506`). Any operation that may run Python code takes `&mut self` on the `Host` trait, ending borrowed object references at compile time. `unsafe` Rust is confined to `braced-py` (CPython and NumPy bindings), `braced-simd` (16-byte vector operations), and two section attributes in `braced-tables`.
- **Bounded reads, byte-checked caches, and buffer copies in `loads`:** `loads` reads under explicit margin rules (`csrc/loads/reader.h`). Cache hits compare both length and bytes rather than hash alone (excluding key confusion like `CVE-2026-111182`). Mutable and buffer-protocol inputs (`bytearray`, `memoryview`, and other buffers) are acquired through CPython's buffer protocol — rejecting released views (excluding use-after-free reads like `CVE-2026-111189`) — and copied before parsing.
- **Guarded CPython internals:** Direct list and dict construction in `loads` and direct dict reading in `dumps` run only on listed, tested CPython patch releases and pass an import-time self-test. Setting `BRACED_SAFE_OBJECTS=1` disables both at run time.
- **Limits:** `loads` is C code without compiler-enforced memory safety, `unsafe` Rust is reviewed and tested rather than formally verified, `Fragment` contents are copied unchecked, and this repository contains no independent audit report. See [docs/security.md#limits](docs/security.md#limits) for the full threat model and limits.

To check these claims yourself:

- **Inspect every `unsafe` block and CPython internal use:** [docs/inventory.md](docs/inventory.md) is generated from the source and checked with `python tools/inventory.py --check`.
- **Run the test suites:** `make test` runs unit, differential, allocation-failure, hostile-input, and hostile-object tests (including callbacks that mutate containers during `dumps`); `make test-slow` runs long-running stress and memory tests; `PYTHONPATH=src python tools/run_orjson_suite.py -q` runs `orjson`'s test suite; `make test-rust` runs Rust crate tests including `compile_fail` lifetime checks.
- **Sanitizers, Miri, Valgrind, and fuzzing:** `make test-asan` tests the C module under AddressSanitizer and UndefinedBehaviorSanitizer; `make test-rust ARGS=miri` checks `braced-py`'s `unsafe` code under Miri against a simulated CPython (using the portable path rather than SIMD); Linux CI runs Valgrind over both modules; and a four-suite fuzzing harness (`verify/run_all.py`: `dumps`, `hostile`, `loads`, `key_cache`) runs on Linux and Windows in CI on every pull request and push to `main`, and for 45 minutes per platform weekly.

See [docs/security.md](docs/security.md) for the security design and [docs/verification.md](docs/verification.md) for what each check covers, where CI runs it, and what is not checked.

## Documentation

| Document | Contents |
|---|---|
| [docs/compatibility.md](docs/compatibility.md) | Supported types, options, exceptions, and differences from `orjson` |
| [docs/building.md](docs/building.md) | Building from source, Windows setup, build switches, and wheel layout |
| [docs/benchmarks.md](docs/benchmarks.md) | Benchmark method, fixtures, error bars, and full results |
| [docs/security.md](docs/security.md) | Threat model, safety rules, limits, and test coverage |
| [docs/verification.md](docs/verification.md) | Verification tools, CI matrix, what each finds, and gaps |
| [docs/inventory.md](docs/inventory.md) | Generated inventory of every `unsafe` block and CPython internal use |
| [docs/architecture.md](docs/architecture.md) | Design of the C parser and Rust serialiser |
| [docs/provenance.md](docs/provenance.md) | Origin of algorithms, build tools, and licences |

## Contributing and security

Bug reports, platform testing, and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request and [docs/building.md](docs/building.md) to set up a local build.

Do not report security issues (including crashes, hangs, wrong results, or out-of-bounds memory accesses) in public issues or pull requests. Report them privately as described in [SECURITY.md](SECURITY.md).

## Licence and acknowledgements

`braced` is released under the [MIT Licence](LICENSE). Third-party copyright notices and compiled component licences are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md); algorithm origins are documented in [docs/provenance.md](docs/provenance.md).

- **[orjson](https://github.com/ijl/orjson)** for the API design and test suite.
- **[zmij](https://github.com/dtolnay/zmij)** for the shortest round-trip float formatting algorithm derived into `dumps`.
- **[fast_float](https://github.com/fastfloat/fast_float)** (Eisel-Lemire) and **[simdjson](https://github.com/simdjson/simdjson)** for decimal-to-float parsing and digit checking in `loads`.
- **[yyjson](https://github.com/ibireme/yyjson)** for the `loads` error message texts.
