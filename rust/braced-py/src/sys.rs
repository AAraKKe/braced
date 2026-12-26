//! Declarations of the CPython functions and objects used. build.rs translates the `extern` block
//! to C and has the compiler compare it with `Python.h`; keep to one item per line.
#[cfg(not(py311))]
use crate::layout::DictObject;
#[cfg(not(py312))]
use crate::layout::ThreadState;
use crate::layout::{ModuleDef, Object, Type};
use core::ffi::{c_char, c_int, c_void};
use core::ptr::null_mut;

pub type Ptr = *mut Object;
/// `PyInterpreterState`, opaque.
pub enum Interpreter {}
/// `PyThreadState`, opaque where nothing in it is used.
#[cfg(py312)]
pub enum ThreadState {}
#[allow(non_camel_case_types)]
pub type PyCapsule_Destructor = Option<unsafe extern "C" fn(Ptr)>;
pub type ExitFunction = Option<extern "C" fn()>;

pub use declared::*;
#[allow(dead_code)] // with `stop_threads` those with variable arguments, which are declared again below; without, what only it uses
mod declared {
    use super::*;

    // On Windows, statics can only be imported if their library is known here. build.rs says which
    // library `pythonXY` stands for.
    #[cfg_attr(windows, link(name = "pythonXY"))]
    unsafe extern "C" {
        #[cfg(not(py311))]
        pub static mut PyType_Type: Type;
        pub static mut PyUnicode_Type: Type;
        pub static mut PyLong_Type: Type;
        pub static mut PyBool_Type: Type;
        pub static mut PyFloat_Type: Type;
        pub static mut PyList_Type: Type;
        pub static mut PyTuple_Type: Type;
        pub static mut PyDict_Type: Type;
        #[cfg(py315)]
        pub static mut PyFrozenDict_Type: Type;
        pub static mut PyBytes_Type: Type;
        pub static mut PyMemberDescr_Type: Type;
        pub static mut _Py_NoneStruct: Object;
        pub static mut _Py_TrueStruct: Object;
        pub static mut _Py_FalseStruct: Object;
        pub static mut PyExc_RuntimeError: Ptr;
        pub static mut PyExc_RecursionError: Ptr;
        pub static mut PyExc_SystemError: Ptr;
        pub static mut PyExc_TypeError: Ptr;
        pub static mut PyExc_ImportError: Ptr;
        pub static mut PyExc_MemoryError: Ptr;

        pub fn Py_IncRef(o: Ptr);
        pub fn Py_DecRef(o: Ptr);
        pub fn PyDict_Next(d: Ptr, pos: *mut isize, k: *mut Ptr, v: *mut Ptr) -> c_int;
        #[cfg(not(py311))]
        pub fn _PyDict_Next(d: Ptr, pos: *mut isize, k: *mut Ptr, v: *mut Ptr, hash: *mut isize) -> c_int;
        #[cfg(not(py311))]
        pub fn PyDict_New() -> Ptr;
        #[cfg(not(py311))]
        pub fn _PyDict_NewPresized(n: isize) -> Ptr;
        #[cfg(not(py311))]
        pub fn PyDict_Size(d: Ptr) -> isize;
        #[cfg(not(py311))]
        pub fn PyDict_SetItem(d: Ptr, k: Ptr, v: Ptr) -> c_int;
        #[cfg(not(py311))]
        pub fn PyDict_DelItem(d: Ptr, k: Ptr) -> c_int;
        #[cfg(not(py311))]
        pub fn PyObject_Hash(o: Ptr) -> isize;
        #[cfg(not(py311))]
        pub fn _PyDict_SizeOf(d: *mut DictObject) -> isize;
        #[cfg(not(py311))]
        pub fn PyTuple_New(n: isize) -> Ptr;
        pub fn PyDict_Contains(d: Ptr, k: Ptr) -> c_int;
        pub fn PyObject_GetAttr(o: Ptr, name: Ptr) -> Ptr;
        #[cfg(py313)]
        pub fn PyObject_HasAttrWithError(o: Ptr, name: Ptr) -> c_int;
        #[cfg(py313)]
        pub fn PyObject_GetOptionalAttr(o: Ptr, name: Ptr, v: *mut Ptr) -> c_int;
        #[cfg(not(py313))]
        pub fn _PyObject_LookupAttr(o: Ptr, name: Ptr, v: *mut Ptr) -> c_int;
        pub fn PyObject_CallFunctionObjArgs(f: Ptr, ...) -> Ptr;
        pub fn PyObject_CallMethodObjArgs(o: Ptr, name: Ptr, ...) -> Ptr;
        pub fn PyType_IsSubtype(a: *mut Type, b: *mut Type) -> c_int;
        pub fn PyImport_ImportModule(name: *const c_char) -> Ptr;
        pub fn PyImport_GetModule(name: Ptr) -> Ptr;
        pub fn Py_EnterRecursiveCall(what: *const c_char) -> c_int;
        pub fn Py_LeaveRecursiveCall();
        #[cfg(not(py312))]
        pub fn PyThreadState_Get() -> *mut ThreadState;
        #[cfg(not(py312))]
        pub fn Py_GetRecursionLimit() -> c_int;
        pub fn PyBytes_FromStringAndSize(p: *const c_char, n: isize) -> Ptr;
        pub fn PyBytes_AsString(o: Ptr) -> *mut c_char;
        pub fn _PyBytes_Resize(o: *mut Ptr, n: isize) -> c_int;
        pub fn PyUnicode_FromStringAndSize(p: *const c_char, n: isize) -> Ptr;
        pub fn PyUnicode_AsUTF8AndSize(o: Ptr, n: *mut isize) -> *const c_char;
        pub fn PyUnicode_InternFromString(p: *const c_char) -> Ptr;
        #[cfg(not(py312))]
        pub fn PyUnicode_GetLength(o: Ptr) -> isize;
        pub fn PyLong_FromLongLong(v: i64) -> Ptr;
        #[cfg(not(py312))]
        pub fn PyGC_Disable() -> c_int;
        #[cfg(not(py312))]
        pub fn PyGC_Enable() -> c_int;
        pub fn PyErr_NoMemory() -> Ptr;
        pub fn PyErr_Clear();
        pub fn PyErr_Occurred() -> Ptr;
        pub fn PyErr_ExceptionMatches(ty: Ptr) -> c_int;
        pub fn PyErr_SetObject(ty: Ptr, v: Ptr);
        #[cfg(py312)]
        pub fn PyErr_GetRaisedException() -> Ptr;
        #[cfg(py312)]
        pub fn PyErr_SetRaisedException(e: Ptr);
        #[cfg(not(py312))]
        pub fn PyErr_Fetch(ty: *mut Ptr, v: *mut Ptr, tb: *mut Ptr);
        #[cfg(not(py312))]
        pub fn PyErr_NormalizeException(ty: *mut Ptr, v: *mut Ptr, tb: *mut Ptr);
        #[cfg(not(py312))]
        pub fn PyErr_Restore(ty: Ptr, v: Ptr, tb: Ptr);
        #[cfg(not(py312))]
        pub fn PyException_SetTraceback(e: Ptr, tb: Ptr) -> c_int;
        #[cfg(not(py312))]
        pub fn PyException_GetTraceback(e: Ptr) -> Ptr;
        pub fn PyException_SetCause(e: Ptr, cause: Ptr);
        pub fn PyModule_New(name: *const c_char) -> Ptr;
        pub fn PyObject_SetAttrString(o: Ptr, name: *const c_char, v: Ptr) -> c_int;
        pub fn PyModuleDef_Init(def: *mut ModuleDef) -> Ptr;
        pub fn PyInterpreterState_Get() -> *mut Interpreter;
        #[cfg(py313)]
        pub fn Py_IsFinalizing() -> c_int;
        #[cfg(not(py313))]
        pub fn _Py_IsFinalizing() -> c_int;
        pub fn PyGILState_GetThisThreadState() -> *mut ThreadState;
        pub fn Py_AtExit(f: ExitFunction) -> c_int;
        pub fn PyInterpreterState_Main() -> *mut Interpreter;
        pub fn PyInterpreterState_GetDict(interp: *mut Interpreter) -> Ptr;
        pub fn PyCapsule_New(p: *mut c_void, name: *const c_char, f: PyCapsule_Destructor) -> Ptr;
        pub fn PyCapsule_GetPointer(o: Ptr, name: *const c_char) -> *mut c_void;
        pub fn PyDict_SetItemString(d: Ptr, k: *const c_char, v: Ptr) -> c_int;
    }
}

/// Runs `f`, a call of CPython that can run Python code and so give up the GIL.
///
/// A daemon thread that wants the GIL back while Python ends does not get it. Up to 3.12, and in the first releases of 3.13,
/// CPython then ends the thread with `pthread_exit`. In glibc that unwinds the stack, which would run destructors here
/// without the GIL and end in `catch_unwind`, and glibc ends a process that catches this. So the thread stops for good
/// before the unwinding gets any further. Later releases of CPython let it wait instead of calling `pthread_exit`.
///
/// Anything else that unwinds the stack, such as a C++ exception that nobody catches, is a bug outside of this module.
/// Then the thread can have the GIL, and to stop it would block the whole process, so the process is ended, as it would be
/// without this function. While Python ends the two cases look the same, and the thread stops in both.
///
/// On 32-bit Arm, CPython's functions have no unwind tables unless it was built with them. The unwinding ends there then, and
/// the thread with it: nothing of this module runs.
///
/// The unwinding can take so long, in frames of other libraries, that a program that embeds Python has started it again when
/// it gets here. That resets the flag which says that Python ends. But CPython also keeps a key of thread-specific data for
/// the state of each thread. It deletes the key at the end, always before it resets the flag, and makes a new one at the next
/// start, for which a thread from before has no value. So a thread without a state is one that CPython has ended. The
/// exception are threads of programs that made the state on another thread: up to 3.11 those have no value either, and
/// stop in both cases.
#[cfg(stop_threads)]
#[inline(always)]
fn stopping<R>(f: impl FnOnce() -> R) -> R {
    struct Stop;
    impl Drop for Stop {
        #[cold]
        #[inline(never)]
        fn drop(&mut self) {
            unsafe extern "C" {
                safe fn pause() -> c_int;
                safe fn usleep(us: core::ffi::c_uint) -> c_int; // that of `std` can panic
                fn write(file: c_int, p: *const c_void, n: usize) -> isize;
            }
            // Several times, because since 3.12 CPython decides by two flags, and sets the one that this reads as the second.
            // A signal can cut each of the pauses short, but hardly all of them.
            for _ in 0..100 {
                // SAFETY: only read variables, the second one that of this thread; need no GIL.
                if unsafe { Py_IsFinalizing() != 0 || PyGILState_GetThisThreadState().is_null() } {
                    loop {
                        pause();
                    }
                }
                usleep(10_000);
            }
            let text = "FATAL: braced.dumps: something other than CPython has unwound the stack\n";
            // Like other messages of this kind it waits if nobody reads from a full pipe.
            // SAFETY: pointer and length come from a string.
            unsafe { write(2, text.as_ptr().cast(), text.len()) };
            std::process::abort()
        }
    }
    let stop = Stop;
    let r = f();
    core::mem::forget(stop);
    r
}
#[cfg(not(stop_threads))]
#[inline(always)]
fn stopping<R>(f: impl FnOnce() -> R) -> R {
    f()
}

/// Functions of `declared` under the same names, which take precedence over a glob import, but called with [`stopping`].
/// "C-unwind" is what makes the compiler expect that they unwind.
#[cfg(stop_threads)]
macro_rules! stopping {
    ($($(#[$when:meta])* fn $name:ident($($a:ident: $t:ty),*) $(-> $r:ty)?;)*) => {$(
        $(#[$when])*
        /// # Safety
        /// As for the function of CPython.
        #[allow(non_snake_case, dead_code)] // its name; and not every function is used on every version
        #[inline(always)]
        pub unsafe fn $name($($a: $t),*) $(-> $r)? {
            const _: unsafe extern "C" fn($($t),*) $(-> $r)? = declared::$name; // which build.rs has checked
            #[allow(clashing_extern_declarations)] // in how they unwind
            unsafe extern "C-unwind" {
                fn $name($($a: $t),*) $(-> $r)?;
            }
            // SAFETY: the same conditions as those of this function.
            stopping(|| unsafe { $name($($a),*) })
        }
    )*};
}
// Every function that can run Python code or give up the GIL in another way, if only by an exception that starts the garbage
// collector before 3.12. Not here: `PyUnicode_GetLength`, `PyBytes_AsString` and `PyDict_Size`, which are only called with
// objects of the right type, or with the collector off.
#[cfg(stop_threads)]
stopping! {
    fn Py_DecRef(o: Ptr);
    #[cfg(not(py311))]
    fn PyDict_New() -> Ptr;
    #[cfg(not(py311))]
    fn _PyDict_NewPresized(n: isize) -> Ptr;
    #[cfg(not(py311))]
    fn PyDict_SetItem(d: Ptr, k: Ptr, v: Ptr) -> c_int;
    #[cfg(not(py311))]
    fn PyDict_DelItem(d: Ptr, k: Ptr) -> c_int;
    #[cfg(not(py311))]
    fn PyObject_Hash(o: Ptr) -> isize;
    #[cfg(not(py311))]
    fn PyTuple_New(n: isize) -> Ptr;
    fn PyDict_Contains(d: Ptr, k: Ptr) -> c_int;
    fn PyObject_GetAttr(o: Ptr, name: Ptr) -> Ptr;
    #[cfg(py313)]
    fn PyObject_HasAttrWithError(o: Ptr, name: Ptr) -> c_int;
    #[cfg(py313)]
    fn PyObject_GetOptionalAttr(o: Ptr, name: Ptr, v: *mut Ptr) -> c_int;
    #[cfg(not(py313))]
    fn _PyObject_LookupAttr(o: Ptr, name: Ptr, v: *mut Ptr) -> c_int;
    fn PyImport_ImportModule(name: *const c_char) -> Ptr;
    fn PyImport_GetModule(name: Ptr) -> Ptr;
    fn Py_EnterRecursiveCall(what: *const c_char) -> c_int;
    fn PyBytes_FromStringAndSize(p: *const c_char, n: isize) -> Ptr;
    fn _PyBytes_Resize(o: *mut Ptr, n: isize) -> c_int;
    fn PyUnicode_FromStringAndSize(p: *const c_char, n: isize) -> Ptr;
    fn PyUnicode_AsUTF8AndSize(o: Ptr, n: *mut isize) -> *const c_char;
    fn PyUnicode_InternFromString(p: *const c_char) -> Ptr;
    fn PyLong_FromLongLong(v: i64) -> Ptr;
    fn PyErr_NoMemory() -> Ptr;
    fn PyErr_Clear();
    fn PyErr_SetObject(ty: Ptr, v: Ptr);
    #[cfg(py312)]
    fn PyErr_SetRaisedException(e: Ptr);
    #[cfg(not(py312))]
    fn PyErr_NormalizeException(ty: *mut Ptr, v: *mut Ptr, tb: *mut Ptr);
    #[cfg(not(py312))]
    fn PyErr_Restore(ty: Ptr, v: Ptr, tb: Ptr);
    #[cfg(not(py312))]
    fn PyException_SetTraceback(e: Ptr, tb: Ptr) -> c_int;
    fn PyException_SetCause(e: Ptr, cause: Ptr);
    fn PyModule_New(name: *const c_char) -> Ptr;
    fn PyObject_SetAttrString(o: Ptr, name: *const c_char, v: Ptr) -> c_int;
    fn Py_AtExit(f: ExitFunction) -> c_int;
    fn PyInterpreterState_GetDict(interp: *mut Interpreter) -> Ptr;
    fn PyCapsule_New(p: *mut c_void, name: *const c_char, f: PyCapsule_Destructor) -> Ptr;
    fn PyCapsule_GetPointer(o: Ptr, name: *const c_char) -> *mut c_void;
    fn PyDict_SetItemString(d: Ptr, k: *const c_char, v: Ptr) -> c_int;
}
// The two with variable arguments cannot be wrapped: they are only called in this file, with `stopping`.
#[cfg(stop_threads)]
#[allow(clashing_extern_declarations)] // in how they unwind
unsafe extern "C-unwind" {
    fn PyObject_CallFunctionObjArgs(f: Ptr, ...) -> Ptr;
    fn PyObject_CallMethodObjArgs(o: Ptr, name: Ptr, ...) -> Ptr;
}
// The types that `build.rs` has compared with `Python.h` in the declarations of `declared`.
#[cfg(stop_threads)]
const _: (unsafe extern "C-unwind" fn(Ptr, ...) -> Ptr, unsafe extern "C-unwind" fn(Ptr, Ptr, ...) -> Ptr) =
    (PyObject_CallFunctionObjArgs, PyObject_CallMethodObjArgs);
#[cfg(not(py313))]
pub use _Py_IsFinalizing as Py_IsFinalizing;

/// `f(a)`
///
/// # Safety
/// Attached thread, valid objects.
pub unsafe fn call(f: Ptr, a: Ptr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    stopping(|| unsafe { PyObject_CallFunctionObjArgs(f, a, null_mut::<Object>()) })
}

/// `f(a)`, or `f(a, b)` unless `b` is null
///
/// # Safety
/// Attached thread, valid objects.
pub unsafe fn call2(f: Ptr, a: Ptr, b: Ptr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    stopping(|| unsafe { PyObject_CallFunctionObjArgs(f, a, b, null_mut::<Object>()) })
}

/// `o.name()`, or `o.name(a)` unless `a` is null
///
/// # Safety
/// Attached thread, valid objects.
pub unsafe fn call_method(o: Ptr, name: Ptr, a: Ptr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    stopping(|| unsafe { PyObject_CallMethodObjArgs(o, name, a, null_mut::<Object>()) })
}

/// `type(name, (), {})`
///
/// # Safety
/// Attached thread.
#[cfg(not(py311))]
pub unsafe fn new_class(name: &core::ffi::CStr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    unsafe {
        // One after the other: with the exception of one that failed, the next must not be called.
        let name = PyUnicode_InternFromString(name.as_ptr());
        let bases = if name.is_null() { null_mut() } else { PyTuple_New(0) };
        let dict = if bases.is_null() { null_mut() } else { PyDict_New() };
        let class = if dict.is_null() {
            null_mut()
        } else {
            stopping(|| PyObject_CallFunctionObjArgs((&raw mut PyType_Type).cast(), name, bases, dict, null_mut::<Object>()))
        };
        [dict, bases, name].into_iter().filter(|o| !o.is_null()).for_each(|o| Py_DecRef(o));
        class
    }
}

/// 1 if `o` has the attribute, 0 if not, -1 if there is an exception, which is set.
///
/// # Safety
/// Attached thread, valid objects.
pub unsafe fn has_attr(o: Ptr, name: Ptr) -> c_int {
    #[cfg(py313)]
    // SAFETY: given.
    unsafe {
        PyObject_HasAttrWithError(o, name)
    }
    // `PyObject_HasAttr` does not say what went wrong.
    #[cfg(not(py313))]
    // SAFETY: given; `v` becomes null or a new reference.
    unsafe {
        let mut v = null_mut();
        let r = _PyObject_LookupAttr(o, name, &mut v);
        if !v.is_null() {
            Py_DecRef(v);
        }
        r
    }
}

/// Takes the current exception (null if there is none), as a new reference.
///
/// # Safety
/// Attached thread.
pub unsafe fn take_raised() -> Ptr {
    #[cfg(py312)]
    // SAFETY: attached.
    unsafe {
        PyErr_GetRaisedException()
    }
    #[cfg(not(py312))]
    // SAFETY: attached. `PyErr_Fetch` hands over three references or nulls, and after
    // normalising a non-null exception `v` is an instance.
    unsafe {
        let (mut ty, mut v, mut tb) = (null_mut(), null_mut(), null_mut());
        PyErr_Fetch(&mut ty, &mut v, &mut tb);
        if ty.is_null() {
            return null_mut();
        }
        PyErr_NormalizeException(&mut ty, &mut v, &mut tb);
        if !tb.is_null() {
            PyException_SetTraceback(v, tb);
            Py_DecRef(tb);
        }
        Py_DecRef(ty);
        v
    }
}

/// Makes `e` the current exception.
///
/// # Safety
/// Attached thread; `e` is an exception instance, and the caller gives away a reference to it.
pub unsafe fn set_raised(e: Ptr) {
    #[cfg(py312)]
    // SAFETY: as above.
    unsafe {
        PyErr_SetRaisedException(e)
    }
    #[cfg(not(py312))]
    // SAFETY: as above; `PyErr_Restore` takes over one reference to each argument.
    unsafe {
        let ty = (*e).ty.cast::<Object>();
        Py_IncRef(ty);
        PyErr_Restore(ty, e, PyException_GetTraceback(e))
    }
}
