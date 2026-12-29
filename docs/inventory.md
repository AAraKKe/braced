# Inventory: `unsafe` code and CPython's internals

For an audit: every piece of `unsafe` Rust with the reason why it is sound, and every use of something that CPython does not
promise to keep. [security.md](security.md) says what these are protected against, [architecture.md](architecture.md) how the
parts work together.

The tables are written by [`tools/inventory.py`](../tools/inventory.py) from the source, and a test
([`test_inventory.py`](../tests/test_inventory.py)) fails if they are out of date. After a change to this code:

```sh
python tools/inventory.py
```

The script also refuses

- an `unsafe` block or `unsafe impl` without a `SAFETY` comment of its own,
- a function that takes the `Gil` by `&mut` and has `unsafe` code before its call of `settle`, unless the script lists the reason,
  and
- a member of a private structure, or a private name, in the C code of the wheels that the script does not describe. Outside of
  `fastobj.c` it knows the members of dicts and key tables, and no others.

It checks that a reason is given, not that the reason is right. Nor does it notice a function that can run Python code and takes the
`Gil` by `&`. That is what the reader is for.

## `unsafe` Rust

### What the reasons refer to

Most reasons name an invariant. They are defined at the top of [`object.rs`](../rust/braced-py/src/object.rs) and
[`object/numpy.rs`](../rust/braced-py/src/object/numpy.rs); in short:

| | Invariant | Kept by |
|---|---|---|
| R1 | A `Ref<'q, K>` points to an object of kind `K` that stays alive for `'q`, and no Python code runs during `'q` | the borrow checker: a `Ref` borrows the `Gil`, and whatever can run Python code takes the `Gil` by `&mut`. Without the GIL, `Host::locked` as well: what is in a list or dict is only borrowed while that is locked, and only the lock of the innermost one is sure to be held |
| R2 | An `Owned<K>` stands for one reference to an object of kind `K`, taken or owed (with the GIL only) | its constructor, which is `unsafe`, and the methods that use up the handle |
| R3 | Structures have the layout in [`layout.rs`](../rust/braced-py/src/layout.rs) | the comparison with Python's headers in the build, and `self_check` at import |
| R4 | An object with an owed reference is alive | `Gil::settle`, which comes before everything that could end its life |
| R5 | The types that are taken for NumPy's are NumPy's, with the layouts in `layout.rs` | `Types::find` and `Types::verify`, [described here](security.md#numpy-arrays) |

Other words in the tables:

- *Given*: the condition is the one in the `# Safety` section of the function around it, which the caller has to meet.
- *As above*: the same reason as in the row before.
- *Attached*: the calling thread has the GIL, which every function that CPython calls may assume.

A method of `Gil` that passes an object to CPython needs the pointer out of an `Owned`, and `Owned::ptr` asks for a token that
only `Gil::settle` returns. There, the compiler finds a missing call. Methods that pass no object get no such help; the check
in the script covers them, and the exceptions are in the last table of this section.

### The code

<!-- unsafe:start -->
| File | Blocks | `unsafe fn` | `unsafe impl` | Attributes |
| --- | --: | --: | --: | --: |
| [`braced-tables/lib.rs`](../rust/braced-tables/src/lib.rs) | 0 | 0 | 0 | 1 |
| [`braced-tables/pow10.rs`](../rust/braced-tables/src/pow10.rs) | 0 | 0 | 0 | 1 |
| [`braced-simd/lib.rs`](../rust/braced-simd/src/lib.rs) | 2 | 2 | 0 | 0 |
| [`braced-simd/neon.rs`](../rust/braced-simd/src/neon.rs) | 33 | 2 | 0 | 0 |
| [`braced-simd/sse.rs`](../rust/braced-simd/src/sse.rs) | 36 | 2 | 0 | 0 |
| [`braced-py/lib.rs`](../rust/braced-py/src/lib.rs) | 22 | 11 | 1 | 1 |
| [`braced-py/object/biased.rs`](../rust/braced-py/src/object/biased.rs) | 5 | 4 | 0 | 0 |
| [`braced-py/object/numpy.rs`](../rust/braced-py/src/object/numpy.rs) | 33 | 6 | 0 | 0 |
| [`braced-py/object.rs`](../rust/braced-py/src/object.rs) | 92 | 14 | 2 | 0 |
| [`braced-py/once.rs`](../rust/braced-py/src/once.rs) | 2 | 0 | 1 | 0 |
| [`braced-py/pool.rs`](../rust/braced-py/src/pool.rs) | 2 | 0 | 1 | 0 |
| [`braced-py/reserve.rs`](../rust/braced-py/src/reserve.rs) | 9 | 4 | 2 | 0 |
| [`braced-py/stack.rs`](../rust/braced-py/src/stack.rs) | 7 | 0 | 0 | 0 |
| [`braced-py/sys.rs`](../rust/braced-py/src/sys.rs) | 12 | 7 | 0 | 0 |
| Total | 255 | 52 | 7 | 3 |

Files without any: [`braced-core/array.rs`](../rust/braced-core/src/array.rs), [`braced-core/decimals.rs`](../rust/braced-core/src/decimals.rs), [`braced-core/float/direct.rs`](../rust/braced-core/src/float/direct.rs), [`braced-core/float/late.rs`](../rust/braced-core/src/float/late.rs), [`braced-core/float.rs`](../rust/braced-core/src/float.rs), [`braced-core/host.rs`](../rust/braced-core/src/host.rs), [`braced-core/int.rs`](../rust/braced-core/src/int.rs), [`braced-core/lib.rs`](../rust/braced-core/src/lib.rs), [`braced-core/out.rs`](../rust/braced-core/src/out.rs), [`braced-core/string.rs`](../rust/braced-core/src/string.rs), [`braced-core/time.rs`](../rust/braced-core/src/time.rs), [`braced-core/write.rs`](../rust/braced-core/src/write.rs), [`braced-simd/portable.rs`](../rust/braced-simd/src/portable.rs), [`braced-py/dumps.rs`](../rust/braced-py/src/dumps.rs), [`braced-py/hook.rs`](../rust/braced-py/src/hook.rs), [`braced-py/host.rs`](../rust/braced-py/src/host.rs), [`braced-py/layout.rs`](../rust/braced-py/src/layout.rs).

#### [`braced-tables/lib.rs`](../rust/braced-tables/src/lib.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `unsafe(link_section = "__DATA_CONST,__const")` | attribute | Puts a constant table into a section for constants |

#### [`braced-tables/pow10.rs`](../rust/braced-tables/src/pow10.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `unsafe(link_section = "__DATA_CONST,__const")` | attribute | Puts a constant table into a section for constants |

#### [`braced-simd/lib.rs`](../rust/braced-simd/src/lib.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `portable_tail` | block | Given. This reads nothing but the `n` bytes. |
| `portable_tail_from` | block | Given. This reads nothing but the `n` bytes. |
| `portable_tail` | `fn` | The `n` bytes are initialised, and the 16 bytes before `end` belong to one live object. |
| `portable_tail_from` | `fn` | `n <= 16`. The `n` bytes, or one if there are none, are initialised, and they and the 7 bytes in front of them belong to one live object. |

#### [`braced-simd/neon.rs`](../rust/braced-simd/src/neon.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `neon!` (the macro, 31 uses) | block | This module is compiled only when NEON is part of the target's baseline. Loads/stores: the pointer is derived from a reference to an array of the full width. |
| `tail` | block | The bytes are readable. The compiler does not look into the instruction, so that its result is whatever is in memory, where an ordinary load of uninitialised bytes is undefined behaviour. `options` describes a plain load. |
| `tail_from` | block | Both begin at `start - 7` or later and end at the last byte or before. The compiler does not look into the instructions, as in `tail`. |
| `tail` | `fn` | The 16 bytes before `end` belong to one live object. Some may be uninitialised, like padding. |
| `tail_from` | `fn` | The `n <= 16` bytes from `start`, or one if there are none, and the 7 bytes in front of them belong to one live object. Those 7 may be uninitialised, like padding. |

#### [`braced-simd/sse.rs`](../rust/braced-simd/src/sse.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `sse!` (the macro, 34 uses) | block | This module is compiled only when SSE4.1 is part of the target's baseline. Loads/stores: the pointer is derived from a reference to an array of the full width, and the instructions have no alignment requirement. |
| `tail` | block | The bytes are readable. The compiler does not look into the instruction, so that its result is whatever is in memory, where an ordinary load of uninitialised bytes is undefined behaviour. `options` describes a plain load. |
| `tail_from` | block | Both begin at `start - 7` or later and end at the last byte or before. The compiler does not look into the instructions, as in `tail`. |
| `tail` | `fn` | The 16 bytes before `end` belong to one live object. Some may be uninitialised, like padding. |
| `tail_from` | `fn` | The `n <= 16` bytes from `start`, or one if there are none, and the 7 bytes in front of them belong to one live object. Those 7 may be uninitialised, like padding. |

#### [`braced-py/lib.rs`](../rust/braced-py/src/lib.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `known` | block | Given, and see `release_known`. |
| `py_dumps` | block | Registered below as METH_FASTCALL \| METH_KEYWORDS. |
| `py_panic_for_tests` | block | Registered below as METH_FASTCALL \| METH_KEYWORDS. |
| `guarded` | block | `_running` lives longer than all uses. |
| `guarded` | block | CPython calls this with the thread attached. |
| `guarded` | block | Given, so CPython calls this with the thread attached and a matching set of arguments. |
| `guarded` | block | Still attached, and the panic ended every use of the first `Gil`. |
| `internal_error` | block | Given. |
| `raise` | block | Given. |
| `create` | block | CPython calls `create` with the thread attached, which is what `create_module` needs. |
| `create` | block | Attached, and the panic ended every use of the `Gil` of `create_module`. |
| `create_module` | block | CPython calls this with the thread attached. |
| `create_module` | block | `_running` lives until the end of the block. `set_known` has just made sure that it is there. |
| `create_module` | block | Attached; NUL-terminated. `True` and `False` are immortal or at least never freed, and the new reference is taken by the function itself. |
| `set_known` | block | Attached. `forget` can be called when no thread will go on in this module. |
| `set_known` | block | From `Box::into_raw`, and not shared. |
| `register` | block | That is how it is declared. |
| `release_known` | block | Attached, as this function requires. |
| `release_known` | block | Attached, as this function requires, and see `take_known`. |
| `release` | block | Attached, as this function requires. |
| `release` | block | From `Box::into_raw`, and nobody uses it or will, see `KNOWN`. |
| `PyInit__dumps_rs` | block | Attached; MODULE is a valid definition that lives forever. |
| `unsafe impl<T> Sync for Static<T>` | `impl` | They are handed to CPython, which only reads them, except that `PyModuleDef_Init` completes the module definition at the first import, while other threads wait, see `DEFINED`. |
| `known` | `fn` | It is only used while there is a [`Running`] that was made before. |
| `py_dumps` | `fn` | To be called by CPython as [`METHODS`] says: the thread is attached, and the arguments are those of a function with `METH_FASTCALL \| METH_KEYWORDS`. If this happens during another call of it, from Python code that `dumps` runs, the `Gil` of that call waits, as [`Gil::assume`] asks for. |
| `py_panic_for_tests` | `fn` | Not stated: only CPython calls it |
| `guarded` | `fn` | The arguments of a function registered as METH_FASTCALL \| METH_KEYWORDS, which CPython calls. |
| `internal_error` | `fn` | The thread is attached and has no `Gil`. |
| `raise` | `fn` | The thread is attached and has no `Gil`. |
| `create` | `fn` | To be called by CPython's import system. |
| `create_module` | `fn` | As `create`. |
| `release_known` | `fn` | The thread is attached. |
| `release` | `fn` | As `release_known`; `known` is null or came from `KNOWN`, which no longer has it. |
| `PyInit__dumps_rs` | `fn` | To be called by CPython's import system. |
| `unsafe(no_mangle)` | attribute | Gives the function the name by which CPython looks for it |

#### [`braced-py/object/biased.rs`](../rust/braced-py/src/object/biased.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `thread_id` | block | Reads a register, or the field of the thread's storage that has its own address, and nothing else. |
| `local` | block | Given, and other threads access both fields as atomics only, too. The answer stays true: only this thread changes the owner if it is the owner, or CPython while it has stopped all threads, which it cannot do to one that is attached before that waits for something. Nobody makes this thread the owner. |
| `incref` | block | Given. |
| `decref_shared` | block | Given: the object is alive as long as the reference is not given away. |
| `count` | block | Given. |
| `local` | `fn` | `o` is alive throughout `'a`, and the thread is attached as long as it relies on the answer. |
| `incref` | `fn` | `o` is alive and the thread is attached. |
| `decref_shared` | `fn` | The thread is attached. The caller gives away a reference to `o` if this returns true. |
| `count` | `fn` | `o` is alive and the thread is attached. |

#### [`braced-py/object/numpy.rs`](../rust/braced-py/src/object/numpy.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `Types::find` | block | R5. |
| `Types::scalar` | block | R5. |
| `Types::matches` | block | The type has the size that this needs, see `Class::fits`. |
| `Types::matches` | block | As above. |
| `Ref::class` | block | R1, R3; the name is a NUL-terminated string that stays during 'q, see `Ref::type_name`. |
| `Gil::int` | block | Attached. |
| `Gil::call2` | block | R2 for all; no `Ref` exists because `self` is borrowed mutably. |
| `Gil::probe_array` | block | Attached, R2. This runs no Python code but for making an exception, which is null. |
| `Gil::probe_array` | block | A capsule without a name from `__array_struct__` of a static type holds a `PyArrayInterface`, whose first member is 2. It lives as long as the capsule. |
| `Gil::probe_array` | block | The type has room for an `ArrayObject`. |
| `Gil::probe_array` | block | For one dimension, both point to one number. |
| `Gil::probe_array` | block | `dtype` is an object, and it is only read if it is large enough. |
| `Ref<'_, Any>::value in scalar` | block | R1 and given. All of `T` are valid for any bytes. |
| `Ref<'_, Any>::scalar` | block | Given. |
| `contiguous` | block | Given. |
| `Ref::dtype` | block | R1, R5. |
| `Ref::view` | block | R1, R5. |
| `Ref::view` | block | As above, and the array owns a reference to its data type. |
| `Ref::view` | block | R1, R5: `nd` numbers, which only Python code can replace. `usize` has the same layout as `isize`. |
| `Ref::view` | block | R5: `nd` strides. |
| `Export::check` | block | Given: a string. |
| `Export::check` | block | Given: `nd` numbers, or none. |
| `Export::check` | block | Given: `nd` strides. |
| `shape` | block | Given. `usize` has the same layout as `isize`. |
| `Export::drop` | block | Attached, as only the functions below and the end of the capsule drop one. A buffer without an owner is left alone. |
| `end` | block | Given: the pointer is that of a box which the capsule owns. |
| `Gil::fill` | block | Attached, R2; there is room for a buffer, and none in it yet. |
| `Gil::fill` | block | NumPy has filled it, as `o` is an array of NumPy's. |
| `Gil::capsule` | block | Attached. If this succeeds, the capsule owns the box. |
| `Gil::capsule` | block | It still belongs to this function. |
| `Ref::view` | block | R1: every handle of an array is a capsule of `Gil::capsule`, which keeps the box. Runs no Python code, as the object is a capsule and has no name. |
| `Ref::view` | block | Checked in `Export::check`. The numbers belong to the export, which lives as long as the capsule. |
| `Data::read` | block | R1, R5: a contiguous array has that many bytes at `data`, and only Python code can free or move them; without the GIL, NumPy does not while there is an `Export`. `to` is not part of them. Copying bytes needs no alignment. Not covered by Rust's rules: other threads can write to the array at the same time, in every build, as NumPy works without the GIL. That is a data race. NumPy's own loops have the same one in C. This relies on the copy being compiled to plain loads, which give old or new bytes, and on nothing here being derived from the array but the copy. The latter is what the function boundary is for. Volatile reads of whole elements take up to 25 % longer. |
| `Ref<'_, Any>::scalar` | `fn` | The type of the object passes `Class::fits` for this `dtype`. (Whether the value is at the place where it is read is another matter.) |
| `Ref<'_, Any>::value` | `fn` | `o` has the size of a `ScalarObject<T>`. |
| `contiguous` | `fn` | `strides` points to as many numbers as `shape` has, unless there are no elements. |
| `Export::check` | `fn` | NumPy has filled `b`. |
| `shape` | `fn` | `p` points to `nd` numbers, which stay the same during `'q`, unless `nd` is 0. |
| `end` | `fn` | CPython calls it, for a capsule of `Gil::capsule`. |

#### [`braced-py/object.rs`](../rust/braced-py/src/object.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `Locking::new` | block | Attached, R2. The memory stays where it is during 'a, and nothing else uses it. No `Ref` exists because the `Gil` is borrowed mutably. |
| `Locking::drop` | block | Attached. `new` has begun this section, and those that were begun after it have ended, because each ends in the call of `Gil::locked` in which it began. `Owned` has no destructor, so the reference is still there after a panic, too. No `Ref` exists because `f` in `Gil::locked` had the `Gil` by `&mut`, and is over. |
| `incref` | block | The count is the first word of the object, and only touched under the GIL. |
| `incref` | block | Given. |
| `decref_shared` | block | As in `incref`. |
| `count` | block | Given, R3. |
| `load` | block | Given. |
| `load` | block | Given; aligned, as it is a field. |
| `load` | block | Given. |
| `Ref::fetch` | block | Every x86-64 processor has SSE, to which the instruction belongs. It is a hint, which is allowed for any address: it does not fault and has no effect on what the program sees. |
| `Ref::to_owned` | block | R1: the object is alive and the thread attached. |
| `Ref::ty` | block | R1, R3. |
| `Ref::flags` | block | R1, R3. |
| `Ref::dict` | block | R1, R3: null or a dict that lives as long as the type. |
| `Ref::version` | block | R1, R3. |
| `Ref<'q, Any>::member` | block | R1, R3. The definition lives as long as the type to which it belongs, which the descriptor keeps alive. That this is `self` means that `self` is a type. |
| `Ref<'q, Any>::has` | block | R1. `m.version` contains the type, which `m` keeps alive, so `self` is an instance of it, and all its instances have a reference or null at this offset. Without the GIL another thread can replace it, with an atomic operation (`PyMember_SetOne`), and release the object. So it is only compared: `v` is alive, and nothing else is there. |
| `Ref<'q, Any>::value` | block | R1, R3, and the type was just checked. |
| `Ref<'q, Any>::as_float` | block | R1, R3, and the type was just checked. |
| `Ref<'q, Any>::as_bytes` | block | R1, R3, and the type was just checked: `size` immutable bytes follow the header. |
| `Ref<'q, Any>::type_name` | block | R1, R3; `tp_name` is a NUL-terminated string that lives as long as the type, which the object keeps alive, or until `__name__` is set. With the GIL only Python code does that. Without it, CPython stops all threads for it (`type_set_name`), which it cannot do to this one during 'q. That is so since 3.14.1; 3.14.0 has to be refused. `PyType_GetName` would be no safer there, and gives another name for types such as `re.Pattern`. |
| `Ref<'_, Int>::size` | block | R1, R3. |
| `Ref<'_, Int>::digit` | block | R1, R3: there are `n` digits. The pointer is derived from the object, not from the one-element array. |
| `Ref<'q, host::Str>::header` | block | R1, R3. |
| `Ref<'q, host::Str>::value` | block | R3: the characters follow the header in the same object. |
| `Ref<'q, host::Str>::make_ready` | block | R1. This only fills in the fields that `text` reads, or raises an exception of a built-in type. No other is set while something is written. |
| `Ref<'q, host::Str>::text` | block | R1, R3: a compact ASCII string has `length` immutable bytes after the header. |
| `Ref<'q, host::Str>::text` | block | R1, R3: `utf8`, when set, points to `utf8_length` bytes that the string owns; once set it is never replaced or freed before the string. The characters, `length` units of the string's kind and aligned for it, are immutable and come after the header if the string is compact, otherwise at `data`. |
| `bytes_of` | block | R1, R3: a compact ASCII string has `length` immutable bytes after the header. |
| `Ascii::tail16` | block | R1, R3: the characters follow a header of at least 16 bytes in the same object. The header may end with padding that nobody has ever written to. |
| `Ascii::tail16` | block | The same, and the characters end with a zero. |
| `Ref<'q, host::List>::len` | block | R1, R3. The list need not be locked: without the GIL, other threads change the length with atomic operations. |
| `Ref<'q, host::List>::get` | block | R1, R3: `items` has `size` entries, each null or a reference owned by the list, and the list cannot change during 'q. |
| `Ref<'q, host::List>::items` | block | As above. `items` can be null if there are none, which a slice must not be. `Ref` is transparent around a `NonNull`, for which `None` is null. |
| `Ref<'q, host::Tuple>::get` | block | R1, R3: as for lists, with the entries inside the object. |
| `SharedEntries::next` | block | As for `Ref::shared`, the only place that makes this. `i` comes from the order, which names only entries that were there before the dict used them, and those do not change. |
| `Ref<'q, host::Dict>::len` | block | R1, R3. As for lists: the dict need not be locked. |
| `Ref<'q, host::Dict>::entries` | block | R1, R3, and `DictLayout` for the key table. A dict always has one. If it has no separate values, the table is its own, which only Python code can change, or the one that all empty dicts share, which nobody can. All `entries` of its entries are initialised, and are two pointers each, null or a reference of the dict. `Ref` is transparent around a `NonNull`, for which `None` is null. |
| `Ref<'q, host::Dict>::shared` | block | As for `entries`, except that the table belongs to several dicts, all of which keep it alive. Keys are only added behind those that are there. With the GIL only Python code does that. There is room for `capacity` values, of which those that have a key are initialised, as the garbage collector visits them all. Then follow the positions, of which `size` are in use.  Without the GIL, other dicts can add keys at any time, and `entries` says nothing about the keys that this one uses: it is stored after the key and without an order, so it can be too large and too small. But in the releases without the GIL all `capacity` values are initialised (`new_dict_with_shared_keys`, `_PyObject_InitInlineValues`). |
| `Ref<'q, host::Dict>::table` | block | See `entries`. |
| `Ref<'q, host::Dict>::first` | block | See `entries`. |
| `Ref<'q, host::Dict>::next` | block | R1. PyDict_Next runs no Python code and checks `pos` against the current state of the dict. On success the dict owns `k` and `v` and cannot change during 'q. |
| `DateTimeTypes::read` | block | R1, R3, and the type was just checked. `tz` is only there if `has_tz`. |
| `DateTimeTypes::read` | block | As above. |
| `DateTimeTypes::read` | block | As above. |
| `DateTimeTypes::zone` | block | As in `read`; the immutable object owns a reference to the timezone. |
| `DateTimeTypes::delta` | block | R1, R2; both arguments are types. |
| `DateTimeTypes::delta` | block | R1, R3, and the type was just checked. |
| `Args::new` | block | `names` is null or a tuple with one entry per value after the positional ones; `args` is only null if there are none at all. |
| `Args::get` | block | R1: nothing has happened to the arguments yet that could free them. The caller need not keep them alive longer than that: `functools.partial` passes the contents of a tuple that a callback can replace. |
| `Args::name` | block | As in `get`; `names` is null or an exact tuple. |
| `Gil::slot` | block | The list outlives `self`, and its entries are only accessed through `Cell`. |
| `Gil::settle_all` | block | R4. |
| `Gil::give_back` | block | R2. If this is not the last reference, nothing else happens. |
| `Gil::give_back` | block | R2; no `Ref` exists because `self` is borrowed mutably. |
| `Gil::call` | block | R2 for both; no `Ref` exists because `self` is borrowed mutably. |
| `Gil::call_method` | block | As above. |
| `Gil::get_attr` | block | As above. |
| `Gil::get_optional_attr` | block | As above. `v` is set to a new reference, or to null. |
| `Gil::has_attr` | block | As above. |
| `Gil::contains` | block | As above. This may call `__eq__` of keys in the dict, which is why the dict has to be owned. |
| `Gil::import` | block | Attached; the name is NUL-terminated. |
| `Gil::imported` | block | R2. |
| `Gil::datetime_types` | block | R2. The name says that a capsule holds a `PyDateTime_CAPI`, whose first members are references to these objects (R3). The capsule is alive until they have been copied. |
| `Gil::intern` | block | Attached; NUL-terminated. |
| `Gil::cache_utf8` | block | Attached; R2; the length may be null. The string owns the result. |
| `Gil::at_exit` | block | Attached. The dict of the interpreter is borrowed and lives as long as it; the capsule needs some pointer other than null. The capsule calls `f` when it is freed. |
| `Gil::once` | block | Attached, and nothing is borrowed that other threads could change, see R1. At the end of the interpreter, a thread that is stopped for ever can be at it, but then there is no other one to wait for. |
| `Gil::in_subinterpreter` | block | Attached. |
| `Gil::enter_recursive` | block | Attached; the string is NUL-terminated. |
| `Gil::leave_recursive` | block | Attached. |
| `Gil::bytes` | block | Pointer and length come from a slice, whose length fits in isize. |
| `Gil::clear_error` | block | Attached. |
| `Gil::no_memory` | block | Attached. Neither runs Python code. |
| `Gil::take_error` | block | Attached; the result is null or a new reference. |
| `Gil::raise_again` | block | Attached; `e` is an exception, and the reference is given away. |
| `Gil::raise` | block | Attached; every pointer is checked or allowed to be null where it is passed, and the references follow the documented ownership of each function. |
| `Gil::raise_no_memory` | block | Attached. |
| `attempt` | block | Attached. |
| `attempt` | block | Attached. The exception refers at most to the one that is being handled, which has other references, so that nothing else is freed. |
| `attempt` | block | Attached. Starts no collection. |
| `BytesMemory::alloc` | block | The thread is attached, as this type is not `Send` and lives no longer than the call from Python. A null pointer asks for arbitrary contents; a size that does not fit is an error. All of its errors are of built-in types. The core asks for memory only while it writes, when no exception is set: one that is raised ends the writing. |
| `Block::finish` | block | The invariant is what `_PyBytes_Resize` asks for. It replaces the object, and on failure leaves null in its place. |
| `Block::drop` | block | The invariant; freeing a `bytes` object runs no Python code. |
| `Block::deref` | block | The invariant. The contents start out arbitrary, but they come from outside of Rust, so that they are some bytes. The core only reads what it has written. |
| `Block::deref_mut` | block | As above, and nobody else has a reference. |
| `RecursionCounter::check` | block | Attached, so there is a thread state, which stays the same and alive while this thread is in braced. The layout of its start is checked by build.rs against the headers of this version. Nothing in between runs Python code, except a failing `Py_EnterRecursiveCall`, before which nothing is owed. |
| `RecursionCounter::far_from_limit` | block | As in `check`; `self` proves the layout. `PyThreadState_Get` runs no Python code. |
| `self_check` | block | Attached. |
| `self_check` | block | Attached; pointer and length come from a str. |
| `self_check` | block | R2, attached. |
| `self_check` | block | `None` always exists; this handle is not given up, and stands for no reference. |
| `unsafe impl<K> Send for Owned<K>` | `impl` | Every use goes through a `Gil`, which is neither `Send` nor `Sync`. |
| `unsafe impl<K> Sync for Owned<K>` | `impl` | As above. |
| `incref` | `fn` | `o` is alive and the thread is attached. |
| `decref_shared` | `fn` | The thread is attached. The caller gives away a reference to `o` if this returns true. |
| `count` | `fn` | `o` is alive and the thread is attached. |
| `load` | `fn` | `p` can be read, and in a build without the GIL nobody writes to it at the same time but with atomic operations. |
| `load` | `fn` | As declared. |
| `load` | `fn` | As for [`Field::load`]. |
| `Ref<'q, Any>::new` | `fn` | `p` is null or points to an object that satisfies R1 for `'q`. |
| `Ref<'q, host::Dict>::table` | `fn` | `keys` is the table of a dict that stays as it is for `'q`, with keys that are exactly `str`. |
| `Ref<'q, host::Dict>::first` | `fn` | `keys` is the table of a dict that stays alive for `'q`, with keys that are exactly `str`. |
| `Owned<Any>::new` | `fn` | `p` is null or a reference that the caller owns and gives away. |
| `Args::new` | `fn` | The arguments CPython passed to such a function, which has just been entered. `get` and `name` are not called after the first use of the `Gil` by `&mut`, other than to raise. |
| `Gil::assume` | `fn` | The thread is attached, and until it returns to Python no Python code runs except through the result. `room` outlives the result. With the GIL it may be shared with other `Gil`s, of other threads, too; without it, it is not used. |
| `Gil::at_exit` | `fn` | `f` can be called with the thread attached and any pointer. |
| `attempt` | `fn` | The thread is attached. There is no current exception. `f` does not panic, and all it does is to call a function of CPython that can neither release the GIL, wait, nor run Python code, except through the garbage collector, and that sets an exception of a built-in type if the result is `None`. |

#### [`braced-py/once.rs`](../rust/braced-py/src/once.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `Once::get` | block | With `P`, the state is `SET`, and nobody writes any more. Without it there is a GIL, see `new`, and this thread has it, as it has a `Gil`. So nobody writes at the same time, and `set` writes only if there is no value and hence no reference to one. |
| `Once::set` | block | Only one thread gets here, and there are no references yet, see `get`. The old value is `None`, so nothing is dropped, and no Python code runs. |
| `unsafe impl<T: Send + Sync, const P: bool> Sync for Once<T, P>` | `impl` | A value is written once, by the thread that has changed the state from `EMPTY`, and read only after that, see `get`. So this gives out shared references to a value that came from any thread, like `OnceLock`. |

#### [`braced-py/pool.rs`](../rust/braced-py/src/pool.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `Pool::take` | block | Only this thread, see `begin`. |
| `Pool::give` | block | Only this thread, see `begin`. |
| `unsafe impl<T: Send> Sync for Pool<T>` | `impl` | A value is only touched by the thread that has changed the state to `BUSY`, and it moves between threads. |

#### [`braced-py/reserve.rs`](../rust/braced-py/src/reserve.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `refused_zeroed` | block | A block of at least `layout.size()` bytes that nobody else uses. |
| `Allocator::alloc` | block | The caller's contract is that of `System`. |
| `Allocator::alloc_zeroed` | block | As above. |
| `Allocator::dealloc` | block | Not from the reserve, so from `System` with this layout. |
| `Allocator::realloc` | block | The caller ensures that this layout is valid. |
| `Allocator::realloc` | block | From `System` with this layout; the caller ensures `size` is valid for it. |
| `Allocator::realloc` | block | A valid layout of non-zero size, as `size` is non-zero for `realloc`. |
| `Allocator::realloc` | block | Both are valid for the smaller size, and they are different allocations. |
| `Allocator::realloc` | block | `p` was allocated with `layout` by this allocator. |
| `unsafe impl Sync for Reserve` | `impl` | Every block is used by at most one owner, which `USED` ensures. |
| `unsafe impl GlobalAlloc for Allocator` | `impl` | Blocks of the reserve are 16-aligned and BLOCK long, handed out once until given back, and recognised by their address; everything else goes to `System` with the layout it was asked for. None of the functions can unwind. |
| `Allocator::alloc` | `fn` | That of [`GlobalAlloc::alloc`]. |
| `Allocator::alloc_zeroed` | `fn` | That of [`GlobalAlloc::alloc_zeroed`]. |
| `Allocator::dealloc` | `fn` | That of [`GlobalAlloc::dealloc`]: `p` came from this allocator with `layout`. |
| `Allocator::realloc` | `fn` | That of [`GlobalAlloc::realloc`]: `p` came from this allocator with `layout`, and `size` is non-zero and fits that alignment. |

#### [`braced-py/stack.rs`](../rust/braced-py/src/stack.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `init` | block | `new` is valid for writes. A key that another thread made in the meantime stays, and nobody has used the new one. |
| `get` | block | The key exists. |
| `set` | block | The key exists, and the value is not used as a pointer. If it cannot be kept, `get` returns `None` as before. |
| `find` | block | The calling thread exists. |
| `find` | block | The calling thread exists and has an `errno`, `attr` is larger than the type, and it is only read and destroyed after it has been filled in. |
| `may_grow` | block | `struct rlimit` is two `rlim_t`, which musl defines as 64-bit everywhere. |
| `end` | block | All are valid for writes. A guarantee of 0 changes nothing and returns the current one: what is kept for handlers of a stack overflow, at the low end. |
| `(module)` | `extern` | Declares `pthread_key_create`, `pthread_key_delete`, `pthread_getspecific`, `pthread_setspecific` |
| `find` | `extern` | Declares `pthread_self`, `pthread_get_stackaddr_np`, `pthread_get_stacksize_np` |
| `find` | `extern` | Declares `pthread_self`, `pthread_getattr_np`, `pthread_attr_getstack`, `pthread_attr_destroy`, `__errno_location` |
| `may_grow` | `extern` | Declares `getpid`, `gettid`, `getrlimit` |
| `end` | `extern` | Declares `GetCurrentThreadStackLimits`, `SetThreadStackGuarantee` |

#### [`braced-py/sys.rs`](../rust/braced-py/src/sys.rs)

| Where | What | Relies on |
| --- | --- | --- |
| `drop in stopping` | block | Only read variables, the second one that of this thread; need no GIL. |
| `drop in stopping` | block | Pointer and length come from a string. |
| `stopping!` (the macro, 1 use) | block | The same conditions as those of this function. |
| `call` | block | The variable arguments are objects, then null. |
| `call2` | block | The variable arguments are objects, then null. |
| `call_method` | block | The variable arguments are objects, then null. |
| `has_attr` | block | Given. |
| `has_attr` | block | Given; `v` becomes null or a new reference. |
| `take_raised` | block | Attached. |
| `take_raised` | block | Attached. `PyErr_Fetch` hands over three references or nulls, and after normalising a non-null exception `v` is an instance. |
| `set_raised` | block | As above. |
| `set_raised` | block | As above; `PyErr_Restore` takes over one reference to each argument. |
| `name in stopping!` | `fn` | As for the function of CPython. |
| `call` | `fn` | Attached thread, valid objects. |
| `call2` | `fn` | Attached thread, valid objects. |
| `call_method` | `fn` | Attached thread, valid objects. |
| `has_attr` | `fn` | Attached thread, valid objects. |
| `take_raised` | `fn` | Attached thread. |
| `set_raised` | `fn` | Attached thread; `e` is an exception instance, and the caller gives away a reference to it. |
| `(module)` | `extern` | Declares 78 functions and objects of CPython; `build.rs` has the C compiler compare them with `Python.h` |
| `drop in stopping` | `extern` | Declares `pause`, `usleep`, `write` |
| `stopping!` | `extern` | Declares `$name` |
| `(module)` | `extern` | Declares `PyObject_CallFunctionObjArgs`, `PyObject_CallMethodObjArgs` |

#### Functions that take the `Gil` by `&mut` and do not call `settle` first

| Function | Why |
| --- | --- |
| `settle_all` | is the part of `settle` that takes the references |
| `Once::set` | writes to a place of its own; nothing is dropped |
| `give_back` | gives back a reference that is not the last one; `settle` comes before the one that may be |
| `enter_recursive` | `settle` only before 3.12, where the failure can start the garbage collector, and only if the counter does not show that the call cannot fail; later it runs no Python code |
| `leave_recursive` | changes a counter |
| `self_check` | runs at import, when nothing is owed; frees its objects through `Gil` |
| `register` | `Gil::at_exit`, the only call, does |
| `set_known` | runs at import; only takes back memory of its own |
| `Locking::new` | exists without the GIL only, where nothing is ever owed |
| `Types::matches` | only reads the fields of the object that it made; all calls go through methods of `Gil` |
<!-- unsafe:end -->

## What `loads` uses of CPython

### Private structures

In the C code, only [`fastobj.c`](../csrc/loads/fastobj.c) uses them, for the three [features](architecture.md#fast-objects) `list`, `dict`
and `gc`.

`dumps` [reads](#entries-of-dicts) some of the structures for dicts as well.

<!-- structures:start -->
| Structure | Header | Feature | Members | For |
| --- | --- | --- | --- | --- |
| `PyListObject` | `cpython/listobject.h` | `list` | `ob_item`, `allocated` | to give a new list its items |
| `PyDictObject` | `cpython/dictobject.h` | `dict` | `ma_keys`, `ma_values`, `ma_used` | to give a new dict its keys and values |
| `PyDictKeysObject` | `internal/pycore_dict.h` | `dict` | `dk_refcnt`, `dk_version`, `dk_kind`, `dk_log2_size`, `dk_log2_index_bytes`, `dk_nentries`, `dk_usable` | to copy the key table that CPython made for a sequence of keys, and share or copy it again for each dict |
| `PyDictKeysObject` | `internal/pycore_dict.h` | `dict`, without the GIL | `dk_mutex` | to give a copy a lock that nobody holds |
| `PyDictUnicodeEntry` | `internal/pycore_dict.h` | `dict` | `me_key`, `me_value` | the entries of these tables |
| `PyDictValues` | `internal/pycore_dict.h` | `dict`, 3.13 and later | `capacity`, `size`, `embedded`, `valid`, `values` | the values of a dict that shares its key table, and the order of insertion behind them |
| `PyInterpreterState` | `internal/pycore_interp.h`; from 3.14 `pycore_interp_structs.h` | `gc` | `gc` | to find the state of the collector |
| `struct _gc_runtime_state` | `internal/pycore_gc.h`; from 3.14 `pycore_interp_structs.h` | `gc` | `generations`, `enabled`, `collecting` | whether a collection is due and may run |
| `struct gc_generation` | `internal/pycore_gc.h`; from 3.14 `pycore_interp_structs.h` | `gc` | `head`, `threshold`, `count` | the same, and the lists of containers |
| `PyGC_Head` | `internal/pycore_gc.h`; from 3.14 `pycore_interp_structs.h` | `gc` | none | its size: it is in front of every container |
| `PyTypeObject` | `cpython/object.h` | `list`, `dict` | `tp_basicsize` | self-test: the size of the structures |
<!-- structures:end -->

`PyListObject`, `PyDictObject` and `PyTypeObject` are in headers that every extension includes, but their members are not part
of a stable interface. The guards are the same for all:

| When | Guard |
|---|---|
| Compilation | The declarations come from the headers of the Python that braced is built for. The only copy is `br_list_array`, for builds without the GIL: the number in front of the items of a list, for which there is no header (`_PyListArray` in `Objects/listobject.c`). |
| | The minor version must be on a list for each feature (`BR_WHITELIST` in [`fastobj.h`](../csrc/loads/fastobj.h)). Debug and 32-bit builds, PyPy and GraalPy are excluded. Without the GIL, `gc` is, too. |
| Import | The running Python must have the minor version of the build, and both releases must be listed below. |
| | `test_list`, `test_dict` and `test_gc` compare the members in use with objects that CPython made, reading only. After that they build objects and compare those. The exception is `dk_version`: it is set to 0 in copies of a key table, and not compared. |
| | `gc` is also off on 3.14.0 to 3.14.4, which have another collector, even if the build is for a later 3.14. |
| Use | Without one of these conditions the feature is off, and exported functions do its work. |

The releases in question (`BR_TESTED_RELEASES`):

<!-- releases:start -->
- on all systems: 3.11.15 to 3.11.18; 3.12.13 to 3.12.16; 3.13.14 to 3.13.18; 3.14.4 to 3.14.11; 3.15.2, 3.15.3
- on Windows and macOS also: 3.11.9; 3.12.10
- without the GIL (`BR_TESTED_FREE_THREADED`): 3.14.11; 3.15.3
<!-- releases:end -->

How a release gets onto the list is described in [building.md](building.md#listing-a-new-cpython-release-as-tested).

### Private names

The names with a leading underscore or from CPython's internal headers, for `dumps` as well:

<!-- names:start -->
| Name | Kind | CPython | Used by | For |
| --- | --- | --- | --- | --- |
| `_PyDict_NewPresized` | exported function | all | `loads`, [`parser.c`](../csrc/loads/parser.c) | a dict with room for its items |
| `_PyDict_SetItem_Take2` | exported function | 3.14, 3.15 | `loads`, [`parser.c`](../csrc/loads/parser.c) | `PyDict_SetItem` that takes over both references |
| `_Py_IsFinalizing` | exported function | 3.11, 3.12 | `loads`, [`braced.h`](../csrc/common/braced.h) | `Py_IsFinalizing`, which is public since 3.13 |
| `_PyGCHead_NEXT` | inline function or macro | as the feature `gc` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | the lists of the garbage collector |
| `_PyGCHead_PREV` | inline function or macro | as the feature `gc` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | the same |
| `_PyGCHead_SET_NEXT` | inline function or macro | as the feature `gc` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | the same |
| `_PyGCHead_SET_PREV` | inline function or macro | as the feature `gc` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | the same |
| `DK_UNICODE_ENTRIES` | inline function or macro | as the feature `dict` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | the entries of a key table |
| `DICT_KEYS_UNICODE` | constant | as the feature `dict` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | a key table with only `str` as keys |
| `DICT_KEYS_SPLIT` | constant | as the feature `dict` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | a key table that dicts share |
| `SHARED_KEYS_MAX_SIZE` | constant | 3.13 and later, as the feature `dict` | `loads`, [`fastobj.c`](../csrc/loads/fastobj.c) | the most keys that such a table can have |
| `_Py_NoneStruct` | exported object | all | `dumps`, [`sys.rs`](../rust/braced-py/src/sys.rs) | `None`; `Py_None` is a macro for its address |
| `_Py_TrueStruct` | exported object | all | `dumps`, [`sys.rs`](../rust/braced-py/src/sys.rs) | `True`; `Py_True` is a macro for its address |
| `_Py_FalseStruct` | exported object | all | `dumps`, [`sys.rs`](../rust/braced-py/src/sys.rs) | `False`; `Py_False` is a macro for its address |
| `_PyObject_LookupAttr` | exported function | 3.11, 3.12 | `dumps`, [`sys.rs`](../rust/braced-py/src/sys.rs) | an attribute that may be missing; later versions have `PyObject_GetOptionalAttr` |
| `_Py_IsFinalizing` | exported function | 3.11, 3.12 | `dumps`, [`sys.rs`](../rust/braced-py/src/sys.rs) | `Py_IsFinalizing`, which is public since 3.13 |
| `_PyBytes_Resize` | exported function, documented | all | `dumps`, [`sys.rs`](../rust/braced-py/src/sys.rs) | cuts the `bytes` object of the output to its final size |
| `_PyLong_NON_SIZE_BITS` | constant | 3.12 and later | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | compared with the one that `dumps` uses, see below |
| `_PyLong_SIGN_MASK` | constant | 3.12 and later | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | the same |
| `_Py_IMMORTAL_REFCNT_LOCAL` | constant | 3.14 and later without the GIL | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | the same |
| `_Py_STATICALLY_ALLOCATED_FLAG` | constant | 3.14 and later without the GIL | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | the same |
| `_Py_REF_SHARED_SHIFT` | constant | 3.14 and later without the GIL | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | the same |
| `DICT_KEYS_UNICODE` | constant | all | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | the same |
| `DICT_KEYS_SPLIT` | constant | 3.13 and later | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | the same |
| `get_insertion_order_array` | inline function | 3.13 and later | the build of `dumps`, [`build.rs`](../rust/braced-py/build.rs) | to compare where `dumps` looks for the order of a dict that shares its keys |
<!-- names:end -->

`_PyDict_NewPresized` and `_PyDict_SetItem_Take2` are not guarded by the list of releases. The version limits are in
[`parser.c`](../csrc/loads/parser.c); outside of them `PyDict_New` and `PyDict_SetItem` are used. `parser.c` declares
`_PyDict_SetItem_Take2` itself, since the declaration is in an internal header. No check compares the two.

## What `dumps` uses of CPython

`dumps` reads the fields of objects directly, on every supported version. The [entries of dicts](#entries-of-dicts) are the exception,
with guards of their own. In objects that it did not create it writes to one field, the reference count. The structures are declared in [`layout.rs`](../rust/braced-py/src/layout.rs). They are in
CPython's installed headers, and [`build.rs`](../rust/braced-py/build.rs) has the C compiler evaluate these offsets and
sizes, which `layout.rs` compares with its own when it is compiled:

<!-- layouts:start -->
| Structure | Places compared | Size compared |
| --- | --- | --- |
| `PyObject` | `ob_type`, `ob_tid`, `ob_flags`, `ob_ref_local`, `ob_ref_shared` | yes |
| `PyVarObject` | `ob_size` |  |
| `PyTypeObject` | `tp_name`, `tp_basicsize`, `tp_flags`, `tp_dict`, `tp_version_tag` |  |
| `PyFloatObject` | `ob_fval` |  |
| `PyLongObject` | `ob_digit`, `lv_tag` |  |
| `PyASCIIObject` | `length`, `hash`, `state.kind`, `state.compact`, `state.ascii`, `state.ready`, `state.interned` | yes |
| `PyCompactUnicodeObject` | `utf8_length`, `utf8` | yes |
| `PyUnicodeObject` | `data` |  |
| `PyListObject` | `ob_item` |  |
| `PyTupleObject` | `ob_item` |  |
| `PyDictObject` | `ma_used` |  |
| `PyMemberDescrObject` | `d_common.d_type`, `d_member` |  |
| `PyMemberDef` | `type`, `offset`, `flags` |  |
| `PyBytesObject` | `ob_sval` |  |
| `PyDateTime_Date` | `data` |  |
| `PyDateTime_Time` | `hastzinfo`, `data` |  |
| `PyDateTime_DateTime` | `hastzinfo`, `data`, `tzinfo` |  |
| `PyDateTime_Delta` | `days`, `seconds` |  |
| `PyDateTime_CAPI` | `DateType`, `DateTimeType`, `TimeType`, `DeltaType`, `TimeZone_UTC` |  |
| `Py_buffer` | `buf`, `obj`, `len`, `itemsize`, `ndim`, `format`, `shape`, `strides` | yes |
| `PyMethodDef` | `ml_meth`, `ml_flags` | yes |
| `PyModuleDef` | `m_name`, `m_methods`, `m_slots` | yes |
| `PyModuleDef_Slot` | `value` | yes |
| `PyThreadState` | `recursion_remaining` |  |

Besides structures, these values are compared: `sizeof(void *)`, `SIZE(ob_tid) << 24 \| SIZE(ob_flags) << 16 \| SIZE(ob_ref_local) << 8 \| SIZE(ob_ref_shared)`, `_Py_IMMORTAL_REFCNT_LOCAL`, `_Py_STATICALLY_ALLOCATED_FLAG`, `_Py_REF_SHARED_SHIFT`, `sizeof(((PyTypeObject *)0)->tp_flags)`, `sizeof(((PyTypeObject *)0)->tp_version_tag)`, `Py_TPFLAGS_VALID_VERSION_TAG`, `Py_TPFLAGS_HEAPTYPE`, `Py_TPFLAGS_LONG_SUBCLASS`, `Py_TPFLAGS_LIST_SUBCLASS`, `Py_TPFLAGS_UNICODE_SUBCLASS`, `Py_TPFLAGS_DICT_SUBCLASS`, `_PyLong_NON_SIZE_BITS \| _PyLong_SIGN_MASK << 8`, `sizeof(digit)`, `PyLong_SHIFT`, `sizeof(((PyASCIIObject *)0)->hash)`, `sizeof(((struct PyMemberDef *)0)->type)`, `sizeof(((struct PyMemberDef *)0)->flags)`, `T_OBJECT_EX`, `sizeof(long double) == sizeof(double) && LDBL_MANT_DIG == DBL_MANT_DIG`, `PyBUF_RECORDS_RO`, `METH_FASTCALL \| METH_KEYWORDS`, `Py_mod_create`, `Py_mod_multiple_interpreters + (size_t)Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED`, `Py_mod_gil \| (size_t)Py_MOD_GIL_NOT_USED << 16`, `sizeof(PyCriticalSection) \| _Alignof(PyCriticalSection) << 16`, `sizeof(((PyThreadState *)0)->recursion_remaining)`.
<!-- layouts:end -->

`lv_tag` is the number of digits and the sign of an `int` since Python 3.12; before, `ob_size` is compared in its place. The
guards:

| When | Guard |
|---|---|
| Compilation | A different offset, size or constant, an unknown minor version and a free-threaded Python for 32 bits stop the build. |
| | The functions and objects of CPython that `sys.rs` declares must have the types that the headers give them. |
| Import | `self_check` reads integers of different sizes, strings of each width and a reference count through the structures. A difference raises `ImportError`. |

Not compared during the build are the place of the reference count in builds with the GIL, which `self_check` covers, and those members of `PyMethodDef` and
`PyModuleDef` that the table does not name; `_dumps_rs` only fills them in, for its own module. An object whose count has reached
2^31, or 2^29 on 32-bit systems, may be immortal, so `dumps` leaves counting it to `Py_IncRef`.

There is no list of tested patch releases for these structures and nothing to fall back to. What these guards cannot see is a field
that keeps its place and type while its meaning changes, other than in the cases that `self_check` covers.

### Type versions

`dumps` [remembers](architecture.md#dataclasses) what it found out about a type until `tp_version_tag` changes. That relies on
CPython giving a type another number after every change of the type or its bases, and before 3.13 on `Py_TPFLAGS_VALID_VERSION_TAG`
for whether the number is valid. The place and the size of both are compared, their meaning is not. The same number guards the one
attribute that is read at an offset from a `PyMemberDescrObject`: `_field_type` of the fields of a dataclass.

### Entries of dicts

The table with the entries of a dict is [read directly](architecture.md#checking-cpythons-layouts), and so are the values of a dict that
shares its keys. Since Python 3.11 their structures, `PyDictKeysObject`, `PyDictUnicodeEntry` and `PyDictValues`, are in CPython's
private headers, and are the same that the feature `dict` of `loads` uses. `build.rs` compares these values with those that
`layout.rs` is written for:

<!-- dicts:start -->
- `offsetof(PyDictObject, ma_keys) - sizeof(PyObject)`
- `offsetof(PyDictObject, ma_values) - sizeof(PyObject)`
- `sizeof(PyDictKeysObject)`
- `offsetof(PyDictKeysObject, dk_indices)`
- `offsetof(PyDictKeysObject, dk_log2_index_bytes)`
- `offsetof(PyDictKeysObject, dk_kind)`
- `offsetof(PyDictKeysObject, dk_nentries)`
- `DICT_KEYS_UNICODE`
- `sizeof(PyDictUnicodeEntry)`
- `offsetof(PyDictUnicodeEntry, me_key)`
- `offsetof(PyDictUnicodeEntry, me_value)`
- `sizeof(((PyDictObject *)0)->ma_keys) << 24 | sizeof(((PyDictKeysObject *)0)->dk_log2_index_bytes) << 16 | sizeof(((PyDictKeysObject *)0)->dk_kind) << 8 | sizeof(((PyDictKeysObject *)0)->dk_nentries)`
- `offsetof(PyDictValues, capacity)`
- `offsetof(PyDictValues, size)`
- `offsetof(PyDictValues, values)`
- `DICT_KEYS_SPLIT`
- `sizeof(((PyDictValues *)0)->capacity) << 8 | sizeof(((PyDictValues *)0)->size)`
- `sizeof(five.values[0])`
- `sizeof(*get_insertion_order_array(&five))`
- `(char *)get_insertion_order_array(&five) - (char *)&five`
<!-- dicts:end -->

| When | Guard |
|---|---|
| Compilation | A 64-bit system. Dicts that share their keys need Python 3.13 or newer. If a value differs or the header is missing, the build prints a warning and leaves the direct reading out. |
| Import | The feature `dict` of `loads` must be on, which includes the [list of releases](#private-structures) and `BRACED_SAFE_OBJECTS`. |
| | `DictLayout::check` reads one dict of each kind directly and with `PyDict_Next`, and compares the results. |
| Use | Without one of these conditions, `PyDict_Next` is used. It also reads all dicts with another kind of table. |

#### What is active

`braced._dumps_rs.fast_dicts` and `fast_attributes` say whether the two kinds are read directly.

### Names in the standard library

`dumps` relies on three undocumented names of the standard library, which it looks up as attributes: `_field_type` of the
fields of a dataclass, `dataclasses._FIELD`, which that is compared with, and the module name `_datetime`, which tells whether
the C version of `datetime` is loaded. They can lead to a wrong selection of fields or an exception, not to a wrong access.

## What `dumps` uses of NumPy

These structures of NumPy's C interface: `PyArrayObject` (called `ArrayObject` in `layout.rs`), the first members of
`PyArray_Descr` (`Descr`), `PyArrayInterface` (`ArrayInterface`), and the objects of scalars (`ScalarObject`, and `MomentObject`
for `datetime64`). NumPy's headers are not used for the build, since NumPy is not needed for it. The layouts are verified
when braced meets a type for the first time, on an object with known contents ([how](security.md#numpy-arrays)).
