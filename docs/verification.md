# Verification

What checks braced, what each check can find and what it cannot, where it runs, and what nothing checks. The design that is
being checked is described in [security.md](security.md); how to set up a working copy in
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Overview

| Check | Command | Covers |
|---|---|---|
| [Tests](#tests) | `make test` | both modules: results, errors, hostile input and objects |
| [Slow tests](#tests) | `make test-slow` | long races, very large documents, growth of time and memory |
| [orjson's test suite](#orjsons-test-suite) | `PYTHONPATH=src python tools/run_orjson_suite.py -q` | the interface |
| [Rust unit tests](#rust-unit-tests) | `make test-rust` | the crates, without Python |
| [Compiler checks](#compiler-checks) | part of every build | lifetimes, memory safety of `braced-core`, layouts |
| [Miri](#miri) | `make test-rust ARGS=miri` | undefined behaviour in `unsafe` Rust |
| [Sanitizers](#sanitizers) | `make test-asan` | memory errors and undefined behaviour in C |
| [ThreadSanitizer](#threadsanitizer) | `tools/ci/tsan.sh build/tsan` | races between threads without the GIL, in both modules |
| [Valgrind](#valgrind) | `make build && tools/ci/valgrind.sh` | memory errors in both modules, as released code |
| [Fuzzing](#fuzzing) | `python verify/run_all.py --seconds 300 --seed 1` | both modules, random cases against Python's `json` |
| [Inventory](#inventory) | `python tools/inventory.py --check` | that `unsafe` code and private CPython structures are documented |
| [Wheels](#wheels) | `python tools/check_wheel.py dist/*.whl` | contents of the packages |
| [Workflows](#the-workflows) | `pipx run zizmor==1.33.1 --persona pedantic .github` | the files that run CI and releases |
| [Changelog](#the-changelog) | `python tools/release.py check` | that the version and the changelog agree, and the names of the entries |
| [Releases](#releases) | in `release.yml` | the tag, and that the files of a release are complete |

## Where each check runs

[`ci.yml`](../.github/workflows/ci.yml) runs for every pull request and every push to `main`. Its job `ok` succeeds only if all
others did. It builds and tests the wheels only for a pull request that changes how they are
built, tested or measured, as every release does, or if a run by hand asks for them. [`packages.yml`](../.github/workflows/packages.yml) does that for all
platforms every week, and [`release.yml`](../.github/workflows/release.yml) for every release. "All" means CPython 3.11 to 3.15, each in the newest patch release that the machine offers,
and for the wheels of 64-bit systems free-threaded 3.14 and 3.15, too.

| Check | Linux x86-64 | Linux Arm | Windows x86-64 | Windows Arm | macOS |
|---|---|---|---|---|---|
| Tests and orjson's suite, default build | all | 3.11, 3.15 | all | all | 3.11, 3.15, arm64 |
| Tests, orjson's test suite and the unit tests of `braced-py`, on free-threaded builds; the tests with several threads twice | 3.14, 3.15, and the oldest releases supported, 3.14.1 and 3.15.0 | 3.14, 3.15 | 3.14, 3.15 | 3.15 | 3.15, arm64 |
| The tests about NumPy again, with NumPy 1, default build | 3.11, 3.12 | 3.11 | 3.11, 3.12 | | 3.11, arm64 |
| Tests and orjson's suite, on the wheels, where they are built | all, glibc and musl | all, glibc and musl | all | all | all, arm64 and x86-64 |
| The same on glibc 2.17, on the manylinux wheels | all | all | | | |
| Slow tests | 3.14 | | 3.14 | | |
| Rust unit tests, with the Rust of the machine and with 1.89, the oldest supported | 3.14 | 3.14 | 3.14 | 3.14 | |
| Tests of panics, with a module built by Rust 1.89 | 3.14 | 3.14 | | | |
| Tests, with a module built by Rust 1.89 | | 3.14, musl | | | |
| Miri | | layouts of 3.14, with the GIL; those of `braced-py` also without it, and some with the layouts of 3.11 | | | |
| Sanitizers: tests and 60 seconds of fuzzing | 3.14 | 3.14 | | | |
| ThreadSanitizer: the tests with several threads, on a Python 3.14 that the script builds | 3.14t | | | | |
| Valgrind | 3.14 | 3.14 | | | |
| Fuzzing, 2 minutes | 3.14 | 3.14 | 3.14 | 3.14 | |

**32-bit Linux.** `ci.yml` runs the tests and the Rust unit tests on i686 with Python 3.14, in a container with the official image
of Python. The tests on the wheels cover all versions for i686 and armv7l, wherever wheels are built. Those for i686 run once more
on glibc 2.17, without psutil, which has no wheel for it. There is no image with that glibc for armv7l.
[`linux-32bit.yml`](../.github/workflows/linux-32bit.yml) has the rest every week, on i686 and armv7l with Python 3.11 and 3.14, and with
3.12 on i686, as 3.12 and 3.13 mark immortal objects differently there: the tests, orjson's suite, the Rust unit tests,
the tests with sanitizers with 60 seconds of fuzzing, the fuzzing harness for 3 minutes, and Miri acting as an i686 machine with 3.11
and 3.14. Valgrind runs only on machines that run armv7l code themselves: on 32-bit x86 it knows no SSE4.1, and under QEMU it does
not run. Where GitHub's Arm machine cannot run 32-bit code, armv7l is emulated. NumPy has to be built there; the tests about it run
in the weekly job with Python 3.14, unless it is emulated, and are skipped in the others. On i686, the tests run on a build with
Clang, too, and [`old_processors.sh`](../tools/ci/old_processors.sh) checks with an emulator that the import refuses processors
without SSE2, SSE3, SSSE3 or SSE4.1, for that build, the default one and the wheel for 3.14.

The version in the row of the Rust tests is the Python whose headers the crates are compiled with. The tests on the wheels are
those of the default build without the ones that compile a variant of the C module
([`test_installed.py`](../tools/test_installed.py)). On a CPython release that is not
[listed as tested](building.md#cpython-releases), the tests of `loads` and `dumps` run twice there, the second time with fast objects on.
If the release that the wheel was built with is not listed for its system, or the wheel lacks a fast object that later releases
of its version have, the test of the wheel fails. On glibc 2.17 the test packages are those of the lock, too, and some of them have
no wheel for it there: the tests that need NumPy or pandas are skipped for every version, and those that compare
with orjson for 3.15. For free-threaded Python, orjson is not installed anywhere,
and `psutil` only on glibc 2.17 with 3.14. The tests that need them are skipped.

[`fuzz.yml`](../.github/workflows/fuzz.yml) runs the fuzzing harness every week for 45 minutes on each of the four 64-bit systems
with Linux or Windows, and again on both Linux systems with sanitizers, on Python 3.14. 32-bit Linux has
both as well, on 3.11 and 3.14. The other workflows are in the [table in CONTRIBUTING.md](../CONTRIBUTING.md#what-runs-on-github). The job `ok` does not depend on any of them.

In CI, `BRACED_REQUIRE_ALL=1` turns a test that is skipped for want of a package, the data or a compiler into a failure. Tests
for another system or Python version are skipped in any case, and reported. The tests on the wheels, the job with the
sanitizers and the job with a module built by Rust 1.89 on musl run without that variable.

## The checks

### Tests

In [`tests/`](../tests); those about hostile input and objects in [`tests/security/`](../tests/security).
[security.md](security.md#how-it-is-tested) lists the groups.

- **References.** Results are compared with Python's `json`, `float()` and `int()`, with orjson, with fixed output, and with a
  second implementation of `dumps` in C ([`csrc/dumps`](../csrc/dumps)) that exists for this purpose.
- **Crashes.** A case that may end the interpreter runs in a process of its own, so a crash is a failed test.
- **Panics.** [`test_dumps_panic.py`](../tests/security/test_dumps_panic.py) makes the Rust module panic
  [on purpose](security.md#writes-beyond-the-output-buffer), in each wheel that CI tests. The
  panic must become `SystemError`, 50,000 of them must not keep memory, and `dumps` must still work: in other threads
  between the panics and while one of them waits in `default`, when the panic happens inside `default`, and when
  Python's allocators fail. Every allocation of the panic itself fails in turn, too, through `malloc`, with the outcomes
  described in [Limits](security.md#limits): for a panic with a fixed message and for one through a bounds check, whose
  message is written first. So does every allocation of a new thread from a request of the Rust module on, outside a
  panic, where the module's allocator must not touch the thread's local storage. A panic that does not unwind would end
  the process. These tests also run with a module built by Rust 1.89, the oldest supported, on Linux.
- **Variants.** Some tests compile the C module again: with one cache slot for all strings, without SIMD, without fast objects,
  and with structures that differ from CPython's on purpose, which the self-test at import has to notice.
- **Failing allocations.** [`fuzz/alloc_failures.c`](../fuzz/alloc_failures.c) makes CPython's allocators fail at the first,
  second, third and every later request of a call, once or from then on. For `dumps`, a second version does the same to
  `malloc`, `calloc` and `realloc`, from which the Rust standard library and the C library get their memory, too: in ordinary
  calls, in the first call of a process and of a thread, and during the import. It has to be loaded before everything else,
  so it does not run on Windows or together with a sanitizer. It has no documents with NumPy objects. What the system
  allocates without these functions is not part of that. During an import, a test also checks that neither module calls
  a function that allocates while the exception of the failed allocation is set.

- **Floating-point modes.** `loads` and `dumps` run with the processor set to round up, down and toward zero, and to treat
  subnormal numbers as zero ([`modes.py`](../tests/modes.py)). The results must be those of the usual mode, and the mode must be the
  same after the call. The test sets the control register of x86-64 and 64-bit Arm on Linux, macOS and Windows, and of 32-bit Arm
  on Linux. On 32-bit x86 Linux it sets only the rounding, with `fesetround`, which sets the x87 unit and the SSE register alike, and checks that both have it.
  Elsewhere it is skipped. The modes that only some Arm processors have, and the unit for `long double` on x86-64, are not set.

They find wrong results in the cases that somebody thought of, or that the random documents hit. A read beyond an object
that happens to hit readable memory goes unnoticed here. That is what the next tools are for.

### orjson's test suite

Runs unmodified, with braced in place of orjson. [compatibility.md](compatibility.md#how-compatibility-is-checked) has the
exceptions. It shows that braced behaves like orjson in what orjson tests. It does not cover behaviour that is particular to
braced.

### Rust unit tests

The tests of `braced-core` compare numbers and strings with the standard library of Rust, and check dates over the whole range
of years. The tests of `braced-py` run complete calls of `dumps`, with the traversal in `braced-core`, against
[`fake_sys.rs`](../rust/braced-py/src/fake_sys.rs): a miniature CPython with real heap objects, reference counts and callbacks
that free the objects being written. The vector code for NEON and SSE4.1 is compared with the
portable version, operation by operation ([`equiv.rs`](../rust/braced-simd/tests/equiv.rs)). Assertions and checks for integer
overflow are on in these builds, unlike in a release.

### Compiler checks

- `#![forbid(unsafe_code)]` in `braced-core`: no access outside an object, as long as the compiler and the crates below are
  right.
- The documentation tests of the [`Host` trait](../rust/braced-core/src/host.rs): programs that use a borrowed object after a
  callback must be rejected.
- The [layouts](inventory.md#what-dumps-uses-of-cpython) of CPython's structures and the types of its functions.

### Miri

[Miri](https://github.com/rust-lang/miri) interprets the unit tests and reports undefined behaviour: use after free, reads of
uninitialised memory, wrong alignment, broken aliasing rules. This covers the `unsafe` code of `braced-py`, as far as the tests
reach it.

Miri can act as another machine than the one it runs on (`BRACED_MIRI_TARGET`), and so checks the 32-bit layouts, too.

It does not see CPython, only the miniature version of it. It uses the portable code instead of NEON and SSE, and the stack
limits of the system are not asked for. The random tests of numbers have far fewer rounds than without Miri.

A second run has the layouts of Python 3.11, for the tests about hostile callbacks, the recursion limit and allocations that fail:
before 3.12, making an exception can start the garbage collector, and strings can have an older form.

A third run has the structures of a free-threaded Python 3.14. In some of the tests several threads count references at the
same time, and in one of them simulated other threads change containers whenever `dumps` would wait for a lock.

### Sanitizers

AddressSanitizer and UndefinedBehaviorSanitizer, with the whole test suite and the fuzzing harness. They find accesses
outside of heap and stack objects, use after free, and undefined operations, in every case that is executed. The build also
turns on the assertions (`BR_CHECK`) for the [reading rules](../csrc/loads/reader.h) of the parser, and uses CPython's plain
`malloc`, so that each object has its own surroundings. A separate program,
[`fuzz/dumps_kernels.c`](../fuzz/dumps_kernels.c), tests the functions for strings and numbers of the C `dumps`; it is part
of the normal tests.

They cover the C code only: this build has no Rust module, and `dumps` is the C version, which is not released. Python itself is
not instrumented. Leaks are not reported by the sanitizer; tests of reference counts and memory use look for them.

### ThreadSanitizer

Finds two accesses to the same memory of which nothing decides the order, even if they did no harm in this run. A test alone
can only find a race that happens. [`tools/ci/tsan.sh`](../tools/ci/tsan.sh) builds a free-threaded Python and both modules with it,
as it has to see every lock and atomic operation, and runs the tests with several threads
([`test_loads_threads.py`](../tests/security/test_loads_threads.py),
[`test_dumps_threads.py`](../tests/security/test_dumps_threads.py)). In these, up to eight threads parse and
serialize, and change what others serialize. Some run with variants of `loads` in which the thread that parses lets the other
threads go on at each container and before allocations. In one of them it waits there for a millisecond, long enough for
another thread to look at all containers with `gc.get_objects()`. A `loads` that creates a list or dict before it has the
contents is reported.

These things are left out:

- Tests that fork, which ThreadSanitizer does not allow for in a process with several threads.
- Changes of lists and instances that CPython itself has races with: `list.sort()`, `del` of a part of a list, and changes
  of `x.__dict__`. The normal runs of the tests have them.
- The one read in `loads` of memory without a lock, such as that of a `memoryview`. Other threads may write to it at that
  moment, see [reading freed memory](security.md#reading-freed-memory).
- Two functions of CPython's `array.array`, in [`tools/ci/tsan.supp`](../tools/ci/tsan.supp), with the reason. CPython's own
  list of races is not used.
- NumPy's arrays. NumPy is not installed for these tests, because it would have to be instrumented, too. The normal runs of
  the tests have them, also with several threads.

### Valgrind

Runs the fuzzing suites `dumps`, `loads` and `hostile` on the normal build. Valgrind needs no special compilation, so this
covers the Rust code with its vector instructions and optimizations. It finds accesses outside of heap objects, use after
free, and decisions that depend on uninitialised memory. It does not find an access outside of an object on the stack, or
inside of the right block but at the wrong place. It is slow, so the number of cases is small.

On Arm, Valgrind says of Python 3.11 alone that it uses values that nobody has set. The script tries that first, and if so,
leaves out reports of this kind where Python's own code uses the value. A value of braced that Python uses is then not
found there, but in the runs with other versions.

### Fuzzing

[`verify/`](../verify) generates cases from a seed, runs them in child processes, and treats a crash, a hang and a result that
differs from Python's `json` as findings. [Its description](../verify/README.md) has the suites, the options and the differences
between braced and `json` that are no findings. With `--ref orjson` it also compares the results with orjson's. That is done by hand
and not in CI; the tests in [`tests/`](#tests) do compare with orjson there.

The cases are random, with knowledge of the subject but without feedback about which code they reach. The harness does not
measure coverage, and is not a coverage-guided fuzzer.

### Inventory

[inventory.md](inventory.md) lists all `unsafe` code and all uses of private structures. The test compares it with the
source, and a block without a stated reason is an error. Whether a reason is true is for a reader to judge.

### Wheels

[`check_wheel.py`](../tools/check_wheel.py) checks every wheel for [what it must and must not
contain](building.md#what-is-in-a-wheel), that the links in its description work on PyPI, how its modules are laid out, that the Rust module has the tables through which
a panic unwinds, and that its functions are [aligned](building.md#compiler-options) in the wheels for Intel Macs. The source distribution is checked by building a wheel
from it. [`size_report.py`](../tools/size_report.py) fails for a wheel that is larger than its [budget](building.md#size).

### The workflows

For every pull request, `actionlint` checks the files in `.github/workflows` for errors, and `zizmor` those in `.github` for common
security mistakes of any severity. [`zizmor.yml`](../.github/zizmor.yml) names the two rules that are off. Some checks need the network
and can start to fail without a change here: whether a vulnerability of an action is known, and whether a pinned commit belongs to the
version next to it. [`audit.yml`](../.github/workflows/audit.yml) runs them every week.

They do not see the settings of the repository, such as the rules for branches and tags, and they do not look into the actions.

### The changelog

[`release.py`](../tools/release.py) checks for every change that `pyproject.toml` has the version of the newest section of `CHANGELOG.md`, that the
sections and links there are in order, and that every entry in `changelog.d/` has a known kind and a text. For a pull request that
changes `src/`, `csrc/` or `rust/`, [`changelog.yml`](../.github/workflows/changelog.yml) also requires an
[entry](../CONTRIBUTING.md#changelog-entries), unless the maintainer has set the label `no changelog`. Whether an entry has the right
kind is for a reader to judge.

[`test_release.py`](../tests/test_release.py) tests the script, and that its rules for the next version are those in
[releases.md](releases.md#versions). The tests that need `towncrier`, which writes the new section, run in `changelog.yml` and are
skipped elsewhere.

### Releases

[`release.yml`](../.github/workflows/release.yml) builds and tests the wheels once more, in the same way as `ci.yml`. Before that, it checks the tag,
its signature, that no entry is left in `changelog.d/`, and that `ci.yml` passed for the commit; after it, that there is exactly one wheel for each version of CPython on each platform.
After the upload to PyPI, it
compares the files there and in the draft with those it built, before the release becomes public.
[releases.md](releases.md) describes what is fixed in the build and how to check a file, and
[`test_release.py`](../tests/test_release.py) tests the script behind these checks, [`release.py`](../tools/release.py).

A dry run from a branch does everything except the checks of the tag and the steps that publish something. Those can only be seen to work in a release.

## What is not checked

- **No proof.** The soundness of the `unsafe` code, the number algorithms and the reading rules are argued in comments, and
  tested. They are not formally verified.
- **No independent audit.** This repository contains no report of one.
- **Rust under AddressSanitizer.** A cargo profile for it exists (`PROFILE=asan` in [`rust/build.py`](building.md#rustbuildpy)),
  and CI does not use it. Valgrind and Miri cover that module instead, each with the gaps above.
- **NEON and SSE code under Miri.**
- **macOS beyond the wheels.** The slow tests, the Rust unit tests, Miri, the sanitizers and the fuzzing harness do not run on
  macOS in CI. They can be run there by hand, as [CONTRIBUTING.md](../CONTRIBUTING.md#sanitizer-build) describes.
- **The default build on Arm Linux and macOS with Python 3.12 to 3.14.** The tests run on the wheels there. On Arm Linux, modules
  built by Rust 1.89 are tested with Python 3.14, too: with all tests on musl, and with those of panics on glibc. Slow tests run on x86-64 only, and the Rust unit tests with the
  headers of Python 3.14 only.
- **`loads` under sanitizers or Valgrind on Windows.** The build refuses sanitizers there.
- **musl beyond the wheels.** Only the tests run there, on 64-bit Arm with Python 3.14 and a module built by Rust 1.89.
- **Slow tests on 32-bit systems,** and the refusal of old processors on x86-64: the latter is tested on i686 only.
- **Valgrind on 32-bit x86,** which knows no SSE4.1. The Rust code there is checked by Miri acting as an i686 machine.
- **Sanitizers, Valgrind, Miri, fuzzing and slow tests on Python versions other than 3.14,** except 3.11 and, on i686, 3.12 on 32-bit Linux. The
  other versions have the normal tests, and Miri runs a few with the layouts of 3.11, and all tests of `braced-py` with those of 3.14 without the GIL. `BRACED_MIRI_MINOR` selects another version for Miri by hand.
- **Other systems and processors.** The portable code that they would use is tested on the processors above: for `loads` by a
  variant without SIMD, for `dumps` by Miri. Nothing runs on a big-endian machine, on a BSD, or on an x86-64 processor
  without SSE4.2, where the import is refused.
- **The released Rust module under Valgrind.** The default build runs there. The [small build](building.md#small-build) of the
  wheels has the same code with another build of Rust's standard library; the tests run on it, Valgrind and the fuzzing harness
  do not.
- **Data races outside of the tests with several threads**, and on other systems than Linux. ThreadSanitizer finds races only
  in code that a test runs in two threads.
- **Timing.** Neither module tries to take the same time for all inputs, and nothing measures it.
- **Code coverage** is not measured.
- **Reproducible builds.** CI does not build twice and compare. [releases.md](releases.md#how-reproducible-the-build-is) has the result of
  one comparison, which did not include Windows or macOS on Arm.
