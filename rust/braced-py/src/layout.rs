//! CPython object layouts, as far as this crate reads them. `cfg(gil_disabled)`: those of builds without the GIL, for 64-bit systems.
//!
//! Nothing here is trusted: build.rs has the C compiler evaluate the same offsets from the real
//! headers, and the assertions at the end compare them, so a wrong layout does not compile.
//! `object::self_check` reads real objects through them when the module is imported.
use core::ffi::{c_char, c_int, c_ulong, c_void};

#[cfg(not(gil_disabled))]
#[repr(C)]
pub struct Object {
    pub refcnt: isize,
    pub ty: *mut Type,
}
/// See `object/biased.rs` for the counts.
#[cfg(gil_disabled)]
#[repr(C)]
pub struct Object {
    /// The thread that the object belongs to, or 0.
    pub owner: usize,
    pub flags: u16,
    pub mutex: u8,
    pub gc_bits: u8,
    pub local: u32,
    /// The count is above the two lowest bits, which say who adds up the counts.
    pub shared: isize,
    pub ty: *mut Type,
}
impl Object {
    /// The head of an object that is not on the heap, like `PyObject_HEAD_INIT`.
    #[cfg(not(gil_disabled))]
    pub const fn fixed(ty: *mut Type) -> Self {
        Object { refcnt: 1, ty }
    }
    #[cfg(gil_disabled)]
    pub const fn fixed(ty: *mut Type) -> Self {
        Object { owner: 0, flags: STATICALLY_ALLOCATED, mutex: 0, gc_bits: 0, local: IMMORTAL_LOCAL, shared: 0, ty }
    }
}
/// `Object::local` of an object that lives as long as the interpreter.
pub const IMMORTAL_LOCAL: u32 = u32::MAX;
/// In `Object::flags`.
pub const STATICALLY_ALLOCATED: u16 = 4;
/// Where the count in `Object::shared` begins.
pub const SHARED_SHIFT: u32 = 2;
#[repr(C)]
pub struct Var {
    pub ob: Object,
    pub size: isize,
}
/// Only the beginning; only used behind pointers.
#[repr(C)]
pub struct Type {
    pub ob: Var,
    pub name: *const c_char,
    pub basicsize: isize,
    pub to_flags: [*const c_void; 16],
    pub flags: c_ulong,
    pub to_dict: [*const c_void; 11],
    pub dict: *mut Object,
    pub to_version: [*const c_void; 14],
    /// 0 after every change of the type or one of its bases, and later a number that no type had before. Until 3.12
    /// the old number stays there instead of 0, without `FLAG_VERSION`.
    pub version: u32,
}
#[repr(C)]
pub struct MemberDef {
    pub name: *const c_char,
    pub kind: c_int,
    /// From the start of the object, if `flags` is 0.
    pub offset: isize,
    pub flags: c_int,
}
/// `MemberDef::kind`: a reference, or null, which means that there is no such attribute.
pub const MEMBER_OBJECT: c_int = 16;
/// What a name in `__slots__` becomes in the namespace of the type.
#[repr(C)]
pub struct MemberDescr {
    pub ob: Object,
    pub ty: *mut Type,
    pub names: [*const c_void; 2],
    /// Belongs to `ty`.
    pub member: *const MemberDef,
}
#[repr(C)]
pub struct Float {
    pub ob: Object,
    pub value: f64,
}
#[repr(C)]
pub struct Long {
    pub ob: Object,
    /// 3.12+: number of digits << 3 | sign. Before: number of digits, negative for a negative int.
    pub tag: isize,
    pub digit: [u32; 1],
}
#[repr(C)]
pub struct Ascii {
    pub ob: Object,
    pub length: isize,
    pub hash: isize,
    /// Whether the string is interned. Never read: other threads can change it at any time.
    #[cfg(gil_disabled)]
    pub interned: u8,
    /// Compilers for Windows give the bits a new word, others put them right behind `interned`.
    #[cfg(all(gil_disabled, windows))]
    pub before_state: [u8; 3],
    pub state: State,
    #[cfg(not(py312))]
    pub wstr: *const c_void,
}
#[repr(C)]
pub struct Unicode {
    pub ascii: Ascii,
    pub utf8_length: isize,
    pub utf8: *const u8,
    #[cfg(not(py312))]
    pub wstr_length: isize,
}
/// Instances of subclasses of `str` have this form.
#[repr(C)]
pub struct Legacy {
    pub unicode: Unicode,
    pub data: *const u8,
}
#[repr(C)]
pub struct ListObject {
    pub ob: Var,
    pub items: *const *mut Object,
}
#[repr(C)]
pub struct TupleObject {
    pub ob: Var,
    #[cfg(py314)]
    pub hash: isize,
    pub items: [*mut Object; 1],
}
#[repr(C)]
pub struct DictObject {
    pub ob: Object,
    pub used: isize,
    pub tag: u64,
    pub keys: *const DictKeys,
    /// Null, unless the dict shares its keys with others and has only the values for itself.
    pub values: *const DictValues,
}
/// The private part of a dict, see `object::DictLayout`.
/// Followed by a hash table of `1 << log2_index_bytes` bytes and the entries in the order of insertion.
#[repr(C)]
pub struct DictKeys {
    pub refcnt: isize,
    pub log2_size: u8,
    pub log2_index_bytes: u8,
    pub kind: u8,
    #[cfg(gil_disabled)]
    pub mutex: u8,
    pub version: u32,
    pub usable: isize,
    pub entries: isize,
}
/// An entry of such a table, with nulls where one was deleted.
#[repr(C)]
pub struct DictEntry<T> {
    /// The key and the value.
    pub item: [T; 2],
}
/// The kind with entries of a key and a value, for keys that are exactly `str`. Others have a hash, too.
pub const KEYS_UNICODE: u8 = 1;

/// The kind that dicts with `DictValues` share; it has the same entries, but without values.
pub const KEYS_SHARED: u8 = 2;
/// Followed by the rest of `capacity` values, and then by as many bytes, of which the first `size` are the
/// positions of the values in the order of insertion.
#[repr(C)]
pub struct DictValues {
    pub capacity: u8,
    pub size: u8,
    pub embedded: u8,
    pub valid: u8,
    pub values: [*mut Object; 1],
}

/// Whether the layout of `DictKeys` is known: if the private headers are there and agree.
pub const DICT_ENTRIES: bool = cfg!(dict_entries);
/// And that of `DictValues`: since 3.13.
#[cfg(not(miri))]
pub const SHARED_ENTRIES: bool = cfg!(shared_entries);
#[cfg(miri)]
pub const SHARED_ENTRIES: bool = cfg!(all(dict_entries, py313));
#[repr(C)]
pub struct BytesObject {
    pub ob: Var,
    pub hash: isize,
    pub data: [u8; 1],
}
#[repr(C)]
pub struct DateObject {
    pub ob: Object,
    pub hash: isize,
    pub has_tz: c_char,
    pub data: [u8; 4],
}
#[repr(C)]
pub struct TimeObject {
    pub ob: Object,
    pub hash: isize,
    pub has_tz: c_char,
    pub data: [u8; 6],
}
/// Without a timezone, the object ends before `tz`.
#[repr(C)]
pub struct DateTimeObject {
    pub ob: Object,
    pub hash: isize,
    pub has_tz: c_char,
    pub data: [u8; 10],
    pub fold: u8,
    pub tz: *mut Object,
}
#[repr(C)]
pub struct DeltaObject {
    pub ob: Object,
    pub hash: isize,
    pub days: c_int,
    pub seconds: c_int,
}
/// Contents of the capsule `datetime.datetime_CAPI`.
#[repr(C)]
pub struct DateTimeApi {
    pub date: *mut Object,
    pub datetime: *mut Object,
    pub time: *mut Object,
    pub delta: *mut Object,
    pub tzinfo: *mut Object,
    pub utc: *mut Object,
}

/* NumPy's objects. There are no headers to compare with, as braced does not need NumPy to be built;
 * `object::numpy` checks these at run time before it uses them. They are public: the macros in NumPy's
 * headers compile accesses to the same fields into every extension module that uses its C API, so
 * NumPy cannot change them without breaking those. The same from NumPy 1.7 to 2.5. */

/// `PyArrayObject_fields`, without what newer versions have behind it.
#[repr(C)]
pub struct ArrayObject {
    pub ob: Object,
    pub data: *const u8,
    pub nd: c_int,
    pub dimensions: *const isize,
    pub strides: *const isize,
    pub base: *mut Object,
    pub descr: *mut Descr,
    pub flags: c_int,
}
/// The beginning of `PyArray_Descr`, which NumPy 1 and 2 have in common.
#[repr(C)]
pub struct Descr {
    pub ob: Object,
    pub typeobj: *mut Type,
    pub kind: u8,
    pub ty: u8,
    pub byteorder: u8,
    pub flags: u8,
    pub type_num: c_int,
}
/// `PyInt8ScalarObject` and so on.
#[repr(C)]
pub struct ScalarObject<T> {
    pub ob: Object,
    pub value: T,
}
/// `PyDatetimeScalarObject`
#[repr(C)]
pub struct MomentObject {
    pub ob: Object,
    pub value: i64,
    pub unit: c_int,
    pub multiple: c_int,
}
/// `PyArrayInterface`, what `__array_struct__` gives.
#[repr(C)]
pub struct ArrayInterface {
    pub two: c_int,
    pub nd: c_int,
    pub typekind: u8,
    pub itemsize: c_int,
    pub flags: c_int,
    pub shape: *const isize,
    pub strides: *const isize,
    pub data: *const u8,
    pub descr: *mut Object,
}
/// `Py_buffer`
#[repr(C)]
pub struct Buffer {
    pub data: *const u8,
    pub owner: *mut Object,
    pub len: isize,
    pub itemsize: isize,
    pub readonly: c_int,
    pub nd: c_int,
    pub format: *const c_char,
    pub shape: *const isize,
    pub strides: *const isize,
    pub rest: [*const c_void; 2],
}
/// `PyBUF_RECORDS_RO`: with shape, strides and format.
pub const BUFFER_RECORDS_RO: c_int = 0x1c;
/// `NPY_ARRAY_C_CONTIGUOUS`
pub const ARRAY_C_CONTIGUOUS: c_int = 1;
/// With that, the flags for Fortran order, aligned and writeable.
pub const ARRAY_FLAGS: c_int = 0x503;
/// `NPY_DATETIME`
pub const TYPE_NUM_DATETIME: c_int = 21;
/// Whether C's `long double` is the same as `double`.
pub const LONG_DOUBLE_IS_DOUBLE: bool = cfg!(any(
    all(target_vendor = "apple", target_arch = "aarch64"),
    target_env = "msvc",
    target_arch = "arm"
));

#[repr(C)]
pub struct MethodDef {
    pub name: *const c_char,
    pub func: Option<FastCall>,
    pub flags: c_int,
    pub doc: *const c_char,
}
pub type FastCall =
    unsafe extern "C" fn(*mut Object, *const *mut Object, isize, *mut Object) -> *mut Object;
#[repr(C)]
pub struct ModuleDef {
    pub ob: Object,
    pub init: *const c_void,
    pub index: isize,
    pub copy: *mut Object,
    pub name: *const c_char,
    pub doc: *const c_char,
    pub size: isize,
    pub methods: *mut MethodDef,
    pub slots: *mut Slot,
    pub rest: [*const c_void; 3],
}
#[repr(C)]
pub struct Slot {
    pub slot: c_int,
    pub value: *const c_void,
}
/// `PyCriticalSection`: memory that CPython needs for as long as a container is locked. Only CPython looks into it.
#[cfg(gil_disabled)]
#[repr(C)]
pub struct Section([usize; 2]);
/// The start of `PyThreadState` on 3.11, up to the counter of `Py_EnterRecursiveCall`: the levels left, which it counts
/// down. Only read; see `Gil::enter_recursive`.
#[repr(C)]
pub struct ThreadState {
    pub before: [*const c_void; 3],
    /// `_initialized` and `_static`, which take as much room as a pointer only on 64-bit systems
    pub flags: [c_int; 2],
    pub recursion: c_int,
}

/// The part of a string's bit-fields that is read. It does not change once other threads can see the string, except for
/// `STATE_READY`.
#[cfg(not(gil_disabled))]
pub type State = u32;
#[cfg(gil_disabled)]
pub type State = u8;
// Bits of `Ascii::state`.
/// With the GIL, the two bits below say whether the string is interned.
pub const STATE_KIND_SHIFT: u32 = if cfg!(gil_disabled) { 0 } else { 2 };
pub const STATE_KIND_MASK: State = 7;
pub const STATE_COMPACT: State = 1 << (STATE_KIND_SHIFT + 3);
pub const STATE_ASCII: State = 1 << (STATE_KIND_SHIFT + 4);
#[cfg(not(py312))]
pub const STATE_READY: State = 1 << 7;

/// Until 3.12: `Type::version` is valid.
pub const FLAG_VERSION: c_ulong = 1 << 19;
pub const FLAG_HEAPTYPE: c_ulong = 1 << 9;
pub const FLAG_LONG: c_ulong = 1 << 24;
pub const FLAG_LIST: c_ulong = 1 << 25;
pub const FLAG_STR: c_ulong = 1 << 28;
pub const FLAG_DICT: c_ulong = 1 << 29;

pub const METH_FASTCALL_KEYWORDS: c_int = 0x80 | 0x02;
pub const MOD_CREATE: c_int = if cfg!(py315) { 84 } else { 1 };
/// With the value null: main interpreter only.
pub const MOD_INTERPRETERS: c_int = if cfg!(py315) { 86 } else if cfg!(py312) { 3 } else { 0 };
/// With the value [`GIL_NOT_USED`]: importing the module does not switch the GIL on.
pub const MOD_GIL: c_int = if cfg!(py315) { 87 } else { 4 };
pub const GIL_NOT_USED: usize = 1;

#[cfg(not(miri))]
#[deny(dead_code)] // every constant that build.rs produces has to be compared
mod check {
    use super::*;
    use core::mem::{offset_of, size_of};

    mod c {
        include!(concat!(env!("OUT_DIR"), "/layout_c.rs"));
    }
    #[cfg(dict_entries)]
    mod private {
        use super::super::*;
        use core::mem::{offset_of, size_of};
        include!(concat!(env!("OUT_DIR"), "/layout_dict.rs"));
        const _: () = assert!(
            offset_of!(DictObject, keys) == size_of::<Object>() + DICT_KEYS
                && offset_of!(DictObject, values) == size_of::<Object>() + DICT_VALUES
                && size_of::<DictKeys>() == KEYS
                && KEYS == KEYS_INDICES
                && offset_of!(DictKeys, log2_index_bytes) == KEYS_LOG2_INDEX_BYTES
                && offset_of!(DictKeys, kind) == KEYS_KIND
                && offset_of!(DictKeys, entries) == KEYS_ENTRIES
                && super::super::KEYS_UNICODE as usize == KIND_UNICODE
                && KEYS_ENTRY == size_of::<DictEntry<*mut Object>>()
                && KEYS_ENTRY_KEY == 0
                && KEYS_ENTRY_VALUE == 8
                && KEYS_FIELD_SIZES == 0x0801_0108
        );
    }
    #[cfg(shared_entries)]
    mod values {
        use super::super::*;
        use core::mem::offset_of;
        include!(concat!(env!("OUT_DIR"), "/layout_values.rs"));
        const _: () = assert!(
            offset_of!(DictValues, capacity) == VALUES_CAPACITY
                && offset_of!(DictValues, size) == VALUES_SIZE
                && offset_of!(DictValues, values) == VALUES
                && super::super::KEYS_SHARED as usize == KIND_SPLIT
                && VALUES_VALUE == 8
                && VALUES_ORDER == VALUES + 5 * 8
                && VALUES_ORDER_ITEM == 1
                && VALUES_FIELD_SIZES == 0x0101
        );
    }
    /// The fields that only builds without the GIL have, and their sizes.
    #[cfg(not(gil_disabled))]
    const COUNTS: [usize; 5] = [0; 5];
    #[cfg(gil_disabled)]
    const COUNTS: [usize; 5] = [
        offset_of!(Object, owner),
        offset_of!(Object, flags),
        offset_of!(Object, local),
        offset_of!(Object, shared),
        0x0802_0408,
    ];
    /// As `BITS` in build.rs: `n` bits of `Ascii::state` from the one that is set in `first` on.
    const fn bits(first: State, n: usize) -> usize {
        8 * offset_of!(Ascii, state) + first.trailing_zeros() as usize | n << 16
    }
    #[cfg(not(py312))]
    const READY: usize = bits(STATE_READY, 1);
    #[cfg(py312)]
    const READY: usize = 0;
    #[cfg(not(gil_disabled))]
    const INTERNED: usize = 0;
    #[cfg(gil_disabled)]
    const INTERNED: usize = 8 * offset_of!(Ascii, interned) | 8 << 16;
    #[cfg(not(gil_disabled))]
    const SECTION: usize = 0;
    #[cfg(gil_disabled)]
    const SECTION: usize = size_of::<Section>() | align_of::<Section>() << 16;
    macro_rules! same {
        ($($c:ident = $rust:expr;)*) => { $(const _: () = assert!($rust == c::$c, stringify!($c));)* };
    }
    same! {
        POINTER = size_of::<usize>();
        OBJECT = size_of::<Object>();
        OBJECT_TYPE = offset_of!(Object, ty);
        OBJECT_OWNER = COUNTS[0];
        OBJECT_FLAGS = COUNTS[1];
        OBJECT_LOCAL = COUNTS[2];
        OBJECT_SHARED = COUNTS[3];
        OBJECT_FIELD_SIZES = COUNTS[4];
        IMMORTAL_LOCAL = if cfg!(gil_disabled) { IMMORTAL_LOCAL as usize } else { 0 };
        STATICALLY_ALLOCATED = if cfg!(gil_disabled) { STATICALLY_ALLOCATED as usize } else { 0 };
        SHARED_SHIFT = if cfg!(gil_disabled) { SHARED_SHIFT as usize } else { 0 };
        VAR_SIZE = offset_of!(Var, size);
        TYPE_NAME = offset_of!(Type, name);
        TYPE_BASICSIZE = offset_of!(Type, basicsize);
        TYPE_FLAGS = offset_of!(Type, flags);
        TYPE_FLAGS_SIZE = size_of::<c_ulong>();
        TYPE_DICT = offset_of!(Type, dict);
        TYPE_VERSION = offset_of!(Type, version);
        TYPE_VERSION_SIZE = 4;
        FLAG_VERSION = FLAG_VERSION as usize;
        MEMBER_DESCR_TYPE = offset_of!(MemberDescr, ty);
        MEMBER_DESCR_MEMBER = offset_of!(MemberDescr, member);
        MEMBER_KIND = offset_of!(MemberDef, kind);
        MEMBER_KIND_SIZE = 4;
        MEMBER_OFFSET = offset_of!(MemberDef, offset);
        MEMBER_FLAGS = offset_of!(MemberDef, flags);
        MEMBER_FLAGS_SIZE = 4;
        MEMBER_OBJECT = MEMBER_OBJECT as usize;
        FLAG_HEAPTYPE = FLAG_HEAPTYPE as usize;
        FLAG_LONG = FLAG_LONG as usize;
        FLAG_LIST = FLAG_LIST as usize;
        FLAG_STR = FLAG_STR as usize;
        FLAG_DICT = FLAG_DICT as usize;
        FLOAT_VALUE = offset_of!(Float, value);
        LONG_TAG = offset_of!(Long, tag);
        LONG_DIGIT = offset_of!(Long, digit);
        LONG_TAG_BITS = if cfg!(py312) { 3 | 3 << 8 } else { 0 };
        DIGIT_SIZE = 4;
        DIGIT_BITS = 30;
        ASCII = size_of::<Ascii>();
        ASCII_LENGTH = offset_of!(Ascii, length);
        ASCII_HASH = offset_of!(Ascii, hash);
        ASCII_HASH_SIZE = size_of::<isize>();
        STATE_KIND = bits(1 << STATE_KIND_SHIFT, 3);
        STATE_COMPACT = bits(STATE_COMPACT, 1);
        STATE_ASCII = bits(STATE_ASCII, 1);
        STATE_READY = READY;
        STATE_INTERNED = INTERNED;
        UNICODE = size_of::<Unicode>();
        UNICODE_UTF8_LENGTH = offset_of!(Unicode, utf8_length);
        UNICODE_UTF8 = offset_of!(Unicode, utf8);
        LEGACY_DATA = offset_of!(Legacy, data);
        LIST_ITEMS = offset_of!(ListObject, items);
        TUPLE_ITEMS = offset_of!(TupleObject, items);
        DICT_USED = offset_of!(DictObject, used);
        BYTES_DATA = offset_of!(BytesObject, data);
        DATE_DATA = offset_of!(DateObject, data);
        TIME_HAS_TZ = offset_of!(TimeObject, has_tz);
        TIME_DATA = offset_of!(TimeObject, data);
        DATETIME_HAS_TZ = offset_of!(DateTimeObject, has_tz);
        DATETIME_DATA = offset_of!(DateTimeObject, data);
        DATETIME_TZ = offset_of!(DateTimeObject, tz);
        DELTA_DAYS = offset_of!(DeltaObject, days);
        DELTA_SECONDS = offset_of!(DeltaObject, seconds);
        API_DATE = offset_of!(DateTimeApi, date);
        API_DATETIME = offset_of!(DateTimeApi, datetime);
        API_TIME = offset_of!(DateTimeApi, time);
        API_DELTA = offset_of!(DateTimeApi, delta);
        API_UTC = offset_of!(DateTimeApi, utc);
        LONG_DOUBLE_IS_DOUBLE = LONG_DOUBLE_IS_DOUBLE as usize;
        METHOD = size_of::<MethodDef>();
        METHOD_FUNC = offset_of!(MethodDef, func);
        BUFFER = size_of::<Buffer>();
        BUFFER_DATA = offset_of!(Buffer, data);
        BUFFER_OWNER = offset_of!(Buffer, owner);
        BUFFER_LEN = offset_of!(Buffer, len);
        BUFFER_ITEMSIZE = offset_of!(Buffer, itemsize);
        BUFFER_ND = offset_of!(Buffer, nd);
        BUFFER_FORMAT = offset_of!(Buffer, format);
        BUFFER_SHAPE = offset_of!(Buffer, shape);
        BUFFER_STRIDES = offset_of!(Buffer, strides);
        BUFFER_RECORDS_RO = BUFFER_RECORDS_RO as usize;
        METHOD_FLAGS = offset_of!(MethodDef, flags);
        METH_FASTCALL_KEYWORDS = METH_FASTCALL_KEYWORDS as usize;
        MODULE = size_of::<ModuleDef>();
        MODULE_NAME = offset_of!(ModuleDef, name);
        MODULE_METHODS = offset_of!(ModuleDef, methods);
        MODULE_SLOTS = offset_of!(ModuleDef, slots);
        SLOT = size_of::<Slot>();
        SLOT_VALUE = offset_of!(Slot, value);
        MOD_CREATE = MOD_CREATE as usize;
        MOD_INTERPRETERS = MOD_INTERPRETERS as usize;
        MOD_GIL = if cfg!(gil_disabled) { MOD_GIL as usize | GIL_NOT_USED << 16 } else { 0 };
        SECTION = SECTION;
        THREAD_RECURSION = if cfg!(py312) { 0 } else { offset_of!(ThreadState, recursion) };
        THREAD_RECURSION_SIZE = if cfg!(py312) { 0 } else { size_of::<c_int>() };
    }
}
