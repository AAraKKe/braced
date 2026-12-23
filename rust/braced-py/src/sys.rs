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
#[allow(non_camel_case_types)]
pub type PyCapsule_Destructor = Option<unsafe extern "C" fn(Ptr)>;
pub type ExitFunction = Option<extern "C" fn()>;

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
    pub fn Py_AtExit(f: ExitFunction) -> c_int;
    pub fn PyInterpreterState_Main() -> *mut Interpreter;
    pub fn PyInterpreterState_GetDict(interp: *mut Interpreter) -> Ptr;
    pub fn PyCapsule_New(p: *mut c_void, name: *const c_char, f: PyCapsule_Destructor) -> Ptr;
    pub fn PyCapsule_GetPointer(o: Ptr, name: *const c_char) -> *mut c_void;
    pub fn PyDict_SetItemString(d: Ptr, k: *const c_char, v: Ptr) -> c_int;
}
#[cfg(not(py313))]
pub use _Py_IsFinalizing as Py_IsFinalizing;

/// `f(a)`
///
/// # Safety
/// Attached thread, valid objects.
pub unsafe fn call(f: Ptr, a: Ptr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    unsafe { PyObject_CallFunctionObjArgs(f, a, null_mut::<Object>()) }
}

/// `f(a)`, or `f(a, b)` unless `b` is null
///
/// # Safety
/// Attached thread, valid objects.
pub unsafe fn call2(f: Ptr, a: Ptr, b: Ptr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    unsafe { PyObject_CallFunctionObjArgs(f, a, b, null_mut::<Object>()) }
}

/// `o.name()`, or `o.name(a)` unless `a` is null
///
/// # Safety
/// Attached thread, valid objects.
pub unsafe fn call_method(o: Ptr, name: Ptr, a: Ptr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    unsafe { PyObject_CallMethodObjArgs(o, name, a, null_mut::<Object>()) }
}

/// `type(name, (), {})`
///
/// # Safety
/// Attached thread.
#[cfg(not(py311))]
pub unsafe fn new_class(name: &core::ffi::CStr) -> Ptr {
    // SAFETY: the variable arguments are objects, then null.
    unsafe {
        let args = [PyUnicode_InternFromString(name.as_ptr()), PyTuple_New(0), PyDict_New()];
        let class = match args {
            [a, b, c] if !a.is_null() && !b.is_null() && !c.is_null() => {
                PyObject_CallFunctionObjArgs((&raw mut PyType_Type).cast(), a, b, c, null_mut::<Object>())
            }
            _ => null_mut(),
        };
        args.into_iter().filter(|o| !o.is_null()).for_each(|o| Py_DecRef(o));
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
