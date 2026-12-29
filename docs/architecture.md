# Architecture

How braced is built and why. For the security view of the same design see [security.md](security.md);
for the build itself see [building.md](building.md). [verification.md](verification.md) says how all of this is checked, and
[provenance.md](provenance.md) where the algorithms come from.

## Overview

braced is one Python package with two extension modules:

| Module | Language | Contains |
|---|---|---|
| `braced._braced` | C ([`csrc/common`](../csrc/common), [`csrc/loads`](../csrc/loads)) | `loads`, `Fragment`, the two exception classes, the `OPT_*` constants |
| `braced._dumps_rs` | Rust ([`rust/`](../rust)) | `dumps` |

```mermaid
flowchart LR
    P["braced/__init__.py"] --> C["_braced (C)<br/>loads, Fragment,<br/>exceptions, options"]
    P --> R["_dumps_rs (Rust)<br/>dumps"]
    R -- "takes Fragment and<br/>JSONEncodeError from" --> C
```

Both are required. If either module cannot be imported, `import braced` fails; there is no pure-Python
version and no fallback from one implementation to another. A missing or broken module is therefore an
error at import, never a silent change of behaviour or speed.

The two halves use different languages because they do different work:

- `loads` runs no Python code of its own accord and produces only exact built-in types. Most of its
  time goes into creating objects through CPython's own C interface.
- `dumps` walks objects that belong to the caller and may call Python code at many points. Object
  lifetimes are the difficult part, and Rust's borrow checker can check them.

There is also a C `dumps` in [`csrc/dumps`](../csrc/dumps). It is a test oracle: it is not compiled into
the default build or the wheels, supports fewer types, and is selected only by `BRACED_DUMPS=c` in a
development build.

## Module life cycle

Both modules work in the main interpreter only and refuse to load in a subinterpreter. The caches, the
exception classes and the tables of type pointers are shared by the whole process.

State is released when the interpreter ends, so a program that embeds Python can finalize it and start it
again ([`tests/test_loads_reinit.py`](../tests/test_loads_reinit.py),
[`tests/test_dumps_rs_interpreters.py`](../tests/test_dumps_rs_interpreters.py)). Each module learns of the end
twice. A capsule in the dict of the interpreter is freed when finalization clears that dict; then the module releases its objects,
unless a call or an import is running, which then does it at its end. An import of `_braced` in which this happened fails. Python code can reach the dict, always since 3.13; if it removes the capsule before the end, the module goes on, and the
objects stay. When the interpreter is gone, a function registered with `Py_AtExit` resets the static variables without
touching the objects, so nothing of one interpreter is used in the next. Finalizers that run after the release can still call
`loads`, which then sets up its caches for that call; `dumps` raises `RuntimeError`.

At import, `_braced` first refuses a subinterpreter, then an x86-64 processor without SSE4.2 and POPCNT, or a 32-bit x86 one
without SSE2, SSE3, SSSE3 and SSE4.1. It creates the
exception classes, the options and the caches, and tests which [fast objects](#fast-objects) it can use. `_dumps_rs` is imported
second. It [checks CPython's layouts](#checking-cpythons-layouts) and looks up the objects that it needs, such as the exception
class and `Fragment`. What is seldom needed, such as the types of `datetime`, is looked up at first use.

## `loads`

```mermaid
flowchart TD
    I["input"] --> T{"type"}
    T -- "exact bytes or str" --> IP["parsed in place"]
    T -- "bytearray, memoryview,<br/>other buffers" --> CP["private copy"]
    IP --> PA["parser: one pass,<br/>no intermediate tree"]
    CP --> PA
    PA --> S["strings: UTF-8 check,<br/>escapes"]
    PA --> N["numbers"]
    S --> K["key and string caches"]
    PA --> O["container filled at its<br/>closing bracket"]
    N --> O
    K --> O
    O --> F{"fast objects on?"}
    F -- yes --> D["filled directly"]
    F -- no --> E["exported C functions"]
```

### The path of a call

1. `br_loads` ([`loads.c`](../csrc/loads/loads.c)) takes a reference to the input, which the caller may only have borrowed, and
   gets its pointer and length, or makes a copy.
2. `parse` starts the bookkeeping for shapes and, from 2 KiB of input on, for the garbage collector.
3. `br_parse` ([`parser.c`](../csrc/loads/parser.c)) reads the document. Strings go to [`strings.h`](../csrc/loads/strings.h) and
   `strings.c`, numbers to [`number.h`](../csrc/loads/number.h) and `number.c`, keys and short strings to
   [`cache.h`](../csrc/loads/cache.h), and containers to [`fastobj.c`](../csrc/loads/fastobj.c) or CPython's functions.
4. After an error, `raise_parse_error` turns the position in bytes into one in characters and makes the exception. If the input
   is not valid UTF-8, that is the error, wherever the parser stopped.
5. The copy is freed and the buffer given back.

### Input

`bytes` and `str` cannot change, so they are parsed where they are. Anything else is read through the
buffer protocol and copied first, because its contents could change during the parse. See
[`loads.c`](../csrc/loads/loads.c).

A `str` is parsed in its UTF-8 form. For text that is not ASCII, CPython creates that form on request and keeps it inside the
`str` object, so parsing such a `str` makes it larger for as long as it lives.

### Bounded reading

The parser reads blocks of fixed size, for example 16 bytes, without checking each byte. This is sound only
if the bytes exist, so [`reader.h`](../csrc/loads/reader.h) sets a rule: at the start of every key and element at
least 128 bytes are readable, and anything of unbounded length checks the limit at each step. When fewer remain, the rest of the input is copied into a
zero-filled buffer on the stack and parsing goes on there. Nothing relies on the bytes behind the caller's
object. Sanitizer builds check the rule with assertions.

`loads` has SIMD code for little-endian AArch64 (NEON) and x86 (SSE2, and on x86-64 SSSE3 for non-ASCII text). Elsewhere, and for blocks of digits on x86, it uses portable C. Non-ASCII strings go through the loops in [`strings.c`](../csrc/loads/strings.c), which decode one character after the other or, on AArch64, runs of characters of the same length. On x86-64, but not on 32-bit x86, longer strings go through [`text.c`](../csrc/loads/text.c) instead, except those with emoji among other characters. That code decodes 16 bytes at a time. In mixed text its branches are always the same, so it helps most where characters of different lengths take turns, such as Greek with its spaces or German with its umlauts. It has shorter loops for runs of characters of the same length. The number of bytes and characters and the largest byte, which are known before the `str` is made, select one of the two. `dumps` has it for AArch64 (NEON) and x86 (SSE4.1, which the C module checks for at import, on x86-64 as part of x86-64-v2).

### Parser

[`parser.c`](../csrc/loads/parser.c) goes from bytes to Python objects in one pass. It is iterative: open
containers are in a fixed array with room for 1024 levels, so nesting in the input does not consume native
stack. Finished values wait on a value stack of owned references, and a list or dict is filled at its closing
bracket, when its size is known. (A container that holds others is created empty before them, because the garbage
collector handles that order faster.) On an error all references are released in one place.

### Numbers and strings

Floats use the Eisel-Lemire algorithm, with code derived from fast_float. It takes the first 19 digits; where
later ones decide, the number is compared exactly with the midpoint of two neighbouring floats. Integers outside
the range of 64 bits become the nearest float. Integers from 0 to 999 that follow one another in a list are
read by a small loop of their own, and so are `true`, `false` and `null`; if a document turns out to have only short rows
of one of the two kinds, the parser stops trying that loop.

Other code in the process may have set the processor to another rounding mode, or to treat subnormal numbers as zero. The results of
`loads` and `dumps` do not depend on that: they come from integer arithmetic, or from operations that give the right result in every
mode. The one exception is a division for short numbers on 64-bit Arm, which is used only if the processor rounds to nearest.

Strings must be valid UTF-8, and lone surrogate escapes are rejected.

### Caches

Objects in JSON documents repeat the same keys, and creating a `str` is expensive compared with finding one.

| Cache | Holds |
|---|---|
| Keys | up to 2048 keys of at most 64 bytes. Once an object has more keys than that, the rest of them go around the cache |
| Strings | up to 1024 ASCII values of 1 to 15 bytes, stored when seen a second time |
| Integers | 0 to 1023, created at import; and up to 2048 others with an absolute value from 1024 to 2^32 - 1, stored when seen a second time |
| Shapes | sequences of keys, see below: a tree with up to 1023 keys, and prepared key tables for objects with up to 85 |

A hash selects the cache slot and nothing else. A hit requires equal length and equal bytes, so a hash
collision costs time and cannot change the result. See [`cache.h`](../csrc/loads/cache.h). A new key, string or integer replaces
the one in its slot. The tree of shapes stops growing when it is full, and is emptied before the next document.

A *shape* is a known sequence of keys. After a key, the parser compares the input with the key that followed
last time, including its closing quote, and skips the general path if the bytes are equal. If a whole object
has a known sequence, its dict can be built from a prepared key table. Documents without repeated structure
switch this off for themselves, and integers that do not repeat do the same for their cache. See [`shape.h`](../csrc/loads/shape.h).

The caches, the shapes and the stack that is [kept for the next call](#memory-and-threads) are declared together in
[`state.h`](../csrc/loads/state.h). With the GIL there is one set of them, in static variables. Without it there are several, and the
parser gets a pointer to the one that it uses.

The caches live as long as the interpreter, and so do the keys and short strings in them. The same holds for the stack
of finished values, up to 1 MiB: allocating it for each call can cost as much as the parsing.

### Fast objects

Building a list or dict through the public C functions repeats checks that are not needed for an object nobody
else can see yet. On CPython releases that were tested, `loads` fills these objects directly. Everything that
depends on CPython's private structures is in [`fastobj.c`](../csrc/loads/fastobj.c), in three features:

| Feature | What it does | CPython |
|---|---|---|
| `list` | fills the item array of a new list | 3.11 and later |
| `dict` | builds a dict from a prepared key table | 3.11 and later |
| `gc` | hands new containers to the garbage collector's next generation when a collection is due anyway | 3.12, 3.13, 3.14.5 and later, 3.15, with the GIL |

A feature is active only if all of these hold:

1. It was compiled in: a listed minor version, 64-bit, not a debug build.
2. Both the release braced was built with and the release it runs on are in `BR_TESTED_RELEASES` in
   [`fastobj.h`](../csrc/loads/fastobj.h). Pre-releases never are. Free-threaded builds have other structures and a list of
   their own, `BR_TESTED_FREE_THREADED`.
3. A self-test at import passes. It first only reads objects that CPython made and compares them with the
   expected layout; after that it builds some and compares those.

```mermaid
flowchart LR
    A["compiled in?"] -- yes --> B["both releases<br/>tested?"] -- yes --> C["self-test<br/>passes?"] -- yes --> ON["fast objects"]
    A -- no --> OFF["exported functions:<br/>same results, slower"]
    B -- no --> OFF
    C -- no --> OFF
```

On a release that braced has not seen, `loads` therefore works and returns the same objects, only more
slowly. To see what is active:

```python
import braced
braced._braced.fast_objects       # names of the active features
braced._braced.fast_objects_off   # the others, with the reason
```

Two environment variables, read at import, change the decision:

- `BRACED_SAFE_OBJECTS=1` turns all three features off, and with them the
  [direct reading of dicts](#checking-cpythons-layouts) in `dumps`. It wins over the other one.
- `BRACED_UNTESTED_OBJECTS=1` drops condition 2 for final releases of a listed minor version. It is meant for
  testing a new release ([procedure](building.md#listing-a-new-cpython-release-as-tested)).

Apart from this file, the parser uses two private functions that CPython exports
(`_PyDict_NewPresized`, `_PyDict_SetItem_Take2`), each only on the minor versions it was checked against.

## `dumps`

Four crates separate the logic from the code that touches Python:

| Crate | Task | `unsafe` |
|---|---|---|
| [`braced-core`](../rust/braced-core) | traversal, options, strings, numbers, dates, output buffer | `#![forbid(unsafe_code)]` |
| [`braced-tables`](../rust/braced-tables) | constant tables | denied, except for the attribute that places two tables in a section |
| [`braced-simd`](../rust/braced-simd) | a 16-byte vector type with a safe interface: NEON, SSE4.1 or portable | the code for NEON and SSE4.1, and two blocks in `lib.rs` |
| [`braced-py`](../rust/braced-py) | the extension module: everything that touches CPython | in nine files |

```mermaid
flowchart TD
    Core["braced-core<br/>(no unsafe code)"] -- "Host trait" --> Py["braced-py"]
    Core --> Simd["braced-simd"]
    Core --> Tab["braced-tables"]
    Py --> CP["CPython"]
```

[inventory.md](inventory.md) lists the `unsafe` code block by block.

### The path of a call

1. CPython calls `py_dumps` ([`lib.rs`](../rust/braced-py/src/lib.rs)), which catches panics.
2. `dumps` ([`dumps.rs`](../rust/braced-py/src/dumps.rs)) reads the arguments and takes the buffer that is kept between calls.
3. `braced_core::dumps` ([`write.rs`](../rust/braced-core/src/write.rs)) walks the objects. Strings, numbers, dates and NumPy
   arrays have files of their own next to it.
4. Whenever it needs something from an object, it asks the `Host`, which `braced-py` implements in
   [`host.rs`](../rust/braced-py/src/host.rs) with the `unsafe` code of [`object.rs`](../rust/braced-py/src/object.rs) and, for arrays,
   [`object/numpy.rs`](../rust/braced-py/src/object/numpy.rs).
5. `dumps` makes a `bytes` object of the output, or in `report` an exception of the error.

### The `Host` trait

`braced-core` does not know Python. It sees the object graph through the `Host` trait
([`host.rs`](../rust/braced-core/src/host.rs)), which hands out three kinds of handle:

- `Ref<'q, K>` is a borrowed reference. It is cheap, and it exists only while the host is borrowed shared.
- `Held<K>` owns a reference and can be kept.
- `Locked<K>` borrows the `Held<K>` of a list or dict that was given to `Host::locked`. Only through it can the contents be read.

### The rule for references

A Python callback can change or free any object. So every operation that may run Python code (calling
`default`, reading an attribute, asking for a UTC offset, giving up a reference) takes the host by `&mut`. In
Rust that ends all shared borrows, which means that every `Ref` obtained before such a call is unusable after
it:

```rust
let item = host.list_item(&list, 0);   // a Ref: borrows `host`
let result = host.call_default(&arg)?; // needs `&mut host`
use_it(item);                          // does not compile: `item` is still borrowed
```

The code must take a `Held` before the call or look the object up
again after it. Documentation tests with `compile_fail` keep this rule from being lost.

The traversal also re-reads the length of a list after each callback. A list that shrank ends early, and one that grew
is written up to its original length. A dict whose size changed raises `RuntimeError`, as iteration in Python does.

`Host::locked` is there for a Python without the GIL, in which other threads can change a container while
`dumps` waits for its lock. It locks a container, runs a closure and unlocks the container, however the closure ends, so no code can forget that.
It follows the same rule: it takes the host by `&mut`, and the containers around are looked up
again afterwards. Only the container that was locked last may be read, as Python can give up the other locks when it waits. The
compiler checks this, too: `Host::locked` takes an `Around`, a value without contents that borrows the container around, so that one
cannot be read before the inner one is unlocked. With the
GIL, there is nothing to lock, and the closure is part of the function around it. Without it, a row of numbers in a list of rows, which is otherwise read without a
reference of its own, has to be locked like any other list (`Host::PARALLEL`).

### Output buffer

`braced-core` writes through safe slices ([`out.rs`](../rust/braced-core/src/out.rs)). Each token, for example
a number with the comma before it, asks for a fixed-size array at the start of the free part of the buffer. If
there is not enough room, the buffer grows first. No code relies on space that was reserved earlier for
several elements, and there is no unchecked store. Short results are collected in a buffer that is kept
between calls; longer ones go into growing `bytes` blocks.

### Running out of memory

Rust's `Box::new`, `format!` and the like end the process if an allocation fails, so `dumps` does not use them. It
reserves memory with functions that report a failure, which becomes `MemoryError`. Thread-local variables have the same
problem in the C library and Rust. What is kept between calls belongs to the module instead. The GIL protects it, or it is
in a pool from which each call takes its own. The end of each thread's stack is kept in a slot from `pthread_key_create`.

### Owed references

Holding a reference to each open container would mean writing to the header of every container in the
document. `braced-py` notes such references instead, and takes them only before something that can run Python
code. Most documents never need them. The step that takes them, `Gil::settle`, is in
[`object.rs`](../rust/braced-py/src/object.rs) together with the other invariants of the `unsafe` code.

Every 16 levels of nesting `dumps` calls `Py_EnterRecursiveCall`. (Without `OPT_INDENT_2` and `OPT_STRICT_INTEGER`,
a list that contains only `float` and `int` that fit in a signed 64-bit integer can be written along with the list around
it. That needs a list as the first item, empty or with a number at both ends, and before this one only such lists and empty
lists or dicts. Then it takes no reference of its own and is not counted for this call, only for the limit of 254 levels.)
Before Python 3.12, when that call fails it makes the
`RecursionError` at once, and making it can start the garbage collector, which runs Python code. So the references are
taken before the call if it can fail. On 3.11 `dumps` reads the counter that the call compares with the limit,
in the thread state, and takes them only within 64 levels of the limit. Otherwise it would take them at every 16th level,
which makes deeply nested documents slower. The counter is read only on the tested releases (or with
`BRACED_UNTESTED_OBJECTS=1`), on 32-bit systems too, and only if a test at import shows that it moves as expected; then
`braced._dumps_rs.fast_recursion` is true. With `BRACED_SAFE_OBJECTS=1`, in a build with `BRACED_NO_FAST_OBJECTS` and on a
debug build of Python it is not read. Without it the references are always taken. Since 3.12 the collector does
not start in the middle of the call.

An allocation that fails makes an exception, too, and memory for the output is asked for while objects are borrowed. Before
3.12 `braced-py` therefore turns the garbage collector off for the duration of that call and turns it on again if it was on.
A collection that is due then starts with the next container that anyone makes. The same applies to strings from the old
`wchar_t` API of CPython, which get their final form when they are written.

### NumPy

NumPy is neither needed to build braced nor imported by it. With `OPT_SERIALIZE_NUMPY`, an object whose type is not one of
Python's is compared with the NumPy types seen so far; a new one is verified first
([how](security.md#numpy-arrays)). Without the option none of this happens.

The `Host` trait describes an array as a data type, a shape and `Elements`, which copies blocks of values out of the array.
[`array.rs`](../rust/braced-core/src/array.rs) in `braced-core` turns them into text: one loop for each data type, and no
Python object for any element. Large integers, and floats with [few decimals](../rust/braced-core/src/decimals.rs), have
loops of their own. Which integers are large depends on the processor and on the length of the rows. Some numbers of a block
select the loop; each of them writes any number correctly. Arrays of up to eight integers have a small loop, too. With
`OPT_INDENT_2`, all data types share the code that walks through the array, and a loop is chosen for each block of 64 elements:
one for integers, one for large integers, one for floats with few decimals, and one for everything else. A complete set of loops
for this layout would almost double the code for arrays. NumPy's structures, which are part of its stable C interface, are known only to
[`object/numpy.rs`](../rust/braced-py/src/object/numpy.rs) and `layout.rs` in `braced-py`.

### Checking CPython's layouts

`braced-py` reads a number of CPython structures. [`build.rs`](../rust/braced-py/build.rs) has the C compiler
evaluate the same offsets from the headers of the target Python, and the build fails if they differ from
[`layout.rs`](../rust/braced-py/src/layout.rs). For a bit-field, a C function sets it and looks which bits of the object
changed. The C compiler checks the declared functions as well. In addition, a few objects are read at import, and a difference
raises `ImportError`.

The tables with the entries of dicts are the only private structures among them. `PyDict_Next`, the exported function
for reading it, costs more than writing a short key. So entries are read directly if the table is of the kind for
keys that are exactly `str` and if the feature `dict` of [`loads`](#fast-objects) is on: the same structure, with the
same tests and switches. In addition, both ways are compared on one dict at import. `braced._dumps_rs.fast_dicts` says
whether this is on. All other dicts are read with `PyDict_Next`.

On 32-bit systems all dicts are read with `PyDict_Next`, on every version.

The entries lie side by side, but the keys and values anywhere in memory. On x86-64, where `dumps` reads the entries directly, it
therefore asks the processor to fetch the key and the value of the entry 12 places ahead while it writes one. That is a hint and
reads nothing. It helps with dicts that are too large for the caches, such as `wide_dict` in the [benchmarks](benchmarks.md). It is
not done for dicts that share their keys, nor on AArch64, where there was no measurable difference.

Python code can run while a value nested in a dict is written, so each time the loop comes back to the dict it checks the
table again.

The instances of a class usually share the table with their keys, and each has only an array of values and the order in
which they were added. Since 3.13 these are read directly, too, with a second comparison at import, and
`braced._dumps_rs.fast_attributes` says whether that is on. Before 3.13 they are read with `PyDict_Next`, and so are
dicts that share their keys with `OPT_INDENT_2` or `OPT_STRICT_INTEGER`, which the fast loop does not handle. The
`__dict__` of a dataclass instance goes through the same loop as any dict, with an additional test for private names,
and is read directly with these options, too.

### Dataclasses

To find out that an object is a dataclass instance, and whether its `__dict__` or the fields of its class decide what is
written, takes several lookups. `dumps` remembers the answer for a few types until the end of the call. An answer counts
only for the same type with the same `tp_version_tag`. CPython takes this number away from a type when an attribute of
the type or of one of its bases changes, or the bases themselves, and does not give it to a type again. So Python code
that runs in the middle of a call cannot make an answer wrong. The metaclass is tested each time, because the number stays
the same when it changes. What belongs to an instance is never remembered, nor is the content of `__dataclass_fields__`.
Neither are subclasses of `str`, `int`, `list` and `dict`: whether they count as dataclasses depends on the options.

### Depth, stack and panics

Containers may nest 254 levels deep. Before callbacks and at intervals during the descent, the code compares
the stack pointer with the end of the thread's stack and raises `RecursionError` while there is still room
([`stack.rs`](../rust/braced-py/src/stack.rs)). A Rust panic, which would be a bug in braced, is caught and becomes
`SystemError`, whose message gives the file and line of the panic: a path in the repository, or in the standard library.
The module installs a panic hook that prints nothing and keeps that place, without allocating
([`hook.rs`](../rust/braced-py/src/hook.rs)). There is room for the places of four threads at once. When the system refuses a request
that is small and the thread panics (`std::thread::panicking()`, true from the start of the panic until it is caught),
the module's allocator serves it from a small reserve ([`reserve.rs`](../rust/braced-py/src/reserve.rs)), so that the
text of the panic's message, its payload and the unwinder's exception object exist also when memory runs out. A larger
request, such as one for the output, fails in the ordinary way.

## Memory and threads

**Who owns what.**

- The result of a call belongs to the caller. `loads` hands out new lists and dicts each time. Strings and integers, which
  cannot change, may be shared with a cache and between results.
- The parser of `loads` owns a reference to every finished value on its stack until it moves into a container. The caches own
  references to their strings and integers, and a lookup returns a new reference, so replacing an entry cannot end the life
  of something that is in use.
- The memory of that stack grows with the longest list. When a call ends, one block of at most 1 MiB is kept for the next one;
  it owns no objects then. A call takes the block for itself, so one that starts inside of another one, from a finalizer, finds
  none and allocates its own ([`stack.c`](../csrc/loads/stack.c)). The module frees it when the interpreter ends.
- `dumps` borrows the objects of the caller as long as no Python code can run, and owns or
  [owes](#owed-references) references otherwise. The module keeps one output buffer. A call takes it and puts it back at its
  end; another call that starts in the meantime, from a callback or on another thread, finds none and allocates its own.
- After a Rust panic, the references that the call held are not given back. The objects stay in memory.

**Threads**, in a build with the GIL. Neither function releases the GIL, so a long document blocks other threads while it is processed. They can run
when a call executes Python code: in `dumps` for example a `default` function or a finalizer, in `loads` the methods
`__buffer__` and `__release_buffer__` of an input object, the creation of an exception, and, before Python 3.12, finalizers when
an allocation starts the garbage collector. Caches and other static variables are changed only with the GIL, and `loads` and `dumps` can be called again from
such code. The stack and the output buffer of a call are never shared. Where such code can run in the middle of a function, a
static variable is read again afterwards, and written only once the new value is there.

A daemon thread can be in such code when Python ends. CPython never gives it the GIL again: it ends the thread with
`pthread_exit`, or, since 3.14 and in later releases of 3.13, lets it wait for ever. In glibc `pthread_exit` unwinds the stack. In
Rust code destructors would then run without the GIL, and catching this kind of unwinding ends the process. So in builds for
glibc and Python before 3.14, the functions of CPython that can run Python code are called through wrappers that stop the
thread for good at that moment (`stopping` in [`sys.rs`](../rust/braced-py/src/sys.rs)). They also do if a program that embeds Python has
already started it again by then: a thread of the interpreter before has no thread state any more. To glibc a stopped thread has begun to exit: a later
`setuid`, for example, does not reach it, unlike a thread that CPython itself lets wait. If anything else unwinds the stack while
Python is not ending, `dumps` writes a message to stderr after about a second and aborts the process. There is one exception: on
3.11, a thread whose state a program made on another thread looks like one that CPython has ended, so it stops for
good. If it holds the GIL, all of Python waits for it. `loads` needs nothing of the kind,
as C has no destructors.
On 32-bit Arm the functions of CPython have no unwind tables, unless it was built with them. There the unwinding ends before it gets
to the module, and the thread is gone without having run anything there.

### Without the GIL

Support for free-threaded builds of CPython is experimental. braced can be built for 3.14.1 and later, and for 3.15. It does not switch
the GIL on. The build stops for 3.13, and the import refuses 3.14.0. Subinterpreters are refused, as everywhere. `loads`
works like this there:

- **Caches.** Everything that a call changes is in one struct, `br_state` in [`state.h`](../csrc/loads/state.h). With the
  GIL the same parts are static variables. Without it a call takes one from a pool of 64 ([`pool.c`](../csrc/loads/pool.c)) and puts it back at its
  end. Taking is an atomic exchange with `NULL`, so no other call can have the same one, and nobody waits. A call that finds
  none makes a new one, which is freed later if the pool is full. A thread begins to look at a place that depends on its
  identifier, so it usually gets the one that it had before.
- **Containers.** `gc.get_objects()` gives other threads every list and dict as soon as it exists. For that CPython stops
  all threads, each at a place where it waits or runs bytecode. So `loads` first allocates the memory for the contents of a
  container and fills it, then creates the container, and then only sets its fields. An allocation in between could wait,
  because a program can replace the allocators of CPython. For the same reason containers are not made before their children
  there, as they are with the GIL.
- **Locks of objects.** A thread that waits for something gives up the lock of an object that it has
  ([critical sections](https://docs.python.org/3/c-api/init.html#python-critical-section-api)). So between
  `BR_BEGIN_SECTION` and `BR_END_SECTION` nothing is allocated, released or called that could wait.
- **Input.** A `bytearray` is copied with its lock, so the copy has the contents from before or after a call of one of its
  methods in another thread. Writing through a `memoryview` of it does not take that lock, and other objects with a buffer,
  such as an `array` or an `mmap`, have none. Then the copy can be a mixture. That gives another result or a
  `JSONDecodeError`, and nothing worse, because only the copy is parsed.
- **Dicts from a template** get a key table of their own. Sharing the table, as the instances of a class do, would need a
  counter and a lock for it.
- **The end of Python.** A daemon thread can be in the middle of a call. What is in the pool is released, and a state that
  is still in use is left alone.
- **A forked child** has only the thread that forked. It finds the pool without what other threads had taken.
- **The import** can run in several threads at the same time. What belongs to the process is made completely before one
  atomic operation makes it visible, or under one lock, which is never held while Python code can run, and which
  no import takes once all of that is made. The first import decides about the [fast objects](#fast-objects) for all.
- **A fork during the first import** in another thread leaves a child that cannot import braced: it waits for ever. That is so
  for every module, as the thread that has the lock of the module in `importlib` is not there any more. The locks of
  `_braced` and `_dumps_rs` for their first import are lost in the same way.

`dumps` reads objects that other threads can change at the same time. In a build with the GIL it owes references and locks
nothing. Without the GIL:

- **References** are taken, and never owed. The counts belong to one thread, which changes its part without an atomic operation
  ([`biased.rs`](../rust/braced-py/src/object/biased.rs)). What a locked container holds is alive as long as the lock is held, so for a string or a
  number in it no reference is taken.
- **Locks.** A list or dict is read inside of a critical section, CPython's way to lock an object, and `Host::locked`
  is the only place that begins and ends one. For a container in a container there are two, and so on. A critical section is not a lock that is held to its end. As soon as the
  thread waits, for another lock, for the collector or in Python code, CPython gives up all locks of the thread. When it goes
  on, only that of the innermost container is there again. That is why threads that lock the same containers in a different
  order cannot wait for each other for ever.
- **After each wait** everything about the outer containers can have changed. The rule that is there for callbacks covers that, too: whatever can wait
  takes the `Host` by `&mut`, so nothing that was read from a container can be used afterwards. The place in a list is a number that is compared with
  the length again, and for a dict the table is compared.
- **What is written** is, for each container, what was in it at one moment or another. If nobody changes a document, the output is
  the same as with the GIL. If the number of keys of a dict changes while something in it is written, `dumps` raises `RuntimeError`, as an iteration
  in Python does. With the GIL that takes a callback; without it, another thread is enough.
- **Output memory** is allocated while containers are locked, so the allocation must not wait. CPython's allocator and `tracemalloc` do
  not, and neither does an allocation that fails: CPython takes the lock for its spare `MemoryError` objects without giving up others
  (`get_memory_error` in `Objects/exceptions.c`). An allocator that a program has set with `PyMem_SetAllocator` must not detach the
  thread state while it waits. CPython relies on the same when a list or dict grows. Nothing else is allocated by CPython while
  something that was read from a container is still in use.
- **Memory** that calls leave for later ones, the output buffer and the estimate of its size, is in a pool of 64 places
  ([`pool.rs`](../rust/braced-py/src/pool.rs)), as in `loads`. What CPython notes about a lock is on the stack, as with its own macros.
- **The end of Python.** CPython 3.14 lets C code attach a new thread while the interpreter ends, so a call can begin while the
  objects of the module are being released. Each call therefore says that it runs before it looks for them, and the release takes them
  away before it looks for calls. If there is one, they stay in memory.
- **NumPy arrays** are read through the buffer protocol, because NumPy changes the fields of an array without a lock. The buffer that NumPy
  exports has its own shape, strides and format. `dumps` takes everything from there, compares it with the number of bytes in the
  buffer, and keeps the export until the array is written. The export has a reference to the array, and NumPy does not
  resize an array to which others have references. This needs NumPy 2.4.2, so `dumps` reads the version when it sees the first
  array, and leaves the arrays of older ones to `default`. A capsule that the garbage collector does not know owns the
  export, so other threads cannot find it. The elements can change at any time. `dumps` copies each of them once and can write
  any bytes. `datetime64` cannot be exported, so `dumps` exports a view of the array as integers. NumPy has ways to free the
  memory in spite of the export. See [the limits](security.md#limits). Scalars never change.

What `dumps` reads falls into three groups:

| How it is read | What |
|---|---|
| Without a lock, as it does not change while a thread that is attached to the interpreter reads it | the type of an object; all of an `int`, `float`, `bytes`, `date`, `time`, `datetime` and `timedelta`; the items of a tuple; the length, kind and characters of a string; the kind and size of a key table; of a type its name, the size of its instances and the address of its namespace; members and their descriptions in types |
| With an atomic operation | the flags and the version of a type; the UTF-8 form of a string, which appears later; the owner and the counts of references; the length of a list or dict, because one that is empty is written without being locked |
| Only inside of a critical section | the items of a list; of a dict, the key table and its entries, the values and their order. The object to lock is the list or the dict itself, also for the `__dict__` of an instance whose attributes are stored in the instance. For what is stored in `__slots__`, and to get the `__dict__`, it is the instance |

What this relies on in CPython, in all releases of 3.14 and 3.15 unless stated otherwise:

- **The type of an object and the name of a type** are changed while all other threads are stopped, or nobody else has a reference to the object (`object_set_class` and
  `type_set_name` in `Objects/typeobject.c`), except that 3.14.0 changes the name without that. That is why the import
  refuses 3.14.0. The size of its instances and its namespace are set when a type is made (`type_new_alloc`,
  `PyType_Ready`). The contents of the namespace are only read through functions of CPython.
- **The UTF-8 form of a string**: `unicode_fill_utf8` in `Objects/unicodeobject.c` stores the length and then, with release, the
  address. Whoever sees the address, read with acquire, sees the length and the text. Neither changes after that.
- **The entries of a key table that dicts share**: `insert_split_key` in `Objects/dictobject.c` stores the key and then, without
  an order between the two, the number of entries. So the number does not say which keys a reader can see, and it is not used. A dict's own
  order of its values names only keys that were there before the dict used them. `dumps` reads those, and
  has no reference to any other entry of the table. All values of a dict are set when they are allocated (`new_dict_with_shared_keys`,
  `_PyObject_InitInlineValues`).
- **The attributes of an instance**: `_PyObject_StoreInstanceAttribute` locks the instance as long as its `__dict__` has not been
  asked for, and from then on the dict, also if the values are still in the instance. `PyMember_SetOne` in
  `Python/structmember.c` locks the instance.

Two fields next to these are written at any time and never read: the hash of a string, and whether it is interned. So the
characters of a short string are loaded with at most 7 of the bytes in front of them, in two parts, where a build with the GIL loads 16 bytes at once
(`tail_from` in `braced-simd`).

## Build variants

| Variant | Purpose | How |
|---|---|---|
| Default | `pip install .`, any stable Rust from 1.89 | nothing to set |
| Small | the released wheels: same code, with a reduced Rust standard library | `BRACED_RUST_STD=private` |
| Development | adds the C `dumps` as a test oracle | `make build` |
| Sanitizer | the C module with AddressSanitizer and UBSan | `make asan` |
| Test variants | no SIMD, all cached strings in one slot, no fast objects | `BRACED_DEFINES` |

[building.md](building.md) describes them in detail.
