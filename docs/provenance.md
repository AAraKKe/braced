# Origin and licences

Where the code and the algorithms of braced come from, what ends up in the packages, and what is used to build them. The legal
notices are in [THIRD-PARTY-NOTICES.md](../THIRD-PARTY-NOTICES.md), which is part of every wheel.

braced is under the [MIT licence](../LICENSE). It has no dependencies at run time: no Python package, no Rust crate from outside
this repository (see [`Cargo.lock`](../rust/Cargo.lock)), and no C library other than the system's.

## Algorithms

"Derived" means that code was taken over and changed, with its copyright notice in THIRD-PARTY-NOTICES.md. "Published" means
that braced has its own code for a method that others described. "None stated" means that the source code names no origin.

| Subject | Where | Origin |
|---|---|---|
| Decimal digits to `float` | `br_eisel_lemire`, `br_eisel_lemire_small` in [`number.h`](../csrc/loads/number.h) | derived from [fast_float](https://github.com/fastfloat/fast_float) (MIT); the algorithm is by Michael Eisel and Daniel Lemire. That it needs no other method for undecided cases was proved by Noble Mushtak and Daniel Lemire, "Fast Number Parsing Without Fallback" |
| `float` from more than 19 digits | `compare_to_midpoint` in [`number.c`](../csrc/loads/number.c) | own code: an exact comparison of two long integers |
| Test for four digits at once | `br_four_digits` in `number.h` | derived from [simdjson](https://github.com/simdjson/simdjson) (MIT) |
| Eight digits at once, in `loads` | `br_nondigits`, `br_parse8` in `number.h` | none stated |
| `float` to shortest decimal digits | [`float.rs`](../rust/braced-core/src/float.rs) and the files in `float/` | derived from [zmij](https://github.com/dtolnay/zmij) 1.0.23 (MIT), which is based on Schubfach by Raffaello Giulietti |
| Doubles with few decimals | [`decimals.rs`](../rust/braced-core/src/decimals.rs) | none stated; the reasoning why it is exact is at the top of the file |
| Number of digits of an integer | [`int.rs`](../rust/braced-core/src/int.rs) | published: Daniel Lemire, "Computing the number of digits of an integer even faster" |
| Digits of an integer, 8 and 16 at once | `bcd8` in `int.rs`, `digits16` in [`neon.rs`](../rust/braced-simd/src/neon.rs) | derived from zmij 1.0.23. `digits16` in [`sse.rs`](../rust/braced-simd/src/sse.rs) and [`sse2.rs`](../rust/braced-simd/src/sse2.rs) does the same for SSE4.1 and SSE2; none stated there |
| Check and decoding of UTF-8 | [`strings.c`](../csrc/loads/strings.c) | none stated; it follows the definition in RFC 3629 |
| Search for quotes, backslashes and control characters | [`strings.h`](../csrc/loads/strings.h), [`string.rs`](../rust/braced-core/src/string.rs) | none stated |
| Escapes in `dumps` | `string.rs` | own code; the layout of the table is known from [sonic-rs](https://github.com/cloudwego/sonic-rs) and orjson |
| Days to dates | [`time.rs`](../rust/braced-core/src/time.rs) | published: Howard Hinnant, "chrono-Compatible Low-Level Date Algorithms" |
| Caches and shapes | [`cache.h`](../csrc/loads/cache.h), [`shape.h`](../csrc/loads/shape.h) | none stated |

The values in the large tables are not copied from anywhere: [`csrc/generate_tables.py`](../csrc/generate_tables.py) computes them,
the powers with exact integer arithmetic, and a test (`test_generated_tables_are_up_to_date`) compares the files with its output.
What the tables of powers for `float` to digits contain is defined as in zmij.

The C `dumps` in [`csrc/dumps`](../csrc/dumps), which is used for tests only, has the same origins as the Rust one.

## orjson

braced has the interface of [orjson](https://github.com/ijl/orjson), and no code from it. Parts of orjson are under the Mozilla
Public License 2.0, which would apply to copied files.

- **What is the same on purpose:** names, option values, the texts of error messages that programs may depend on, and the order
  in which rules apply. Most messages of `loads` are those of [yyjson](https://github.com/ibireme/yyjson) (MIT), the parser in
  orjson.
- **What contributors may use:** orjson's documentation, its tests and the behaviour of the installed package. The rule is to
  compare behaviour, not source.
- **What is downloaded:** [`fetch_test_data.py`](../tools/fetch_test_data.py) clones orjson's repository at a pinned commit,
  for its tests and for the benchmark documents. The clone is ignored by git, and is not part of the source distribution or
  the wheels.

No tool compares the two code bases. The rule depends on the people who write and review changes.

## What is in the packages

| Package | Contents that are not braced's own code |
|---|---|
| Source distribution | the derived code named above |
| Wheels | the same, compiled, and the parts in use of Rust's standard library with the crates that it depends on (MIT or Apache-2.0, some with more choices) |
| Wheels for musl | also GCC's stack unwinder, `libgcc_eh` (GPL 3.0 with the GCC Runtime Library Exception, which permits this in programs under any licence) |

[THIRD-PARTY-NOTICES.md](../THIRD-PARTY-NOTICES.md) lists the components one by one.

## What is used to build and to test

None of this is in the packages, except for what the table above says. The licences are those that the projects state; this
repository has no copy of them.

| Tool | Used for | Licence |
|---|---|---|
| [setuptools](https://github.com/pypa/setuptools) | every build | MIT |
| [Rust](https://www.rust-lang.org) with cargo | every build | MIT or Apache-2.0 |
| GCC, or Clang and LLD from [LLVM](https://llvm.org) | every build | GPL 3.0 with the Runtime Library Exception; Apache-2.0 with the LLVM exception |
| [cibuildwheel](https://github.com/pypa/cibuildwheel), with auditwheel on Linux and delocate on macOS | the wheels | BSD-2-Clause; MIT; BSD-2-Clause |
| pytest, pytest-xdist, pytz | tests | MIT |
| python-dateutil | tests | Apache-2.0 or BSD-3-Clause |
| psutil, NumPy | tests, NumPy also benchmarks | BSD-3-Clause; NumPy has parts under other permissive licences |
| tzdata | tests | Apache-2.0 |
| pendulum, Faker | orjson's test suite | MIT |
| pandas | orjson's test suite | BSD-3-Clause |
| orjson | tests and benchmarks, as an installed package and as the downloaded test suite | MPL-2.0 and (Apache-2.0 or MIT) |

The test packages are the dependency group `test` in [`pyproject.toml`](../pyproject.toml). A build for Windows also needs Microsoft's
SDK and C runtime libraries. CI also uses `build` for the source distribution, `maturin` where it has to
build orjson for the tests, and Valgrind, Miri, actionlint and zizmor for checks.
