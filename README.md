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
    <img alt="Speed of braced and nine other Python JSON libraries on Linux x86-64, CPython 3.15, braced = 100 %, longer is faster" src="assets/charts/speedup.svg">
  </picture>
</p>

<p align="center">
  <sub>Linux x86-64, CPython 3.15, mean of the four real documents; braced = 100 %, longer is faster.</sub>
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

In the geometric mean of the four real documents on CPython 3.15, `loads` is faster than every measured library on all six 64-bit machines, by at least 1.7 times including error bars. `dumps` is faster than every measured library except `ssrJSON`, which shows no measurable difference on Linux x86-64 and Windows x86-64; `ssrJSON` has no wheel for Intel Macs or Windows on Arm, so nothing is claimed about it there.

<!-- bench:start -->
`loads`, braced against each library (2 = braced is twice as fast):

| Library | macOS<br>Apple Silicon | Linux<br>Arm | Linux<br>x86-64 | macOS<br>Intel | Windows<br>x86-64 | Windows<br>Arm |
| --- | --: | --: | --: | --: | --: | --: |
| ssrJSON<br><sub>0.0.27</sub> | ▲&nbsp;2.10<br><sub>(1.99–2.27)</sub> | ▲&nbsp;1.86<br><sub>(1.81–1.90)</sub> | ▲&nbsp;1.81<br><sub>(1.74–1.90)</sub> | no wheel | ▲&nbsp;2.15<br><sub>(2.06–2.24)</sub> | no wheel |
| orjson<br><sub>3.13.0</sub> | ▲&nbsp;2.07<br><sub>(1.99–2.19)</sub> | ▲&nbsp;1.82<br><sub>(1.80–1.84)</sub> | ▲&nbsp;1.84<br><sub>(1.76–1.89)</sub> | ▲&nbsp;1.80<br><sub>(1.71–1.91)</sub> | ▲&nbsp;2.34<br><sub>(2.26–2.43)</sub> | ▲&nbsp;1.89<br><sub>(1.85–1.96)</sub> |
| msgspec<br><sub>0.23.0</sub> | ▲&nbsp;2.32<br><sub>(2.23–2.42)</sub> | ▲&nbsp;2.13<br><sub>(2.09–2.17)</sub> | ▲&nbsp;2.10<br><sub>(2.03–2.17)</sub> | ▲&nbsp;1.95<br><sub>(1.85–2.04)</sub> | ▲&nbsp;2.51<br><sub>(2.40–2.64)</sub> | ▲&nbsp;2.14<br><sub>(2.08–2.18)</sub> |
| jiter&nbsp;¹<br><sub>0.21.0</sub> | ▲&nbsp;2.24<br><sub>(2.11–2.38)</sub> | ▲&nbsp;2.15<br><sub>(2.10–2.22)</sub> | ▲&nbsp;2.01<br><sub>(1.95–2.07)</sub> | ▲&nbsp;2.02<br><sub>(1.95–2.11)</sub> | ▲&nbsp;2.47<br><sub>(2.41–2.52)</sub> | ▲&nbsp;2.64<br><sub>(2.60–2.69)</sub> |
| pydantic-core&nbsp;¹<br><sub>2.50.5</sub> | ▲&nbsp;2.51<br><sub>(2.36–2.73)</sub> | ▲&nbsp;2.57<br><sub>(2.54–2.61)</sub> | ▲&nbsp;2.65<br><sub>(2.55–2.75)</sub> | ▲&nbsp;2.12<br><sub>(2.00–2.27)</sub> | ▲&nbsp;3.21<br><sub>(3.15–3.29)</sub> | ▲&nbsp;2.68<br><sub>(2.61–2.80)</sub> |
| ujson<br><sub>6.1.0</sub> | ▲&nbsp;3.41<br><sub>(3.25–3.57)</sub> | ▲&nbsp;3.10<br><sub>(3.06–3.15)</sub> | ▲&nbsp;3.02<br><sub>(2.87–3.18)</sub> | ▲&nbsp;3.02<br><sub>(2.93–3.14)</sub> | ▲&nbsp;4.28<br><sub>(4.15–4.46)</sub> | ▲&nbsp;3.36<br><sub>(3.32–3.43)</sub> |
| python-rapidjson<br><sub>1.26</sub> | ▲&nbsp;6.74<br><sub>(6.38–7.10)</sub> | ▲&nbsp;5.21<br><sub>(4.95–5.40)</sub> | ▲&nbsp;5.57<br><sub>(5.09–5.96)</sub> | ▲&nbsp;4.43<br><sub>(4.28–4.64)</sub> | ▲&nbsp;8.61<br><sub>(8.43–8.88)</sub> | ▲&nbsp;5.91<br><sub>(5.81–6.03)</sub> |
| simplejson<br><sub>4.3.0</sub> | ▲&nbsp;6.71<br><sub>(6.34–6.96)</sub> | ▲&nbsp;4.83<br><sub>(4.75–4.90)</sub> | ▲&nbsp;5.31<br><sub>(4.87–5.60)</sub> | ▲&nbsp;4.68<br><sub>(4.55–4.91)</sub> | ▲&nbsp;7.36<br><sub>(7.15–7.54)</sub> | ▲&nbsp;5.81<br><sub>(5.72–5.89)</sub> |
| Python's `json` | ▲&nbsp;6.22<br><sub>(5.96–6.40)</sub> | ▲&nbsp;4.85<br><sub>(4.79–4.94)</sub> | ▲&nbsp;5.52<br><sub>(5.17–5.79)</sub> | ▲&nbsp;4.59<br><sub>(4.44–4.76)</sub> | ▲&nbsp;6.97<br><sub>(6.79–7.13)</sub> | ▲&nbsp;5.86<br><sub>(5.70–6.09)</sub> |

`dumps`, braced against each library (2 = braced is twice as fast):

| Library | macOS<br>Apple Silicon | Linux<br>Arm | Linux<br>x86-64 | macOS<br>Intel | Windows<br>x86-64 | Windows<br>Arm |
| --- | --: | --: | --: | --: | --: | --: |
| ssrJSON<br><sub>0.0.27</sub> | ▲&nbsp;1.26<br><sub>(1.19–1.34)</sub> | ▲&nbsp;1.04<br><sub>(1.03–1.05)</sub> | =&nbsp;0.98<br><sub>(0.95–1.04)</sub> | no wheel | =&nbsp;1.03<br><sub>(0.99–1.07)</sub> | no wheel |
| orjson<br><sub>3.13.0</sub> | ▲&nbsp;2.01<br><sub>(1.80–2.24)</sub> | ▲&nbsp;1.51<br><sub>(1.46–1.55)</sub> | ▲&nbsp;1.24<br><sub>(1.19–1.34)</sub> | ▲&nbsp;1.47<br><sub>(1.41–1.53)</sub> | ▲&nbsp;1.23<br><sub>(1.19–1.27)</sub> | ▲&nbsp;1.49<br><sub>(1.44–1.51)</sub> |
| msgspec<br><sub>0.23.0</sub> | ▲&nbsp;2.36<br><sub>(2.25–2.46)</sub> | ▲&nbsp;1.90<br><sub>(1.85–1.93)</sub> | ▲&nbsp;2.00<br><sub>(1.93–2.07)</sub> | ▲&nbsp;2.15<br><sub>(2.05–2.30)</sub> | ▲&nbsp;2.12<br><sub>(2.00–2.22)</sub> | ▲&nbsp;2.03<br><sub>(1.95–2.10)</sub> |
| jiter&nbsp;¹<br><sub>0.21.0</sub> | ▲&nbsp;2.20<br><sub>(2.10–2.34)</sub> | ▲&nbsp;2.01<br><sub>(1.97–2.06)</sub> | ▲&nbsp;2.17<br><sub>(2.11–2.27)</sub> | ▲&nbsp;2.30<br><sub>(2.16–2.47)</sub> | ▲&nbsp;2.23<br><sub>(2.15–2.30)</sub> | ▲&nbsp;2.22<br><sub>(2.19–2.29)</sub> |
| pydantic-core&nbsp;¹<br><sub>2.50.5</sub> | ▲&nbsp;4.77<br><sub>(4.46–5.01)</sub> | ▲&nbsp;4.07<br><sub>(3.90–4.41)</sub> | ▲&nbsp;4.66<br><sub>(4.46–4.85)</sub> | ▲&nbsp;5.40<br><sub>(4.95–5.72)</sub> | ▲&nbsp;4.40<br><sub>(3.83–4.83)</sub> | ▲&nbsp;4.96<br><sub>(4.66–5.22)</sub> |
| ujson<br><sub>6.1.0</sub> | ▲&nbsp;11.14<br><sub>(10.49–11.71)</sub> | ▲&nbsp;7.44<br><sub>(7.04–8.23)</sub> | ▲&nbsp;9.15<br><sub>(8.89–9.35)</sub> | ▲&nbsp;12.04<br><sub>(10.84–13.76)</sub> | ▲&nbsp;8.62<br><sub>(8.16–9.21)</sub> | ▲&nbsp;7.89<br><sub>(7.35–8.32)</sub> |
| python-rapidjson<br><sub>1.26</sub> | ▲&nbsp;13.31<br><sub>(12.54–14.03)</sub> | ▲&nbsp;10.05<br><sub>(9.55–10.35)</sub> | ▲&nbsp;9.59<br><sub>(9.26–10.04)</sub> | ▲&nbsp;10.54<br><sub>(9.50–12.37)</sub> | ▲&nbsp;10.82<br><sub>(10.23–11.36)</sub> | ▲&nbsp;9.99<br><sub>(9.61–10.48)</sub> |
| simplejson<br><sub>4.3.0</sub> | ▲&nbsp;25.95<br><sub>(24.45–27.19)</sub> | ▲&nbsp;20.86<br><sub>(19.71–23.27)</sub> | ▲&nbsp;28.24<br><sub>(26.92–29.04)</sub> | ▲&nbsp;32.24<br><sub>(30.06–34.85)</sub> | ▲&nbsp;26.57<br><sub>(25.03–28.23)</sub> | ▲&nbsp;22.46<br><sub>(21.13–23.58)</sub> |
| Python's `json` | ▲&nbsp;14.99<br><sub>(13.93–15.81)</sub> | ▲&nbsp;10.89<br><sub>(10.35–12.01)</sub> | ▲&nbsp;13.12<br><sub>(12.87–13.42)</sub> | ▲&nbsp;14.98<br><sub>(13.31–17.66)</sub> | ▲&nbsp;14.36<br><sub>(13.64–15.02)</sub> | ▲&nbsp;12.81<br><sub>(12.56–13.13)</sub> |

▲ faster, ▼ slower, = no measurable difference (the interval contains 1). In brackets: the error bar. Geometric mean of the four real documents, CPython 3.15.3 / 3.15.2, 3 jobs for each machine. “no wheel”: the library has none for that machine. ¹ Not measured with every document of the benchmark, because the library refuses it or gives another result: jiter and pydantic-core with `deep_nesting`. None of the four is among them.
<!-- bench:end -->

See [docs/benchmarks.md](docs/benchmarks.md) for the method, per-document results, error bars, and comparisons against `orjson` for CPython 3.11, 32-bit x86 Linux, fresh objects, and NumPy arrays; musl Linux and 32-bit Arm are not benchmarked.

### Where it is slower

On CPython 3.15, another library in this comparison is measurably faster than `braced` in these cases (values below 1 mean the other library is faster; error bars and known causes are in [docs/benchmarks.md](docs/benchmarks.md)):

| Case | Library | Machine | Ratio |
|---|---|---|--:|
| `dumps` `str_nonascii` | `ssrJSON` | Linux x86-64, Linux Arm, macOS Apple Silicon, Windows x86-64 | 0.30, 0.39, 0.65, 0.78 |
| `dumps` `str_nonascii` | `orjson` | all six 64-bit machines | 0.36–0.67 |
| `dumps` `str_nonascii` | `jiter` | Linux Arm, Windows Arm, macOS Apple Silicon | 0.51, 0.71, 0.80 |
| `dumps` `str_nonascii` | `msgspec` | Linux Arm, Windows Arm | 0.79, 0.936 |
| `dumps` `twitter` | `ssrJSON` | Linux x86-64, Linux Arm, Windows x86-64 | 0.86, 0.91, 0.94 |
| `dumps` `canada` | `ssrJSON` | Linux x86-64 | 0.91 |
| `dumps` `ints_large` | `ssrJSON` | Linux x86-64 | 0.95 |
| `dumps` `deep_nesting` | `ssrJSON` | macOS Apple Silicon, Windows x86-64, Linux Arm, Linux x86-64 | 0.89, 0.91, 0.92, 0.93 |
| `dumps` `deep_nesting` | `orjson` | Linux 32-bit x86 (repeated; fresh objects) | 0.84; 0.86 |
| `loads` `str_nonascii` | `ssrJSON` | Linux Arm | 0.93 |
| `loads` `wide_dict` | `ssrJSON` | Windows x86-64 | 0.924 |

- **Non-ASCII strings in `dumps`:** `orjson`, `ssrJSON`, `msgspec`, `jiter`, `pydantic-core`, and `python-rapidjson` cache UTF-8 bytes inside non-ASCII `str` objects, which speeds up repeated writes of `str_nonascii` and `twitter`. `braced` does not cache UTF-8 by default to save memory; with fresh objects (measured against `orjson`), `braced` is faster on `str_nonascii`, and passing `braced.OPT_CACHE_UTF8` opts into caching.
- **Unbenchmarked features:** `OPT_SORT_KEYS`, `OPT_INDENT_2`, `OPT_NON_STR_KEYS`, `default`, `UUID`, `Enum`, dataclasses, `datetime`, `date`, `time`, and `Fragment` are not in the main benchmark, so measure your own workload.

## Free-threaded Python

`braced` has experimental support for 64-bit free-threaded CPython 3.14.1t and later and 3.15t, with prebuilt wheels for all 64-bit platforms; 3.13t, 3.14.0t, and 32-bit free-threaded builds are not supported. Importing `braced` leaves the GIL off, so `loads` and `dumps` run concurrently across threads. Free-threaded behaviour can change in any release while experimental; see [docs/releases.md](docs/releases.md).

Two things differ without the GIL. First, `dumps` raises `RuntimeError` if another thread adds or removes keys of a dict while values inside it are being written, and each container is written as it was at one moment rather than as a whole-document snapshot. Second, NumPy arrays require NumPy 2.4.2 or newer, and while an array is serialised other threads may write to its elements, but must not resize it, set its `shape`, `strides`, or `dtype`, or call `__setstate__`; see [docs/compatibility.md](docs/compatibility.md) and [docs/security.md](docs/security.md).

## Switching from `orjson`

Replace `import orjson` with `import braced as orjson`; libraries that import `orjson` by name still use it. `braced` supports `OPT_SERIALIZE_NUMPY` without importing NumPy and passes `orjson`'s test suite aside from three tests that check the module name, plus two on free-threaded builds where `braced` accepts `memoryview` and `BytesIO` buffers.

Differences that can affect existing code:

- **`JSONEncodeError`:** `except TypeError` still works, but `except braced.JSONEncodeError` no longer catches every other `TypeError`.
- **Non-ASCII strings:** `dumps` does not cache UTF-8 inside non-ASCII `str` objects by default; see [Where it is slower](#where-it-is-slower).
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
