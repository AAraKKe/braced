//! A miniature CPython for tests: the functions and statics of `sys.rs`, implemented in Rust on
//! real heap objects with the layouts of `layout.rs`. It lets Miri execute `object.rs`, i.e. all
//! the unsafe code of this crate, including callbacks that free the objects being serialised.
//! Everything that can run Python code in CPython can run a closure here.
#![allow(non_upper_case_globals, non_snake_case, static_mut_refs)]
use crate::layout::*;
use core::ffi::{CStr, c_char, c_int, c_ulong, c_void};
use core::mem::{MaybeUninit, offset_of};
use core::ptr::{null, null_mut};
use std::alloc::{Layout, alloc, dealloc};
use std::cell::{Cell, RefCell, UnsafeCell};
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
#[cfg(gil_disabled)]
use crate::object::biased::thread_id;
#[cfg(gil_disabled)]
use std::sync::atomic::{AtomicIsize, AtomicU32, AtomicUsize};

pub type Ptr = *mut Object;

/// The smallest count that an immortal object can have in any version, see `ORDINARY` in object.rs. It stays
/// what it is, so that nobody else may change it either.
const IMMORTAL: isize = if size_of::<usize>() == 8 { 1 << 31 } else { (1 << 30) - 1 };
/// There are none before 3.12.
const STATIC: isize = if cfg!(py312) { IMMORTAL } else { 1 << 20 };
/// The head of an object with `count` references, all of them this thread's own in builds without the GIL.
#[cfg(not(gil_disabled))]
const fn head(count: isize, ty: *mut Type) -> Object {
    Object { refcnt: count, ty }
}
#[cfg(gil_disabled)]
const fn head(count: isize, ty: *mut Type) -> Object {
    let fixed = Object::fixed(ty);
    if count == IMMORTAL { fixed } else { Object { local: count as u32, flags: 0, ..fixed } }
}
/// The number of references to `o`.
#[cfg(not(gil_disabled))]
pub unsafe fn count(o: Ptr) -> isize {
    unsafe { (*o).refcnt }
}
/// While no other thread uses it.
#[cfg(gil_disabled)]
pub unsafe fn count(o: Ptr) -> isize {
    unsafe { (*o).local as isize + ((*o).shared >> SHARED_SHIFT) }
}
const fn ty(name: &'static CStr, flags: c_ulong, meta: *mut Type) -> Type {
    sized(name, 0, flags, meta)
}
const fn sized(name: &'static CStr, basicsize: usize, flags: c_ulong, meta: *mut Type) -> Type {
    Type {
        ob: Var { ob: head(STATIC, meta), size: 0 },
        name: name.as_ptr(),
        basicsize: basicsize as isize,
        to_flags: [null(); 16],
        flags,
        to_dict: [null(); 11],
        dict: null_mut(),
        to_version: [null(); 14],
        version: 0,
    }
}
macro_rules! types {
    ($($name:ident($text:literal, $flags:expr, $meta:expr);)*) => {
        $(pub static mut $name: Type = ty($text, $flags, $meta);)*
    };
}
types! {
    TypeType(c"type", 0, &raw mut TypeType);
    PyUnicode_Type(c"str", FLAG_STR, &raw mut TypeType);
    PyLong_Type(c"int", FLAG_LONG, &raw mut TypeType);
    PyBool_Type(c"bool", FLAG_LONG, &raw mut TypeType);
    PyFloat_Type(c"float", 0, &raw mut TypeType);
    PyList_Type(c"list", FLAG_LIST, &raw mut TypeType);
    PyTuple_Type(c"tuple", 0, &raw mut TypeType);
    PyBytes_Type(c"bytes", 0, &raw mut TypeType);
    NoneType(c"NoneType", 0, &raw mut TypeType);
    ExceptionType(c"Exception", 0, &raw mut TypeType);
    DateType(c"datetime.date", 0, &raw mut TypeType);
    TimeType(c"datetime.time", 0, &raw mut TypeType);
    DateTimeType(c"datetime.datetime", 0, &raw mut TypeType);
    DeltaType(c"datetime.timedelta", 0, &raw mut TypeType);
    // the rest are instances with attributes
    OtherType(c"X", 0, &raw mut TypeType);
    PyMemberDescr_Type(c"member_descriptor", 0, &raw mut TypeType);
    FragmentType(c"braced.Fragment", 0, &raw mut TypeType);
    UuidType(c"UUID", 0, &raw mut TypeType);
    EnumMeta(c"EnumMeta", 0, &raw mut TypeType);
    EnumType(c"E", 0, &raw mut EnumMeta);
    // Tests put a dict with `__dataclass_fields__` into it.
    DataclassType(c"D", 0, &raw mut TypeType);
    // subclasses
    StrSub(c"S", FLAG_STR, &raw mut TypeType);
    IntSub(c"I", FLAG_LONG, &raw mut TypeType);
    ListSub(c"L", FLAG_LIST, &raw mut TypeType);
    DictSub(c"M", FLAG_DICT, &raw mut TypeType);
}
pub static mut PyDict_Type: Type = sized(c"dict", size_of::<DictObject>(), FLAG_DICT, &raw mut TypeType);
/// `dataclasses.Field`
pub static mut FieldType: Type = Type { version: u32::MAX, ..ty(c"Field", FLAG_VERSION, &raw mut TypeType) };
static mut FieldMemberDef: MemberDef = MemberDef {
    name: c"_field_type".as_ptr(),
    kind: MEMBER_OBJECT,
    offset: offset_of!(Instance, slot) as isize,
    flags: 0,
};
static mut FieldMember: MemberDescr = MemberDescr {
    ob: head(STATIC, &raw mut PyMemberDescr_Type),
    ty: &raw mut FieldType,
    names: [null(); 2],
    member: &raw const FieldMemberDef,
};
macro_rules! numpy_types {
    ($($name:ident($text:literal, $size:ty);)*) => {
        $(pub static mut $name: Type = sized($text, size_of::<$size>(), 0, &raw mut TypeType);)*
    };
}
numpy_types! {
    NdArray(c"numpy.ndarray", FullArray);
    DtypeType(c"numpy.dtype", FullDescr);
    NpBool(c"numpy.bool", ScalarObject<u8>);
    NpInt8(c"numpy.int8", ScalarObject<i8>);
    NpInt64(c"numpy.int64", ScalarObject<i64>);
    NpUint64(c"numpy.uint64", ScalarObject<u64>);
    NpFloat16(c"numpy.float16", ScalarObject<u16>);
    NpFloat32(c"numpy.float32", ScalarObject<f32>);
    NpFloat64(c"numpy.float64", ScalarObject<f64>);
    NpDatetime(c"numpy.datetime64", MomentObject);
    // These are not what their names say. The first makes objects of another type, the next has
    // values of another kind, the next raises, and the others are too small or made by Python.
    NpUint8(c"numpy.uint8", ScalarObject<u8>);
    NpInt32(c"numpy.int32", ScalarObject<i32>);
    NpInt16(c"numpy.int16", ScalarObject<i16>);
    NpUint16(c"numpy.uint16", Object);
}
pub static mut HeapInt64: Type = sized(c"numpy.int64", size_of::<ScalarObject<i64>>(), FLAG_HEAPTYPE, &raw mut TypeType);

#[cfg(py315)]
pub static mut PyFrozenDict_Type: Type = ty(c"frozendict", FLAG_DICT, &raw mut TypeType);

pub static mut _Py_NoneStruct: Object = head(STATIC, &raw mut NoneType);
pub static mut _Py_TrueStruct: Object = head(STATIC, &raw mut PyBool_Type);
pub static mut _Py_FalseStruct: Object = head(STATIC, &raw mut PyBool_Type);
/// `datetime.timezone.utc`
pub static mut Utc: Object = head(STATIC, &raw mut NoneType);
pub static mut PyExc_RuntimeError: Ptr = null_mut();
pub static mut PyExc_RecursionError: Ptr = null_mut();
pub static mut PyExc_SystemError: Ptr = null_mut();
pub static mut PyExc_TypeError: Ptr = null_mut();
pub static mut PyExc_ImportError: Ptr = null_mut();
pub static mut PyExc_MemoryError: Ptr = null_mut();

thread_local! {
    static ERROR: Cell<Ptr> = const { Cell::new(null_mut()) };
    pub static SUBINTERPRETER: Cell<bool> = const { Cell::new(false) };
    pub static ON_CACHE: RefCell<Option<Rc<dyn Fn() -> bool>>> = const { RefCell::new(None) };
    /// `_braced.fast_objects`
    pub static FAST: RefCell<Vec<&'static str>> = RefCell::new(vec!["list", "dict", "gc"]);
    #[cfg(gil_disabled)]
    pub static ON_WAIT: RefCell<Option<Rc<dyn Fn()>>> = const { RefCell::new(None) };
    /// Called when a data type has its attribute `str` read.
    pub static ON_DTYPE: RefCell<Option<Rc<dyn Fn()>>> = const { RefCell::new(None) };
    /// `None`: NumPy is not imported. For `"not a string"`, the version is a number.
    #[cfg(gil_disabled)]
    pub static NUMPY_VERSION: Cell<Option<&'static str>> = const { Cell::new(Some("2.4.2")) };
    static ALIVE: RefCell<isize> = const { RefCell::new(0) };
}
pub fn alive() -> isize {
    ALIVE.with_borrow(|a| *a)
}
/// Message of the current exception, followed by those of its causes.
pub fn take_error() -> Option<String> {
    let e = ERROR.take();
    if e.is_null() {
        return None;
    }
    // SAFETY: the only values of ERROR are exceptions made in this file.
    unsafe {
        let mut text = (*e.cast::<Exception>()).text.clone();
        let mut cause = (*e.cast::<Exception>()).cause;
        while !cause.is_null() {
            text = text + " <- " + &(*cause.cast::<Exception>()).text;
            cause = (*cause.cast::<Exception>()).cause;
        }
        Py_DecRef(e);
        Some(text)
    }
}
pub fn raise(text: &str) -> Ptr {
    // SAFETY: as above.
    unsafe {
        PyErr_Clear();
        let e = new(size_of::<Exception>(), &raw mut ExceptionType);
        (&raw mut (*e.cast::<Exception>()).text).write(text.into());
        (&raw mut (*e.cast::<Exception>()).cause).write(null_mut());
        ERROR.set(e);
    }
    null_mut()
}

/// Reads an attribute (null argument) or calls a method. Null: raises.
pub type Attr = Rc<dyn Fn(Ptr) -> Ptr>;
#[repr(C)]
struct Instance {
    ob: Object,
    /// `_field_type` of a `FieldType`, which is immortal.
    slot: Ptr,
    attrs: RefCell<Vec<(&'static str, Attr)>>,
}
#[repr(C)]
struct Exception {
    ob: Object,
    text: String,
    cause: Ptr,
}
#[repr(C)]
struct FullList {
    head: ListObject,
    allocated: usize,
}
#[repr(C)]
struct FullDict {
    head: DictObject,
    /// What `PyDict_Next` sees, with nulls where an entry was deleted. The key table has the same.
    entries: Vec<(Ptr, Ptr)>,
}
/// Number of bytes of the hash table, which nobody reads. In CPython it depends on the number of entries, too.
fn index_bytes(entries: usize) -> usize {
    8 << (entries % 3)
}
fn table_layout(entries: usize) -> Layout {
    Layout::from_size_align(size_of::<DictKeys>() + index_bytes(entries) + 16 * entries, 8).unwrap()
}
unsafe fn free_table(keys: *const DictKeys) {
    unsafe { dealloc(keys.cast_mut().cast(), table_layout((*keys).entries as usize)) }
}
/// While this is set, all dicts that can share their keys do.
pub static SHARE_KEYS: AtomicBool = AtomicBool::new(false);
/// Whether such a dict shares its keys with others. Its values are then somewhere else. As in CPython, the keys are
/// `str` and there are at most 30.
fn is_split(entries: &[(Ptr, Ptr)]) -> bool {
    let share = entries.len() % 6 == 5 || !entries.is_empty() && SHARE_KEYS.load(Ordering::Relaxed);
    share && entries.len() <= 30 && entries.iter().all(|e| unsafe { (*e.0).ty == &raw mut PyUnicode_Type })
}
/// Room for values, more than the table has keys.
fn capacity(entries: usize) -> usize {
    entries + 3
}
/// Where the key of entry `i` is: not in the order of insertion, as if another instance had got its attributes in
/// another order. With an entry that this dict does not have.
fn shared_position(i: usize, entries: usize) -> usize {
    (i + 2) % (entries + 1)
}
/// The type has room for one value already.
fn values_layout(capacity: usize) -> Layout {
    Layout::from_size_align(size_of::<DictValues>() + 9 * capacity - 8, 8).unwrap()
}
unsafe fn separate_values(entries: &[(Ptr, Ptr)]) -> *const DictValues {
    if !is_split(entries) {
        return null();
    }
    let n = entries.len();
    unsafe {
        let v = alloc(values_layout(capacity(n))).cast::<DictValues>();
        let null = null_mut::<Object>();
        v.write(DictValues { capacity: capacity(n) as u8, size: n as u8, embedded: 0, valid: 0, values: [null] });
        // Outside an object, CPython does not set it.
        (&raw mut (*v).valid).cast::<MaybeUninit<u8>>().write(MaybeUninit::uninit());
        let values = (&raw mut (*v).values).cast::<Ptr>();
        let order = values.add(capacity(n)).cast::<u8>();
        (0..capacity(n)).for_each(|i| values.add(i).write(null));
        for (i, e) in entries.iter().enumerate() {
            values.add(shared_position(i, n)).write(e.1);
            order.add(i).write(shared_position(i, n) as u8);
        }
        v
    }
}
unsafe fn free_values(v: *const DictValues) {
    unsafe {
        if !v.is_null() {
            dealloc(v.cast_mut().cast(), values_layout((*v).capacity as usize));
        }
    }
}
/// A table for `entries`, as long as it says and not a byte longer. In dicts of two entries and more, one has
/// been deleted.
unsafe fn dict_table(entries: &[(Ptr, Ptr)]) -> (*const DictKeys, Vec<(Ptr, Ptr)>) {
    let mut all = entries.to_vec();
    if is_split(entries) {
        all.push((null_mut(), null_mut())); // has a key, but no value
    } else if all.len() > 1 {
        all.insert(all.len() % 3, (null_mut(), null_mut()));
    }
    unsafe {
        let exact = entries.iter().all(|e| (*e.0).ty == &raw mut PyUnicode_Type) && !is_split(entries);
        let keys = alloc(table_layout(all.len())).cast::<DictKeys>();
        keys.write(DictKeys {
            refcnt: 1,
            #[cfg(gil_disabled)]
            mutex: 0,
            log2_size: 3,
            log2_index_bytes: index_bytes(all.len()).trailing_zeros() as u8,
            kind: if exact { KEYS_UNICODE } else { 2 * is_split(entries) as u8 },
            version: 0,
            usable: 0,
            entries: all.len() as isize,
        });
        let first = keys.add(1).cast::<u8>().add(index_bytes(all.len())).cast::<[Ptr; 2]>();
        if is_split(entries) {
            for (i, e) in entries.iter().enumerate() {
                first.add(shared_position(i, entries.len())).write([e.0, null_mut()]);
            }
            first.add(shared_position(entries.len(), entries.len())).write([entries[0].0, null_mut()]);
            return (keys, all);
        }
        for (i, e) in all.iter().enumerate() {
            // an entry of the other kind is larger; nobody may look at these
            first.add(i).write(if exact { [e.0, e.1] } else { [core::ptr::without_provenance_mut(8); 2] });
        }
        (keys, all)
    }
}

#[repr(C)]
struct FullArray {
    head: ArrayObject,
    /// Size of the memory at `data`.
    size: usize,
}
#[repr(C)]
struct FullDescr {
    head: Descr,
    text: String,
}

/// A data type.
pub unsafe fn descr(text: &str, type_num: c_int) -> Ptr {
    unsafe {
        let o = new(size_of::<FullDescr>(), &raw mut DtypeType).cast::<FullDescr>();
        let byteorder = if text.starts_with('>') { b'>' } else { b'=' };
        (&raw mut (*o).head.typeobj).write(null_mut());
        (&raw mut (*o).head.kind).write(text.as_bytes()[1]);
        (&raw mut (*o).head.ty).write(0);
        (&raw mut (*o).head.byteorder).write(byteorder);
        (&raw mut (*o).head.flags).write(0);
        (&raw mut (*o).head.type_num).write(type_num);
        (&raw mut (*o).text).write(text.into());
        o.cast()
    }
}

/// Takes over the reference to `descr`. The memory of the elements is exactly as long as `bytes`.
pub unsafe fn array(shape: &[isize], strides: &[isize], descr: Ptr, bytes: &[u8]) -> Ptr {
    unsafe {
        let o = new(size_of::<FullArray>(), &raw mut NdArray);
        (&raw mut (*o.cast::<ArrayObject>()).base).write(null_mut());
        (&raw mut (*o.cast::<ArrayObject>()).flags).write(0x507);
        array_fill(o, shape, strides, descr, bytes);
        o
    }
}
unsafe fn array_fill(o: Ptr, shape: &[isize], strides: &[isize], descr: Ptr, bytes: &[u8]) {
    unsafe {
        let a = o.cast::<ArrayObject>();
        let data = if bytes.is_empty() {
            null_mut()
        } else {
            let data = alloc(Layout::from_size_align(bytes.len(), 1).unwrap());
            data.copy_from(bytes.as_ptr(), bytes.len());
            data
        };
        (&raw mut (*a).data).write(data);
        (&raw mut (*o.cast::<FullArray>()).size).write(bytes.len());
        (&raw mut (*a).nd).write(shape.len() as c_int);
        (&raw mut (*a).dimensions).write(Box::leak(shape.to_vec().into_boxed_slice()).as_mut_ptr());
        (&raw mut (*a).strides).write(Box::leak(strides.to_vec().into_boxed_slice()).as_mut_ptr());
        (&raw mut (*a).descr).write(descr.cast());
    }
}
unsafe fn array_empty(o: Ptr) {
    unsafe {
        let a = o.cast::<ArrayObject>();
        let (size, nd) = ((*o.cast::<FullArray>()).size, (*a).nd as usize);
        if size > 0 {
            dealloc((*a).data.cast_mut(), Layout::from_size_align(size, 1).unwrap());
        }
        for p in [(*a).dimensions, (*a).strides] {
            drop(Box::from_raw(core::ptr::slice_from_raw_parts_mut(p.cast_mut(), nd)));
        }
        Py_DecRef((*a).descr.cast());
    }
}
/// Gives an array other contents, freeing the old ones.
pub unsafe fn array_set(o: Ptr, shape: &[isize], strides: &[isize], descr: Ptr, bytes: &[u8]) {
    unsafe {
        array_empty(o);
        array_fill(o, shape, strides, descr, bytes);
    }
}
pub unsafe fn scalar<T>(value: T, ty: *mut Type) -> Ptr {
    unsafe {
        let o = new((*ty).basicsize as usize, ty);
        (&raw mut (*o.cast::<ScalarObject<T>>()).value).write(value);
        o
    }
}
pub unsafe fn moment(value: i64, unit: c_int, multiple: c_int) -> Ptr {
    unsafe {
        let o = scalar(value, &raw mut NpDatetime).cast::<MomentObject>();
        (&raw mut (*o).unit).write(unit);
        (&raw mut (*o).multiple).write(multiple);
        o.cast()
    }
}

/// What NumPy's types make when they are called, for the arguments that braced uses.
pub unsafe fn call2(f: Ptr, a: Ptr, b: Ptr) -> Ptr {
    unsafe {
        let n = (*a.cast::<Long>()).digit[0];
        let t = f.cast::<Type>();
        match CStr::from_ptr((*t).name).to_str().unwrap() {
            "numpy.ndarray" => {
                assert_eq!(text(b), "M8[25s]");
                array(&[n as isize], &[8], descr("<M8[25s]", 21), &vec![0; 8 * n as usize])
            }
            "numpy.datetime64" => {
                assert_eq!(text(b), "25s");
                moment(n as i64, 7, 25)
            }
            "numpy.bool" => scalar((n != 0) as u8, t),
            "numpy.int8" => scalar(n as i8, t),
            "numpy.int64" => scalar(n as i64, t),
            "numpy.uint64" => scalar(n as u64, t),
            "numpy.float16" => scalar(0x54d0u16, t),
            "numpy.float32" => scalar(n as f32, t),
            "numpy.float64" => scalar(n as f64, t),
            "numpy.uint8" => other(),
            "numpy.int32" => scalar(n as f32, t),
            _ => raise("TypeError"),
        }
    }
}
unsafe fn array_struct(o: Ptr) -> Ptr {
    unsafe {
        let a = &*o.cast::<ArrayObject>();
        let interface = Box::into_raw(Box::new(ArrayInterface {
            two: 2,
            nd: a.nd,
            typekind: (*a.descr).kind,
            itemsize: 8,
            flags: a.flags | 0x200,
            shape: a.dimensions,
            strides: a.strides,
            data: a.data,
            descr: null_mut(),
        }));
        let end = method(move |_| {
            drop(Box::from_raw(interface));
            own(&raw mut _Py_NoneStruct)
        });
        instance(&raw mut OtherType, &[("pointer", method(move |_| interface.cast())), ("__del__", end)])
    }
}
/// Like NumPy's export, this has a copy of the shape and strides, and the address of the elements.
#[cfg(gil_disabled)]
pub unsafe fn PyObject_GetBuffer(o: Ptr, b: *mut Buffer, flags: c_int) -> c_int {
    assert_eq!(flags, BUFFER_RECORDS_RO);
    unsafe {
        assert_eq!((*o).ty, &raw mut NdArray);
        let a = &*o.cast::<ArrayObject>();
        let (format, itemsize) = match (*a.descr).type_num {
            0 => (c"?", 1),
            2 => (c"B", 1),
            9 if (*a.descr).byteorder == b'>' => (c">q", 8),
            9 => (c"q", 8),
            12 => (c"d", 8),
            15 => (c"Zd", 16),
            23 => (c"e", 2),
            _ => {
                raise("ValueError"); // as for `datetime64`
                return -1;
            }
        };
        let nd = a.nd as usize;
        let copy = |p: *const isize| Box::into_raw(core::slice::from_raw_parts(p, nd).to_vec().into_boxed_slice()).cast::<isize>().cast_const();
        let items = |n: isize, &m: &isize| n.wrapping_mul(m);
        b.write(Buffer {
            data: a.data,
            owner: own(o),
            len: core::slice::from_raw_parts(a.dimensions, nd).iter().fold(itemsize, items),
            itemsize,
            readonly: 0,
            nd: a.nd,
            format: format.as_ptr(),
            shape: copy(a.dimensions),
            strides: copy(a.strides),
            rest: [null(); 2],
        });
        0
    }
}
#[cfg(gil_disabled)]
pub unsafe fn PyBuffer_Release(b: *mut Buffer) {
    unsafe {
        let b = &mut *b;
        if b.owner.is_null() {
            return;
        }
        for p in [b.shape, b.strides] {
            drop(Box::from_raw(core::ptr::slice_from_raw_parts_mut(p.cast_mut(), b.nd as usize)));
        }
        Py_DecRef(core::mem::replace(&mut b.owner, null_mut()));
    }
}
fn method(f: impl Fn(Ptr) -> Ptr + 'static) -> Attr {
    Rc::new(f)
}
pub unsafe fn PyCapsule_GetPointer(o: Ptr, _: *const c_char) -> *mut c_void {
    unsafe { attr(o, "pointer").map_or_else(|| raise("ValueError").cast(), |f| f(null_mut()).cast()) }
}

/// An object of `size` bytes, aligned to 8, uninitialised except for its head.
unsafe fn new(size: usize, ty: *mut Type) -> Ptr {
    unsafe {
        ALIVE.with_borrow_mut(|a| *a += 1);
        let p = alloc(Layout::from_size_align(size, 8).unwrap()).cast::<Object>();
        #[allow(unused_mut)]
        let mut head = head(1, ty);
        #[cfg(gil_disabled)]
        {
            head.owner = thread_id();
        }
        p.write(head);
        p
    }
}

pub unsafe fn str(text: &str) -> Ptr {
    unsafe { str_of(text, &raw mut PyUnicode_Type) }
}

/// Subclass instances keep their characters in a separate allocation. A zero follows the characters, as in CPython.
pub unsafe fn str_of(text: &str, ty: *mut Type) -> Ptr {
    unsafe {
        let n = text.chars().count();
        let max = text.chars().map(u32::from).max().unwrap_or(0);
        let kind = if max < 0x100 { 1 } else if max < 0x10000 { 2 } else { 4 };
        let compact = ty == &raw mut PyUnicode_Type;
        let head = if max < 0x80 { size_of::<Ascii>() } else { size_of::<Unicode>() };
        let o = new(if compact { head + (n + 1) * kind } else { size_of::<Legacy>() }, ty);
        let a = o.cast::<Ascii>();
        (&raw mut (*a).length).write(n as isize);
        (&raw mut (*a).hash).write(-1);
        let mut state = (kind as State) << STATE_KIND_SHIFT;
        state |= if max < 0x80 { STATE_ASCII } else { 0 };
        state |= if compact { STATE_COMPACT } else { 0 };
        #[cfg(not(py312))]
        {
            state |= STATE_READY;
            (&raw mut (*a).wstr).write(null());
        }
        (&raw mut (*a).state).write(state);
        #[cfg(gil_disabled)]
        (&raw mut (*a).interned).write(0);
        if max >= 0x80 || !compact {
            (&raw mut (*o.cast::<Unicode>()).utf8_length).write(0);
            (&raw mut (*o.cast::<Unicode>()).utf8).write(null());
        }
        let data = if compact {
            o.cast::<u8>().add(head)
        } else {
            let data = alloc(Layout::from_size_align(n * kind + 4, 4).unwrap());
            (&raw mut (*o.cast::<Legacy>()).data).write(data);
            data
        };
        for (i, c) in text.chars().chain(['\0']).enumerate() {
            match kind {
                1 => data.add(i).write(c as u32 as u8),
                2 => data.cast::<u16>().add(i).write(c as u32 as u16),
                _ => data.cast::<u32>().add(i).write(c as u32),
            }
        }
        o
    }
}

pub unsafe fn int(v: i128) -> Ptr {
    unsafe { int_of(v, &raw mut PyLong_Type) }
}
pub unsafe fn int_of(v: i128, ty: *mut Type) -> Ptr {
    unsafe {
        let mut digits = vec![];
        let mut a = v.unsigned_abs();
        while a > 0 {
            digits.push((a & ((1 << 30) - 1)) as u32);
            a >>= 30;
        }
        // zero has no digit that may be read: that is so in 3.11
        let o = new(offset_of!(Long, digit) + 4 * digits.len(), ty);
        let n = digits.len() as isize;
        let tag = if cfg!(py312) {
            n << 3 | if v == 0 { 1 } else if v < 0 { 2 } else { 0 }
        } else {
            n * v.signum() as isize
        };
        (&raw mut (*o.cast::<Long>()).tag).write(tag);
        o.cast::<u8>().add(offset_of!(Long, digit)).cast::<u32>().copy_from(digits.as_ptr(), digits.len());
        o
    }
}

pub unsafe fn float(v: f64) -> Ptr {
    unsafe {
        let o = new(size_of::<Float>(), &raw mut PyFloat_Type);
        (&raw mut (*o.cast::<Float>()).value).write(v);
        o
    }
}

/// Takes over the references in `items`, like the other containers.
pub unsafe fn list(items: &[Ptr]) -> Ptr {
    unsafe { list_of(items, &raw mut PyList_Type) }
}
pub unsafe fn list_of(items: &[Ptr], ty: *mut Type) -> Ptr {
    unsafe {
        let o = new(size_of::<FullList>(), ty).cast::<ListObject>();
        (&raw mut (*o).ob.size).write(items.len() as isize);
        (&raw mut (*o).items).write(Box::leak(items.to_vec().into_boxed_slice()).as_mut_ptr());
        (&raw mut (*o.cast::<FullList>()).allocated).write(items.len());
        o.cast()
    }
}

/// What other threads do while `dumps` waits for a lock.
#[cfg(gil_disabled)]
fn other_threads() {
    let f = ON_WAIT.with_borrow(Clone::clone);
    if let Some(f) = f {
        f();
    }
}
#[cfg(gil_disabled)]
thread_local! {
    /// The sections of this thread and what they lock, from the outside to the inside.
    static SECTIONS: RefCell<Vec<(*mut Section, Ptr)>> = const { RefCell::new(Vec::new()) };
}
#[cfg(gil_disabled)]
pub fn sections() -> usize {
    SECTIONS.with_borrow(Vec::len)
}
#[cfg(gil_disabled)]
pub unsafe fn PyCriticalSection_Begin(c: *mut Section, o: Ptr) {
    unsafe {
        other_threads(); // while it waits
        assert!(alive_count(o), "a container that is gone");
        c.write(core::mem::zeroed());
        SECTIONS.with_borrow_mut(|s| s.push((c, o)));
    }
}
/// CPython unlocks the object, so it has to be there, and then begins the next section again.
#[cfg(gil_disabled)]
pub unsafe fn PyCriticalSection_End(c: *mut Section) {
    let (last, o) = SECTIONS.with_borrow_mut(|s| s.pop().expect("a section"));
    assert_eq!(last, c, "not the section that was begun last");
    unsafe {
        assert!(alive_count(o), "a container that is gone");
        drop(c.read());
    }
    other_threads();
}
#[cfg(gil_disabled)]
unsafe fn alive_count(o: Ptr) -> bool {
    unsafe { !(*(&raw const (*o).ty)).is_null() }
}

/// `list.clear()`: frees the items and their array.
pub unsafe fn list_clear(o: Ptr) {
    unsafe {
        let l = o.cast::<ListObject>();
        let (items, n) = ((*l).items, (*l).ob.size as usize);
        (*l).ob.size = 0;
        (*l).items = null();
        if !items.is_null() {
            let items = Box::from_raw(core::ptr::slice_from_raw_parts_mut(items.cast_mut(), (*o.cast::<FullList>()).allocated));
            items[..n].iter().filter(|i| !i.is_null()).for_each(|&i| Py_DecRef(i));
        }
    }
}

/// `list.append(item)`. Takes over the reference.
pub unsafe fn list_push(o: Ptr, item: Ptr) {
    unsafe {
        let l = o.cast::<ListObject>();
        let (items, n) = ((*l).items, (*l).ob.size as usize);
        let mut all = Vec::with_capacity(n + 1);
        if !items.is_null() {
            let old = Box::from_raw(core::ptr::slice_from_raw_parts_mut(items.cast_mut(), (*o.cast::<FullList>()).allocated));
            all.extend_from_slice(&old[..n]);
        }
        all.push(item);
        (*o.cast::<FullList>()).allocated = n + 1;
        (*l).items = Box::leak(all.into_boxed_slice()).as_mut_ptr();
        (*l).ob.size += 1;
    }
}

/// `del list[n:]`, keeping the array.
pub unsafe fn list_truncate(o: Ptr, n: usize) {
    unsafe {
        let l = o.cast::<ListObject>();
        while (*l).ob.size as usize > n {
            (*l).ob.size -= 1;
            Py_DecRef(*(*l).items.add((*l).ob.size as usize));
        }
    }
}

pub unsafe fn tuple(items: &[Ptr]) -> Ptr {
    unsafe {
        let head = offset_of!(TupleObject, items);
        let o = new(head + size_of::<Ptr>() * items.len(), &raw mut PyTuple_Type);
        (&raw mut (*o.cast::<Var>()).size).write(items.len() as isize);
        o.cast::<u8>().add(head).cast::<Ptr>().copy_from(items.as_ptr(), items.len());
        o
    }
}

pub unsafe fn dict(entries: &[(Ptr, Ptr)]) -> Ptr {
    unsafe { dict_of(entries, &raw mut PyDict_Type) }
}
pub unsafe fn dict_of(entries: &[(Ptr, Ptr)], ty: *mut Type) -> Ptr {
    unsafe {
        let o = new(size_of::<FullDict>(), ty).cast::<FullDict>();
        let (keys, all) = dict_table(entries);
        (&raw mut (*o).head.used).write(entries.len() as isize);
        (&raw mut (*o).head.tag).write(0);
        (&raw mut (*o).head.keys).write(keys);
        (&raw mut (*o).head.values).write(separate_values(entries));
        (&raw mut (*o).entries).write(all);
        o.cast()
    }
}

/// Replaces the contents, freeing the old ones.
pub unsafe fn dict_set(o: Ptr, entries: &[(Ptr, Ptr)]) {
    unsafe {
        let d = o.cast::<FullDict>();
        let (keys, all) = dict_table(entries);
        let old_keys = core::mem::replace(&mut (*d).head.keys, keys);
        let old = core::mem::replace(&mut (*d).entries, all);
        (*d).head.used = entries.len() as isize;
        free_values(core::mem::replace(&mut (*d).head.values, separate_values(entries)));
        free_table(old_keys);
        for (k, v) in old.into_iter().filter(|e| !e.0.is_null()) {
            Py_DecRef(k);
            Py_DecRef(v);
        }
    }
}

pub unsafe fn instance(ty: *mut Type, attrs: &[(&'static str, Attr)]) -> Ptr {
    unsafe {
        let o = new(size_of::<Instance>(), ty);
        (&raw mut (*o.cast::<Instance>()).attrs).write(RefCell::new(attrs.to_vec()));
        let is_field = ty == &raw mut FieldType;
        (*o.cast::<Instance>()).slot = if is_field { (attrs[0].1)(null_mut()) } else { null_mut() };
        o
    }
}
/// An object that nothing knows; calling it runs `f`.
pub unsafe fn function(f: impl Fn(Ptr) -> Ptr + 'static) -> Ptr {
    unsafe { instance(&raw mut OtherType, &[("()", Rc::new(f))]) }
}
pub unsafe fn other() -> Ptr {
    unsafe { instance(&raw mut OtherType, &[]) }
}

pub unsafe fn date(data: [u8; 4]) -> Ptr {
    unsafe {
        let o = new(size_of::<DateObject>(), &raw mut DateType);
        (&raw mut (*o.cast::<DateObject>()).data).write(data);
        o
    }
}
pub unsafe fn time(data: [u8; 6], has_tz: bool) -> Ptr {
    unsafe {
        let o = new(size_of::<TimeObject>(), &raw mut TimeType);
        (&raw mut (*o.cast::<TimeObject>()).data).write(data);
        (&raw mut (*o.cast::<TimeObject>()).has_tz).write(has_tz as _);
        o
    }
}
const NAIVE: usize = offset_of!(DateTimeObject, tz);
/// Takes over the reference to `tz`. Without one, the object ends before the field.
pub unsafe fn datetime(data: [u8; 10], tz: Ptr) -> Ptr {
    unsafe {
        let o = new(if tz.is_null() { NAIVE } else { size_of::<DateTimeObject>() }, &raw mut DateTimeType);
        let d = o.cast::<DateTimeObject>();
        (&raw mut (*d).data).write(data);
        (&raw mut (*d).has_tz).write(!tz.is_null() as _);
        if !tz.is_null() {
            (&raw mut (*d).tz).write(tz);
        }
        o
    }
}
pub unsafe fn delta(days: i32, seconds: i32) -> Ptr {
    unsafe {
        let o = new(size_of::<DeltaObject>(), &raw mut DeltaType);
        (&raw mut (*o.cast::<DeltaObject>()).days).write(days);
        (&raw mut (*o.cast::<DeltaObject>()).seconds).write(seconds);
        o
    }
}

#[cfg(not(gil_disabled))]
pub unsafe fn Py_IncRef(o: Ptr) {
    unsafe { (*o).refcnt += ((*o).refcnt < IMMORTAL) as isize }
}
#[cfg(gil_disabled)]
pub unsafe fn Py_IncRef(o: Ptr) {
    unsafe {
        let (local, shared, mine) = counts(o);
        match local.load(Ordering::Relaxed) {
            IMMORTAL_LOCAL => {}
            n if mine => local.store(n + 1, Ordering::Relaxed),
            _ => _ = shared.fetch_add(1 << SHARED_SHIFT, Ordering::SeqCst),
        }
    }
}
/// The count of the owner, that of the others, and whether this thread is the owner.
#[cfg(gil_disabled)]
unsafe fn counts<'a>(o: Ptr) -> (&'a AtomicU32, &'a AtomicIsize, bool) {
    unsafe {
        let owner = AtomicUsize::from_ptr(&raw mut (*o).owner).load(Ordering::Relaxed);
        let local = AtomicU32::from_ptr(&raw mut (*o).local);
        (local, AtomicIsize::from_ptr(&raw mut (*o).shared), owner == thread_id())
    }
}
/// Gives up a reference. Returns whether it was the last one.
#[cfg(not(gil_disabled))]
unsafe fn last(o: Ptr) -> bool {
    unsafe {
        (*o).refcnt -= ((*o).refcnt < IMMORTAL) as isize;
        (*o).refcnt <= 0
    }
}
/// The same. In CPython the owner adds up the counts. Here everybody does, as the owner may have been the thread of another
/// test. So two threads must not give up the last two references at the same time.
#[cfg(gil_disabled)]
unsafe fn last(o: Ptr) -> bool {
    unsafe {
        let (local, shared, mine) = counts(o);
        match local.load(Ordering::Relaxed) {
            IMMORTAL_LOCAL => return false,
            n if mine => local.store(n - 1, Ordering::Relaxed),
            _ => _ = shared.fetch_sub(1 << SHARED_SHIFT, Ordering::SeqCst),
        }
        local.load(Ordering::Relaxed) as isize + (shared.load(Ordering::SeqCst) >> SHARED_SHIFT) == 0
    }
}

pub unsafe fn Py_DecRef(o: Ptr) {
    assert!(!std::thread::panicking(), "can run Python code, and is called during a panic");
    unsafe {
        if !last(o) {
            return;
        }
        let t = (*o).ty;
        let flags = (*t).flags;
        let size = if flags == FLAG_STR {
            if let Some(u) = utf8_of(o)
                && !(*u).utf8.is_null()
            {
                let n = (*u).utf8_length as usize + 1;
                dealloc((*u).utf8.cast_mut(), Layout::from_size_align(n, 1).unwrap());
            }
            let (s, n) = ((*o.cast::<Ascii>()).state, (*o.cast::<Ascii>()).length as usize);
            let kind = (s >> STATE_KIND_SHIFT & STATE_KIND_MASK) as usize;
            let n = n * kind;
            if s & STATE_COMPACT == 0 {
                let data = (*o.cast::<Legacy>()).data.cast_mut();
                dealloc(data, Layout::from_size_align(n + 4, 4).unwrap());
                size_of::<Legacy>()
            } else {
                n + kind + if s & STATE_ASCII != 0 { size_of::<Ascii>() } else { size_of::<Unicode>() }
            }
        } else if flags == FLAG_LONG {
            let tag = (*o.cast::<Long>()).tag;
            offset_of!(Long, digit) + 4 * if cfg!(py312) { tag as usize >> 3 } else { tag.unsigned_abs() }
        } else if t == &raw mut PyFloat_Type {
            size_of::<Float>()
        } else if flags == FLAG_LIST {
            list_clear(o);
            size_of::<FullList>()
        } else if t == &raw mut PyTuple_Type {
            let n = (*o.cast::<Var>()).size as usize;
            let head = offset_of!(TupleObject, items);
            for i in 0..n {
                Py_DecRef(*o.cast::<u8>().add(head).cast::<Ptr>().add(i));
            }
            head + size_of::<Ptr>() * n
        } else if flags == FLAG_DICT {
            dict_set(o, &[]);
            free_table((*o.cast::<DictObject>()).keys);
            core::ptr::drop_in_place(&raw mut (*o.cast::<FullDict>()).entries);
            size_of::<FullDict>()
        } else if t == &raw mut PyBytes_Type {
            offset_of!(BytesObject, data) + (*o.cast::<Var>()).size as usize + 1
        } else if t == &raw mut DateType {
            size_of::<DateObject>()
        } else if t == &raw mut TimeType {
            size_of::<TimeObject>()
        } else if t == &raw mut DeltaType {
            size_of::<DeltaObject>()
        } else if t == &raw mut DateTimeType {
            let d = o.cast::<DateTimeObject>();
            if (*d).has_tz != 0 {
                Py_DecRef((*d).tz);
                size_of::<DateTimeObject>()
            } else {
                NAIVE
            }
        } else if t == &raw mut NdArray {
            array_empty(o);
            size_of::<FullArray>()
        } else if t == &raw mut DtypeType {
            core::ptr::drop_in_place(&raw mut (*o.cast::<FullDescr>()).text);
            size_of::<FullDescr>()
        } else if CStr::from_ptr((*t).name).to_bytes().starts_with(b"numpy.") {
            (*t).basicsize as usize
        } else if t == &raw mut ExceptionType {
            let e = o.cast::<Exception>();
            if !(*e).cause.is_null() {
                Py_DecRef((*e).cause);
            }
            core::ptr::drop_in_place(&raw mut (*e).text);
            size_of::<Exception>()
        } else {
            Py_IncRef(o); // alive for its finaliser
            if let Some(f) = attr(o, "__del__") {
                Py_DecRef(f(null_mut()));
            }
            core::ptr::drop_in_place(&raw mut (*o.cast::<Instance>()).attrs);
            size_of::<Instance>()
        };
        ALIVE.with_borrow_mut(|a| *a -= 1);
        dealloc(o.cast(), Layout::from_size_align(size, 8).unwrap());
    }
}

unsafe fn attr(o: Ptr, name: &str) -> Option<Attr> {
    unsafe {
        let t = (*o).ty;
        let known = [&raw mut OtherType, &raw mut FieldType, &raw mut FragmentType, &raw mut UuidType, &raw mut EnumType, &raw mut DataclassType];
        if !known.contains(&t) {
            return None;
        }
        let attrs = (*o.cast::<Instance>()).attrs.borrow();
        attrs.iter().find(|a| a.0 == name).map(|a| a.1.clone())
    }
}
unsafe fn text(o: Ptr) -> String {
    unsafe {
        let a = o.cast::<Ascii>();
        let (state, n) = ((*a).state, (*a).length as usize);
        let data = if state & STATE_COMPACT == 0 {
            (*o.cast::<Legacy>()).data
        } else if state & STATE_ASCII != 0 {
            a.add(1).cast::<u8>()
        } else {
            o.cast::<Unicode>().add(1).cast()
        };
        (0..n)
            .map(|i| match state >> STATE_KIND_SHIFT & STATE_KIND_MASK {
                1 => char::from(data.add(i).read()),
                2 => char::from_u32(data.cast::<u16>().add(i).read() as u32).unwrap(),
                _ => char::from_u32(data.cast::<u32>().add(i).read()).unwrap(),
            })
            .collect()
    }
}

pub unsafe fn PyDict_Next(d: Ptr, pos: *mut isize, k: *mut Ptr, v: *mut Ptr) -> c_int {
    unsafe {
        let entries = &(*d.cast::<FullDict>()).entries;
        loop {
            let Some(e) = entries.get(*pos as usize) else { return 0 };
            *pos += 1;
            if !e.0.is_null() {
                (*k, *v) = *e;
                return 1;
            }
        }
    }
}
/// Keys that are instances have their `__eq__` called first, as if their hash collided.
pub unsafe fn PyDict_Contains(d: Ptr, key: Ptr) -> c_int {
    unsafe {
        let keys: Vec<Ptr> = (*d.cast::<FullDict>()).entries.iter().map(|e| e.0).filter(|k| !k.is_null()).collect();
        for k in keys {
            if (*k).ty == &raw mut PyUnicode_Type {
                if text(k) == text(key) {
                    return 1;
                }
            } else if let Some(f) = attr(k, "__eq__") {
                let r = f(key);
                if r.is_null() {
                    return -1;
                }
                Py_DecRef(r);
            }
        }
        0
    }
}

pub unsafe fn PyObject_GetAttr(o: Ptr, name: Ptr) -> Ptr {
    unsafe {
        if o == (&raw mut FieldType).cast() && text(name) == "_field_type" {
            return &raw mut FieldMember.ob;
        }
        call_method(o, name, null_mut())
    }
}
#[cfg(py313)]
pub unsafe fn PyObject_GetOptionalAttr(o: Ptr, name: Ptr, v: *mut Ptr) -> c_int {
    unsafe { optional_attr(o, name, v) }
}
#[cfg(not(py313))]
pub unsafe fn _PyObject_LookupAttr(o: Ptr, name: Ptr, v: *mut Ptr) -> c_int {
    unsafe { optional_attr(o, name, v) }
}
unsafe fn optional_attr(o: Ptr, name: Ptr, v: *mut Ptr) -> c_int {
    unsafe {
        *v = attr(o, &text(name)).map_or(null_mut(), |f| f(null_mut()));
        !(*v).is_null() as c_int
    }
}
pub unsafe fn has_attr(o: Ptr, name: Ptr) -> c_int {
    unsafe { attr(o, &text(name)).is_some() as c_int }
}
pub unsafe fn call_method(o: Ptr, name: Ptr, a: Ptr) -> Ptr {
    unsafe {
        match (&raw mut NdArray == (*o).ty, &*text(name)) {
            (true, "dtype") => return own((*o.cast::<ArrayObject>()).descr.cast()),
            (true, "__array_struct__") => return array_struct(o),
            #[cfg(gil_disabled)]
            (true, "flags") => {
                let contiguous = (*o.cast::<ArrayObject>()).flags & 1 != 0;
                let flag = move |_| own(if contiguous { &raw mut _Py_TrueStruct } else { &raw mut _Py_FalseStruct });
                return instance(&raw mut OtherType, &[("c_contiguous", method(flag))]);
            }
            (true, "view") => {
                assert_eq!(text(a), "i8");
                let (a, size) = (&*o.cast::<ArrayObject>(), (*o.cast::<FullArray>()).size);
                if (*a.descr).type_num != 21 {
                    return raise("ValueError"); // as for elements of another size, in an array with gaps
                }
                let numbers = |p| core::slice::from_raw_parts(p, a.nd as usize);
                let bytes: &[u8] = if size == 0 { &[] } else { core::slice::from_raw_parts(a.data, size) };
                return array(numbers(a.dimensions), numbers(a.strides), descr("<i8", 9), bytes);
            }
            _ => {}
        }
        if (*o).ty == &raw mut DtypeType && text(name) == "str" {
            let r = str(&(*o.cast::<FullDescr>()).text);
            if let Some(f) = ON_DTYPE.with_borrow(Option::clone) {
                f();
            }
            return r;
        }
        match attr(o, &text(name)) {
            Some(f) => f(a),
            None => raise("AttributeError"),
        }
    }
}
pub unsafe fn call(f: Ptr, a: Ptr) -> Ptr {
    unsafe {
        match attr(f, "()") {
            Some(f) => f(a),
            None => raise("not callable"),
        }
    }
}
pub unsafe fn PyType_IsSubtype(a: *mut Type, b: *mut Type) -> c_int {
    (a == b) as c_int
}

/// A dict that shares its keys, see `is_split`.
pub unsafe fn attributes() -> Ptr {
    unsafe { dict(&["a", "b", "c", "d", "e"].map(|k| (str(k), int(1)))) }
}
fn object(t: *mut Type) -> Attr {
    Rc::new(move |_| t.cast())
}
pub unsafe fn PyImport_ImportModule(name: *const c_char) -> Ptr {
    unsafe {
        let encode_error = object(&raw mut ExceptionType);
        match CStr::from_ptr(name).to_str().unwrap() {
            "braced._braced" => instance(
                &raw mut OtherType,
                &[
                    ("JSONEncodeError", encode_error),
                    ("Fragment", object(&raw mut FragmentType)),
                    ("fast_objects", Rc::new(|_| tuple(&FAST.with_borrow(|f| f.iter().map(|s| str(s)).collect::<Vec<_>>())))),
                    ("layouts_allowed", Rc::new(|_| &raw mut _Py_TrueStruct)),
                    ("__dict__", Rc::new(|_| dict(&[(str("a"), str("b")), (str("c"), int(1))]))),
                    ("__spec__", Rc::new(|_| instance(&raw mut OtherType, &[("__dict__", Rc::new(|_| attributes()))]))),
                ],
            ),
            // the marker can be any object
            "dataclasses" => instance(&raw mut OtherType, &[("_FIELD", object(&raw mut NoneType)), ("Field", object(&raw mut FieldType))]),
            _ => raise("ImportError"),
        }
    }
}
pub unsafe fn PyImport_GetModule(name: Ptr) -> Ptr {
    unsafe {
        match &*text(name) {
            "_datetime" => instance(&raw mut OtherType, &[("datetime_CAPI", method(|_| datetime_capi()))]),
            "uuid" => instance(&raw mut OtherType, &[("UUID", object(&raw mut UuidType))]),
            "enum" => instance(&raw mut OtherType, &[("EnumMeta", object(&raw mut EnumMeta))]),
            #[cfg(gil_disabled)]
            "numpy" => match NUMPY_VERSION.get() {
                None => null_mut(),
                Some("not a string") => instance(&raw mut OtherType, &[("__version__", method(|_| int(2)))]),
                Some(v) => instance(&raw mut OtherType, &[("__version__", method(move |_| str(v)))]),
            },
            _ => null_mut(),
        }
    }
}
unsafe fn datetime_capi() -> Ptr {
    struct Api(#[allow(dead_code)] DateTimeApi);
    // SAFETY: never written.
    unsafe impl Sync for Api {}
    static API: Api = Api(DateTimeApi {
        date: (&raw mut DateType).cast(),
        datetime: (&raw mut DateTimeType).cast(),
        time: (&raw mut TimeType).cast(),
        delta: (&raw mut DeltaType).cast(),
        tzinfo: null_mut(),
        utc: &raw mut Utc,
    });
    unsafe { instance(&raw mut OtherType, &[("pointer", method(|_| (&raw const API).cast_mut().cast()))]) }
}

thread_local! {
    // at depth 0 with the limit 1000
    static THREAD: UnsafeCell<ThreadState> =
        const { UnsafeCell::new(ThreadState { before: [null(); 3], flags: [0; 2], recursion: 1000 }) };
    /// `sys.getrecursionlimit()`
    pub static RECURSION_LIMIT: Cell<c_int> = const { Cell::new(1000) };
    /// Called when `Py_EnterRecursiveCall` fails, as if making the exception had started the garbage collector.
    pub static ON_RECURSION_ERROR: RefCell<Option<Rc<dyn Fn()>>> = const { RefCell::new(None) };
    /// Called at the start of every `Py_EnterRecursiveCall`, with the depth before it.
    pub static ON_RECURSION_CALL: RefCell<Option<Rc<dyn Fn(c_int)>>> = const { RefCell::new(None) };
}
/// Sets the depth of Python code in the thread, from which `Py_EnterRecursiveCall` counts.
pub fn set_recursion_depth(depth: c_int) {
    // As CPython 3.11, which counts what is left of the limit.
    THREAD.with(|t| unsafe { (*t.get()).recursion = RECURSION_LIMIT.get() - depth });
}
/// `sys.setrecursionlimit`, which keeps the depth.
pub fn set_recursion_limit(limit: c_int) {
    let depth = recursion_depth();
    RECURSION_LIMIT.set(limit);
    set_recursion_depth(depth);
}
pub fn recursion_depth() -> c_int {
    RECURSION_LIMIT.get() - THREAD.with(|t| unsafe { (*t.get()).recursion })
}
#[cfg(not(py312))]
pub unsafe fn PyThreadState_Get() -> *mut ThreadState {
    THREAD.with(UnsafeCell::get)
}
/// As in CPython 3.11; since 3.12 nothing happens here that could run Python code.
pub unsafe fn Py_EnterRecursiveCall(_: *const c_char) -> c_int {
    if let Some(f) = ON_RECURSION_CALL.with_borrow(Option::clone) {
        f(recursion_depth())
    }
    let depth = recursion_depth() + 1;
    if depth > RECURSION_LIMIT.get() && cfg!(not(py312)) {
        if let Some(f) = ON_RECURSION_ERROR.with_borrow(Option::clone) {
            f()
        }
        raise("maximum recursion depth exceeded in braced.dumps");
        return -1;
    }
    set_recursion_depth(depth);
    0
}
pub unsafe fn Py_LeaveRecursiveCall() {
    set_recursion_depth(recursion_depth() - 1);
}

thread_local! {
    /// How many more objects `PyBytes_FromStringAndSize` can make without contents, if limited, and whether it can
    /// make others after the next failure.
    pub static BYTES_LEFT: Cell<Option<(usize, bool)>> = const { Cell::new(None) };
    /// Called when an allocation fails and the garbage collector is on, as if making the exception had started it.
    pub static ON_NO_MEMORY: RefCell<Option<Rc<dyn Fn()>>> = const { RefCell::new(None) };
    /// `gc.isenabled()`
    pub static COLLECTOR: Cell<bool> = const { Cell::new(true) };
}
#[cfg(not(py312))]
pub unsafe fn PyGC_Disable() -> c_int {
    assert!(ERROR.get().is_null(), "an exception is set, which `attempt` would clear");
    COLLECTOR.replace(false) as c_int
}
#[cfg(not(py312))]
pub unsafe fn PyGC_Enable() -> c_int {
    COLLECTOR.replace(true) as c_int
}
/// As in CPython 3.11; since 3.12 making an exception runs no Python code.
fn no_memory() {
    if cfg!(not(py312)) && COLLECTOR.get() {
        if let Some(f) = ON_NO_MEMORY.with_borrow(Option::clone) {
            f()
        }
    }
    raise("MemoryError");
}

pub unsafe fn PyBytes_FromStringAndSize(p: *const c_char, n: isize) -> Ptr {
    if p.is_null() {
        match BYTES_LEFT.get() {
            Some((0, once)) => {
                BYTES_LEFT.set(if once { None } else { Some((0, false)) });
                no_memory();
                return null_mut();
            }
            Some((n, once)) => BYTES_LEFT.set(Some((n - 1, once))),
            None => {}
        }
    }
    unsafe {
        let o = new(offset_of!(BytesObject, data) + n as usize + 1, &raw mut PyBytes_Type);
        (&raw mut (*o.cast::<Var>()).size).write(n);
        if !p.is_null() {
            PyBytes_AsString(o).copy_from(p, n as usize);
        }
        o
    }
}
pub unsafe fn _PyBytes_Resize(o: *mut Ptr, n: isize) -> c_int {
    unsafe {
        assert_eq!(count(*o), 1);
        let new = PyBytes_FromStringAndSize(null(), n);
        if new.is_null() {
            Py_DecRef(*o);
            *o = new;
            return -1;
        }
        let keep = n.min((*(*o).cast::<Var>()).size) as usize;
        PyBytes_AsString(new).cast::<core::mem::MaybeUninit<u8>>().copy_from(PyBytes_AsString(*o).cast(), keep);
        Py_DecRef(*o);
        *o = new;
        0
    }
}
pub unsafe fn PyBytes_AsString(o: Ptr) -> *mut c_char {
    unsafe { o.cast::<u8>().add(offset_of!(BytesObject, data)).cast() }
}
pub unsafe fn bytes<'a>(o: Ptr) -> &'a [u8] {
    unsafe { core::slice::from_raw_parts(PyBytes_AsString(o).cast(), (*o.cast::<Var>()).size as usize) }
}
pub unsafe fn PyUnicode_FromStringAndSize(p: *const c_char, n: isize) -> Ptr {
    unsafe { str(core::str::from_utf8(core::slice::from_raw_parts(p.cast(), n as usize)).unwrap()) }
}
pub unsafe fn PyUnicode_InternFromString(p: *const c_char) -> Ptr {
    unsafe { str(CStr::from_ptr(p).to_str().unwrap()) }
}
#[cfg(not(py312))]
pub unsafe fn PyUnicode_GetLength(o: Ptr) -> isize {
    unsafe {
        if (*o.cast::<Ascii>()).state & STATE_READY == 0 {
            no_memory(); // for the characters of a string made by the old API
            return -1;
        }
        (*o.cast::<Ascii>()).length
    }
}
pub unsafe fn PyLong_FromLongLong(v: i64) -> Ptr {
    unsafe { int(v as i128) }
}

pub unsafe fn PyErr_NoMemory() -> Ptr {
    raise("MemoryError")
}
pub unsafe fn PyErr_Occurred() -> Ptr {
    ERROR.get()
}
/// Asked about `MemoryError` only.
pub unsafe fn PyErr_ExceptionMatches(_: Ptr) -> c_int {
    unsafe { ((*ERROR.get().cast::<Exception>()).text == "MemoryError") as c_int }
}
pub unsafe fn PyErr_Clear() {
    let e = ERROR.take();
    if !e.is_null() {
        unsafe { Py_DecRef(e) };
    }
}
pub unsafe fn PyErr_SetObject(_: Ptr, v: Ptr) {
    raise(&unsafe { text(v) });
}
pub unsafe fn take_raised() -> Ptr {
    ERROR.take()
}
pub unsafe fn set_raised(e: Ptr) {
    unsafe { PyErr_Clear() };
    ERROR.set(e);
}
pub unsafe fn PyException_SetCause(e: Ptr, cause: Ptr) {
    unsafe { (*e.cast::<Exception>()).cause = cause };
}
pub unsafe fn PyModule_New(_: *const c_char) -> Ptr {
    unsafe { other() }
}
pub unsafe fn PyObject_SetAttrString(_: Ptr, _: *const c_char, v: Ptr) -> c_int {
    unsafe { assert_eq!((*v).ty, &raw mut PyBool_Type) };
    0
}
pub unsafe fn PyModuleDef_Init(def: *mut ModuleDef) -> Ptr {
    def.cast()
}
pub enum Interpreter {}
pub unsafe fn PyInterpreterState_Get() -> *mut Interpreter {
    if SUBINTERPRETER.get() { core::ptr::dangling_mut::<u8>().cast() } else { null_mut() }
}
static FINALIZING: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
pub unsafe fn Py_IsFinalizing() -> c_int {
    FINALIZING.load(std::sync::atomic::Ordering::Acquire) as c_int
}
pub fn PyThread_get_thread_ident() -> core::ffi::c_ulong {
    static NEXT: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(1);
    thread_local!(static MINE: u32 = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed));
    MINE.with(|&n| 4096 * core::ffi::c_ulong::from(n))
}
pub unsafe fn PyInterpreterState_Main() -> *mut Interpreter {
    null_mut()
}

/// The dict of the interpreter: one entry.
static INTERPRETER_DICT: std::sync::atomic::AtomicPtr<Object> = std::sync::atomic::AtomicPtr::new(null_mut());
pub unsafe fn PyInterpreterState_GetDict(_: *mut Interpreter) -> Ptr {
    (&raw const INTERPRETER_DICT).cast_mut().cast()
}
pub unsafe fn PyCapsule_New(p: *mut c_void, _: *const c_char, f: Option<unsafe extern "C" fn(Ptr)>) -> Ptr {
    let capsule = Rc::new(Cell::new(null_mut()));
    let this = capsule.clone();
    let destructor: Attr = Rc::new(move |_| unsafe {
        f.unwrap()(this.get());
        own(&raw mut _Py_NoneStruct)
    });
    let o = unsafe { instance(&raw mut OtherType, &[("pointer", method(move |_| p.cast())), ("__del__", destructor)]) };
    capsule.set(o);
    o
}
pub unsafe fn PyDict_SetItemString(_: Ptr, _: *const c_char, v: Ptr) -> c_int {
    let old = INTERPRETER_DICT.swap(unsafe { own(v) }, std::sync::atomic::Ordering::AcqRel);
    assert!(old.is_null(), "registered twice");
    0
}
#[cfg(gil_disabled)]
pub unsafe fn PyEval_SaveThread() -> *mut ThreadState {
    null_mut()
}
#[cfg(gil_disabled)]
pub unsafe fn PyEval_RestoreThread(_: *mut ThreadState) {}
static AT_EXIT: std::sync::Mutex<Option<extern "C" fn()>> = std::sync::Mutex::new(None);
pub unsafe fn Py_AtExit(f: Option<extern "C" fn()>) -> c_int {
    assert!(AT_EXIT.lock().unwrap().is_none(), "registered twice");
    *AT_EXIT.lock().unwrap() = f;
    0
}
/// The part in which finalizers can still call `dumps`.
pub unsafe fn clear_interpreter_dict() {
    FINALIZING.store(true, std::sync::atomic::Ordering::Release);
    unsafe { free_exit_capsule() }
    FINALIZING.store(false, std::sync::atomic::Ordering::Release);
}
pub unsafe fn end_interpreter() {
    unsafe { clear_interpreter_dict() }
    let f = AT_EXIT.lock().unwrap().take();
    f.unwrap()();
}
/// What Python code can do that has found the dict, also `at_the_end` of the interpreter.
pub unsafe fn take_out_exit_capsule(at_the_end: bool) {
    FINALIZING.store(at_the_end, std::sync::atomic::Ordering::Release);
    unsafe { free_exit_capsule() }
    FINALIZING.store(false, std::sync::atomic::Ordering::Release);
}
unsafe fn free_exit_capsule() {
    let capsule = INTERPRETER_DICT.swap(null_mut(), std::sync::atomic::Ordering::AcqRel);
    if !capsule.is_null() {
        unsafe { Py_DecRef(capsule) }
    }
}
unsafe fn own(o: Ptr) -> Ptr {
    unsafe { Py_IncRef(o) };
    o
}

/// Where a string has its UTF-8 form, if it has room for one.
unsafe fn utf8_of(o: Ptr) -> Option<*mut Unicode> {
    unsafe {
        let s = (*o.cast::<Ascii>()).state;
        (s & STATE_COMPACT == 0 || s & STATE_ASCII == 0).then_some(o.cast())
    }
}
pub unsafe fn has_utf8(o: Ptr) -> bool {
    unsafe { utf8_of(o).is_some_and(|u| !(*u).utf8.is_null()) }
}
/// Runs `ON_CACHE`, as if the garbage collector had started, and fails if that returns false.
pub unsafe fn PyUnicode_AsUTF8AndSize(o: Ptr, _: *mut isize) -> *const c_char {
    let hook = ON_CACHE.with_borrow(Option::clone);
    unsafe {
        if hook.is_some_and(|f| !f()) {
            raise("UnicodeEncodeError");
            return null();
        }
        let u = utf8_of(o).expect("asked for nothing else");
        if (*u).utf8.is_null() {
            let s = text(o);
            let p = alloc(Layout::from_size_align(s.len() + 1, 1).unwrap());
            p.copy_from_nonoverlapping(s.as_ptr(), s.len());
            p.add(s.len()).write(0);
            (&raw mut (*u).utf8_length).write(s.len() as isize);
            (&raw mut (*u).utf8).write(p);
        }
        (*u).utf8.cast()
    }
}
