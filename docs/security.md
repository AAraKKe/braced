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
`tzinfo` or `__del__` method that changes the objects being serialized.

For all of these the intended outcome is a correct result or a Python exception. A crash, a read or write
outside an object, a wrong result or contents of unrelated memory in the output are security bugs.

Not covered:

- Native code in the same process that breaks CPython's rules, or a modified interpreter.
- Memory and time in proportion to the input. A large document makes a large result; limit the input size
  in the application.
- What the data means. Duplicate keys, for example, are accepted and the last one wins, as in Python's `json`.

## Published orjson advisories

braced has the same interface as orjson, so the advisories published for orjson 3.13.0 and earlier are the
first classes of bug it has to exclude.

| Advisory | Class of bug |
|---|---|
| [CVE-2026-111186](https://nvd.nist.gov/vuln/detail/CVE-2026-111186) | Heap buffer overflow in `dumps`: lists that mix strings and numbers |
| CVE-2026-120505 ([VU#691395](https://kb.cert.org/vuls/id/691395)) | Out-of-bounds heap write in `dumps`: closing brackets of nested arrays |
| CVE-2026-120506 ([VU#691395](https://kb.cert.org/vuls/id/691395)) | Out-of-bounds heap write in `dumps`: NumPy `float64` arrays |
| [CVE-2026-111182](https://nvd.nist.gov/vuln/detail/CVE-2026-111182) | Key substitution in `loads`: cached keys compared by hash only |
| [CVE-2026-111189](https://nvd.nist.gov/vuln/detail/CVE-2026-111189) | Use-after-free read in `loads`: released `memoryview` |

The numbers 120505 and 120506 are used here as in the CERT/CC note. The published CVE record of 120506
describes the nested-array case. Both classes are covered below.

### Writes beyond the output buffer (111186, 120505, 120506)

In these bugs, space reserved for several tokens is used up by earlier ones, or the reservation is too small
for one token, and a later write is not checked.

- The output code is in `braced-core`, which is compiled with `#![forbid(unsafe_code)]`. It can only write
  through slices, which carry their length.
- Each token takes a fixed-size array from the free part of the buffer, and the buffer grows first if the rest
  is too short. A token never depends on what an earlier one left over. If a size were computed too small, the
  result would be a Rust panic, reported as `SystemError`, and not a write outside the buffer.
- Closing brackets are tokens like any other. Nesting is limited to 254 levels.
- braced does not serialize NumPy arrays itself, so there is no counterpart of the code in 120506.

### Key confusion (111182)

`loads` caches keys and short strings across calls. The hash only selects a slot. A hit requires equal length
and equal bytes, compared with a copy of the key in the cache entry. Predicted keys (shapes) are compared byte
by byte as well. A collision leads to a cache miss.

The tests do not depend on finding collisions: they build a variant of the module in which every string has
the same hash ([`test_loads_keycache.py`](../tests/security/test_loads_keycache.py)).

### Reading freed memory (111189)

`loads` never takes a pointer out of a `memoryview` object. It asks for the buffer through CPython's buffer
protocol, which refuses a released view; the caller gets a `JSONDecodeError`. While the buffer is held, its
owner cannot free or resize it. The contents are then copied, so a change by another thread during the parse
has no effect on the parser.

## Objects that change during `dumps`

A callback may clear the list that is being serialized or drop the last reference to the current object. In
`braced-core`, a borrowed reference to a Python object cannot be used after an operation that may run Python
code, because the compiler rejects it ([how](architecture.md#the-rule-for-references)). Where an object is
needed later, the code owns a reference to it.

## Where `unsafe` is

The compiler does not check the memory safety of `unsafe` Rust, so its amount and place matter. Counted with
[`count_unsafe.py`](../rust/tools/count_unsafe.py), without tests:

| Crate | Code lines | `unsafe` blocks | Lines in them | Used for |
|---|---|---|---|---|
| `braced-core` | 2561 | 0 | 0 | forbidden by the compiler |
| `braced-tables` | 654 | 0 | 0 | two `unsafe` attributes that place constant tables |
| `braced-simd` | 706 | 66 | 179 | NEON and SSE instructions |
| `braced-py` | 2338 | 98 | 290 | CPython: 76 in `object.rs`, 12 in `lib.rs`, 6 in `sys.rs`, 4 in `stack.rs` |
| Total | 6259 | 164 | 469 | |

There are also 20 `unsafe fn` and 4 `unsafe impl`. The numbers describe the current source; run the script for
those of another version. The invariants that the blocks rely on are listed at the top of
[`object.rs`](../rust/braced-py/src/object.rs).

## How it is tested

| Method | What it covers | Where |
|---|---|---|
| Hostile objects | callbacks, properties, enums, `tzinfo`, subclasses and finalizers that clear, shrink, grow or replace containers, raise, or call `dumps` again; each case in its own process | [`test_dumps_hostile.py`](../tests/security/test_dumps_hostile.py), [`test_dumps_rs_hostile.py`](../tests/security/test_dumps_rs_hostile.py) |
| Hostile input | truncation at every offset, every alignment to the end of the input, invalid UTF-8, deep nesting, released and changing buffers, time linear in the size (`make test-slow`) | [`test_loads_hostile.py`](../tests/security/test_loads_hostile.py) |
| Out of memory | each allocation of a call made to fail in turn, with a check for leaks | [`test_loads_oom.py`](../tests/security/test_loads_oom.py), [`test_dumps_oom.py`](../tests/security/test_dumps_oom.py) |
| Directly built objects | random operations on the results of `loads`, in step with the results of Python's `json` | [`test_loads_torture.py`](../tests/test_loads_torture.py) |
| Differential tests | random documents, compared with Python's `json` and orjson | [`tests/`](../tests) |
| Fuzzing | four suites, see below | [`verify/`](../verify) |
| AddressSanitizer, UBSan | the C module, with the whole test suite | [`Makefile`](../Makefile), [`ci.yml`](../.github/workflows/ci.yml) |
| Miri | the `unsafe` code of `braced-py`, against a simulated CPython with the real layouts and callbacks that free objects | [`rust/test.sh`](../rust/test.sh) |
| Compile-fail tests | that the rule for references is still enforced | [`host.rs`](../rust/braced-core/src/host.rs) |

The fuzzing harness has a suite each for generated values in `dumps`, hostile objects in `dumps`, mutated
documents in `loads`, and the key cache. It runs the library in child processes, and treats a crash, a hang
and a result that differs from the reference as failures.

CI runs all of this for every change, with a short run of the fuzzing harness, and starts a long one every week.
[CONTRIBUTING.md](../CONTRIBUTING.md) has the commands to do it by hand.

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
- **`unsafe` Rust is reviewed, not proven.** One example: `braced-py` delays taking some references and must
  take them before any Python code runs. The borrow checker does not see a forgotten call there.
- **Sanitizers do not cover the Rust module** in the standard setup, and Miri runs the portable code instead
  of the NEON and SSE code.
- **Recursion limits.** `loads` accepts 1024 nested containers and `dumps` 254; beyond that they raise
  `JSONDecodeError` and `JSONEncodeError`. A `default` callback may return an object that needs `default`
  again, up to a fixed limit. `dumps` also measures the remaining stack on Linux, macOS and Windows, and raises
  `RecursionError`. On other systems only Python's own recursion count applies.
- **`loads` uses about 60 KiB of stack** whatever the input is, and does not check that it is there. Threads
  with a smaller stack than that are not supported.
- **`Fragment` is not validated.** Its contents are copied into the output. Wrapping untrusted data in a
  `Fragment` lets that data decide the structure of the document.
- **Cached text stays in memory.** Keys and short strings from parsed documents remain in the caches until
  they are displaced or the interpreter ends. Do not count on braced to remove secrets from memory.
- **Timing is not constant.** A cached key is parsed faster than a new one.
- **Compilers and dependencies are trusted**: the C compiler, Rust and its standard library, and CPython.
