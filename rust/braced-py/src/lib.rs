//! `braced._dumps_rs`: the Python module, i.e. the two functions that CPython calls.
#![deny(unsafe_op_in_unsafe_fn)]
// A build that does not read the tables of dicts does not need the functions that test them.
#![cfg_attr(not(dict_entries), allow(dead_code))]

mod dumps;
mod host;
#[allow(dead_code)]
mod layout;
mod object;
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
use layout::{METH_FASTCALL_KEYWORDS, MOD_CREATE, MOD_INTERPRETERS, MethodDef, ModuleDef, Object, Slot};
use dumps::Local;
use object::{Args, Exc, Gil, Owed, into_raw};
use std::panic::{AssertUnwindSafe, catch_unwind};
use core::ffi::{CStr, c_void};
use std::sync::atomic::{AtomicPtr, Ordering};
use sys::Ptr;

/// Set from the first import until the interpreter ends. Not changed or freed in between, and no
/// call of `dumps` is running when the interpreter ends.
static KNOWN: AtomicPtr<Known> = AtomicPtr::new(null_mut());

unsafe extern "C" fn py_dumps(_: Ptr, args: *const Ptr, nargs: isize, kwnames: Ptr) -> Ptr {
    // A panic means that a bounds check or an assertion caught a bug in this crate. References
    // held at that point are leaked, which is safe.
    let r = catch_unwind(AssertUnwindSafe(|| {
        Local::with(|local| {
            // SAFETY: see `KNOWN`.
            let known = unsafe { KNOWN.load(Ordering::Acquire).as_ref() };
            // SAFETY: registered below as METH_FASTCALL | METH_KEYWORDS, so CPython calls this with
            // the thread attached and a matching set of arguments.
            let (gil, args) = unsafe { (Gil::assume(&local.owed), Args::new(args, nargs, kwnames)) };
            let Some(known) = known else {
                let mut gil = gil;
                gil.raise(Exc::Runtime, "braced.dumps called after the end of the interpreter", None);
                return None;
            };
            let mut host = PyHost::new(gil, known);
            dumps::dumps(&mut host, local, &args, known)
        })
    }));
    into_raw(r.unwrap_or_else(|_| {
        // SAFETY: still attached, and the panic ended every use of the first `Gil`.
        unsafe { internal_error() };
        None
    }))
}

/// # Safety
/// The thread is attached and has no `Gil`.
#[cold]
#[inline(never)]
unsafe fn internal_error() {
    let owed = Owed::new();
    // SAFETY: given.
    let mut gil = unsafe { Gil::assume(&owed) };
    let cause = gil.take_error();
    gil.raise(Exc::System, "braced.dumps: internal error", cause);
}

struct Static<T>(UnsafeCell<T>);
// SAFETY: handed to CPython, which accesses them under the GIL.
unsafe impl<T> Sync for Static<T> {}

static METHODS: Static<[MethodDef; 2]> = Static(UnsafeCell::new([
    MethodDef {
        name: c"dumps".as_ptr(),
        func: Some(py_dumps),
        flags: METH_FASTCALL_KEYWORDS,
        doc: c"dumps(obj, /, default=None, option=None)\n--\n\nReturn obj as JSON, encoded as UTF-8 bytes.".as_ptr(),
    },
    MethodDef { name: core::ptr::null(), func: None, flags: 0, doc: core::ptr::null() },
]));

static SLOTS: Static<[Slot; 3]> = Static(UnsafeCell::new([
    Slot { slot: MOD_CREATE, value: create as *const c_void },
    // refused by CPython itself then; before 3.12 this is the end of the list
    Slot { slot: MOD_INTERPRETERS, value: core::ptr::null() },
    Slot { slot: 0, value: core::ptr::null() },
]));

static MODULE: Static<ModuleDef> = Static(UnsafeCell::new(ModuleDef {
    ob: Object { refcnt: 1, ty: null_mut() },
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
    let owed = Owed::new();
    // SAFETY: CPython calls this with the thread attached.
    let mut gil = unsafe { Gil::assume(&owed) };
    if gil.in_subinterpreter() {
        gil.raise(Exc::Import, "braced does not support subinterpreters", None);
        return null_mut();
    }
    if let Err(what) = object::self_check(&mut gil) {
        let cause = gil.take_error();
        let text = ["braced._dumps_rs was built for a different Python (", what, ")"].concat();
        gil.raise(Exc::Import, &text, cause);
        return null_mut();
    }
    if !set_known(&mut gil) {
        return null_mut();
    }
    // SAFETY: see `KNOWN`; `set_known` has just made sure that it is there.
    let fast = unsafe { KNOWN.load(Ordering::Acquire).as_ref() }.map_or([false; 2], Known::reads_dicts);
    // SAFETY: attached; NUL-terminated. `True` and `False` are immortal or at least never freed, and the new
    // reference is taken by the function itself.
    unsafe {
        let module = sys::PyModule_New(c"braced._dumps_rs".as_ptr());
        if module.is_null() {
            return module;
        }
        for (name, on) in [c"fast_dicts", c"fast_attributes"].into_iter().zip(fast) {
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
    let Some(known) = Known::new(gil) else { return false };
    let known = Box::into_raw(Box::new(known));
    if KNOWN.compare_exchange(null_mut(), known, Ordering::AcqRel, Ordering::Acquire).is_err() {
        // looking things up let another thread import this, too, and it may be in use already
        // SAFETY: from `Box::into_raw`, and not shared.
        unsafe { Box::from_raw(known) }.release(gil);
        return true;
    }
    // Unique, because a process can have loaded several copies of this library.
    let mut key = *b"braced._dumps_rs ................\0";
    let address = &raw const KNOWN as usize;
    let digits = key.len() - 17..key.len() - 1; // before the final 0, whatever the module's name
    for (i, c) in key[digits].iter_mut().enumerate() {
        *c = b"0123456789abcdef"[address >> (4 * i) & 15];
    }
    // SAFETY: that is how it is declared.
    unsafe { gil.at_exit(CStr::from_bytes_until_nul(&key).unwrap_or_default(), release_known) }
}

/// # Safety
/// The thread is attached, and the interpreter about to end or the import failing.
unsafe extern "C" fn release_known(_: Ptr) {
    let known = KNOWN.swap(null_mut(), Ordering::AcqRel);
    if known.is_null() {
        return;
    }
    let owed = Owed::new();
    // SAFETY: given.
    let mut gil = unsafe { Gil::assume(&owed) };
    // SAFETY: from `Box::into_raw`, and nobody uses it or will, see `KNOWN`.
    unsafe { Box::from_raw(known) }.release(&mut gil);
}

/// # Safety
/// To be called by CPython's import system.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn PyInit__dumps_rs() -> Ptr {
    // SAFETY: attached; MODULE is a valid definition that lives forever.
    unsafe { sys::PyModuleDef_Init(MODULE.0.get()) }
}
