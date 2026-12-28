# Security design

What braced is designed to withstand, how, and where the limits are. To report a problem, see
[SECURITY.md](../SECURITY.md). The structure of the code is described in
[architecture.md](architecture.md).

## Threat model

braced assumes that an attacker may control:

- **The input of `loads`**, completely: any bytes, any length, any nesting, chosen keys.
- **The values given to `dumps`**: strings, numbers, nesting depth, sizes and their combination.
- **The order of calls in one process**: one request must not influence the result of another.

braced also has to stay correct when the *application* does something unusual: passes a released
`memoryview`, changes a `bytearray` from another thread, or has a `default` callback, property,
`tzinfo` or `__del__` method that changes the objects being serialized. The same holds when other code in the process has set
the processor to [another floating-point mode](architecture.md#numbers-and-strings), as some numeric libraries do.

For all of these the intended outcome is a correct result or a Python exception. A crash, a read or write
outside an object, a wrong result or contents of unrelated memory in the output are security bugs.

Not covered:

- Native code in the same process that breaks CPython's rules, or a modified interpreter.
- Memory and time in proportion to the input. A large document makes a large result; limit the input size
  in the application. An invalid document costs memory, too: the attribute `doc` of the exception is a `str` of the whole input,
  with up to four bytes for each byte of it.
- The size of the output of `dumps` compared with the objects. An object that occurs in several places is written in each of
  them, as in Python's `json`. Twenty lists, each holding the next one twice, become 5 MB of text, and each further one doubles
  that. `loads` never returns such objects; they matter if an attacker can decide how the application connects its objects.
- What the data means. Duplicate keys, for example, are accepted and the last one wins, as in Python's `json`.

## Kinds of bug that the design excludes

These are the ones that are most likely in a fast JSON library. Each has a mechanism against it, and tests.

| | Kind of bug | Against it |
|---|---|---|
| `dumps` | A write beyond the end of the output buffer | every token checks its own space, in code without `unsafe` |
| `loads` | One key taken for another | a cache hit compares length and bytes, not only a hash |
| `loads` | A read of memory that was freed | the input is held through CPython's buffer protocol, and copied where it could change |
| `dumps` | Use of an object that a callback has freed | the compiler rejects a borrowed reference after code that can run Python |

### Writes beyond the output buffer

Fast serializers reserve space for several tokens at a time. That goes wrong if an earlier token uses up what was meant for a
later one, or if the reservation is too small for a token, and the write is not checked again.

- The output code is in `braced-core`, which is compiled with `#![forbid(unsafe_code)]`. It can only write
  through slices, which carry their length.
- Each token takes a fixed-size array from the free part of the buffer, and the buffer grows first if the rest is too
  short. A token never depends on what an earlier one left over. If a size were computed too small, the result would be
  a Rust panic, reported as `SystemError`, and not a write outside the buffer. The Rust module has a function for the
  tests only, `braced._dumps_rs._panic_for_tests()`, which panics inside the same wrapper as `dumps`, so that they can
  show on every wheel that the panic becomes `SystemError` and that `dumps` keeps working. The message is "braced.dumps:
  internal error at" and the place of the panic, such as `rust/braced-py/src/dumps.rs:37`: a path in the repository or
  in the standard library (at most its last 96 bytes), and a line, and nothing of the data. This holds when memory runs
  out, too: the module's allocator keeps a reserve of 8 KiB for the allocations of a panic
  ([`reserve.rs`](../rust/braced-py/src/reserve.rs)), with one exception under [Limits](#limits). It knows that a panic
  has begun from the standard library, which counts panics before it writes the message and allocates anything else. A
  unit test of the Rust code shows that on every system, with the Rust the wheels are built with and with 1.89; the
  tests in which allocations fail show it on Linux and macOS.
- Closing brackets are tokens like any other. Nesting is limited to 254 levels.
- The elements of NumPy arrays are written by the same code in the same way: each number, date or group of four bools
  asks for the space that it needs at most.

### Key confusion

`loads` caches keys and short strings across calls. The hash only selects a slot. A hit requires equal length
and equal bytes, compared with a copy of the key in the cache entry. Predicted keys (shapes) are compared byte
by byte as well. A collision leads to a cache miss.

The tests do not depend on finding collisions: they build a variant of the module in which every string has
the same hash ([`test_loads_keycache.py`](../tests/security/test_loads_keycache.py)).

### Reading freed memory

`loads` never takes a pointer out of a `memoryview` object. It asks for the buffer through CPython's buffer
protocol, which refuses a released view; the caller gets a `JSONDecodeError`. While the buffer is held, its
owner cannot free or resize it. The contents are then copied, so a change by another thread during the parse
has no effect on the parser. In a free-threaded build it can change what is copied while it is copied, except by the
methods of a `bytearray`, which take its lock. The parser accepts any bytes, so the outcome is a result or a `JSONDecodeError`.

## Objects that change during `dumps`

A callback may clear the list that is being serialized or drop the last reference to the current object. In
`braced-core`, a borrowed reference to a Python object cannot be used after an operation that may run Python
code, because the compiler rejects it ([how](architecture.md#the-rule-for-references)). Where an object is
needed later, the code owns a reference to it.

## NumPy arrays

With `OPT_SERIALIZE_NUMPY`, `dumps` reads the fields of array objects and the memory that they point to. Two questions
matter: is the object what it seems to be, and does its memory stay in place?

**Recognition.** An object is never believed because of what it says about itself. Attributes such as
`__array_struct__`, the buffer protocol, the name of a Python class and its `__class__` play no part. A type is
considered only if it is a static type, which Python code can neither create nor rename, has the name of one of NumPy's
types, and has instances of the expected size. The first time that braced sees such a type, it calls it to make an object with
known contents, and compares every field that it will use. Fields that enclose the pointers are compared first, and only then
are the pointers followed. If anything differs, objects of the type go to `default`.

**Shape and strides.** They are read from the array for each use. `braced-core` gets the shape and a source of elements whose
length is the product of the dimensions, computed with overflow checks, and which checks every position against that length.
The strides must be those of a contiguous array.

**Changes during the call.** Writing an array runs no Python code, except to ask for the unit of `datetime64` elements. That
happens first, and everything about the array is read after it. Elements are copied in blocks and then formatted, so a thread
that writes to the array without holding the GIL can change which values appear in the output, but not where braced writes.

**Arrays without elements** can have an enormous shape and take no memory. The text for them is limited to 64 MiB.

braced has to trust NumPy about the address and size of the data, as any user of an array does. See [Limits](#limits).

**Without the GIL** other threads can change an array at any moment, so its fields are not read. NumPy exports the memory, with
a shape and strides that do not change, and `dumps` compares these with its length
([how](architecture.md#without-the-gil)). NumPy has to lock the array for that, as it does since 2.4.2. `dumps` relies on
`numpy.__version__`, and leaves arrays to `default` if that is older or cannot be read. What other threads write to the
elements meanwhile can end up in the output, also as an element with some bytes from before and some from after. A few
operations of NumPy free the memory in spite of the export, see [Limits](#limits).

## The rules and what enforces them

[AGENTS.md](../AGENTS.md#rules) has the rules that every change must keep. The ones about safety, and where each is kept:

| | Rule | Enforced by | Left to review and tests |
|---|---|---|---|
| 1 | The outcome is a correct result or an exception, never a crash | everything on this page | whether it is enough |
| 2 | No `unsafe` in `braced-core` | the compiler: `#![forbid(unsafe_code)]` in [`lib.rs`](../rust/braced-core/src/lib.rs) | |
| 3 | What can run Python code ends all borrows | the compiler, for users of the `Host` trait: such methods take `&mut self` ([compile-fail tests](../rust/braced-core/src/host.rs)). In `braced-py`, `Owned::ptr` needs a token that `Gil::settle` returns, and [`inventory.py`](../tools/inventory.py) looks for functions that take the `Gil` by `&mut` and have `unsafe` code but not that call | that a function which can run Python code takes the `Gil` by `&mut`; that `object.rs` and `object/numpy.rs`, which can also read the pointer in an `Owned` without the token, do so only where no Python code can run |
| 4 | A cache hit compares length and bytes | `br_key_matches` and its like in [`cache.h`](../csrc/loads/cache.h) | a build in which all strings have one hash runs the tests ([`test_loads_keycache.py`](../tests/security/test_loads_keycache.py)) |
| 5 | Every write to the output checks its own space | the types in [`out.rs`](../rust/braced-core/src/out.rs): a token gets an array of fixed size out of a slice, or the buffer grows | |
| 6 | Reads in `loads` follow the rules of [`reader.h`](../csrc/loads/reader.h) | assertions (`BR_CHECK`) in sanitizer builds | truncation at every offset and every alignment ([`test_loads_hostile.py`](../tests/security/test_loads_hostile.py)), sanitizers, fuzzing |
| 7 | CPython's private structures only in two places, behind checks | `inventory.py` for the C code: internal headers and the members of dicts only in `fastobj.c`, private names only as listed; the [checks](inventory.md) at build and import time, which for the entries of dicts in `dumps` include the list of releases. | other members of structures outside of `fastobj.c`; whether a field still means the same |

The limits that keep hostile input from using up the stack or the memory:

| Limit | Value | Where | Beyond it |
|---|---|---|---|
| Nesting in `loads` | 1024 | `BR_LOADS_MAX_DEPTH` in [`braced.h`](../csrc/common/braced.h) | `JSONDecodeError` |
| Nesting in `dumps` | 254 | `MAX_DEPTH` in [`write.rs`](../rust/braced-core/src/write.rs) | `JSONEncodeError` |
| `default` calls inside of each other | 255 | `MAX_CHAIN` in `write.rs` | `JSONEncodeError` |
| Enum members whose value is an enum member | 255 | the same | `JSONEncodeError` |
| Remaining stack in `dumps`, on Linux, macOS and Windows | an eighth of the thread's stack, at least 64 KiB and at most 1 MiB, on Windows also the pages that the system keeps for handling an overflow; looked at every 16 levels, at every `default` call and for every enum member | `RESERVE` in [`stack.rs`](../rust/braced-py/src/stack.rs) | `RecursionError` |
| Text for NumPy arrays without elements | 64 MiB | `MAX_EMPTY` in [`array.rs`](../rust/braced-core/src/array.rs) | `JSONEncodeError` |
| Dimensions of a NumPy array | 64, as in NumPy itself | `MAX_DIMENSIONS` in [`host.rs`](../rust/braced-core/src/host.rs) | treated as an array of an unsupported type |
| Caches of `loads` | a fixed number of entries of limited size, together less than 4 MiB | `cache.h`, [`shape.h`](../csrc/loads/shape.h), [`number.h`](../csrc/loads/number.h) | a new key, string or integer replaces an old one; the shapes are all dropped before the next document |
| Memory that `loads` keeps for the values of the next call | 1 MiB | `SPARE_MAX` in [`stack.c`](../csrc/loads/stack.c) | a larger block is freed at the end of the call |
| Sets of these caches and this memory, in free-threaded builds | as many as calls have run at the same time, at most 64: after ordinary documents about 0.6 MiB each, after ones that are made to fill them up to 4 MiB, together 256 MiB | `BR_POOL_SLOTS` in [`pool.h`](../csrc/loads/pool.h) | a call that finds none makes one, which is freed at its end if 64 are there |

Everything else grows in proportion to the input or the output. There is no limit for the length of a document, a string or a
number.

## Where `unsafe` is

[inventory.md](inventory.md) lists every block with the reason why it is sound, and is generated from the source. It counts each use
of the macros `neon!` and `sse!` as a block, as does the following table. The table also counts two blocks of tests in
each of `object/numpy.rs`, `object/biased.rs` and `once.rs`, and leaves out the block and the `unsafe fn` in the macro `stopping!` of `sys.rs`, which makes a wrapper for each function of
CPython that can run Python code.

The compiler does not check the memory safety of `unsafe` Rust, so its amount and place matter. Counted with
[`count_unsafe.py`](../rust/tools/count_unsafe.py), without tests:

| Crate | Code lines | `unsafe` blocks | Lines in them | Used for |
|---|---|---|---|---|
| `braced-core` | 4446 | 0 | 0 | forbidden by the compiler |
| `braced-tables` | 654 | 0 | 0 | two `unsafe` attributes that place constant tables |
| `braced-simd` | 755 | 71 | 190 | NEON and SSE instructions |
| `braced-py` | 4914 | 191 | 550 | CPython: 90 in `object.rs`, 9 in `object/biased.rs`, 22 in `lib.rs`, 11 in `sys.rs`, 7 in `stack.rs`, 4 in `once.rs`, 2 in `pool.rs`; NumPy: 37 in `object/numpy.rs`; the allocator: 9 in `reserve.rs` |
| Total | 10769 | 262 | 740 | |

There are also 51 `unsafe fn` and 7 `unsafe impl`. The numbers describe the current source; run the script for
those of another version. The invariants that the blocks rely on are listed at the top of
[`object.rs`](../rust/braced-py/src/object.rs) and [`object/numpy.rs`](../rust/braced-py/src/object/numpy.rs).

## How it is tested

| Method | What it covers | Where |
|---|---|---|
| Hostile objects | callbacks, properties, enums, `tzinfo`, subclasses and finalizers that clear, shrink, grow or replace containers, raise, or call `dumps` again; each case in its own process | [`test_dumps_hostile.py`](../tests/security/test_dumps_hostile.py), [`test_dumps_rs_hostile.py`](../tests/security/test_dumps_rs_hostile.py) |
| Hostile NumPy objects | imitations of arrays and their types, manipulated shapes and strides, arrays that are resized, replaced or freed during the call, memory maps, failing allocations | [`test_dumps_numpy_hostile.py`](../tests/security/test_dumps_numpy_hostile.py) |
| Hostile input | truncation at every offset, every alignment to the end of the input, invalid UTF-8, deep nesting, released and changing buffers, code that the garbage collector calls in the middle of a call, time linear in the size (`make test-slow`) | [`test_loads_hostile.py`](../tests/security/test_loads_hostile.py) |
| Panics | a panic in the module as shipped becomes `SystemError`, keeps no memory when it holds no references, and leaves `dumps` working, also while another thread is inside `dumps`, inside `default`, when Python's allocators fail and when any allocation of the panic itself fails | [`test_dumps_panic.py`](../tests/security/test_dumps_panic.py) |
| Out of memory | each allocation of a call made to fail in turn, for `dumps` also those of Rust and the C library, with a check for leaks; the garbage collector calling Python code at that moment, which also imports the modules again | [`test_loads_oom.py`](../tests/security/test_loads_oom.py), [`test_dumps_oom.py`](../tests/security/test_dumps_oom.py) |
| Directly built objects | random operations on the results of `loads`, in step with the results of Python's `json` | [`test_loads_torture.py`](../tests/test_loads_torture.py) |
| Differential tests | random documents, compared with Python's `json` and orjson | [`tests/`](../tests) |
| Fuzzing | four suites, see below | [`verify/`](../verify) |
| AddressSanitizer, UBSan | the C module, with the whole test suite | [`Makefile`](../Makefile), [`ci.yml`](../.github/workflows/ci.yml) |
| ThreadSanitizer | both modules on a Python without the GIL, with the tests that use several threads | [`tsan.sh`](../tools/ci/tsan.sh) |
| Miri | the `unsafe` code of `braced-py`, against a simulated CPython with the real layouts and callbacks that free objects | [`rust/test.sh`](../rust/test.sh) |
| Compile-fail tests | that the rule for references is still enforced | [`host.rs`](../rust/braced-core/src/host.rs) |

The fuzzing harness has a suite each for generated values in `dumps`, hostile objects in `dumps`, mutated
documents in `loads`, and the key cache. It runs the library in child processes, and treats a crash, a hang
and a result that differs from the reference as failures.

The normal build also runs under Valgrind, which covers the Rust module as well. [verification.md](verification.md) says on which
systems and Python versions CI does each of these, what they can and cannot find, and what is not checked at all.

## From the source to the package

The sections above are about the code. Someone who can change what is built or downloaded does not need a bug in it. Against that:

- A pull request is tested with a token that can only read, without secrets, and without a cache that a later run would use. Nothing that
  it builds is used for a release.
- Released files are built by one [workflow](../.github/workflows/release.yml), from a signed tag on a commit of `main` that passed `ci`. Actions are
  pinned to commits, the Python packages for the build to checksums, and the images of containers to digests. One of these images is QEMU's, from
  the project [`tonistiigi/binfmt`](https://github.com/tonistiigi/binfmt): the armv7l wheels are built with it when GitHub's machine cannot run 32-bit Arm code.
- The jobs that can sign files or create a release run no code of this repository.
- Each file has a signed statement about the commit and the workflow it comes from. The upload to PyPI checks it for every file, and so can everyone else.

[releases.md](releases.md) has the details: how to verify a download, and which tools of the build have no checksum. The steps of a release,
and what is left to the maintainer, are in [RELEASING.md](../.github/RELEASING.md).

## Limits

What is **not** guaranteed:

- **The C half is C.** `loads`, the exceptions and `Fragment` have no compiler-enforced memory safety. They
  rely on a small set of written rules for reading, on tests, on fuzzing and on sanitizers.
- **Fast objects depend on CPython internals.** On listed releases `loads` writes to private structures of
  CPython, and `dumps` reads the entries of dicts from them. The list of releases, the check against the headers and
  the self-test are there to detect a change, but they cannot prove that there is none. `BRACED_SAFE_OBJECTS=1`
  turns both off at run time.
- **`dumps` reads CPython's structures on every supported version.** The layouts are compared with the headers
  during the build and in part at import. Except for the entries of dicts, `dumps` has no list of tested patch
  releases and no slower path to fall back to.
- **Builds without the GIL are experimental.** Other threads can change a document at any moment, and the correctness of `dumps`
  rests on the [rules for locks](architecture.md#without-the-gil), on the places in CPython's source that they name, and on tests in which threads
  change what others write. Such tests can only find a race that happens.
- **A NumPy array can itself be invalid.** `numpy.lib.stride_tricks.as_strided`, an `__array_interface__` with an arbitrary
  address, and views that are left behind by `resize(refcheck=False)` create arrays whose memory does not exist. NumPy
  crashes when it reads them, and so does braced. Do not let untrusted code or data decide these.
- **Without the GIL, some operations on a NumPy array crash the interpreter if another thread uses the array.** These are
  `resize(refcheck=False)`, `__setstate__`, and setting `shape`, `strides` or `dtype`. They free or replace memory
  without looking whether it is in use. NumPy's own functions crash with them in the same way, and
  [NumPy's documentation](https://numpy.org/doc/stable/reference/thread_safety.html) warns of them. `dumps` cannot prevent that. Do not use them on an array that
  another thread may be serializing. Writing to its elements is allowed. The input cannot cause this, only the program.
- **Reading the elements of a NumPy array while another thread writes to them is a data race.** That is possible in every
  build, because NumPy works without the GIL. The languages C and Rust leave open what such a read gives. `dumps` relies on
  the compiler making one plain copy of the bytes, as NumPy does in its own loops. It writes only what is in the copy, and any
  bytes in it give valid JSON. The function that copies is kept separate, so that the compiler cannot read the
  array a second time instead (`Data::read` in [`object/numpy.rs`](../rust/braced-py/src/object/numpy.rs)).
- **`unsafe` Rust is reviewed, not proven.** One example: `braced-py` delays taking some references and must
  take them before any Python code runs. The compiler finds a forgotten call only where an owned object is passed on with
  `Owned::ptr`.
  On Python 3.11 it skips taking them before `Py_EnterRecursiveCall` where that call cannot fail. That rests on
  reading CPython's source for the tested releases, on a counter in the thread state, and on tests at the limit; a release
  that is not listed, or a counter that does not move as expected at import, means that they are always taken.
  `BRACED_UNTESTED_OBJECTS=1` uses the counter on releases that are not listed, too.
- **AddressSanitizer does not cover the Rust module** in the standard setup, and Miri runs the portable code instead
  of the NEON and SSE code. Valgrind runs both, with a small number of cases.
- **Recursion limits.** `loads` accepts 1024 nested containers and `dumps` 254; beyond that they raise
  `JSONDecodeError` and `JSONEncodeError`. A `default` callback may return an object that needs `default`
  again, up to 255 times. `dumps` also measures the remaining stack on Linux, macOS and Windows, and raises
  `RecursionError`. On other systems only Python's own recursion count applies.
- **`loads` uses about 60 KiB of stack** whatever the input is, and does not check that it is there. Threads
  with a smaller stack than that are not supported.
- **`Fragment` is not validated.** Its contents are copied into the output. Wrapping untrusted data in a
  `Fragment` lets that data decide the structure of the document.
- **Cached text stays in memory.** Keys and short strings from parsed documents remain in the caches until
  they are displaced or the interpreter ends. Do not count on braced to remove secrets from memory.
- **Timing is not constant.** A cached key is parsed faster than a new one.
- **A panic on a thread whose thread-local storage cannot be allocated.** No panic of the Rust module is known. If a
  bug in braced made it panic, on a thread on which it has not panicked before, at the moment the system cannot allocate that
  thread's local storage for the module, the process ends. The systems differ in when they allocate it:
  - macOS allocates it when the thread first uses it, which is during that panic. The process ends with `SIGSEGV`.
  - Linux with glibc on x86-64 allocates it the same way, and the dynamic linker ends the process with exit status 127
    and the message "cannot allocate memory for thread-local data"; this was seen with glibc 2.28. With glibc 2.17 the
    dynamic linker did not take the storage from `malloc` in a test, and the process went on; whether that allocation
    can fail when memory runs out was not tested.
  - Linux with glibc on 64-bit Arm made no such allocation during a panic when tested: it placed the storage when the module
    was loaded. Where it cannot place it then, the outcome of x86-64 applies.
  - Linux with glibc on i686 and on 32-bit Arm behaves like x86-64; this was seen with glibc 2.28 and 2.31.
  - Linux with musl allocates it when the module is loaded and when a thread starts. Every failure during a panic ended
    as an exception. There the unwinder that is linked into the module also allocates two tables of a few kilobytes on
    the first panic, and when that fails it searches without them; a later toolchain could change that.
  - Windows was not tested with failing allocations. Its loader sets up the storage of a DLL when the DLL is loaded and when a
    thread starts, so the limit is expected not to apply there.

  In a free-threaded build the same can happen to another thread, if the system refuses it memory during such a panic: the
  allocator of the module then asks the standard library whether that thread panics, which uses this storage. That
  is not tested.

  [`test_dumps_panic.py`](../tests/security/test_dumps_panic.py) asserts the outcome at every failure point on the systems
  where it runs, including these.
- **Compilers and dependencies are trusted**: the C compiler, Rust and its standard library, and CPython. For released files, so are
  GitHub, its machines, and the account of the maintainer.
