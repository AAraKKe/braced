# Building

How to build braced from source, for users and packagers. To work on braced itself, start with
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Requirements

| | |
|---|---|
| Python | CPython 3.11 to 3.15 with its headers; 64-bit, on Linux also 32-bit. Experimental, 64-bit only: free-threaded builds of 3.14.1 and later, and of 3.15 |
| C compiler | Clang or GCC: C11 and some GNU extensions. On Windows clang-cl, [see below](#windows) |
| Rust | 1.89 or newer, with `cargo` |
| Python packages | `setuptools` 77 or newer; `pip` installs it for the build |
| System | Linux (glibc or musl), macOS or Windows, on x86-64 (x86-64-v2: SSE4.2 and POPCNT) or 64-bit Arm. Linux with glibc also on [32-bit systems](#32-bit-linux) |

A build is for one Python version and for the machine it runs on. Cross-compilation is not supported: the build
compiles and runs a small C program to compare CPython's structures with the ones the Rust code expects. A
universal2 Python on macOS gives a wheel for the machine's own architecture only.

## Default build

```sh
pip install .
```

This is for a copy of the repository; `pip install git+https://github.com/AAraKKe/braced` fetches and builds the newest state of
`main`. Both work with any stable Rust toolchain from 1.89 on. It uses the standard library that comes with Rust. The Rust
crates have no dependencies outside this repository, and `cargo` runs with `--locked --offline`, so it downloads
nothing. (`pip` fetches `setuptools` unless it is told not to.)

CI tests the oldest of these toolchains, 1.89: the unit tests of the crates on Linux with glibc (x86-64 and 64-bit Arm)
and on Windows (x86-64 and Arm), a module with the tests of panics on Linux with glibc, and a module with the tests in
`tests/` on Linux with musl on 64-bit Arm. The wheels are built and tested with the Rust in
[`pyproject.toml`](../pyproject.toml), and Miri has a nightly version of its own. The other jobs that need Rust use that of
the machine.

When memory runs out during a panic, the module relies on two properties of the standard library, which the comment at
the top of [`reserve.rs`](../rust/braced-py/src/reserve.rs) names. They hold in 1.89 and in the Rust that the wheels are
built with. For a build with another Rust, only the tests in
[`test_dumps_panic.py`](../tests/security/test_dumps_panic.py) check them.

## Windows

Both modules are built for the ABI of Microsoft's compiler, like Python itself, but not with it: the C code uses builtins
and attributes of GCC and Clang. `setup.py` uses clang-cl and lld-link, and everything else that setuptools finds: the
headers and libraries of Visual Studio and the Windows SDK. It looks for clang-cl in `CC`, on the `PATH`, in Visual Studio
(component "C++ Clang tools for Windows") and in `C:\Program Files\LLVM`.

| | |
|---|---|
| Visual Studio | 2022 or newer, or its Build Tools, with "Desktop development with C++" |
| Rust | a toolchain for `x86_64-pc-windows-msvc` or `aarch64-pc-windows-msvc` |
| Python | from python.org, NuGet or a distribution with the same ABI; not from MSYS2 |

The modules depend on `python3XX.dll`, `vcruntime140.dll`, which comes with Python, and libraries of Windows.
[`tools/check_wheel.py`](../tools/check_wheel.py) checks this, so the wheels need no repair with `delvewheel`.

On Arm, a Python for x86-64 gets modules for x86-64, and one for Arm gets modules for Arm.

## 32-bit Linux

`pip install .` works on i686 and on ARMv7 with hardware floating point, for a 32-bit Python on a 64-bit kernel, too. The
Rust toolchain needs the target of that Python: `i686-unknown-linux-gnu` or `armv7-unknown-linux-gnueabihf`.

On i686, `setup.py` compiles the C code for SSE2 (`-msse2 -mfpmath=sse`), which many compilers do not assume there. Then
`loads` scans strings and whitespace with SSE2 as on x86-64, and doubles are not handled in the x87 registers. The C code
converts numbers with integer arithmetic only. The Rust code is compiled for SSSE3 and SSE4.1. On ARMv7 nothing beyond the
baseline of the target is used, so NEON is not needed.

A 64-bit machine can build and test for both in a container. This starts one with the official Python image, as CI does:

```sh
tools/ci/start_32bit.sh linux/386 3.14      # or linux/arm/v7
docker exec py make test
```

x86-64 processors run i686 code themselves, and some 64-bit Arm ones run ARMv7 code; elsewhere Docker needs QEMU. Use a
clean copy of the repository, because what is in `build/` depends on the machine.

What is slower or missing in comparison with 64-bit Linux:

- `loads` builds lists and dicts, and `dumps` reads dicts, through CPython's public functions: the
  [fast objects](architecture.md#fast-objects) rely on 64-bit layouts.
- On ARMv7 both directions use portable code instead of vector instructions.
- Numbers need more instructions, because products of 64-bit integers are put together from 32-bit ones.
- The speed on i686 is measured next to orjson's like that of other platforms. The averages against orjson 3.13.0, in three jobs
  for each version of Python: with 3.11 on Intel Xeon Platinum 8573C and 6975P-C, 2.02 (1.95–2.10) for `loads` and 1.88 (1.77–1.94)
  for `dumps`; with 3.15 on AMD EPYC 7763 and 9V74, 1.51 (1.48–1.55) and 1.84 (1.76–1.93). `dumps` was slower for one document, only
  with 3.15: `deep_nesting`, 0.86 (0.80–0.90). With new objects for each call that was `tiny_doc` with 3.11, 0.94 (0.92–0.98).
- The speed on ARMv7 is not measured, because some of GitHub's Arm machines can only emulate it.
- The wheels are larger than the 64-bit ones: a download of about 225 KB on i686 and 250 KB on ARMv7, where those have about 200 KB.
- There are no wheels for musl. NumPy has no wheels for either processor; its arrays work with a NumPy built from source.
- A document can have at most 2 GiB.
- Free-threaded builds of Python are not supported: the build stops with a message that says so.

## Small build

The released wheels are built with `BRACED_RUST_STD=private`:

```sh
rustup toolchain install 1.100.1 --profile minimal --component rust-src
RUSTUP_TOOLCHAIN=1.100.1 BRACED_RUST_STD=private pip install .
```

| | Default | Small |
|---|---|---|
| Rust version | any stable version from 1.89 | exactly the one in [`pyproject.toml`](../pyproject.toml) |
| Standard library | the one that comes with Rust | rebuilt with braced |
| Component `rust-src` | not needed | needed |
| Network access for `cargo` | no | once, for the dependencies of the standard library |
| Unstable flags | none | see below |
| braced's own code | the same | the same |
| Size of the Rust module | larger | smaller |

**Why the standard library is rebuilt.** The one that comes with Rust contains code that turns addresses into function
names for backtraces, which a Python extension never uses. It takes up a large part of so small a module, and can only be
left out by building the library again. [`rust/small.toml`](../rust/small.toml) does that, and compiles the library for
size.

**Which unstable features it uses.** `RUSTC_BOOTSTRAP=1` permits them on a stable compiler.

| Feature | Effect |
|---|---|
| `build-std` (cargo) | builds `std` and `panic_unwind` from source |
| `build-std-features` (cargo) | `panic-unwind` and `optimize_for_size`; leaves out the backtrace code |
| `-Zlocation-detail=file,line` | the file and line of a panic, which `SystemError` reports, without the column |
| `-Zfmt-debug=none` | no derived `Debug` output |
| `-Zuse-sync-unwind=yes` | unwind tables that are exact at calls only, which is where panics start |

**Why the version is pinned.** Unstable features may change or disappear in any release of Rust, so this build is
tested with one version. To move to another one, change it everywhere in `pyproject.toml` (and the default in
[`install_rust.sh`](../tools/ci/install_rust.sh)), run the test suite, and compare sizes with [`tools/size_report.py`](../tools/size_report.py).

Packagers should use the default build unless they can meet these conditions. CI's test jobs use it.

## Switches

Set these as environment variables. "Build" variables are read by `setup.py`, "run time" variables when braced is
imported.

### Build

| Variable | Effect |
|---|---|
| `BRACED_RUST_STD=private` | small build, see above |
| `BRACED_C_DUMPS=1` | also builds the C `dumps`, the test oracle |
| `BRACED_NO_RUST=1` | no Rust module; needs `BRACED_C_DUMPS=1`, and the package then imports only with `BRACED_DUMPS=c` |
| `BRACED_SANITIZE=1` | builds the C module with AddressSanitizer and UndefinedBehaviorSanitizer; not on Windows |
| `BRACED_SANITIZE=thread` | builds both modules with ThreadSanitizer, for a Python that has it, too; needs a nightly toolchain, see [`tsan.sh`](../tools/ci/tsan.sh) |
| `BRACED_DEFINES="A B=1"` | extra preprocessor definitions for the C module, see the next table |

`CC`, `CFLAGS`, `RUSTFLAGS` and `MACOSX_DEPLOYMENT_TARGET` work as usual. `ARCHFLAGS` may only name the architecture of the machine.
On Windows, clang-cl takes more arguments from `CL` instead of `CFLAGS`.

### Definitions for `BRACED_DEFINES`

| Definition | Effect |
|---|---|
| `BRACED_NO_FAST_OBJECTS` | leaves out the direct construction of lists and dicts ([fast objects](architecture.md#fast-objects)) |
| `BRACED_NO_SIMD` | portable C instead of NEON or SSE2 |
| `BRACED_TEST_HASH=0` | for tests: all cached strings share one slot |
| `BRACED_TEST_STOPS=0` | for tests without the GIL: `loads` lets other threads run at each container and before allocations, for so many milliseconds |

`setup.py` sets `BRACED_VERSION`, from `pyproject.toml`, and `BRACED_NO_DUMPS` when the C `dumps` is not built.
Tests also use `BRACED_DRIFT` and some names that begin with `BR_`. `BRACED_NO_INT128` is for a test program and
selects 64-bit arithmetic in the C `dumps`.

### Run time

| Variable | Effect |
|---|---|
| `BRACED_SAFE_OBJECTS=1` | turns off the direct construction of objects in `loads` and the direct reading of dicts in `dumps`; in a free-threaded build only the first import in a process looks at it |
| `BRACED_UNTESTED_OBJECTS=1` | permits both on a final CPython release that is not listed as tested; at your own risk |
| `BRACED_DUMPS=c` | uses the C `dumps`; only in a build that has it |

For the first two, an empty value and `0` count as not set.

### Tests and tools

| Variable | Effect |
|---|---|
| `BRACED_REQUIRE_ALL=1` | a test that needs something that is missing (orjson, the test data, a compiler) fails instead of being skipped |
| `BRACED_INSTALLED_ONLY=1` | leaves out the tests that compile the C module again; `tools/test_installed.py` sets it |
| `BRACED_EXPECT_NO_FAST=1` | tells the tests that the build has no fast objects |
| `BRACED_COMPAT_STAGE=DIR` | where `tools/run_orjson_suite.py` puts its copy of the tests |
| `BRACED_COMPAT_LIB` | set by that script: the module under test |
| `BRACED_DIFF_DOCS`, `_FLOATS`, `_SECONDS`, `_SEED` | size and seed of the differential tests of `dumps` |
| `BRACED_FUZZ_N`, `BRACED_FUZZ_SEED` | the same for `loads`; the seed is also that of the number tests |
| `BRACED_FUZZ_SECONDS` | duration of the random test of reference counts in `dumps` |
| `BRACED_NUM_N` | number of random numbers in the number tests |
| `BRACED_TORTURE_N`, `BRACED_TORTURE_SEED` | size and seed of the container tests |
| `BRACED_NUMPY_ARRAYS`, `BRACED_NUMPY_SEED` | number and seed of the random arrays in the NumPy tests |
| `BRACED_GC_DOCS` | number of documents in the garbage collector tests |
| `BRACED_KERNEL_ITERATIONS` | rounds of the test program for the C `dumps`, `fuzz/dumps_kernels.c` |
| `BRACED_OOM_STEP` | the tests of failing allocations try every N-th one; 1 for all |
| `BRACED_LEAK_ROUNDS` | rounds of the slow test of memory use in `loads` |
| `BRACED_MIRI_TOOLCHAIN` | toolchain for `rust/test.sh miri`, `nightly` by default |
| `BRACED_MIRI_PARTS` | parts that `rust/test.sh miri` runs: `14`, `11`, `14t`. All of them by default |
| `BRACED_MIRI_MINOR` | minor version of the Python that Miri simulates; by default 14, and then 11 for the tests of what differs before 3.12 |
| `BRACED_MIRI_TARGET` | target that Miri simulates, this machine by default; `i686-unknown-linux-gnu` is one with 32 bits |
| `BRACED_MIRI_GIL_DISABLED` | 1 for a simulated Python without the GIL, with `BRACED_MIRI_MINOR` |

### `rust/build.py`

`python rust/build.py DEST` builds only the Rust module, for the Python that runs it, and copies it to `DEST`. `setup.py`
calls it, and so does `make rust`. It reads:

| Variable | Effect |
|---|---|
| `STD=prebuilt` or `private` | standard library as above, `prebuilt` by default |
| `PROFILE` | cargo profile: `release`, `checked` (with assertions and overflow checks), `asan`, `tsan`, `prof` |
| `BUILD` | directory for build files |
| `BRACED_RUST_TARGET` | cargo's target directory, to share it between Python versions |
| `BRACED_LINK_ARGS` | more linker arguments, one per line; on macOS `setup.py` replaces them with its own, on Linux this script and `setup.py` add their own |
| `TRIPLE`, `RUSTFLAGS`, `CARGO_ARGS` | passed on to cargo |

`rust/build.py` passes the directory of Python's headers to the crate's build script in `BRACED_PYTHON_INCLUDE` and, for
Windows, that of `python3XX.lib` in `BRACED_PYTHON_LIBS`. `BRACED_PYTHON_GIL_DISABLED` is 1 for a free-threaded Python. To run `cargo` by hand, set them. On Windows also set `CC` if
`clang-cl` is not on the `PATH`.

If the directory `.rust/` exists in the repository, the scripts use the Rust toolchain in it instead of the one on the
`PATH`.

## Wheels and source distribution

```sh
make wheel                             # default build, in dist/
make sdist
BRACED_RUST_STD=private make wheel     # small build; needs the pinned toolchain, see above
```

`PY` selects the Python, `python3` by default. `python -m build`, from the package `build`, works as well.

The sdist contains everything needed to build the package, and braced's tests. Two things the tests need are not in it:
orjson's test suite and the benchmark documents, which `tools/fetch_test_data.py` downloads with `git`. The harness in
`verify/` and the documentation are not in it either.

The version number is in `pyproject.toml` and nowhere else; `setup.py` passes it to the compiler. Before a release it is
the number of the version in development, so a build from Git has no mark of its own.

Released wheels are built with [cibuildwheel](https://cibuildwheel.pypa.io), configured in `pyproject.toml`:

| Platform | Architectures |
|---|---|
| manylinux 2.17 (manylinux2014) | x86-64, AArch64, i686 |
| manylinux 2.31 | armv7l |
| musllinux 1.2 | x86-64, AArch64 |
| macOS | arm64, x86-64 |
| Windows | x86-64, arm64 |

The oldest macOS that a wheel works on is that of the Python it is for, and at least what Rust needs: 11.0 on arm64, and 10.12
(Python 3.11), 10.13 (3.12 and 3.13) or 10.15 (3.14 and 3.15) on x86-64. The name of the file states it. For Windows there
is no limit in the name; braced needs what Python and Rust need.

The manylinux wheels for x86-64, AArch64 and i686 are built in the manylinux_2_28 image, with its compilers, but use only functions
that glibc 2.17 has. So they get the tags `manylinux2014` and `manylinux_2_17`, too, and pip installs them on glibc 2.17 and newer. That
is the oldest version that Rust supports, and they are tested on it. The functions that the i686 modules use exist since glibc 2.5; the
configuration keeps auditwheel from adding tags for versions before 2.17. The armv7l wheels are built in the manylinux_2_31 image and
use functions of glibc 2.30.

There is one wheel for each Python version from 3.11 to 3.15, and on 64-bit systems one more each for free-threaded 3.14 and 3.15.
The stable ABI is not used, because both modules depend on structures that it does not cover. After the build,

- [`tools/test_installed.py`](../tools/test_installed.py) runs the test suite and orjson's suite against the
  installed wheel,
- [`tools/check_wheel.py`](../tools/check_wheel.py) checks its contents, and
- for the manylinux wheels except armv7l, [`tools/ci/test_old_glibc.py`](../tools/ci/test_old_glibc.py) runs
  `test_installed.py` once more in the manylinux2014 image, on glibc 2.17.

CI builds and tests them with the exact versions of `setuptools`, `pytest` and the other Python packages in
`tools/ci/requirements-*.txt`. How a release is made from these wheels, and how to verify one, is in [releases.md](releases.md).

On musl, the functions that unwind a Rust panic are linked statically, so that the wheel needs no `libgcc_s`. On Windows the
wheel is compressed again, at deflate's highest level, by [`recompress_wheel.py`](../tools/ci/recompress_wheel.py): Python
3.14 and later for Windows use zlib-ng, whose default level makes the modules in the wheel about 3 % larger.

### Size

The wheels for CPython 3.15 in the last published run (1 KB = 1000 bytes):

<!-- sizes:start -->
| Wheel | Download | Installed |
| --- | --: | --: |
| macOS, Apple Silicon | 193 KB | 456 KB |
| Linux, Arm | 197 KB | 563 KB |
| Linux, x86-64 | 205 KB | 423 KB |
| macOS, Intel | 205 KB | 412 KB |
| Windows, x86-64 | 199 KB | 396 KB |
| Windows, Arm | 191 KB | 367 KB |
| Alpine Linux, Arm | 214 KB | 561 KB |
| Alpine Linux, x86-64 | 223 KB | 459 KB |
<!-- sizes:end -->

Much of the installed size on Linux for Arm is [padding](#compiler-options) between segments, which takes disk space but no memory.

[`tools/size_report.py`](../tools/size_report.py) lists the size of each wheel, compressed and installed, and sorts the bytes of
each module into kinds: code, constants, data, relocations, unwind tables, symbols, headers, and padding, of which it lists the
gaps between segments ([`tools/sections.py`](../tools/sections.py) reads ELF, Mach-O and PE files). CI runs it in the job `sizes`. It fails if a wheel is larger than its limit in
[`tools/size_budget.toml`](../tools/size_budget.toml): the size when the limit was set, plus 4 KB compressed and 24 KB
installed. On Linux for Arm, 32-bit as well, where each loaded segment of a module takes whole pages of 64 KiB, the installed margin
is 90 KB, one page and about 24 KB; a change that takes more than one segment over the end of a page can fail with less
growth. A change that needs more raises the limits in the same pull request and says why there.

```sh
python tools/size_report.py wheels/*.whl                                     # the artifacts wheels-* of a CI run
python tools/size_report.py wheels/*.whl --new-budget tools/size_budget.toml   # limits from these wheels
python tools/sections.py src/braced/_dumps_rs*                                # one module
```

Most of a wheel is code. What else takes space: two modules, each with its own headers, tables and page alignment; the unwind
tables and landing pads that turn a panic into an exception (on musl also the unwinder, about 30 KB); code compiled separately
for each NumPy element type; and on Linux the alignment of segments that [the compiler options](#compiler-options) describe.

### What is in a wheel

| File | |
|---|---|
| `braced/__init__.py`, `braced/__init__.pyi`, `braced/py.typed` | exports and type annotations |
| `braced/_braced.*` | the C module, without the C `dumps` |
| `braced/_dumps_rs.*` | the Rust module |
| `braced-*.dist-info/` | metadata, `LICENSE` and `THIRD-PARTY-NOTICES.md` |

`check_wheel.py` refuses any other file in the package, a missing one, a C module that contains the C `dumps` or another version
number, a path of the build machine in a module, a Linux wheel without a manylinux or musllinux tag, a manylinux wheel
whose oldest tag is not for glibc 2.17 (2.31 for armv7l) or with a module that needs a newer glibc, for Windows a library that
does not come with Python or the system, and modules that are not linked as the next section describes. On Linux that is
code on a page that also holds headers or sections that are not code, a segment that is writable and executable, RELRO that
does not end on a page boundary, symbols that are bound lazily, relocations in the code, an executable stack or none marked as
not executable, segments that are not aligned to 64 KiB on Arm, and a processor whose page size it does not know; on macOS,
local symbols, and in the Rust module for Intel Macs functions that do not begin at a multiple of 64 bytes. A Rust module must
also have the tables through which a panic unwinds, without which the panic would end the process instead of becoming `SystemError`: `.eh_frame` and `PT_GNU_EH_FRAME` on Linux (`.ARM.exidx` and `PT_ARM_EXIDX` on
32-bit Arm), `__unwind_info` or `__eh_frame` on macOS, `.pdata` on Windows. That a panic does unwind is shown by the tests,
not by this check. The tests check the same of the modules they use (`tests/test_sizes.py`).

Nor does it accept what it cannot check: an ELF file without section headers, a macOS module that is not for exactly one
64-bit processor, such as a universal one, a Linux wheel with tags for more than one processor, and a symbol version of glibc
that is no release, such as `GLIBC_PRIVATE`. An empty RELRO counts as none, and `.pdata` only if the exception directory, from
which Windows reads it, lies in it and is not empty.

### Compiler options

| | C module | Rust module |
|---|---|---|
| Defined in | [`setup.py`](../setup.py) | [`rust/Cargo.toml`](../rust/Cargo.toml), [`rust/build.py`](../rust/build.py), `setup.py`; for the small build also [`rust/small.toml`](../rust/small.toml) |
| Optimization | `-O3 -flto` | `opt-level = 3`, link-time optimization over all crates, one codegen unit |
| Processor | the baseline of the platform, on x86-64 at least SSE2; on i686 `-msse2 -mfpmath=sse` | on x86-64 `-Ctarget-cpu=x86-64-v2`, on i686 `-Ctarget-feature=+sse3,+ssse3,+sse4.1`, otherwise the baseline |
| Start of functions | where the compiler puts them | for Intel Macs at multiples of 64 bytes, see below; otherwise where the compiler puts them |
| Semantics | `-std=c11 -fno-strict-aliasing` | panics unwind, and become a `SystemError` |
| Visible names | only the init function (`-fvisibility=hidden`) | only the init function |
| Debug information | none (`-g0`); on Linux no symbol table, on macOS no local symbols | none, stripped |
| Linux linker | GNU ld with `-z relro -z now -z separate-code`, pages as below | the same options, from `rust/build.py`; on x86-64 with glibc rustc links with the lld that comes with Rust, and so does the small build on 64-bit Arm |

**How the modules are laid out on Linux.** Code is on pages of its own (`-z separate-code`), so that no other bytes of a module
can be executed. After loading, the dynamic loader makes the relocated pointers read-only (`-z relro -z now`); it can only do that
for whole pages, so this part ends on a page boundary. Both hold for the largest pages of the processor: 64 KiB on 64-bit Arm,
where some systems use them (`-z max-page-size=65536 -z common-page-size=65536`), and on 32-bit Arm, whose programs can run under
the same kernels; 4 KiB on x86-64 and 32-bit x86. On other processors the linker's default stays. The alignment costs bytes in the file, not memory: up to a page before and
after the code. GNU ld adds up to another page of zeros to end RELRO on a page
boundary; lld does that with padding in memory only, so on 64-bit Arm the small build links the Rust module with the lld that
comes with Rust. On processors with 4 KiB pages that saves little; rustc uses that lld anyway on x86-64 with glibc, while on
Alpine for x86-64 it cannot read the startup files and `libgcc_eh.a`, whose debug information is compressed, so GNU ld links
there. The C module stays with GNU ld, because lld cannot read the objects of GCC's link-time optimization. On 64-bit Arm this
padding is 110 to 130 KB of the C module and 30 to 70 KB of the Rust module, all zeros, which take almost no space in the
compressed wheel. On x86-64, lld fills the gap after the code with breakpoint instructions instead.

**Why functions begin at multiples of 64 on Intel Macs.** Many Intel Macs have a processor of the family that began
with Skylake, which does not keep every jump in its cache of decoded instructions: with the microcode for
[Intel's jump conditional code erratum](https://www.intel.com/content/dam/support/us/en/documents/processors/mitigations-jump-conditional-code-erratum.pdf),
one that crosses or ends at a multiple of 32 bytes is decoded again each time, and in our measurements the 64 bytes around it as well.
A change anywhere in the module could therefore move a loop, and with it the time of a document by about 20 %. With
`-align-all-functions=6`, an option of LLVM, only the code of a function itself decides where its jumps are. LLVM can also move
the jumps away from these places, but not in the file format of macOS. On Linux, where the measured processors do not have this
erratum, the option made `dumps` faster on average nowhere. If rustc does not know the option, the module is built without it;
`check_wheel.py` refuses such a wheel.

To the C options, setuptools adds those that Python itself was compiled with, and `CFLAGS`. On Windows `setup.py` replaces them: the
options there have the form that clang-cl takes. On x86-64, `_braced` checks for SSE4.2 and POPCNT at import, on i686 for SSE2, SSE3, SSSE3 and
SSE4.1. That is before the Rust module is loaded, and the import raises `ImportError` without them.

### Repeating a build

To build a module again from the same source, use the same of each of these:

| | Where it is stated |
|---|---|
| Rust | pinned for the released wheels in `pyproject.toml`; in the Linux images, [`install_rust.sh`](../tools/ci/install_rust.sh) checks rustup's installer against a SHA-256 sum |
| cibuildwheel | pinned to a commit in [`wheels.yml`](../.github/workflows/wheels.yml); its version determines the Linux images and the Python releases. The manylinux2014 images of the test on glibc 2.17 are pinned separately, in [`test_old_glibc.py`](../tools/ci/test_old_glibc.py), and QEMU for armv7l in [`arm32.sh`](../tools/ci/arm32.sh) |
| C compiler | not pinned by braced: the one in the Linux image, or on GitHub's macOS and Windows machines |
| Crates of Rust's standard library, for the small build | by the lock file in the source of that version of Rust, with checksums |
| Python | by cibuildwheel for the wheels. Its headers decide about [fast objects](#cpython-releases) |
| System libraries | the Linux image; on macOS and Windows the SDK of GitHub's machines, not pinned |
| `setuptools` | pinned with checksums for the released wheels in [`requirements-build.txt`](../tools/ci/requirements-build.txt); otherwise only the lower limit in `pyproject.toml` |
| Dates of the files in the wheel | `SOURCE_DATE_EPOCH`; `wheels.yml` sets it to the time of the commit |

The path of the Rust toolchain is replaced in the Rust module (`--remap-path-prefix`), unless it contains a space, and the files of
braced are named relative to the repository. The small build keeps the file and line of each place that can panic, but not the
column. On Windows, `/Brepro` leaves the time stamp out of the C module. No test compares two builds;
[releases.md](releases.md#how-reproducible-the-build-is) says where two of them gave identical files.

## CPython releases

`loads` fills new lists and dicts directly only on CPython releases that are listed in `BR_TESTED_RELEASES` in
[`fastobj.h`](../csrc/loads/fastobj.h). **Both** the release used for the build and the one at run time must be listed.
A wheel built with an unlisted release works everywhere, with the slower way of building objects. `dumps` reads the
entries of dicts directly under the same condition. If the headers of the release used for the build describe another
structure, the build prints a warning and leaves that out. Both modules decide when they are imported for the first time.

```sh
python -c "import braced; print(braced._braced.fast_objects, dict(braced._braced.fast_objects_off))"
```

### Listing a new CPython release as tested

For a new patch release of a supported minor version:

1. Compare the structures with those of a release that is already listed. Use a Python of the same minor version:

   ```sh
   git clone --filter=blob:none --no-checkout https://github.com/python/cpython /tmp/cpython
   python3.14 tools/cpython_layouts.py /tmp/cpython v3.14.11 v3.14.12
   ```

   Releases printed on the same line have the same layout. A difference has to be understood before going on. The same
   layout is not proof enough, because the meaning of a field can change; hence the next steps.

   For 3.11, also compare `Python/ceval.c`, `Include/internal/pycore_ceval.h`, `Include/cpython/pystate.h` and
   `Include/pythonrun.h` with those of a listed release. `dumps` skips taking references before `Py_EnterRecursiveCall`
   on the strength of how `_Py_MakeRecCheck` and `_Py_CheckRecursiveCall` work there (see `RecursionCounter` in
   `rust/braced-py/src/object.rs`); a change to them has to be read against that.

   ```sh
   git -C /tmp/cpython diff v3.11.18 v3.11.19 -- Python/ceval.c Include/internal/pycore_ceval.h \
       Include/cpython/pystate.h Include/pythonrun.h
   ```
2. Build braced with the new release, in an environment of its own.
3. Run the complete test suite with the direct construction on, and again with it off:

   ```sh
   BRACED_UNTESTED_OBJECTS=1 make test test-slow
   BRACED_SAFE_OBJECTS=1 make test test-slow
   PYTHONPATH=src python tools/run_orjson_suite.py -q
   ```

   Check with the command above that the features really are on in the first run. A sanitizer run with
   `BRACED_UNTESTED_OBJECTS=1` is recommended; `make test-asan` sets it.
4. Extend the range in `BR_TESTED_RELEASES`, rebuild, and check that `fast_objects` lists the features without any
   variable set.

A release that was tested only on some systems goes into a list of its own, like `BR_TESTED_INSTALLERS` for Windows and macOS.
Free-threaded builds have the list `BR_TESTED_FREE_THREADED`; use such a Python for each step.

The versions in step 1 are examples. CI does part of step 3 by itself: on an unlisted release,
`tools/test_installed.py` runs the tests of `loads` and `dumps` a second time with `BRACED_UNTESTED_OBJECTS=1`. On 32-bit
systems it does so for Python 3.11, the only version on which the list matters there.

The release that a wheel is built with must be listed for its system as well: otherwise every fast path is off in that wheel,
wherever it is installed. `braced._braced.built_with` and `built_with_tested_release` say which release that was and whether it
is listed. `tools/test_installed.py --wheel`, which CI runs on every wheel, fails if it is not, and if the wheel lacks a fast
object that later releases of its version have: one built with Python 3.14.4 has no `gc`. That includes the dicts that `dumps`
reads directly (`fast_dicts` and `fast_attributes` of `braced._dumps_rs`). Wheels for 32-bit systems have no fast objects on any
release, and the check requires that none is on there. The release they are built with must be listed for Python 3.11, where
`dumps` [reads a counter](architecture.md#owed-references) of the thread state.

### A new minor version

A new minor version, for example 3.16, needs more than an entry in the list:

| Place | What to check |
|---|---|
| [`fastobj.h`](../csrc/loads/fastobj.h), `fastobj.c` | the ranges of `BR_WHITELIST`, and all structures used |
| [`parser.c`](../csrc/loads/parser.c) | the version limits of the two private functions |
| [`rust/braced-py/build.rs`](../rust/braced-py/build.rs) | `NEWEST`; the build refuses newer versions |
| [`layout.rs`](../rust/braced-py/src/layout.rs) and the code that uses it | the structures `dumps` reads. A changed offset stops the build; for the entries of dicts it leads to a warning and the slower way. A changed meaning does neither |
| `pyproject.toml`, `.github/workflows`, `tools/ci/matrix.py` | the lists of versions |
| [`test_loads_fastobj.py`](../tests/test_loads_fastobj.py) | `supported()` and the list of minor versions |
| [`tools/inventory.py`](../tools/inventory.py) | the versions next to the private names |
| [`bench/publish.py`](../bench/publish.py) | `PYTHON`, the version that the README shows |
