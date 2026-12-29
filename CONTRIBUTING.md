# Contributing

Bug reports and pull requests are welcome. **Do not report security problems in a public issue or pull request**;
[SECURITY.md](SECURITY.md) explains how to report them. A crash, a hang, a wrong result or an access outside an object
counts as a security problem.

The [code of conduct](CODE_OF_CONDUCT.md) applies everywhere in the project.

Useful reading: [docs/architecture.md](docs/architecture.md) for the structure,
[docs/security.md](docs/security.md) for the rules the code has to keep, [docs/verification.md](docs/verification.md) for what
each test can find, [docs/building.md](docs/building.md) for all build switches.

## Set up

You need Linux, macOS or Windows, CPython 3.11 to 3.15 with its headers, `make`, `git`, a C compiler (GCC or Clang), and Rust
1.89 or newer. [Windows](#windows) needs a few words more.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip      # --group needs pip 25.1 or newer
python -m pip install --group test
make test
```

`make test` compiles both modules in place, in `src/braced/`, downloads orjson's test suite and the benchmark documents if
they are missing, and runs the tests. All commands below assume that the environment is active. Without that, or for another
interpreter, pass one to `make`, with a directory for its build files:

```sh
make test PY=path/to/python3.13 BUILD=build/py313
```

To import the build, put `src` on the path:

```sh
PYTHONPATH=src python -c "import braced; print(braced.dumps([1, 2]))"
```

Rust does not have to be on the `PATH`: if the repository has a directory `.rust/` with `cargo` and `rustup` in it (made by
installing Rust with `CARGO_HOME=$PWD/.rust/cargo RUSTUP_HOME=$PWD/.rust/rustup`), the scripts use that one, through
[`tools/rustenv.sh`](tools/rustenv.sh).

### Windows

Besides Python from python.org and Rust for the target `*-pc-windows-msvc`, install

- Visual Studio or its Build Tools, with "Desktop development with C++" and "C++ Clang tools for Windows". LLVM from
  [llvm.org](https://llvm.org) does instead of the latter. braced is [compiled with clang-cl](docs/building.md#windows).
- [Git](https://git-scm.com), whose Git Bash has `sh` and the other programs that the `Makefile` uses.
- `make`, for example with `winget install ezwinports.make`.

Run the commands of this page in Git Bash. The environment is activated with `. .venv/Scripts/activate`, and `make` needs
`PY=python`.

The sanitizer build, Miri and Valgrind are for Linux and macOS. The tests of stacks, memory and failing allocations run on
Windows as well, except for those that make `malloc` itself fail.

## Test

| Command | What it runs |
|---|---|
| `make test` | builds, then runs `tests/` without the slow tests |
| `make test-slow` | the tests marked `slow`: long races, very large documents, and measurements of time and memory |
| `make test-asan` | `tests/` against the C code with sanitizers, see below |
| `make test-rust` | unit tests of the Rust crates |
| `make test-rust ARGS=miri` | the same under Miri; needs a nightly toolchain with the component `miri` |
| `PYTHONPATH=src python tools/run_orjson_suite.py -q` | orjson's own tests against braced |

`ARGS` passes arguments to pytest, for example `make test ARGS="-x -k numbers"`.

A test that needs something that is missing, for example orjson, a compiler or the downloaded data, is skipped;
`make test ARGS=-rs` lists the reasons. With `BRACED_REQUIRE_ALL=1`, as in CI, such a test fails. Tests for other Python
versions or platforms are skipped in any case.

The random tests are short by default; the variables in [building.md](docs/building.md#tests-and-tools) make them longer.

After a change to `loads`, run the tests with the direct construction of objects turned off as well:

```sh
BRACED_SAFE_OBJECTS=1 make test
```

The tables in `csrc/` and `rust/braced-tables/` are written by [`csrc/generate_tables.py`](csrc/generate_tables.py). Change
the script, not the files; a test compares them.

## Sanitizer build

`make test-asan` builds the C module, including the C `dumps`, with AddressSanitizer and UndefinedBehaviorSanitizer in
`build/asan/lib`, and runs the tests with it. `make asan` only builds. This build has no Rust module, so it is used with
`BRACED_DUMPS=c`.

On Linux this works with GCC, which links the sanitizers dynamically; some distributions have them in packages of their own
(`libasan`, `libubsan`).

On macOS, Python must not be a framework build (the ones from python.org and Homebrew are), because the launcher of a
framework build drops the variable that loads the sanitizer. Use a second environment for it, made with another Python:

```sh
path/to/non-framework/python3 -m venv .venv-asan
.venv-asan/bin/python -m pip install --upgrade pip
.venv-asan/bin/python -m pip install --group test
make test-asan PYASAN=.venv-asan/bin/python
```

ThreadSanitizer finds races between threads in both modules, on a Python without the GIL. It needs Linux, clang, lld, a nightly
Rust with `rust-src`, and a Python that is built with it. The script builds that one the first time, which takes some minutes:

```sh
tools/ci/tsan.sh build/tsan
tools/ci/tsan.sh build/tsan tests/security/test_dumps_threads.py -k callbacks
```

## Fuzzing harness

`verify/run_all.py` generates documents and objects, runs them in child processes and compares the results with Python's
`json` and, with `--ref`, with another library:

```sh
make build
python verify/run_all.py --seconds 300 --seed 1
python verify/run_all.py --seconds 300 --seed 1 --ref orjson
```

The last one, the comparison with orjson, is run locally, not in CI, because orjson is outside this project's control. Run it after a
change to the results of `loads` or `dumps`.

Use a new seed for each long run. The exit status is not 0 if something was found; programs that show the findings again are
written to `build/fuzz-findings/`. With `--asan` the harness uses the sanitizer build from `make asan`; on macOS, start it
with the Python for which that was built. [verify/README.md](verify/README.md) describes all options and suites.

## Code that may crash

Run code that may crash the interpreter, such as a reproducer or a test of broken input, with a sanitizer build. A test
that may crash belongs in a child process of its own, so that a crash is an exit status and not the end of the test run.
The tests in [`tests/security`](tests/security) have helpers for that.

## What runs on GitHub

| Workflow | When | What |
|---|---|---|
| [`ci`](.github/workflows/ci.yml) | pull requests, pushes to `main`, by hand | all tests, sanitizers, Miri, short fuzzing; for pull requests that change how wheels are built, also the wheels for every platform and their sizes |
| [`changelog`](.github/workflows/changelog.yml) | pull requests, also when a label changes | [the entry in `changelog.d/`](#changelog-entries) |
| [`compare`](.github/workflows/compare.yml) | pull requests that change the code, by hand | [speed before and after the change](docs/benchmarks.md) |
| [`packages`](.github/workflows/packages.yml) | every week, by hand | the wheels for every platform with their tests, their sizes, and [their speed](docs/benchmarks.md) |
| [`fuzz`](.github/workflows/fuzz.yml) | every week, by hand | long fuzzing |
| [`linux-32bit`](.github/workflows/linux-32bit.yml) | every week, by hand | tests, sanitizers, short fuzzing and Miri on 32-bit Linux; `ci` has only the tests on i686 with one Python |
| [`audit`](.github/workflows/audit.yml) | every week, by hand | the workflow files, against lists of known problems |
| [`release`](.github/workflows/release.yml) | tags `v*`, by hand as a dry run | [a release](.github/RELEASING.md) on PyPI and GitHub, after the maintainer's approval |

**Pull requests.** A pull request from a fork runs the complete `ci`, with a token that can only read and without secrets. The
job `ok` sums it up and has to pass. So does the short workflow `changelog`. For your first pull request, the maintainer has to start it. Nothing a pull request builds is
used anywhere else.

**In your fork.** GitHub keeps workflows off in a new fork until you enable them on its Actions tab. After that, `ci` needs no settings,
variables or secrets, and runs on free machines only. It starts for pushes to the `main` of your fork and for pull requests
within it. To test another branch before you open a pull request, choose **Run workflow** on the page of `ci`, or:

```sh
gh workflow run ci.yml --repo YOU/braced --ref YOUR-BRANCH -f platforms=linux      # or none, linux-macos, linux-32bit, windows, all
```

`platforms` says for which systems the run also builds and tests wheels. Use it for a change that may behave differently on musl or on an
Intel Mac: no other job of `ci` runs on an Intel Mac, and on musl only `oldest-rust-musl` does, on 64-bit Arm with Python 3.14 and
Rust 1.89.

The weekly workflows run in a fork only when you start them by hand. `release` ignores tags there, so nothing
is uploaded to PyPI, which accepts files only from this repository.

**Locked packages.** CI installs the Python packages for the build, the tests and the changelog from `tools/ci/requirements-*.txt`, with exact versions and
checksums. If you change a group in `pyproject.toml`, run `make locks` (it needs [`uv`](https://docs.astral.sh/uv/)) and commit the result; CI fails
otherwise. Tools that are not used for a release have a fixed version but no checksum: `actionlint` and `zizmor`, and `cibuildwheel` in
`compare`. What NumPy itself needs to be compiled, for the tests on 32-bit Linux, has neither.

## What a change must come with

For every change:

- A test that fails without it.
- `make test` and orjson's test suite pass.
- A change to `unsafe` code, to a `SAFETY` comment or to the use of CPython's structures, in Rust or C, needs a run of
  `python tools/inventory.py`, which updates [docs/inventory.md](docs/inventory.md). A test fails without it.
- One subject per pull request. Update the documentation if behaviour, options or switches change.
- A [changelog entry](#changelog-entries) if users will notice the change. Do not edit `CHANGELOG.md`, and do not change the version number.

### Changelog entries

An entry is a file in `changelog.d/` with one sentence or a short paragraph for the users of the library, in Markdown. Its name is the
number of the pull request and the kind of the change. For example, `changelog.d/51.added.md`:

```markdown
Wheels for CPython 3.16, on all platforms.
```

| Kind | For |
|---|---|
| `added` | something new, such as an option or a platform |
| `changed` | different behaviour of something that is there |
| `removed` | something that is gone |
| `eol` | the end of support for a version of CPython that has reached its end of life |
| `fixed` | a corrected mistake, or an improvement that changes no behaviour, such as speed |
| `security` | a fixed security problem; see [SECURITY.md](SECURITY.md) first |

The kinds decide the number of the next version, by the [rules for versions](docs/releases.md#versions). Before you know the number
of the pull request, use a name of your choice after a plus sign: `changelog.d/+python316.added.md`. For a second entry of the same kind, add a number:
`51.added.1.md`. The release turns all entries into a section of [CHANGELOG.md](CHANGELOG.md), with links to the pull requests, and removes the files.

The workflow `changelog` requires an entry if a pull request changes something in `src/`, `csrc/` or `rust/`. If users cannot notice
the change, say so in the pull request, and the maintainer sets the label `no changelog`. `python tools/release.py check` checks the
names of the entries and that none is empty.

### `loads` and the other C code (`csrc/`)

- A passing sanitizer run. CI does one on Linux, with the direct construction of objects on.
- For a change to the parser, strings, numbers or caches: a run of the fuzzing suites `loads` and `key_cache`, and a test
  with truncated input.
- The rules at the top of [`reader.h`](csrc/loads/reader.h) still hold. If a read needs more than the guaranteed margin, it
  needs its own check.
- A cache hit must compare length and bytes. A hash may only select a slot.
- Use of private CPython structures belongs in [`fastobj.c`](csrc/loads/fastobj.c), behind its three conditions, with an
  equivalent path through exported functions. A change there needs the tests with fast objects on and off, on every minor
  version it affects. See also [listing a new CPython release](docs/building.md#listing-a-new-cpython-release-as-tested).

### `dumps` (`rust/`)

- No `unsafe` in `braced-core`; the compiler rejects it.
- New `unsafe` code elsewhere only where there is no safe way, with a `SAFETY` comment that names the invariant it relies on.
  Run `python rust/tools/count_unsafe.py` (it needs [`ast-grep`](https://ast-grep.github.io)) and state the difference in the pull request.
- Everything in the `Host` trait that can run Python code, releasing a reference included, takes `&mut self`. In `braced-py`
  it must call `Gil::settle` first; the compiler does not check that.
- A passing Miri run for changes to `braced-py`, and a run of the fuzzing suites `dumps` and `hostile`.
- For a new type or a new call into Python: cases in
  [`test_dumps_rs_hostile.py`](tests/security/test_dumps_rs_hostile.py) in which the called code clears or replaces the
  containers being serialized.

The C `dumps` in `csrc/dumps` is only a test oracle. It does not need to support new types.

### Performance

A claim about speed needs a direct comparison of the two builds with error bars, as
[docs/benchmarks.md](docs/benchmarks.md#did-a-change-make-braced-faster) describes. For a pull request that changes code, the workflow
`compare` makes one; for a branch, start it with `gh workflow run compare.yml --ref BRANCH`. On your own machine:

```sh
make build && mkdir -p build/base && cp -R src/braced build/base/       # before the change
make build && PYTHONPATH=src python bench/bench.py --base build/base     # after it
```

There are three possible results for each document: **faster** (the whole error bar is above 1), **slower** (below 1) and
**no measurable difference** (the bar contains 1). Use these words, and give the ratio with its bar, the processor and the Python
version. State what became slower as well. A faster path must not remove one of the checks above.
