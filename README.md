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
  <a href="#status"><img alt="Python 3.11 to 3.15" src="https://img.shields.io/badge/python-3.11--3.15-blue"></a>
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

`braced` started as an experiment: how fast, and how safe with hostile input, can a JSON library with the interface of `orjson` be?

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

A few details behind the averages:

- **Real documents:** `loads` is faster for `twitter`, `github`, `citm_catalog` and `canada` on all four machines, from **1.20 (1.17–1.24)** to **2.41 (2.21–2.72)**. `dumps` is faster on both Arm machines in 7 of 8 cases, and `github` on Apple Silicon shows no measurable difference. On Linux x86-64 only `github` is measurably faster. On the Intel Mac the other three are faster and `github` is slower, at **0.56 (0.51–0.59)**.
- **Linux x86-64:** the `dumps` figure depends on the processor that GitHub assigns, so its error bar is wide.
- **Error bars:** every figure comes from three jobs for each machine, with 12 processes each. The bar reaches over the 95% intervals of all three.

See [docs/benchmarks.md](docs/benchmarks.md) for the benchmark method, fixtures, and full per-document numbers.

## Where it is slower

These are the cases where `orjson` 3.13.0 is measurably faster on CPython 3.15. Below 1 means `braced` is slower; [docs/benchmarks.md](docs/benchmarks.md) has every document.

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

For any input and any object, the outcome should be a correct result or a Python exception. [docs/security.md](docs/security.md) explains how `braced` is built for that, and the limits of the design.

- **Confined `unsafe` in `dumps`:** `braced-core`, which holds the serialiser's logic, forbids `unsafe` Rust at compile time. `unsafe` blocks are confined to two other crates: the one that talks to CPython, and the vector instructions. `loads` is written in C.
- **Compatibility and unit tests:** `orjson`'s own test suite passes (aside from three name checks; see [docs/compatibility.md](docs/compatibility.md)), alongside `braced`'s own unit, differential, and allocation-failure tests.
- **Hostile inputs and fuzzing:** Dedicated suites test hostile inputs and hostile objects, such as callbacks that mutate containers during serialisation. A four-suite fuzzing harness runs in CI on every change and in a longer weekly job, treating crashes, hangs, and wrong results as failures.
- **Sanitizers and Miri:** The C module is tested with AddressSanitizer and UBSan. The `unsafe` Rust code that talks to CPython is tested under Miri against a simulated CPython (using the portable path rather than SIMD).

See [docs/security.md](docs/security.md) for the threat model, verification details, and limits, and [docs/architecture.md](docs/architecture.md) for how the C and Rust halves fit together.

## Status

**What works**

- CPython 3.11 to 3.15 (with the GIL) with no runtime dependencies.
- Built and tested in CI on Linux (glibc and musl, x86-64 and Arm; with glibc also 32-bit x86 and Arm), macOS (Apple Silicon and Intel) and Windows (x86-64 and Arm).
- On x86-64, requires a processor with SSE4.2 and POPCNT (the level x86-64-v2), on 32-bit x86 SSSE3 and SSE4.1; otherwise importing fails with a clear error.

**Not supported yet**

- **Free-threaded Python** (`t` builds): experimental from 3.14.1 on; see [docs/compatibility.md](docs/compatibility.md).
- **Subinterpreters**: importing outside the main interpreter raises `ImportError`.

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
