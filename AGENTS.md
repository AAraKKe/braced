# Guide for coding agents

Instructions for AI coding tools that work on this repository, and for the people who use them. People should start with
[CONTRIBUTING.md](CONTRIBUTING.md); it applies to agents as well. Whoever opens a pull request is responsible for its
content and must be able to explain it, however it was written.

## The project

braced is a JSON library for CPython 3.11 to 3.15 with the interface of orjson. It is one Python package with two extension
modules. Both are required, and there is no fallback.

| Path | Contents |
|---|---|
| `src/braced/` | the Python package: exports and type stubs |
| `csrc/common/`, `csrc/loads/` | C: `loads`, exceptions, options, `Fragment` |
| `rust/braced-core/` | Rust: the logic of `dumps`. No `unsafe`, and it does not know about Python |
| `rust/braced-py/` | Rust: everything in `dumps` that touches CPython |
| `rust/braced-simd/`, `rust/braced-tables/` | Rust: vector type with a safe interface; constant tables |
| `csrc/dumps/` | a C `dumps`, used **only** to check the Rust one. Not in the wheels |
| `tests/`, `tests/security/` | pytest suite; hostile input, memory failures, threads |
| `verify/` | fuzzing harness |
| `bench/` | benchmarks against orjson and other JSON libraries |
| `tools/`, `.github/` | release checks and CI |

Read [docs/architecture.md](docs/architecture.md) before you change how something works, and
[docs/security.md](docs/security.md) before you change C code or `unsafe` Rust.

## Commands

```sh
python3 -m venv .venv && . .venv/bin/activate
python -m pip install --upgrade pip && python -m pip install --group test

make test                                        # build in place, fetch test data, run tests/
make test ARGS="-x -k numbers"                   # some of the tests
make test-rust                                   # unit tests of the crates
make test-asan                                   # the C code with sanitizers; see CONTRIBUTING.md for macOS
PYTHONPATH=src python tools/run_orjson_suite.py -q   # orjson's own tests
python verify/run_all.py --seconds 60 --seed 1   # fuzzing
make bench                                       # speed against orjson
```

You need `make`, a C compiler and Rust 1.89 or newer. Rebuild after every change to C or Rust: `make test` does, plain
`pytest` does not.

## Rules

A change that breaks one of these will not be merged, even if all tests pass.

1. **A crash is never acceptable.** For any input and any object the outcome is a correct result or a Python exception. The one
   exception: on free-threaded Python, a program that frees or replaces the memory of a NumPy array while another thread serializes it, see
   [Limits](docs/security.md#limits).
2. **`braced-core` stays free of `unsafe`.** Do not remove `#![forbid(unsafe_code)]`. New `unsafe` elsewhere needs a reason
   and a `SAFETY` comment.
3. **Anything that can run Python code ends all borrows.** In the `Host` trait such methods take `&mut self`. In `braced-py`
   they call `Gil::settle` first. The compiler does not check the second part, so check it yourself. Releasing a reference
   can run Python code, too. Waiting for a lock counts as well: other threads run meanwhile.
4. **A cache hit compares length and bytes.** A hash only selects the slot.
5. **Every write to the output checks its own space.** Never rely on space reserved for an earlier value.
6. **Reads in `loads` follow the rules at the top of `csrc/loads/reader.h`.**
7. **CPython's private structures are used only in `csrc/loads/fastobj.c` and `rust/braced-py/`,** behind the version checks
   that are there. Do not add a release to the tested list without the
   [procedure](docs/building.md#listing-a-new-cpython-release-as-tested).
8. **No code from orjson.** Parts of it are under MPL-2.0. Compare behaviour, not source.
9. **No new runtime dependencies,** neither Python packages nor crates.

Do not make a failing test pass by weakening it, skipping it or raising its limits. Do not edit generated tables; change the
generator. Do not turn off a check to gain speed.

## Before you open a pull request

- Add a test that fails without your change. For a new call into Python, add a hostile case in which the called code changes
  the containers being serialized.
- Run `make test`, `make test-rust` and orjson's suite. For C code also run `make test-asan`. For the parser or `unsafe` code
  also run the fuzzing harness.
- For a claim about speed, compare the two builds directly: the workflow `compare`, or `bench/bench.py --base BUILD`. A document is
  faster, slower, or has no measurable difference, and the error bar alone decides. Name the processor and the Python version. See
  [docs/benchmarks.md](docs/benchmarks.md#did-a-change-make-braced-faster).
- After a change to `unsafe` code, to a `SAFETY` comment or to the use of CPython's structures, run `python tools/inventory.py`
  and commit `docs/inventory.md`.
- Say what you ran and what you did not run. Do not report a check as passed if you did not see it pass.
- One subject per pull request. Update the documentation if behaviour, options or switches change. Describe what users will
  notice in a file in `changelog.d/`, such as `51.fixed.md`, see [CONTRIBUTING.md](CONTRIBUTING.md#changelog-entries). Do not edit
  `CHANGELOG.md`.

## Security problems

If you find a crash, a hang, a wrong result or an access outside an object, **do not open a public issue or pull request and
do not publish a reproducer.** Tell the person you work for, and follow [SECURITY.md](SECURITY.md). The same applies to
problems in other projects that you come across: they go to that project, in private.

Run code that may crash the interpreter in a child process.
