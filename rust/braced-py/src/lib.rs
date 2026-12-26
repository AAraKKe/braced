//! `braced._dumps_rs`: the Python module, i.e. the functions that CPython calls.
#![deny(unsafe_op_in_unsafe_fn)]
// A build that does not read the tables of dicts does not need the functions that test them.
#![cfg_attr(not(dict_entries), allow(dead_code))]

mod dumps;
mod host;
#[allow(dead_code)]
mod layout;
mod object;
mod hook;
mod once;
#[cfg(gil_disabled)]
mod pool;
mod reserve;
mod stack;
#[cfg(not(test))]
mod sys;
#[cfg(test)]
#[path = "fake_sys.rs"]
mod sys;
#[cfg(test)]
mod tests;
// build.rs names the library in any case, see sys.rs, and that needs somebody who uses the name.
#[cfg(all(windows, test))]
#[link(name = "pythonXY")]
unsafe extern "C" {}

use core::cell::UnsafeCell;
use core::ptr::null_mut;
use host::{Known, PyHost};
#[cfg(gil_disabled)]
use layout::{GIL_NOT_USED, MOD_GIL};
use layout::{METH_FASTCALL_KEYWORDS, MOD_CREATE, MOD_INTERPRETERS, MethodDef, ModuleDef, Object, Slot};
use object::{Args, Exc, Gil, Owned, Room, Step, into_raw};
use braced_core::host::Any;
use braced_core::boxed;
use std::panic::{AssertUnwindSafe, catch_unwind};
use core::ffi::{CStr, c_void};
use std::sync::atomic::{AtomicPtr, AtomicUsize, Ordering};
use sys::Ptr;

/// Set from the first import that succeeds until the interpreter ends, and not changed in between. What it points to is
/// freed only if nobody uses it, see [`release_known`], and otherwise never. Whoever uses it has a [`Running`] from before
/// [`known`] until after the last use.
static KNOWN: AtomicPtr<Known> = AtomicPtr::new(null_mut());

/// What `KNOWN` points to.
///
/// # Safety
/// It is only used while there is a [`Running`] that was made before.
#[inline(always)]
unsafe fn known() -> Option<&'static Known> {
    // Without the GIL, `release_known` changes this and then looks at the numbers, and `Running::new` changes a number before
    // this is read. Of two threads that do that at the same time, at least one sees what the other has done, but only if all
    // four are `SeqCst`.
    const ORDER: Ordering = if cfg!(gil_disabled) { Ordering::SeqCst } else { Ordering::Acquire };
    // SAFETY: given, and see `release_known`.
    unsafe { KNOWN.load(ORDER).as_ref() }
}

/// Whether [`forget`] will be called.
static REGISTERED: Step = Step::new();
/// Whether CPython has completed [`MODULE`]. That outlives the interpreter.
static DEFINED: Step = Step::new();

/// How many calls are running.
#[cfg(not(gil_disabled))]
static RUNNING: AtomicUsize = AtomicUsize::new(0);
/// The same as a sum of several numbers, so that threads do not have to wait for each other's.
#[cfg(gil_disabled)]
static RUNNING: pool::Numbers = pool::Numbers::new();

/// Whether a call is running. If not, all that calls have done with `KNOWN` is visible to this thread.
fn in_use() -> bool {
    running().any(|n| n.load(Ordering::SeqCst) != 0)
}

fn running() -> impl Iterator<Item = &'static AtomicUsize> {
    #[cfg(not(gil_disabled))]
    return [&RUNNING].into_iter();
    #[cfg(gil_disabled)]
    RUNNING.all()
}

/// One of [`RUNNING`].
#[cfg(gil_disabled)]
struct Running(&'static AtomicUsize);
#[cfg(gil_disabled)]
impl Running {
    #[inline(always)]
    fn new() -> Self {
        let mine = RUNNING.mine();
        mine.fetch_add(1, Ordering::SeqCst); // see `known`
        Self(mine)
    }
}
#[cfg(gil_disabled)]
impl Drop for Running {
    #[inline(always)]
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Release); // after everything that was done with `KNOWN`
    }
}
/// One of [`RUNNING`]. Changed under the GIL only.
#[cfg(not(gil_disabled))]
struct Running;
#[cfg(not(gil_disabled))]
impl Running {
    #[inline(always)]
    fn new() -> Self {
        RUNNING.store(RUNNING.load(Ordering::Relaxed).wrapping_add(1), Ordering::Relaxed);
        Self
    }
}
#[cfg(not(gil_disabled))]
impl Drop for Running {
    #[inline(always)]
    fn drop(&mut self) {
        RUNNING.store(RUNNING.load(Ordering::Relaxed).wrapping_sub(1), Ordering::Relaxed);
    }
}

/// `braced.dumps`.
///
/// # Safety
/// To be called by CPython as [`METHODS`] says: the thread is attached, and the arguments are those of a function with
/// `METH_FASTCALL | METH_KEYWORDS`. If this happens during another call of it, from Python code that `dumps` runs, the
/// `Gil` of that call waits, as [`Gil::assume`] asks for.
unsafe extern "C" fn py_dumps(_: Ptr, args: *const Ptr, nargs: isize, kwnames: Ptr) -> Ptr {
    // SAFETY: registered below as METH_FASTCALL | METH_KEYWORDS.
    unsafe { guarded(args, nargs, kwnames, dumps::dumps) }
}

/// `_panic_for_tests()` panics where `dumps` would, in the same wrapper, which turns the panic into
/// `SystemError`: with a fixed message, or with an argument through a bounds check of `core`, whose message
/// has arguments. It holds no reference when it panics, only the output buffer, as `dumps` does. It is there
/// to show that a panic unwinds in the module that is shipped, however it was linked
/// (`tests/security/test_dumps_panic.py`).
unsafe extern "C" fn py_panic_for_tests(_: Ptr, args: *const Ptr, nargs: isize, kwnames: Ptr) -> Ptr {
    // SAFETY: registered below as METH_FASTCALL | METH_KEYWORDS.
    unsafe {
        guarded(args, nargs, kwnames, |host, args, known| {
            if args.len() != args.positional() || args.positional() > 1 {
                host.gil().raise(Exc::Type, "_panic_for_tests() takes at most one positional argument", None);
                return None;
            }
            dumps::panic_for_tests(known, args.positional() == 1)
        })
    }
}

/// Runs `call` for a function of this module. A panic in it means that a bounds check or an assertion
/// caught a bug in this crate, and becomes `SystemError`. References held at that point are leaked,
/// which is safe.
///
/// # Safety
/// The arguments of a function registered as METH_FASTCALL | METH_KEYWORDS, which CPython calls.
#[inline(always)]
unsafe fn guarded(
    args: *const Ptr,
    nargs: isize,
    kwnames: Ptr,
    call: impl FnOnce(&mut PyHost, &Args, &'static Known) -> Option<Owned<Any>>,
) -> Ptr {
    let r = catching(|| {
        let _running = Running::new();
        // SAFETY: `_running` lives longer than all uses.
        let Some(known) = (unsafe { known() }) else {
            // SAFETY: CPython calls this with the thread attached.
            unsafe { raise(Exc::Runtime, "braced.dumps called after the end of the interpreter") };
            return None;
        };
        #[cfg(not(gil_disabled))]
        let room = &known.local.room;
        #[cfg(gil_disabled)]
        let room = &Room::new();
        // SAFETY: given, so CPython calls this with the thread attached and a matching set of arguments.
        let (gil, args) = unsafe { (Gil::assume(room), Args::new(args, nargs, kwnames)) };
        let mut host = PyHost::new(gil, known);
        call(&mut host, &args, known)
    }, || {
        // SAFETY: still attached, and the panic ended every use of the first `Gil`.
        unsafe { internal_error("braced.dumps: internal error") };
        None
    });
    into_raw(r)
}

/// Raises `SystemError` for a panic: `what`, and where it happened if that is known.
///
/// # Safety
/// The thread is attached and has no `Gil`.
#[cold]
#[inline(never)]
unsafe fn internal_error(what: &str) {
    let message = hook::Message::new(what, hook::caught());
    // SAFETY: given.
    unsafe { raise(Exc::System, message.as_str()) };
}

/// The current exception, if there is one, becomes the cause.
///
/// # Safety
/// The thread is attached and has no `Gil`.
#[cold]
#[inline(never)]
unsafe fn raise(exc: Exc, text: &str) {
    let room = Room::new();
    // SAFETY: given.
    let mut gil = unsafe { Gil::assume(&room) };
    let cause = gil.take_error();
    gil.raise(exc, text, cause);
}

struct Static<T>(UnsafeCell<T>);
// SAFETY: they are handed to CPython, which only reads them, except that `PyModuleDef_Init` completes the module definition
// at the first import, while other threads wait, see `DEFINED`.
unsafe impl<T> Sync for Static<T> {}

static METHODS: Static<[MethodDef; 3]> = Static(UnsafeCell::new([
    MethodDef {
        name: c"dumps".as_ptr(),
        func: Some(py_dumps),
        flags: METH_FASTCALL_KEYWORDS,
        doc: c"dumps(obj, /, default=None, option=None)\n--\n\nReturn obj as JSON, encoded as UTF-8 bytes.".as_ptr(),
    },
    MethodDef {
        name: c"_panic_for_tests".as_ptr(),
        func: Some(py_panic_for_tests),
        flags: METH_FASTCALL_KEYWORDS,
        doc: c"_panic_for_tests(*args)\n--\n\nPanic in Rust, which raises SystemError: with a fixed message, \
               or through a bounds check if one argument is given. For the tests only."
            .as_ptr(),
    },
    MethodDef { name: core::ptr::null(), func: None, flags: 0, doc: core::ptr::null() },
]));

static SLOTS: Static<[Slot; if cfg!(gil_disabled) { 4 } else { 3 }]> = Static(UnsafeCell::new([
    Slot { slot: MOD_CREATE, value: create as *const c_void },
    #[cfg(gil_disabled)]
    Slot { slot: MOD_GIL, value: core::ptr::without_provenance(GIL_NOT_USED) },
    // refused by CPython itself then; before 3.12 this is the end of the list
    Slot { slot: MOD_INTERPRETERS, value: core::ptr::null() },
    Slot { slot: 0, value: core::ptr::null() },
]));

static MODULE: Static<ModuleDef> = Static(UnsafeCell::new(ModuleDef {
    ob: Object::fixed(null_mut()),
    init: core::ptr::null(),
    index: 0,
    copy: null_mut(),
    name: c"braced._dumps_rs".as_ptr(),
    doc: c"braced native dumps".as_ptr(),
    size: 0,
    methods: METHODS.0.get().cast(),
    slots: SLOTS.0.get().cast(),
    rest: [core::ptr::null(); 3],
}));

/// The only way to get a module object, called in the interpreter that does the import. (That is
/// not true of `PyInit__dumps_rs`.) Does everything, so that there is no module that is not
/// completely set up. CPython adds the functions.
///
/// Like `_braced`, this module works in the main interpreter only, as `KNOWN` is shared by all.
/// A host can end the interpreter that the objects in `KNOWN` belong to and start another one, so
/// they are released at the end and looked up again by the next import.
///
/// # Safety
/// To be called by CPython's import system.
unsafe extern "C" fn create(_spec: Ptr, _def: *mut ModuleDef) -> Ptr {
    // Before anything that could panic.
    std::panic::set_hook(Box::new(hook::hook));
    catching(
        // SAFETY: CPython calls `create` with the thread attached, which is what `create_module` needs.
        || unsafe { create_module() },
        || {
            // SAFETY: attached, and the panic ended every use of the `Gil` of `create_module`.
            unsafe { internal_error("braced._dumps_rs: internal error during import") };
            null_mut()
        },
    )
}

/// Runs `f`, and `on_panic` if it panics. Every function that CPython calls goes through this, so
/// that no panic reaches CPython, apart from `PyInit__dumps_rs` and the installation of the hook in
/// `create`, which cannot panic. `on_panic` calls [`hook::caught`], which forgets where the panic was.
/// The payload is freed first, so that the blocks of the reserve that it holds are free while the
/// exception is raised.
#[inline(always)]
fn catching<R>(f: impl FnOnce() -> R, on_panic: impl FnOnce() -> R) -> R {
    catch_unwind(AssertUnwindSafe(f)).unwrap_or_else(|payload| {
        drop(payload);
        on_panic()
    })
}

/// # Safety
/// As `create`.
unsafe fn create_module() -> Ptr {
    let room = Room::new();
    // SAFETY: CPython calls this with the thread attached.
    let mut gil = unsafe { Gil::assume(&room) };
    if gil.in_subinterpreter() {
        gil.raise(Exc::Import, "braced does not support subinterpreters", None);
        return null_mut();
    }
    if let Err(what) = object::self_check(&mut gil) {
        if gil.no_memory() {
            return null_mut();
        }
        let cause = gil.take_error();
        match host::format(format_args!("braced._dumps_rs was built for a different Python ({what})")) {
            Ok(text) => gil.raise(Exc::Import, &text, cause),
            Err(_) => {
                if let Some(cause) = cause {
                    gil.discard(cause);
                }
                gil.raise_no_memory();
            }
        }
        return null_mut();
    }
    stack::init();
    if !set_known(&mut gil) {
        return null_mut();
    }
    let fast = {
        let _running = Running::new();
        // SAFETY: `_running` lives until the end of the block. `set_known` has just made sure that it is there.
        unsafe { known() }.map_or([false; 3], Known::uses_layouts)
    };
    // SAFETY: attached; NUL-terminated. `True` and `False` are immortal or at least never freed, and the new
    // reference is taken by the function itself.
    unsafe {
        let module = sys::PyModule_New(c"braced._dumps_rs".as_ptr());
        if module.is_null() {
            return module;
        }
        for (name, on) in [c"fast_dicts", c"fast_attributes", c"fast_recursion"].into_iter().zip(fast) {
            let v = if on { &raw mut sys::_Py_TrueStruct } else { &raw mut sys::_Py_FalseStruct };
            if sys::PyObject_SetAttrString(module, name.as_ptr(), v) < 0 {
                sys::Py_DecRef(module);
                return null_mut();
            }
        }
        module
    }
}

/// `false`: a Python exception is set.
fn set_known(gil: &mut Gil) -> bool {
    // a repeated import
    if !KNOWN.load(Ordering::Acquire).is_null() {
        return true;
    }
    // SAFETY: attached. `forget` can be called when no thread will go on in this module.
    if !gil.once(&REGISTERED, || unsafe { sys::Py_AtExit(Some(forget)) } == 0) {
        gil.raise(Exc::Import, "braced cannot be imported: no room for another function of Py_AtExit", None);
        return false;
    }
    let Some(known) = Known::new(gil) else { return false };
    let mut known = Some(known);
    let Some(place) = boxed::<_, 1>(core::iter::from_fn(|| known.take())) else {
        if let Some(known) = known {
            known.release(gil);
        }
        gil.raise_no_memory();
        return false;
    };
    let known = Box::into_raw(place).cast::<Known>(); // an array of one is laid out like its element
    // Looking things up can have let another thread import this, too, and before 3.12 code that the garbage collector
    // called, which `register` can start as well. That module may be in use already, so its objects stay.
    let registered = register(gil);
    if registered && KNOWN.compare_exchange(null_mut(), known, Ordering::AcqRel, Ordering::Acquire).is_ok() {
        return true;
    }
    let error = gil.take_error();
    // SAFETY: from `Box::into_raw`, and not shared.
    unsafe { Box::from_raw(known) }.release(gil);
    if let Some(e) = error {
        gil.raise_again(e);
    }
    registered
}

/// Has [`release_known`] called at the end of the interpreter. `false`: a Python exception is set.
fn register(gil: &mut Gil) -> bool {
    // Unique, because a process can have loaded several copies of this library.
    let mut key = *b"braced._dumps_rs ................\0";
    let address = (&raw const KNOWN).addr() as u64;
    let digits = key.len() - 17..key.len() - 1; // before the final 0, whatever the module's name
    for (i, c) in key[digits].iter_mut().enumerate() {
        *c = b"0123456789abcdef"[(address >> (4 * i) & 15) as usize];
    }
    // SAFETY: that is how it is declared.
    unsafe { gil.at_exit(CStr::from_bytes_until_nul(&key).unwrap_or_default(), release_known) }
}

/// Frees what `KNOWN` points to if this is the end of the interpreter and no call is running. Before the end, or if this
/// happens during a call, everything stays as it is.
///
/// CPython lets no thread that it knew at the beginning of the end go on (`Py_FinalizeEx` stops all, and
/// `_PyThreadState_SetShuttingDown` keeps them from coming back). But without the GIL, 3.14 lets C code make a new state for a
/// thread after that (`PyGILState_Ensure`), so a call can begin on another thread at any moment here. If one does, the
/// objects stay in memory.
///
/// CPython calls it when it clears the dict with the capsule, but `gc.get_objects()` can find that dict, always since 3.13,
/// before if an object in it is known to the collector. So Python code can take the capsule out at any time, also a
/// finalizer during a call.
///
/// # Safety
/// The thread is attached.
unsafe extern "C" fn release_known(_: Ptr) {
    // SAFETY: attached, as this function requires.
    if unsafe { sys::Py_IsFinalizing() } == 0 {
        return;
    }
    let known = take_known();
    // A panic here leaves the objects in memory, which is safe.
    // SAFETY: attached, as this function requires, and see `take_known`.
    catching(|| unsafe { release(known) }, || drop(hook::caught()))
}

/// What `KNOWN` pointed to, if nobody uses that or will. Null if a call is running, or if one has just begun.
fn take_known() -> *mut Known {
    if in_use() {
        return null_mut();
    }
    let known = KNOWN.swap(null_mut(), Ordering::SeqCst); // see `known`
    if in_use() { null_mut() } else { known }
}

/// Called by CPython when the interpreter is gone, with all objects, and nothing can prevent that. If `KNOWN` still
/// refers to some, that is a leak, but the next interpreter does not use them. A call can have been left in the middle,
/// by a thread that CPython has stopped.
extern "C" fn forget() {
    KNOWN.store(null_mut(), Ordering::Release);
    running().for_each(|n| n.store(0, Ordering::Relaxed));
    REGISTERED.reset();
}

/// # Safety
/// As `release_known`; `known` is null or came from `KNOWN`, which no longer has it.
unsafe fn release(known: *mut Known) {
    if known.is_null() {
        return;
    }
    let room = Room::new();
    // SAFETY: attached, as this function requires.
    let mut gil = unsafe { Gil::assume(&room) };
    // SAFETY: from `Box::into_raw`, and nobody uses it or will, see `KNOWN`.
    unsafe { Box::from_raw(known) }.release(&mut gil);
}

/// # Safety
/// To be called by CPython's import system.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn PyInit__dumps_rs() -> Ptr {
    let room = Room::new();
    // SAFETY: attached; MODULE is a valid definition that lives forever.
    let (mut gil, define) = unsafe { (Gil::assume(&room), || sys::PyModuleDef_Init(MODULE.0.get())) };
    // The first call writes to the definition, and marks it as done before all of that is there. Later ones only read it.
    gil.once(&DEFINED, || !define().is_null());
    define()
}
