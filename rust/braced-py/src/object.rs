//! Safe, typed access to Python objects. All reads of object memory are in this file and in
//! `object/numpy.rs`.
//!
//! [`Gil`] is the proof that foreign code can only run when we say so. A [`Ref<'q, K>`](Ref)
//! exists only within a shared borrow of it; whatever can run Python code takes it by `&mut`.
//!
//! Invariants the `unsafe` blocks rely on:
//! * **R1** A `Ref<'q, K>` points to an object of kind `K` that is alive throughout `'q`, and no
//!   Python code runs, and the GIL is not released, during `'q`. Without a GIL: the thread stays attached to the
//!   interpreter, and what keeps the object alive is a reference that this call has, or a container that it has locked.
//! * **R2** An `Owned<K>` stands for one reference to an object of kind `K`: either one that was
//!   taken, or one that is *owed*, which means that the object is listed in [`Room`].
//! * **R3** Layouts are those of `layout.rs` (checked by the C compiler and `self_check`).
//! * **R4** A listed object is alive. It was when it was listed, and everything that could change
//!   that begins with [`Gil::settle`], which takes the owed references and empties the list.
//!   References are interchangeable, so it does not matter which handle of an object is the one
//!   that is owed.
//!
//! `List`, `Dict`, `Str` and `Int` include subclasses, whose instances begin with the same
//! struct; `Tuple` is exact. `Any` is any object.
//!
//! Owing references is what makes plain data cheap: a container that is only read is not written
//! to, which for a large document would mean sending every one of its headers back to memory.
//!
//! From R1: list items, dict entries and string buffers reached from a `Ref<'q, _>` stay put and
//! alive for `'q`, because only Python code could change or free them.
//!
//! Without the GIL, other threads can do that at any time, and three things change:
//! * No reference is owed. Every [`Owned`] is a reference that was taken.
//! * The items of a list and the entries of a dict are only read while the container is locked, with [`Gil::locked`]. It is a
//!   critical section of CPython, so the locks of all containers are given up when the thread waits for anything, and only
//!   that of the one that was locked last is sure to come back. Whatever can wait takes the [`Gil`] by `&mut`, so that no
//!   `Ref` from a container lives longer than its lock. That the container is locked is up to `host.rs`, which hands out its
//!   contents only for a `Locked`, and that has to be the last one.
//! * Fields that others can write meanwhile are read with atomic operations, see [`Field`].
#[cfg(gil_disabled)]
pub mod biased;
pub mod numpy;

use crate::host::PyHost;
use crate::layout::*;
use crate::sys::*;
#[cfg(not(gil_disabled))]
use core::cell::Cell;
#[cfg(gil_disabled)]
use core::cell::UnsafeCell;
use core::ffi::{CStr, c_ulong};
use core::fmt;
use core::marker::PhantomData;
use core::mem::ManuallyDrop;
#[cfg(gil_disabled)]
use core::mem::MaybeUninit;
#[cfg(any(gil_disabled, target_arch = "x86_64"))]
use core::mem::offset_of;
use core::num::NonZeroU32;
use core::ops::{Deref, DerefMut};
use core::ptr::{NonNull, null, null_mut};
use core::sync::atomic::{AtomicBool, Ordering};
#[cfg(gil_disabled)]
use biased::{count, decref_shared, incref};
use core::slice;
#[cfg(not(gil_disabled))]
use braced_core::tail;
#[cfg(gil_disabled)]
use braced_core::tail_from;
use braced_core::{Memory, U8x16};
use braced_core::host::{self, Any, AsciiStr, DictPos, Number, Text, Zone};
use braced_core::time::{Date, Time};

/// The attached thread state. Not `Send`; one per call from Python.
pub struct Gil {
    /// Valid as long as the `Gil`.
    #[cfg(not(gil_disabled))]
    room: NonNull<Room>,
    #[cfg(gil_disabled)]
    room: PhantomData<*const Room>, // not `Send`
    /// The first `owing` entries are the objects for R2 and R4.
    #[cfg(not(gil_disabled))]
    owing: Cell<usize>,
}

/// A handle can be given up while its object is still listed, if another reference was given back
/// for it. So the list has to be settled in the end, too, whichever way the end comes.
impl Drop for Gil {
    #[inline(always)]
    fn drop(&mut self) {
        self.settle();
    }
}

/// Room for the list in [`Gil`], enough for the deepest nesting of plain containers.
#[cfg(not(gil_disabled))]
pub struct Room([Cell<Ptr>; 256]);
#[cfg(not(gil_disabled))]
impl Room {
    pub const fn new() -> Self {
        Room([const { Cell::new(null_mut()) }; 256])
    }
}

/// There is no list without the GIL.
#[cfg(gil_disabled)]
pub struct Room(());
#[cfg(gil_disabled)]
impl Room {
    pub const fn new() -> Self {
        Room(())
    }
}

/// Something that is done once, see [`Gil::once`].
pub struct Step {
    done: AtomicBool,
    /// Whether a thread is at it.
    ///
    /// This is not a `PyMutex`. CPython keeps a list of the threads that wait for one, and those that it stopped at the end of
    /// the interpreter stay there. In the next one it would pass the mutex on to one of them (`mutex_unpark`), and nobody would
    /// get it again.
    #[cfg(gil_disabled)]
    busy: AtomicBool,
}
impl Step {
    pub const fn new() -> Self {
        Step {
            done: AtomicBool::new(false),
            #[cfg(gil_disabled)]
            busy: AtomicBool::new(false),
        }
    }
    /// It has to be done again. For when there are no other threads any more; one that CPython has stopped can have been at it.
    pub fn reset(&self) {
        self.done.store(false, Ordering::Relaxed);
        #[cfg(gil_disabled)]
        self.busy.store(false, Ordering::Relaxed);
    }
}

/// A critical section of CPython, from `new` to the end of this value, which also comes after a panic.
#[cfg(gil_disabled)]
struct Locking<'a> {
    section: *mut Section,
    /// CPython uses the object until the end, and `'a` is part of the lifetime of a reference to it.
    _borrowed: PhantomData<&'a Section>,
}
#[cfg(gil_disabled)]
impl<'a> Locking<'a> {
    #[inline(always)]
    fn new<K>(_gil: &mut Gil, o: &'a Owned<K>, section: &'a UnsafeCell<MaybeUninit<Section>>) -> Self {
        let section = section.get().cast();
        // SAFETY: attached, R2. The memory stays where it is during 'a, and nothing else uses it. No `Ref` exists because the
        // `Gil` is borrowed mutably.
        unsafe { PyCriticalSection_Begin(section, o.0.as_ptr()) };
        Locking { section, _borrowed: PhantomData }
    }
}
#[cfg(gil_disabled)]
impl Drop for Locking<'_> {
    #[inline(always)]
    fn drop(&mut self) {
        // SAFETY: attached. `new` has begun this section, and those that were begun after it have ended, because each ends in
        // the call of `Gil::locked` in which it began. `Owned` has no destructor, so the reference is still there after a
        // panic, too. No `Ref` exists because `f` in `Gil::locked` had the `Gil` by `&mut`, and is over.
        unsafe { PyCriticalSection_End(self.section) }
    }
}

/// Proof that no reference is owed, for as long as `'g` lasts.
struct Settled<'g>(PhantomData<&'g mut Gil>);

/// Borrowed reference, see R1. In an `Option` it is a pointer that can be null.
#[repr(transparent)]
pub struct Ref<'q, K>(NonNull<Object>, PhantomData<(&'q Object, K)>);
impl<K> Clone for Ref<'_, K> {
    #[inline(always)]
    fn clone(&self) -> Self {
        *self
    }
}
impl<K> Copy for Ref<'_, K> {}

/// Strong reference, see R2. Giving it up can run Python code, so it has to go through
/// [`Gil::release`]; merely dropping it leaks the object, which is safe.
#[must_use]
#[repr(transparent)]
pub struct Owned<K>(NonNull<Object>, PhantomData<K>);
// SAFETY: every use goes through a `Gil`, which is neither `Send` nor `Sync`.
unsafe impl<K> Send for Owned<K> {}
// SAFETY: as above.
unsafe impl<K> Sync for Owned<K> {}

pub type Value<'q> = host::Value<'q, PyHost>;

/// Reference counts below this belong to ordinary objects in every supported version. Those of
/// immortal objects must not change: they begin at 2^31 in the low half of a 64-bit count, and at
/// 2^30 - 1 in a 32-bit one.
#[cfg(not(gil_disabled))]
const ORDINARY: u32 = if cfg!(target_pointer_width = "64") { 1 << 31 } else { 1 << 29 };

/// `Py_INCREF` without a call for ordinary counts.
///
/// # Safety
/// `o` is alive and the thread is attached.
#[cfg(not(gil_disabled))]
#[inline(always)]
unsafe fn incref(o: Ptr) {
    if cfg!(target_endian = "little") {
        // In every supported version the low 32 bits of the first word are the (low part of the)
        // count. From `ORDINARY` on, the object may be immortal or the count may carry into the
        // upper half; both are left to CPython.
        // SAFETY: the count is the first word of the object, and only touched under the GIL.
        unsafe {
            let count = o.cast::<u32>();
            let c = count.read();
            if c < ORDINARY {
                return count.write(c + 1);
            }
        }
    }
    // SAFETY: given.
    unsafe { Py_IncRef(o) }
}

/// `Py_DECREF` if that is sure to leave the object alive and simple to do. Returns whether it was.
///
/// # Safety
/// The thread is attached. The caller gives away a reference to `o` if this returns true.
#[cfg(not(gil_disabled))]
#[inline(always)]
unsafe fn decref_shared(o: Ptr) -> bool {
    if cfg!(target_endian = "little") {
        // SAFETY: as in `incref`.
        unsafe {
            let count = o.cast::<u32>();
            let c = count.read();
            if c > 1 && c < ORDINARY {
                count.write(c - 1);
                return true;
            }
        }
    }
    false
}

/// The number of references, for `self_check`.
///
/// # Safety
/// `o` is alive and the thread is attached.
#[cfg(not(gil_disabled))]
unsafe fn count(o: *const Object) -> Option<u32> {
    // SAFETY: given, R3.
    Some(unsafe { (*o).refcnt } as u32)
}

/// A type of the fields that CPython writes with atomic operations in builds without the GIL, because threads read them
/// without a lock. docs/architecture.md lists them.
trait Field: Copy {
    /// # Safety
    /// `p` can be read, and in a build without the GIL nobody writes to it at the same time but with atomic operations.
    unsafe fn load(p: *const Self) -> Self;
}
macro_rules! fields {
    ($($ty:ty, $atomic:ident;)*) => {$(
        impl Field for $ty {
            /// # Safety
            /// As declared.
            #[inline(always)]
            unsafe fn load(p: *const Self) -> Self {
                #[cfg(not(gil_disabled))]
                // SAFETY: given.
                return unsafe { p.read() };
                // Enough for what the value refers to, such as the text of a string, to be there.
                #[cfg(gil_disabled)]
                // SAFETY: given; aligned, as it is a field.
                return unsafe { core::sync::atomic::$atomic::from_ptr(p.cast_mut().cast()) }
                    .load(core::sync::atomic::Ordering::Acquire);
            }
        }
    )*};
}
fields! {
    u32, AtomicU32;
    u64, AtomicU64;
    isize, AtomicIsize;
    *const u8, AtomicPtr;
    Ptr, AtomicPtr;
}
/// # Safety
/// As for [`Field::load`].
#[inline(always)]
unsafe fn load<T: Field>(p: *const T) -> T {
    // SAFETY: given.
    unsafe { T::load(p) }
}

pub enum Int {}

impl<'q, K> Ref<'q, K> {
    /// Asks the processor to fetch the start of the object: its type, and what follows the length of a string. Reads nothing.
    #[inline(always)]
    pub fn fetch(self) {
        #[cfg(target_arch = "x86_64")]
        for offset in [offset_of!(Object, ty), offset_of!(Object, ty) + 32] {
            use core::arch::x86_64::{_mm_prefetch, _MM_HINT_T0};
            // SAFETY: every x86-64 processor has SSE, to which the instruction belongs. It is a hint, which is allowed for any
            // address: it does not fault and has no effect on what the program sees.
            unsafe { _mm_prefetch::<_MM_HINT_T0>(self.cast::<i8>().wrapping_add(offset)) };
        }
    }
    #[inline(always)]
    fn cast<T>(self) -> *const T {
        self.0.as_ptr().cast_const().cast()
    }
    /// Not `unsafe`, but private: the caller has checked the type.
    #[inline(always)]
    fn kind<L>(self) -> Ref<'q, L> {
        Ref(self.0, PhantomData)
    }
    #[inline(always)]
    pub fn to_owned(self) -> Owned<K> {
        // SAFETY: R1: the object is alive and the thread attached.
        unsafe { incref(self.0.as_ptr()) };
        Owned(self.0, PhantomData)
    }
    #[inline(always)]
    pub fn is<L>(self, o: &Owned<L>) -> bool {
        self.0 == o.0
    }
    #[inline(always)]
    fn ty(self) -> *mut Type {
        // SAFETY: R1, R3.
        unsafe { (*self.cast::<Object>()).ty }
    }
    /// The type as an object. Alive as long as the object, whose `__class__` cannot change
    /// during 'q.
    #[inline(always)]
    pub fn type_of(self) -> Ref<'q, TypeObject> {
        match NonNull::new(self.ty().cast()) {
            Some(p) => Ref(p, PhantomData),
            None => unreachable!("an object without a type"),
        }
    }
}

pub enum TypeObject {}

impl<'q> Ref<'q, TypeObject> {
    #[inline(always)]
    fn flags(self) -> c_ulong {
        // SAFETY: R1, R3.
        unsafe { load(&raw const (*self.cast::<Type>()).flags) }
    }
    /// The type's own namespace. Static builtin types do not have one here since 3.12.
    #[inline(always)]
    pub fn dict(self) -> Option<Ref<'q, host::Dict>> {
        // SAFETY: R1, R3: null or a dict that lives as long as the type.
        unsafe { Ref::new((*self.cast::<Type>()).dict).map(Ref::kind) }
    }
    /// Stays the same only as long as no attribute of the type and its bases changes, nor the bases themselves.
    #[inline(always)]
    pub fn version(self) -> Option<TypeVersion> {
        if cfg!(not(py313)) && self.flags() & FLAG_VERSION == 0 {
            return None; // the number is an old one
        }
        // SAFETY: R1, R3.
        let version = NonZeroU32::new(unsafe { load(&raw const (*self.cast::<Type>()).version) })?;
        Some(TypeVersion { ty: self.0.as_ptr().addr(), version })
    }
}

/// To recognise a type and the state in which it was. Does not keep it alive: another type at the same address
/// has another version.
#[derive(Clone, Copy, PartialEq)]
pub struct TypeVersion {
    ty: usize,
    version: NonZeroU32,
}

impl TypeVersion {
    /// Differs for most types that differ.
    #[inline(always)]
    pub fn slot(self) -> usize {
        self.version.get() as usize
    }
}

/// An attribute that the instances of `ty` have because of `__slots__`, as long as `ty` has this version.
pub struct Member {
    ty: Owned<Any>,
    version: TypeVersion,
    offset: usize,
}

impl Member {
    pub fn into_type(self) -> Owned<Any> {
        self.ty
    }
}

/// Whether [`Ref::value`] looks for constants after floats and containers. These would have to wait
/// for the three comparisons on x86; on Arm, with its conditional comparisons, that costs nothing.
const CONSTANTS_LAST: bool = cfg!(any(target_arch = "x86_64", target_arch = "x86"));

impl<'q> Ref<'q, Any> {
    /// If `descr` is the descriptor of a reference in the instances of the type `self`: the version of the type, and
    /// where the reference is.
    fn member(self, descr: Self) -> Option<(TypeVersion, usize)> {
        if descr.ty() != &raw mut PyMemberDescr_Type {
            return None;
        }
        let d = descr.cast::<MemberDescr>();
        // SAFETY: R1, R3. The definition lives as long as the type to which it belongs, which the descriptor keeps
        // alive. That this is `self` means that `self` is a type.
        unsafe {
            let m = (*d).member;
            if (*d).ty.cast_const() != self.cast() || (*m).kind != MEMBER_OBJECT || (*m).flags != 0 {
                return None;
            }
            Some((self.kind::<TypeObject>().version()?, (*m).offset.try_into().ok()?))
        }
    }
    /// Whether the instance has `v` at `m`. `None`: it is not an instance of that type, or its attribute is not set.
    #[inline(always)]
    pub fn has(self, m: &Member, v: &Owned<Any>) -> Option<bool> {
        if self.type_of().version() != Some(m.version) {
            return None;
        }
        // SAFETY: R1. `m.version` contains the type, which `m` keeps alive, so `self` is an instance of it, and all its
        // instances have a reference or null at this offset. Without the GIL another thread can replace it, with an atomic
        // operation (`PyMember_SetOne`), and release the object. So it is only compared: `v` is alive, and nothing else is there.
        let p = unsafe { load(self.cast::<u8>().add(m.offset).cast::<Ptr>()) };
        (!p.is_null()).then_some(p == v.0.as_ptr())
    }
    /// # Safety
    /// `p` is null or points to an object that satisfies R1 for `'q`.
    #[inline(always)]
    unsafe fn new(p: Ptr) -> Option<Self> {
        Some(Ref(NonNull::new(p)?, PhantomData))
    }

    #[inline(always)]
    pub fn value(self) -> Value<'q> {
        let ty = self.ty();
        if ty == &raw mut PyUnicode_Type {
            self.kind::<host::Str>().value()
        } else if ty == &raw mut PyLong_Type {
            match self.kind::<Int>().number() {
                Number::Int(v) => Value::Int(v),
                Number::Big(v) => Value::BigInt(v),
                Number::Huge => Value::HugeInt,
            }
        } else if !CONSTANTS_LAST && let Some(i) = self.constant() {
            Value::Const(i)
        } else if ty == &raw mut PyFloat_Type {
            // SAFETY: R1, R3, and the type was just checked.
            Value::Float(unsafe { (*self.cast::<Float>()).value })
        } else if ty == &raw mut PyList_Type {
            let r = self.kind::<host::List>();
            if r.len() == 0 { Value::Empty(*b"[]") } else { Value::List(r) }
        } else if ty == &raw mut PyDict_Type {
            let r = self.kind::<host::Dict>();
            if r.len() == 0 { Value::Empty(*b"{}") } else { Value::Dict(r) }
        } else if CONSTANTS_LAST && let Some(i) = self.constant() {
            Value::Const(i)
        } else if ty == &raw mut PyTuple_Type {
            Value::Tuple(self.kind())
        } else {
            #[cfg(py315)]
            if ty == &raw mut PyFrozenDict_Type {
                return Value::Dict(self.kind());
            }
            Value::Other
        }
    }

    /// The number of `None`, `True` or `False` in [`Value::Const`].
    ///
    /// Which one it is cannot be predicted, so there must be no branch on it. And it is computed in
    /// 32 bits: on x86-64 an instruction with a result of 8 bits waits for the last use of its
    /// register, which made each item of a list wait for the one before.
    #[inline(always)]
    fn constant(self) -> Option<u32> {
        let o = self.0.as_ptr();
        let is_none = (o == &raw mut _Py_NoneStruct) as u32;
        let is_bool = (self.ty() == &raw mut PyBool_Type) as u32;
        let is_true = (o == &raw mut _Py_TrueStruct) as u32;
        if CONSTANTS_LAST {
            // Compilers turn an "or" into two branches here, but not a sum.
            (is_none + 3 * is_bool - is_true).checked_sub(1)
        } else {
            (is_none | is_bool != 0).then_some(is_bool << 1 >> is_true)
        }
    }

    #[inline(always)]
    pub fn as_str(self) -> Option<Ref<'q, host::Str>> {
        (self.ty() == &raw mut PyUnicode_Type).then(|| self.kind())
    }
    /// The number of `None`, `True` or `False` in [`Value::Const`]. A sum, because compilers turn an "or" into branches
    /// that cannot be predicted, and without a look at the object.
    #[inline(always)]
    pub fn as_const(self) -> Option<u32> {
        let o = self.0.as_ptr();
        let is_none = (o == &raw mut _Py_NoneStruct) as u32;
        let is_true = (o == &raw mut _Py_TrueStruct) as u32;
        let is_false = (o == &raw mut _Py_FalseStruct) as u32;
        (is_none + 2 * is_true + 3 * is_false).checked_sub(1)
    }
    /// The value of a `float`, not of a subclass.
    #[inline(always)]
    pub fn as_float(self) -> Option<f64> {
        // SAFETY: R1, R3, and the type was just checked.
        (self.ty() == &raw mut PyFloat_Type).then(|| unsafe { (*self.cast::<Float>()).value })
    }
    /// A `list`, not a subclass.
    #[inline(always)]
    pub fn as_list(self) -> Option<Ref<'q, host::List>> {
        (self.ty() == &raw mut PyList_Type).then(|| self.kind())
    }
    /// The value of an `int` that fits, not of a subclass.
    #[inline(always)]
    pub fn as_i64(self) -> Option<i64> {
        match (self.ty() == &raw mut PyLong_Type).then(|| self.kind::<Int>().number()) {
            Some(Number::Int(v)) => Some(v),
            _ => None,
        }
    }
    /// An `int`, not a subclass.
    pub fn as_int(self) -> Option<Ref<'q, Int>> {
        (self.ty() == &raw mut PyLong_Type).then(|| self.kind())
    }
    /// What `value` returns for lists and dicts.
    #[inline(always)]
    pub fn container(self) -> Option<Value<'q>> {
        let ty = self.ty();
        if ty == &raw mut PyList_Type {
            let r = self.kind::<host::List>();
            Some(if r.len() == 0 { Value::Empty(*b"[]") } else { Value::List(r) })
        } else if ty == &raw mut PyDict_Type {
            let r = self.kind::<host::Dict>();
            Some(if r.len() == 0 { Value::Empty(*b"{}") } else { Value::Dict(r) })
        } else {
            None
        }
    }
    /// A `dict` or a subclass.
    pub fn as_dict(self) -> Option<Ref<'q, host::Dict>> {
        (self.type_of().flags() & FLAG_DICT != 0).then(|| self.kind())
    }
    /// The contents of a `bytes` object, not of a subclass.
    pub fn as_bytes(self) -> Option<&'q [u8]> {
        if self.ty() != &raw mut PyBytes_Type {
            return None;
        }
        let p = self.cast::<BytesObject>();
        // SAFETY: R1, R3, and the type was just checked: `size` immutable bytes follow the header.
        unsafe { Some(slice::from_raw_parts((&raw const (*p).data).cast(), (*p).ob.size as usize)) }
    }

    /// What an instance of a subclass of exactly one of these four types is.
    pub fn subclass(self) -> Option<Subclass<'q>> {
        match self.type_of().flags() & (FLAG_STR | FLAG_LONG | FLAG_LIST | FLAG_DICT) {
            FLAG_STR => Some(Subclass::Str(self.kind())),
            FLAG_LONG => Some(Subclass::Int(self.kind())),
            FLAG_LIST => Some(Subclass::List(self.kind())),
            FLAG_DICT => Some(Subclass::Dict(self.kind())),
            _ => None,
        }
    }

    pub fn type_name(self) -> TypeName<'q> {
        // SAFETY: R1, R3; `tp_name` is a NUL-terminated string that lives as long as the type, which the object keeps alive,
        // or until `__name__` is set. With the GIL only Python code does that. Without it, CPython stops all threads for it
        // (`type_set_name`), which it cannot do to this one during 'q. That is so since 3.14.1; 3.14.0 has to be refused.
        // `PyType_GetName` would be no safer there, and gives another name for types such as `re.Pattern`.
        TypeName(unsafe { CStr::from_ptr((*self.ty()).name) })
    }
}

/// The name of a type, to be written into a message.
pub struct TypeName<'q>(&'q CStr);
impl fmt::Display for TypeName<'_> {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        for part in self.0.to_bytes().utf8_chunks() {
            f.write_str(part.valid())?;
            if !part.invalid().is_empty() {
                f.write_str("\u{fffd}")?;
            }
        }
        Ok(())
    }
}

pub enum Subclass<'q> {
    Str(Ref<'q, host::Str>),
    Int(Ref<'q, Int>),
    List(Ref<'q, host::List>),
    Dict(Ref<'q, host::Dict>),
}

impl Ref<'_, Int> {
    /// Number of digits and sign (1, 0 or -1).
    #[inline(always)]
    fn size(self) -> (usize, i64) {
        // SAFETY: R1, R3.
        let tag = unsafe { (*self.cast::<Long>()).tag };
        if cfg!(py312) {
            return (tag as usize >> 3, 1 - (tag & 3) as i64);
        }
        // Up to one digit, this is the sign itself. `signum` would be computed in 8-bit registers on x86-64,
        // where each int has to wait for what was in them before.
        let n = tag.unsigned_abs();
        (n, if n <= 1 { tag as i64 } else { tag as i64 >> 63 | 1 })
    }
    /// `i < n`, the number of digits.
    #[inline(always)]
    fn digit(self, i: usize, n: usize) -> u64 {
        assert!(i < n);
        let p = self.cast::<Long>();
        // SAFETY: R1, R3: there are `n` digits. The pointer is derived from the object, not from
        // the one-element array.
        unsafe { *(&raw const (*p).digit).cast::<u32>().add(i) as u64 }
    }

    #[inline(always)]
    pub fn number(self) -> Number {
        let (n, sign) = self.size();
        if n <= 1 {
            return Number::Int(if n == 0 { 0 } else { sign * self.digit(0, n) as i64 });
        }
        let top = if n == 3 { self.digit(2, n) } else { 0 };
        if n > 3 || top >> 4 != 0 {
            return Number::Huge;
        }
        let abs = self.digit(0, n) | self.digit(1, n) << 30 | top << 60;
        match (sign >= 0, i64::try_from(abs)) {
            (true, Ok(v)) => Number::Int(v),
            (true, Err(_)) => Number::Big(abs),
            (false, _) if abs <= 1 << 63 => Number::Int((abs as i64).wrapping_neg()),
            _ => Number::Huge,
        }
    }

    /// `None` if out of range.
    pub fn to_u128(self) -> Option<u128> {
        let (n, sign) = self.size();
        if n > 5 || sign < 0 || (n == 5 && self.digit(4, n) >> 8 != 0) {
            return None;
        }
        Some((0..n).fold(0, |v, i| v | (self.digit(i, n) as u128) << (30 * i)))
    }
}

/// Start and length of the characters. Not a slice: `tail16` also reads the header before them,
/// which a pointer derived from a slice of the characters must not do (found by Miri).
#[derive(Clone, Copy)]
pub struct Ascii<'q>(*const u8, usize, PhantomData<&'q Object>);

type AsciiHeader = crate::layout::Ascii;

impl<'q> Ref<'q, host::Str> {
    #[inline(always)]
    fn header(self) -> (State, usize) {
        let p = self.cast::<AsciiHeader>();
        // SAFETY: R1, R3.
        unsafe { ((*p).state, (*p).length as usize) }
    }

    #[inline(always)]
    pub fn value(self) -> Value<'q> {
        let (state, len) = self.header();
        if state & (STATE_COMPACT | STATE_ASCII) == STATE_COMPACT | STATE_ASCII {
            // SAFETY: R3: the characters follow the header in the same object.
            Value::Ascii(Ascii(unsafe { self.cast::<AsciiHeader>().add(1).cast() }, len, PhantomData))
        } else {
            Value::Str(self)
        }
    }

    /// For a string made by the old wchar_t API and not looked at since. Out of line, because `text` is
    /// a part of the loops.
    #[cfg(not(py312))]
    #[cold]
    #[inline(never)]
    fn make_ready(self) -> Option<()> {
        // SAFETY: R1. This only fills in the fields that `text` reads, or raises an exception of a
        // built-in type. No other is set while something is written.
        unsafe { attempt(|| (PyUnicode_GetLength(self.0.as_ptr()) >= 0).then_some(()))? }
        assert!(self.header().0 & STATE_READY != 0);
        Some(())
    }

    /// Any string, by its storage kind. `None`: out of memory.
    #[inline(always)]
    pub fn text(self) -> Option<Text<'q>> {
        #[cfg(not(py312))]
        if self.header().0 & STATE_READY == 0 {
            self.make_ready()?;
        }
        let p = self.cast::<Unicode>();
        let (state, len) = self.header();
        let compact = state & STATE_COMPACT != 0;
        if compact && state & STATE_ASCII != 0 {
            // SAFETY: R1, R3: a compact ASCII string has `length` immutable bytes after the header.
            return Some(Text::Utf8(unsafe { slice::from_raw_parts(self.cast::<AsciiHeader>().add(1).cast(), len) }));
        }
        // SAFETY: R1, R3: `utf8`, when set, points to `utf8_length` bytes that the string owns;
        // once set it is never replaced or freed before the string. The characters, `length` units
        // of the string's kind and aligned for it, are immutable and come after the header if the
        // string is compact, otherwise at `data`.
        unsafe {
            let utf8 = load(&raw const (*p).utf8);
            if !utf8.is_null() {
                // CPython stores the length first, and `utf8` with release (`unicode_fill_utf8`).
                return Some(Text::Utf8(slice::from_raw_parts(utf8, load(&raw const (*p).utf8_length) as usize)));
            }
            let data = if compact { p.add(1).cast() } else { (*self.cast::<Legacy>()).data };
            assert!(!data.is_null());
            Some(match state >> STATE_KIND_SHIFT & STATE_KIND_MASK {
                1 if state & STATE_ASCII != 0 => Text::Utf8(slice::from_raw_parts(data, len)),
                1 => Text::Ucs1(slice::from_raw_parts(data, len)),
                2 => Text::Ucs2(slice::from_raw_parts(data.cast(), len)),
                4 => Text::Ucs4(slice::from_raw_parts(data.cast(), len)),
                _ => unreachable!(),
            })
        }
    }
}

#[inline(always)]
fn bytes_of<'q>(s: Ascii<'q>) -> &'q [u8] {
    // SAFETY: R1, R3: a compact ASCII string has `length` immutable bytes after the header.
    unsafe { slice::from_raw_parts(s.0, s.1) }
}

impl AsciiStr for Ascii<'_> {
    #[inline(always)]
    fn len(&self) -> usize {
        self.1
    }
    #[inline(always)]
    fn bytes(&self) -> &[u8] {
        bytes_of(*self)
    }
    #[inline(always)]
    fn tail16(&self) -> U8x16 {
        const { assert!(size_of::<AsciiHeader>() >= 16) };
        // SAFETY: R1, R3: the characters follow a header of at least 16 bytes in the same object.
        // The header may end with padding that nobody has ever written to.
        #[cfg(not(gil_disabled))]
        return unsafe { tail(self.0.add(self.1), self.1) };
        // Other threads can write to the header: the hash, and whether the string is interned. Neither is in its last 7 bytes.
        #[cfg(gil_disabled)]
        const {
            assert!(offset_of!(AsciiHeader, hash) + size_of::<isize>() + 7 <= size_of::<AsciiHeader>());
            assert!(offset_of!(AsciiHeader, interned) + 1 + 7 <= size_of::<AsciiHeader>());
        }
        // SAFETY: the same, and the characters end with a zero.
        #[cfg(gil_disabled)]
        return unsafe { tail_from(self.0, self.1) };
    }
}

impl<'q> Ref<'q, host::List> {
    #[inline(always)]
    pub fn len(self) -> usize {
        // SAFETY: R1, R3. The list need not be locked: without the GIL, other threads change the length with atomic operations.
        unsafe { load(&raw const (*self.cast::<Var>()).size) as usize }
    }
    #[inline(always)]
    pub fn get(self, i: usize) -> Option<Ref<'q, Any>> {
        if i >= self.len() {
            return None;
        }
        // SAFETY: R1, R3: `items` has `size` entries, each null or a reference owned by the list,
        // and the list cannot change during 'q.
        unsafe { Ref::new(*(*self.cast::<ListObject>()).items.add(i)) }
    }
    #[inline(always)]
    pub fn items(self) -> &'q [Option<Ref<'q, Any>>] {
        // SAFETY: as above. `items` can be null if there are none, which a slice must not be. `Ref` is
        // transparent around a `NonNull`, for which `None` is null.
        unsafe {
            let items = NonNull::new((*self.cast::<ListObject>()).items.cast_mut().cast());
            slice::from_raw_parts(items.unwrap_or(NonNull::dangling()).as_ptr(), self.len())
        }
    }
}

impl<'q> Ref<'q, host::Tuple> {
    #[inline(always)]
    pub fn get(self, i: usize) -> Option<Ref<'q, Any>> {
        let p = self.cast::<TupleObject>();
        // SAFETY: R1, R3: as for lists, with the entries inside the object.
        unsafe {
            if i >= (*p).ob.size as usize {
                return None;
            }
            Ref::new(*(&raw const (*p).items).cast::<Ptr>().add(i))
        }
    }
}

/// The entries of a dict whose keys belong to several dicts. Entry `n` has the key at `order[n]` in the table and the value
/// at the same place. Which entries of the table this dict uses, only its order says, so there is no other way to them:
/// without the GIL, another thread can be writing the rest.
#[derive(Clone, Copy)]
pub struct SharedEntries<'q> {
    #[cfg(not(gil_disabled))]
    keys: &'q [DictEntry<Option<Ref<'q, Any>>>],
    #[cfg(gil_disabled)]
    keys: *const DictEntry<Option<Ref<'q, Any>>>,
    values: &'q [Option<Ref<'q, Any>>],
    order: &'q [u8],
}

impl<'q> SharedEntries<'q> {
    #[inline(always)]
    pub fn next(&self, pos: &mut DictPos) -> Option<(Ref<'q, Any>, Ref<'q, Any>)> {
        let i = *self.order.get(pos.0 as usize)? as usize;
        pos.0 += 1;
        #[cfg(not(gil_disabled))]
        let key = self.keys.get(i)?.item[0]?;
        #[cfg(gil_disabled)]
        if i >= self.values.len() {
            return None;
        }
        // SAFETY: as for `Ref::shared`, the only place that makes this. `i` comes from the order, which names only entries
        // that were there before the dict used them, and those do not change.
        #[cfg(gil_disabled)]
        let key = unsafe { (*self.keys.add(i)).item[0]? };
        Some((key, (*self.values.get(i)?)?))
    }
}

impl<'q> Ref<'q, host::Dict> {
    #[inline(always)]
    pub fn len(self) -> usize {
        // SAFETY: R1, R3. As for lists: the dict need not be locked.
        unsafe { load(&raw const (*self.cast::<DictObject>()).used) as usize }
    }
    /// The entries as they are stored, so `None` where one was deleted. The positions are those of
    /// [`Self::next`]. Only for the usual kind of dict: with keys of its own that are exactly `str`.
    #[inline(always)]
    pub fn entries(self, _: &DictLayout) -> Option<host::Entries<'q, PyHost>> {
        let d = self.cast::<DictObject>();
        // SAFETY: R1, R3, and `DictLayout` for the key table. A dict always has one. If it has no separate values,
        // the table is its own, which only Python code can change, or the one that all empty dicts share, which
        // nobody can. All `entries` of its entries are initialised, and are two pointers each, null or a
        // reference of the dict. `Ref` is transparent around a `NonNull`, for which `None` is null.
        unsafe {
            let keys = (*d).keys;
            if !(*d).values.is_null() || (*keys).kind != KEYS_UNICODE {
                return None;
            }
            Some(Self::table(keys))
        }
    }
    /// The same for a dict that shares its keys with others and has only the values for itself.
    #[inline(always)]
    pub fn shared(self, layout: &DictLayout) -> Option<SharedEntries<'q>> {
        if !SHARED_ENTRIES || !layout.shared {
            return None;
        }
        let d = self.cast::<DictObject>();
        // SAFETY: as for `entries`, except that the table belongs to several dicts, all of which keep it alive.
        // Keys are only added behind those that are there. With the GIL only Python code does that. There is room for
        // `capacity` values, of which those that have a key are initialised, as the garbage collector visits them all.
        // Then follow the positions, of which `size` are in use.
        //
        // Without the GIL, other dicts can add keys at any time, and `entries` says nothing about the keys that this one
        // uses: it is stored after the key and without an order, so it can be too large and too small. But in the releases
        // without the GIL all `capacity` values are initialised (`new_dict_with_shared_keys`, `_PyObject_InitInlineValues`).
        unsafe {
            let (keys, v) = ((*d).keys, (*d).values);
            if v.is_null() || (*keys).kind != KEYS_SHARED {
                return None;
            }
            #[cfg(not(gil_disabled))]
            let keys = Self::table(keys); // here, because the order of these reads decides how the loop is compiled
            let values = (&raw const (*v).values).cast::<Option<Ref<'q, Any>>>();
            let capacity = (*v).capacity as usize;
            #[cfg(gil_disabled)]
            let (keys, len) = (Self::first(keys), capacity);
            #[cfg(not(gil_disabled))]
            let len = capacity.min(keys.len());
            Some(SharedEntries {
                keys,
                values: slice::from_raw_parts(values, len),
                order: slice::from_raw_parts(values.add(capacity).cast(), (*v).size as usize),
            })
        }
    }
    /// # Safety
    /// `keys` is the table of a dict that stays as it is for `'q`, with keys that are exactly `str`.
    #[inline(always)]
    unsafe fn table(keys: *const DictKeys) -> host::Entries<'q, PyHost> {
        // SAFETY: see `entries`.
        unsafe { slice::from_raw_parts(Self::first(keys), (*keys).entries as usize) }
    }
    /// Where the entries begin.
    ///
    /// # Safety
    /// `keys` is the table of a dict that stays alive for `'q`, with keys that are exactly `str`.
    #[inline(always)]
    unsafe fn first(keys: *const DictKeys) -> *const DictEntry<Option<Ref<'q, Any>>> {
        // SAFETY: see `entries`.
        unsafe { keys.add(1).cast::<u8>().add(1 << (*keys).log2_index_bytes).cast() }
    }
    #[inline(always)]
    pub fn next(self, pos: &mut DictPos) -> Option<(Ref<'q, Any>, Ref<'q, Any>)> {
        let (mut k, mut v) = (null_mut(), null_mut());
        // SAFETY: R1. PyDict_Next runs no Python code and checks `pos` against the current state
        // of the dict. On success the dict owns `k` and `v` and cannot change during 'q.
        unsafe {
            if PyDict_Next(self.0.as_ptr(), &mut pos.0, &mut k, &mut v) == 0 {
                return None;
            }
            Some((Ref::new(k)?, Ref::new(v)?))
        }
    }
}

/// Proof that key tables have the layout [`DictKeys`] in the CPython that this runs on. Unlike those of the
/// other structs, it is private to CPython, so it has to be known for the release and not only for the headers.
pub struct DictLayout {
    /// That of [`DictValues`], too.
    shared: bool,
}

impl DictLayout {
    /// `fast` is `_braced.fast_objects`: `_braced` builds dicts with the same layout, so it knows on which releases
    /// that was tested, what the environment says, and whether its test at import has passed. Then "dict" is in
    /// there. `dict` is any dict of the usual kind, to compare with the exported function, and `attributes` one that
    /// shares its keys. If there is none, such dicts are read with that function.
    ///
    /// Who replaces that attribute before this module is imported vouches for the layout, as with the variable
    /// `BRACED_UNTESTED_OBJECTS`.
    pub fn check(gil: &mut Gil, fast: &Owned<Any>, dict: &Owned<Any>, attributes: Option<&Owned<Any>>) -> Option<Self> {
        let Value::Tuple(names) = fast.borrow(gil).value() else { return None };
        let mut names = (0..).map_while(|i| names.get(i));
        if !DICT_ENTRIES || !names.any(|s| matches!(s.value(), Value::Ascii(s) if s.bytes() == b"dict")) {
            return None;
        }
        // one after the other, as only the last one is sure to be locked
        Gil::locked(gil, |gil| gil, dict, |gil| Self::finds_own(dict.borrow(gil)))?;
        let layout = DictLayout { shared: true };
        let shared = attributes.is_some_and(|d| {
            Gil::locked(gil, |gil| gil, d, |gil| d.borrow(gil).as_dict().is_some_and(|d| layout.finds_shared(d)))
        });
        Some(DictLayout { shared })
    }

    fn finds_own(dict: Ref<Any>) -> Option<()> {
        let layout = DictLayout { shared: true };
        let dict = dict.as_dict()?;
        let mut pos = DictPos::default();
        let mut found = 0;
        for (i, entry) in dict.entries(&layout)?.iter().enumerate() {
            let [Some(k), Some(v)] = entry.item else { continue };
            let (k2, v2) = dict.next(&mut pos)?;
            if k.0 != k2.0 || v.0 != v2.0 || pos.0 != i as isize + 1 {
                return None;
            }
            found += 1;
        }
        (found != 0 && found == dict.len() && dict.next(&mut pos).is_none()).then_some(())
    }

    pub fn reads_shared(&self) -> bool {
        self.shared
    }

    fn finds_shared(&self, dict: Ref<host::Dict>) -> bool {
        let Some(entries) = dict.shared(self) else { return false };
        let (mut mine, mut pos) = (DictPos::default(), DictPos::default());
        let mut n = 0;
        while let Some((k, v)) = entries.next(&mut mine) {
            n += 1;
            if !dict.next(&mut pos).is_some_and(|(k2, v2)| k.0 == k2.0 && v.0 == v2.0 && pos.0 == n as isize) {
                return false;
            }
        }
        n != 0 && n == entries.order.len() && n == dict.len() && dict.next(&mut pos).is_none()
    }
}

/// The types of the `datetime` module, from its C API rather than its attributes, which anybody
/// can replace: the layouts are only valid for the original types.
pub struct DateTimeTypes {
    date: Owned<Any>,
    datetime: Owned<Any>,
    time: Owned<Any>,
    delta: Owned<Any>,
    utc: Owned<Any>,
}

pub enum Moment {
    Date(Date),
    Time(Time, bool),
    DateTime(Date, Time, Zone),
}

impl DateTimeTypes {
    pub fn into_array(self) -> [Owned<Any>; 5] {
        let DateTimeTypes { date, datetime, time, delta, utc } = self;
        [date, datetime, time, delta, utc]
    }
    /// What `o` is if its type is exactly `date`, `time` or `datetime`.
    pub fn read(&self, o: Ref<Any>) -> Option<Moment> {
        let date = |d: &[u8]| Date { year: u16::from_be_bytes([d[0], d[1]]), month: d[2], day: d[3] };
        let time = |d: &[u8]| Time {
            hour: d[0],
            minute: d[1],
            second: d[2],
            micros: u32::from_be_bytes([0, d[3], d[4], d[5]]),
        };
        let ty = o.type_of();
        if ty.is(&self.datetime) {
            let p = o.cast::<DateTimeObject>();
            // SAFETY: R1, R3, and the type was just checked. `tz` is only there if `has_tz`.
            let (data, zone) = unsafe {
                let zone = if (*p).has_tz == 0 {
                    Zone::Naive
                } else if (*p).tz == self.utc.0.as_ptr() {
                    Zone::Utc
                } else {
                    Zone::Other
                };
                ((*p).data, zone)
            };
            Some(Moment::DateTime(date(&data[..4]), time(&data[4..]), zone))
        } else if ty.is(&self.date) {
            // SAFETY: as above.
            Some(Moment::Date(date(unsafe { &(*o.cast::<DateObject>()).data })))
        } else if ty.is(&self.time) {
            let p = o.cast::<TimeObject>();
            // SAFETY: as above.
            let (data, has_tz) = unsafe { ((*p).data, (*p).has_tz != 0) };
            Some(Moment::Time(time(&data), has_tz))
        } else {
            None
        }
    }

    /// The timezone of a `datetime`.
    pub fn zone<'q>(&self, o: Ref<'q, Any>) -> Option<Ref<'q, Any>> {
        if !o.type_of().is(&self.datetime) {
            return None;
        }
        let p = o.cast::<DateTimeObject>();
        // SAFETY: as in `read`; the immutable object owns a reference to the timezone.
        unsafe { if (*p).has_tz == 0 { None } else { Ref::new((*p).tz) } }
    }

    /// Days and seconds of a `timedelta` (or subclass).
    pub fn delta(&self, o: Ref<Any>) -> Option<(i32, i32)> {
        // SAFETY: R1, R2; both arguments are types.
        if unsafe { PyType_IsSubtype(o.ty(), self.delta.0.as_ptr().cast()) } == 0 {
            return None;
        }
        let p = o.cast::<DeltaObject>();
        // SAFETY: R1, R3, and the type was just checked.
        unsafe { Some(((*p).days, (*p).seconds)) }
    }
}

impl<K> Owned<K> {
    #[inline(always)]
    pub fn borrow<'q>(&'q self, _gil: &'q Gil) -> Ref<'q, K> {
        Ref(self.0, PhantomData) // R1 from R2 or R4, and `_gil` keeps Python from running
    }
    /// For C functions, which may run Python code.
    #[inline(always)]
    fn ptr(&self, _: &Settled) -> Ptr {
        self.0.as_ptr()
    }
}

impl Owned<Any> {
    /// # Safety
    /// `p` is null or a reference that the caller owns and gives away.
    pub unsafe fn new(p: Ptr) -> Option<Self> {
        Some(Owned(NonNull::new(p)?, PhantomData))
    }
}

/// Arguments of a METH_FASTCALL | METH_KEYWORDS call: positional ones, then keyword values.
pub struct Args<'a> {
    values: &'a [Ptr],
    positional: usize,
    names: Ptr,
}

impl<'a> Args<'a> {
    /// # Safety
    /// The arguments CPython passed to such a function, which has just been entered. `get` and
    /// `name` are not called after the first use of the `Gil` by `&mut`, other than to raise.
    #[inline(always)]
    pub unsafe fn new(args: *const Ptr, nargs: isize, names: Ptr) -> Self {
        // SAFETY: `names` is null or a tuple with one entry per value after the positional ones;
        // `args` is only null if there are none at all.
        unsafe {
            let n = nargs + if names.is_null() { 0 } else { (*names.cast::<Var>()).size };
            let values = if n == 0 { &[] } else { slice::from_raw_parts(args, n as usize) };
            Args { values, positional: nargs as usize, names }
        }
    }
    #[inline(always)]
    pub fn positional(&self) -> usize {
        self.positional
    }
    /// Arguments, positional and by keyword.
    pub fn len(&self) -> usize {
        self.values.len()
    }
    #[inline(always)]
    pub fn get<'q>(&'q self, _gil: &'q Gil, i: usize) -> Option<Ref<'q, Any>> {
        // SAFETY: R1: nothing has happened to the arguments yet that could free them. The caller
        // need not keep them alive longer than that: `functools.partial` passes the contents of a
        // tuple that a callback can replace.
        unsafe { Ref::new(*self.values.get(i)?) }
    }
    /// Name of the value at `i`, if it was passed by keyword.
    #[inline(always)]
    pub fn name<'q>(&'q self, _gil: &'q Gil, i: usize) -> Option<&'q [u8]> {
        // SAFETY: as in `get`; `names` is null or an exact tuple.
        let names = unsafe { Ref::new(self.names)? }.kind::<host::Tuple>();
        match names.get(i.checked_sub(self.positional)?)?.value() {
            Value::Ascii(s) => Some(bytes_of(s)),
            _ => Some(b"?"),
        }
    }
}

/// Everything that can run Python code, hence `&mut self`. `None` and `false` mean that a Python
/// exception is set, unless stated otherwise.
///
/// Each of them calls `settle` before anything else, see R4, unless it says why not.
impl Gil {
    /// # Safety
    /// The thread is attached, and until it returns to Python no Python code runs except through
    /// the result. `room` outlives the result. With the GIL it may be shared with other `Gil`s, of other threads, too;
    /// without it, it is not used.
    #[inline(always)]
    pub unsafe fn assume(room: &Room) -> Self {
        // Sharing is fine because whatever leads to another `Gil`, or lets another thread run, empties
        // the list first.
        #[cfg(not(gil_disabled))]
        return Gil { room: NonNull::from(room), owing: Cell::new(0) };
        #[cfg(gil_disabled)]
        return {
            let _ = room;
            Gil { room: PhantomData }
        };
    }

    #[cfg(not(gil_disabled))]
    #[inline(always)]
    fn slot(&self, i: usize) -> Option<&Cell<Ptr>> {
        // SAFETY: the list outlives `self`, and its entries are only accessed through `Cell`.
        unsafe { self.room.as_ref() }.0.get(i)
    }

    /// A handle whose reference is owed, if there is room. Without the GIL it is taken.
    #[inline(always)]
    pub fn hold<'q, K>(&'q self, r: Ref<'q, K>) -> Owned<K> {
        #[cfg(not(gil_disabled))]
        if let Some(h) = self.hold_if_room(r) {
            return h;
        }
        r.to_owned()
    }

    /// The same without a call. `None`: there is no room.
    #[inline(always)]
    pub fn hold_if_room<'q, K>(&'q self, r: Ref<'q, K>) -> Option<Owned<K>> {
        #[cfg(not(gil_disabled))]
        {
            let n = self.owing.get();
            let slot = self.slot(n)?;
            slot.set(r.0.as_ptr());
            self.owing.set(n + 1);
            Some(Owned(r.0, PhantomData))
        }
        #[cfg(gil_disabled)]
        Some(r.to_owned())
    }

    /// Takes the owed references.
    #[inline(always)]
    fn settle(&mut self) -> Settled<'_> {
        #[cfg(not(gil_disabled))]
        if self.owing.get() != 0 {
            self.settle_all();
        }
        Settled(PhantomData)
    }
    #[cfg(not(gil_disabled))]
    #[inline(never)]
    fn settle_all(&mut self) {
        for i in 0..self.owing.replace(0) {
            let Some(slot) = self.slot(i) else { break };
            // SAFETY: R4.
            unsafe { incref(slot.get()) }
        }
    }

    /// Runs `f`, and keeps other threads from changing the container until it returns or calls something that can wait. This can
    /// wait, too, before and after `f`: for the lock, and for that of the container around it if that had been given up. Then
    /// other threads run and can have the locks of all containers around. See `Include/cpython/critical_section.h`. With the
    /// GIL it only runs `f`.
    ///
    /// `gil` finds the `Gil` in what `f` gets.
    #[inline(always)]
    pub fn locked<T, K, R>(t: &mut T, gil: impl FnOnce(&mut T) -> &mut Gil, o: &Owned<K>, f: impl FnOnce(&mut T) -> R) -> R {
        #[cfg(not(gil_disabled))]
        let _ = (gil, o);
        #[cfg(gil_disabled)]
        let section = UnsafeCell::new(MaybeUninit::uninit());
        #[cfg(gil_disabled)]
        let _section = Locking::new(gil(t), o, &section);
        f(t)
    }

    #[inline(always)]
    pub fn release<K>(&mut self, o: Owned<K>) {
        #[cfg(not(gil_disabled))]
        {
            let last = self.owing.get().wrapping_sub(1);
            if self.slot(last).is_some_and(|slot| slot.get() == o.0.as_ptr()) {
                return self.owing.set(last);
            }
        }
        self.give_back(Owned(o.0, PhantomData))
    }
    /// `release` where speed does not matter.
    #[inline(never)]
    pub fn discard<K>(&mut self, o: Owned<K>) {
        self.release(o)
    }
    #[inline(never)]
    fn give_back(&mut self, o: Owned<Any>) {
        // SAFETY: R2. If this is not the last reference, nothing else happens.
        if !unsafe { decref_shared(o.0.as_ptr()) } {
            let at = self.settle();
            // SAFETY: R2; no `Ref` exists because `self` is borrowed mutably.
            unsafe { Py_DecRef(o.ptr(&at)) }
        }
    }

    pub fn call(&mut self, f: &Owned<Any>, arg: &Owned<Any>) -> Option<Owned<Any>> {
        let at = self.settle();
        // SAFETY: R2 for both; no `Ref` exists because `self` is borrowed mutably.
        unsafe { Owned::new(call(f.ptr(&at), arg.ptr(&at))) }
    }

    pub fn call_method(&mut self, o: &Owned<Any>, name: &Owned<Any>, arg: Option<&Owned<Any>>) -> Option<Owned<Any>> {
        let at = self.settle();
        // SAFETY: as above.
        unsafe { Owned::new(call_method(o.ptr(&at), name.ptr(&at), arg.map_or(null_mut(), |a| a.ptr(&at)))) }
    }

    pub fn get_attr<K>(&mut self, o: &Owned<Any>, name: &Owned<K>) -> Option<Owned<Any>> {
        let at = self.settle();
        // SAFETY: as above.
        unsafe { Owned::new(PyObject_GetAttr(o.ptr(&at), name.ptr(&at))) }
    }

    /// `None` with an exception, or without one if there is no such attribute.
    pub fn get_optional_attr(&mut self, o: &Owned<Any>, name: &Owned<Any>) -> Option<Owned<Any>> {
        let at = self.settle();
        let mut v = null_mut();
        // SAFETY: as above. `v` is set to a new reference, or to null.
        unsafe {
            #[cfg(py313)]
            PyObject_GetOptionalAttr(o.ptr(&at), name.ptr(&at), &mut v);
            #[cfg(not(py313))]
            _PyObject_LookupAttr(o.ptr(&at), name.ptr(&at), &mut v);
            Owned::new(v)
        }
    }

    /// Where the instances of `ty` have the attribute `name`. `None` if it is anything but a name in `__slots__` of
    /// `ty` itself.
    pub fn member(&mut self, ty: Owned<Any>, name: &Owned<Any>) -> Result<Option<Member>, NoMemory> {
        let Some(descr) = self.get_attr(&ty, name) else {
            let failed = self.forgive();
            self.discard(ty);
            return failed.map(|()| None);
        };
        let found = ty.borrow(self).member(descr.borrow(self));
        self.discard(descr);
        Ok(match found {
            Some((version, offset)) => Some(Member { ty, version, offset }),
            None => {
                self.discard(ty);
                None
            }
        })
    }

    /// An exception other than `MemoryError` means no.
    pub fn has_attr(&mut self, o: &Owned<Any>, name: &Owned<Any>) -> Result<bool, NoMemory> {
        let at = self.settle();
        // SAFETY: as above.
        let r = unsafe { has_attr(o.ptr(&at), name.ptr(&at)) };
        if r < 0 {
            self.forgive()?;
        }
        Ok(r == 1)
    }

    /// Whether the dict has this key. An exception other than `MemoryError` means no.
    pub fn contains(&mut self, dict: &Owned<host::Dict>, key: &Owned<Any>) -> Result<bool, NoMemory> {
        let at = self.settle();
        // SAFETY: as above. This may call `__eq__` of keys in the dict, which is why the dict has
        // to be owned.
        let r = unsafe { PyDict_Contains(dict.ptr(&at), key.ptr(&at)) };
        if r < 0 {
            self.forgive()?;
        }
        Ok(r == 1)
    }

    pub fn import(&mut self, name: &CStr) -> Option<Owned<Any>> {
        self.settle();
        // SAFETY: attached; the name is NUL-terminated.
        unsafe { Owned::new(PyImport_ImportModule(name.as_ptr())) }
    }

    /// The module if it has been imported already.
    pub fn imported(&mut self, name: &Owned<Any>) -> Result<Option<Owned<Any>>, NoMemory> {
        let at = self.settle();
        // SAFETY: R2.
        let m = unsafe { Owned::new(PyImport_GetModule(name.ptr(&at))) };
        if m.is_none() {
            self.forgive()?;
        }
        Ok(m)
    }

    /// From the capsule that `datetime` has for C code. `PyCapsule_Import` would get it, too, but makes
    /// an `ImportError` of whatever goes wrong. `None`: a Python exception is set.
    pub fn datetime_types(&mut self, capsule: &Owned<Any>) -> Option<DateTimeTypes> {
        let at = self.settle();
        // SAFETY: R2. The name says that a capsule holds a `PyDateTime_CAPI`, whose first members are
        // references to these objects (R3). The capsule is alive until they have been copied.
        unsafe {
            let api = PyCapsule_GetPointer(capsule.ptr(&at), c"datetime.datetime_CAPI".as_ptr()).cast::<DateTimeApi>();
            let own = |p| Ref::<Any>::new(p).map(Ref::to_owned);
            let DateTimeApi { date, datetime, time, delta, utc, .. } = *api.as_ref()?;
            Some(DateTimeTypes {
                date: own(date)?,
                datetime: own(datetime)?,
                time: own(time)?,
                delta: own(delta)?,
                utc: own(utc)?,
            })
        }
    }

    /// An interned string.
    #[inline(never)]
    pub fn intern(&mut self, s: &CStr) -> Option<Owned<Any>> {
        self.settle();
        // SAFETY: attached; NUL-terminated.
        unsafe { Owned::new(PyUnicode_InternFromString(s.as_ptr())) }
    }

    /// Has CPython store the UTF-8 form in the string, if it can. Leaves no exception.
    ///
    /// If the string has surrogates this could run Python code (a replaced "strict" error handler),
    /// whose result would be stored, so the core does not ask for it then.
    #[cold]
    #[inline(never)]
    pub fn cache_utf8(&mut self, s: &Owned<host::Str>) {
        let at = self.settle();
        // SAFETY: attached; R2; the length may be null. The string owns the result.
        unsafe {
            if PyUnicode_AsUTF8AndSize(s.ptr(&at), null_mut()).is_null() {
                PyErr_Clear();
            }
        }
    }

    /// Has `f` called when the interpreter ends, after the last Python code (but for finalisers of objects in cycles),
    /// or when Python code takes the capsule that does it out of the dict of the interpreter, or puts something in its
    /// place. `false`: an exception is set. `f` can have been called.
    ///
    /// # Safety
    /// `f` can be called with the thread attached and any pointer.
    pub unsafe fn at_exit(&mut self, key: &CStr, f: unsafe extern "C" fn(Ptr)) -> bool {
        self.settle();
        // SAFETY: attached. The dict of the interpreter is borrowed and lives as long as it; the
        // capsule needs some pointer other than null. The capsule calls `f` when it is freed.
        unsafe {
            let dict = PyInterpreterState_GetDict(PyInterpreterState_Get());
            if dict.is_null() {
                PyErr_NoMemory();
                return false;
            }
            let capsule = PyCapsule_New(dict.cast(), null(), Some(f));
            if capsule.is_null() {
                return false;
            }
            let r = PyDict_SetItemString(dict, key.as_ptr(), capsule);
            Py_DecRef(capsule);
            r == 0
        }
    }

    /// Whether `f` has returned `true`, now or before; after that it is not called again. Only one thread at a time calls it.
    /// `f` must not run Python code, which could come back here and wait for itself.
    pub fn once(&mut self, step: &Step, f: impl FnOnce() -> bool) -> bool {
        self.settle();
        if step.done.load(Ordering::Acquire) {
            return true;
        }
        #[cfg(gil_disabled)]
        let mine = loop {
            if !step.busy.swap(true, Ordering::Acquire) {
                break true;
            }
            // SAFETY: attached, and nothing is borrowed that other threads could change, see R1. At the end of the interpreter,
            // a thread that is stopped for ever can be at it, but then there is no other one to wait for.
            unsafe {
                if Py_IsFinalizing() != 0 {
                    break false;
                }
                let thread = PyEval_SaveThread();
                std::thread::yield_now();
                PyEval_RestoreThread(thread);
            }
        };
        let ok = step.done.load(Ordering::Acquire) || f();
        if ok {
            step.done.store(true, Ordering::Release);
        }
        #[cfg(gil_disabled)]
        if mine {
            step.busy.store(false, Ordering::Release);
        }
        ok
    }

    /// Whether this is an interpreter other than the main one.
    pub fn in_subinterpreter(&self) -> bool {
        // SAFETY: attached.
        unsafe { PyInterpreterState_Get() != PyInterpreterState_Main() }
    }

    /// Runs Python code only before 3.12, where making the exception for a failure can start the
    /// garbage collector. Since then that has to wait for the interpreter loop. Before 3.12 the owed
    /// references are therefore taken first, unless `counter` shows that this call cannot fail.
    pub fn enter_recursive(&mut self, counter: Option<&RecursionCounter>) -> bool {
        if cfg!(not(py312)) && !counter.is_some_and(RecursionCounter::far_from_limit) {
            self.settle();
        }
        // SAFETY: attached; the string is NUL-terminated.
        unsafe { Py_EnterRecursiveCall(c" in braced.dumps".as_ptr()) == 0 }
    }

    /// Must be paired with a successful `enter_recursive`; an unpaired call only miscounts.
    /// Just a counter.
    pub fn leave_recursive(&mut self) {
        // SAFETY: attached.
        unsafe { Py_LeaveRecursiveCall() }
    }

    /// New `bytes` holding `data`.
    #[inline]
    pub fn bytes(&mut self, data: &[u8]) -> Option<Owned<Any>> {
        self.settle();
        // SAFETY: pointer and length come from a slice, whose length fits in isize.
        unsafe { Owned::new(PyBytes_FromStringAndSize(data.as_ptr().cast(), data.len() as isize)) }
    }

    pub fn clear_error(&mut self) {
        self.settle();
        // SAFETY: attached.
        unsafe { PyErr_Clear() }
    }

    /// Whether there is a current exception and it is a `MemoryError`.
    pub fn no_memory(&self) -> bool {
        // SAFETY: attached. Neither runs Python code.
        unsafe { !PyErr_Occurred().is_null() && PyErr_ExceptionMatches(PyExc_MemoryError) != 0 }
    }

    /// Clears the current exception, if any, after which it counts as an answer. A `MemoryError` is
    /// none and becomes the result.
    pub fn forgive(&mut self) -> Result<(), NoMemory> {
        let no_memory = self.no_memory();
        self.clear_error();
        if no_memory { Err(NoMemory) } else { Ok(()) }
    }

    /// Takes the current exception, if any, so that cleaning up can run Python code.
    #[cold]
    pub fn take_error(&mut self) -> Option<Owned<Any>> {
        self.settle();
        // SAFETY: attached; the result is null or a new reference.
        unsafe { Owned::new(take_raised()) }
    }

    /// Raises an exception that came from `take_error`.
    #[cold]
    pub fn raise_again(&mut self, e: Owned<Any>) {
        let at = self.settle();
        // SAFETY: attached; `e` is an exception, and the reference is given away.
        unsafe { set_raised(e.ptr(&at)) }
    }

    /// Raises `exc(msg)`, with `cause` as its cause. There must be no current exception.
    #[cold]
    pub fn raise(&mut self, exc: Exc, msg: &str, cause: Option<Owned<Any>>) {
        let at = self.settle();
        // SAFETY: attached; every pointer is checked or allowed to be null where it is passed,
        // and the references follow the documented ownership of each function.
        unsafe {
            let ty = match exc {
                Exc::Encode(ref e) => e.ptr(&at),
                Exc::Runtime => PyExc_RuntimeError,
                Exc::Recursion => PyExc_RecursionError,
                Exc::System => PyExc_SystemError,
                Exc::Import => PyExc_ImportError,
                Exc::Type => PyExc_TypeError,
            };
            let text = PyUnicode_FromStringAndSize(msg.as_ptr().cast(), msg.len() as isize);
            if !text.is_null() {
                PyErr_SetObject(ty, text);
                Py_DecRef(text);
            }
            if let Some(cause) = cause {
                let e = take_raised();
                if e.is_null() {
                    return self.release(cause);
                }
                PyException_SetCause(e, cause.ptr(&at)); // steals the reference
                set_raised(e);
            }
        }
    }

    #[cold]
    pub fn raise_no_memory(&mut self) {
        self.settle();
        // SAFETY: attached.
        unsafe { PyErr_NoMemory() };
    }
}

/// `f()`, without the exception if it fails, for calls that are made while objects are borrowed: no
/// Python code runs.
///
/// Before 3.12 making an exception can start the garbage collector, and with it finalizers and
/// `gc.callbacks`. So the collector is off during the call. Nobody can see that, as nothing else runs
/// in the meantime; a collection that is due starts when the next container is made. Since 3.12
/// collections only start in the interpreter loop.
///
/// Without the GIL the call must not wait either, as the locks of containers would be given up meanwhile. Neither
/// CPython's allocator nor `tracemalloc` does, and for a `MemoryError` CPython does not: `get_memory_error` and
/// `MemoryError_dealloc` in `Objects/exceptions.c`, like `Python/tracemalloc.c`, take their lock with
/// `_Py_LOCK_DONT_DETACH`. An allocator that a program sets with `PyMem_SetAllocator` must not wait with its thread state
/// detached. CPython needs that, too: `py_list_resize` and `dictresize` allocate while the list or dict is locked, and go on
/// with what they have read before.
///
/// # Safety
/// The thread is attached. There is no current exception. `f` does not panic, and all it does is to
/// call a function of CPython that can neither release the GIL, wait, nor run Python code, except through the
/// garbage collector, and that sets an exception of a built-in type if the result is `None`.
#[inline(always)]
unsafe fn attempt<R>(f: impl FnOnce() -> Option<R>) -> Option<R> {
    // SAFETY: attached.
    #[cfg(not(py312))]
    let on = unsafe { PyGC_Disable() } != 0;
    let r = f();
    if r.is_none() {
        // SAFETY: attached. The exception refers at most to the one that is being handled, which has
        // other references, so that nothing else is freed.
        unsafe { PyErr_Clear() }
    }
    #[cfg(not(py312))]
    if on {
        // SAFETY: attached. Starts no collection.
        unsafe { PyGC_Enable() };
    }
    r
}

/// Output memory: `bytes` objects that nobody else has seen yet. Needs the attached thread like
/// [`Gil`], but making and freeing them runs no Python code, also if it fails, see [`attempt`].
pub struct BytesMemory(PhantomData<*mut ()>);

impl Gil {
    pub fn memory(&self) -> BytesMemory {
        BytesMemory(PhantomData)
    }
}

impl Memory for BytesMemory {
    type Block = Block;
    fn alloc(&mut self, n: usize) -> Option<Block> {
        if cfg!(gil_disabled) && n > isize::MAX as usize / 2 {
            return None; // CPython would make another exception than a `MemoryError`, see `attempt`
        }
        // SAFETY: the thread is attached, as this type is not `Send` and lives no longer than the
        // call from Python. A null pointer asks for arbitrary contents; a size that does not fit
        // is an error. All of its errors are of built-in types. The core asks for memory only while it writes,
        // when no exception is set: one that is raised ends the writing.
        unsafe {
            let size = isize::try_from(n).ok()?;
            let object = attempt(|| NonNull::new(PyBytes_FromStringAndSize(core::ptr::null(), size)))?;
            let data = NonNull::new(PyBytes_AsString(object.as_ptr()).cast())?;
            Some(Block { object, data, len: n })
        }
    }
}

/// Invariant: owns the only reference to a `bytes` object with `len` bytes at `data`.
pub struct Block {
    object: NonNull<Object>,
    data: NonNull<u8>,
    len: usize,
}

impl Block {
    /// The first `n` bytes as a `bytes` object. `None`: a Python exception is set, and making it can
    /// have run Python code before 3.12.
    pub fn finish(self, gil: &mut Gil, n: usize) -> Option<Owned<Any>> {
        assert!(n <= self.len);
        gil.settle();
        let mut o = ManuallyDrop::new(self).object.as_ptr();
        // SAFETY: the invariant is what `_PyBytes_Resize` asks for. It replaces the object, and on
        // failure leaves null in its place.
        unsafe {
            _PyBytes_Resize(&mut o, n as isize);
            Owned::new(o)
        }
    }
}
impl Drop for Block {
    fn drop(&mut self) {
        // SAFETY: the invariant; freeing a `bytes` object runs no Python code.
        unsafe { Py_DecRef(self.object.as_ptr()) }
    }
}
impl Deref for Block {
    type Target = [u8];
    #[inline(always)]
    fn deref(&self) -> &[u8] {
        // SAFETY: the invariant. The contents start out arbitrary, but they come from outside of
        // Rust, so that they are some bytes. The core only reads what it has written.
        unsafe { slice::from_raw_parts(self.data.as_ptr(), self.len) }
    }
}
impl DerefMut for Block {
    #[inline(always)]
    fn deref_mut(&mut self) -> &mut [u8] {
        // SAFETY: as above, and nobody else has a reference.
        unsafe { slice::from_raw_parts_mut(self.data.as_ptr(), self.len) }
    }
}

/// Memory ran out. No exception is set.
#[derive(Debug)]
pub struct NoMemory;

pub enum Exc<'a> {
    Encode(&'a Owned<Any>),
    Runtime,
    Recursion,
    System,
    Import,
    Type,
}

/// Transfers the reference to C; null for `None`. For handles from a C function, whose reference
/// is never owed.
pub fn into_raw(o: Option<Owned<Any>>) -> Ptr {
    o.map_or(null_mut(), |o| o.0.as_ptr())
}

/// Levels between the point at which `Py_EnterRecursiveCall` can fail and the point at which the owed references are
/// taken anyway. This is for a mistake in reading the comparisons in [`RecursionCounter::far_from_limit`]: a count
/// taken before instead of after the change, or `>` read as `>=`. It does not make up for a path to the function that
/// raises that is missing there; that is why the counter is only used on the releases that were read.
#[cfg(not(py312))]
const RECURSION_MARGIN: core::ffi::c_int = 64;

/// Proof that [`ThreadState::recursion`] is the counter of `Py_EnterRecursiveCall` in the CPython this runs on.
pub struct RecursionCounter(());

impl RecursionCounter {
    /// Made at import, before 3.12 only, where `_braced.layouts_allowed` is true: on a release that was tested, or with
    /// `BRACED_UNTESTED_OBJECTS`, and not with `BRACED_SAFE_OBJECTS`, as for the other layouts. A call of
    /// `Py_EnterRecursiveCall` has to move the counter by one level and `Py_LeaveRecursiveCall` back. Without the
    /// proof the owed references are taken before every call. A Python exception is never left.
    ///
    /// Listing a release as tested includes reading the functions named in [`Self::far_from_limit`] again.
    #[cfg(not(py312))]
    pub fn check(gil: &mut Gil) -> Option<Self> {
        gil.settle();
        // SAFETY: attached, so there is a thread state, which stays the same and alive while this thread is in braced.
        // The layout of its start is checked by build.rs against the headers of this version. Nothing in between
        // runs Python code, except a failing `Py_EnterRecursiveCall`, before which nothing is owed.
        unsafe {
            let thread = PyThreadState_Get();
            let count = || (&raw const (*thread).recursion).read();
            let before = count();
            if Py_EnterRecursiveCall(c" in braced".as_ptr()) != 0 {
                PyErr_Clear();
                return None;
            }
            let during = count();
            Py_LeaveRecursiveCall();
            (during == before.wrapping_sub(1) && count() == before).then_some(RecursionCounter(()))
        }
    }

    /// Whether `Py_EnterRecursiveCall`, called right after this with nothing in between, cannot run Python code.
    #[cfg(py312)]
    fn far_from_limit(&self) -> bool {
        true
    }
    /// Whether `Py_EnterRecursiveCall`, called right after this with nothing in between, cannot run Python code.
    ///
    /// Read in CPython 3.11.9 to 3.11.18, in which `Python/ceval.c`, `Include/internal/pycore_ceval.h`,
    /// `Include/cpython/pystate.h` and `Include/pythonrun.h` are the same:
    /// * The exported `Py_EnterRecursiveCall` is `_Py_MakeRecCheck(tstate) && _Py_CheckRecursiveCall(tstate, where)`
    ///   with the thread state of the calling thread, the one `PyThreadState_Get` returns. It does nothing else: no
    ///   tracing, no trashcan, no frame.
    /// * `_Py_MakeRecCheck` is `tstate->recursion_remaining-- <= 0`. With `USE_STACKCHECK` it also calls
    ///   `_Py_CheckRecursiveCall` every 64 calls, for `PyOS_CheckStack`; `pythonrun.h` defines that only for 32-bit
    ///   Windows built with MSVC (`WIN32` and `_MSC_VER` without `MS_WIN64` or `_M_ARM`). build.rs refuses a Python
    ///   whose headers define it.
    /// * Only `_Py_CheckRecursiveCall` can make an exception (a `RecursionError`, or a `MemoryError` from the stack
    ///   check) or end the process (overflowing again while one is handled, `recursion_headroom`). Making an exception
    ///   can start the garbage collector, whose callbacks and the finalizers it calls are Python code. If it is not
    ///   called, no Python code runs.
    /// * So it is not called if `recursion_remaining > 0`. `Py_SetRecursionLimit` updates that in every thread.
    ///
    /// It is read here, right before the call, because Python code can change the limit whenever it runs.
    #[cfg(not(py312))]
    fn far_from_limit(&self) -> bool {
        // SAFETY: as in `check`; `self` proves the layout. `PyThreadState_Get` runs no Python code.
        unsafe { (&raw const (*PyThreadState_Get()).recursion).read() > RECURSION_MARGIN }
    }
}

/// Checks what `layout.rs` assumes about bit fields, and the reference counts, on objects created
/// through the public API. Objects created here are leaked on failure only.
pub fn self_check(gil: &mut Gil) -> Result<(), &'static str> {
    let mut int = |v: i64| {
        // SAFETY: attached.
        let o = unsafe { Owned::new(PyLong_FromLongLong(v)) }.ok_or("out of memory")?;
        let ok = matches!(o.borrow(gil).value(), Value::Int(r) if r == v);
        gil.discard(o);
        if ok { Ok(()) } else { Err("int layout") }
    };
    for v in [0, 1, -1, 7, (1 << 30) - 1, 1 << 30, -(1 << 30), (1 << 60) - 1, 1 << 60, -(1 << 60), i64::MAX, i64::MIN] {
        int(v)?;
    }
    // the expected characters of those that are not ASCII
    for (text, kind, first) in [("", 0, 0), ("ascii", 0, 0), ("\u{e9}x", 1, 0xe9), ("\u{20ac}x", 2, 0x20ac), ("\u{1f600}x", 4, 0x1f600)] {
        // SAFETY: attached; pointer and length come from a str.
        let o = unsafe { Owned::new(PyUnicode_FromStringAndSize(text.as_ptr().cast(), text.len() as isize)) }
            .ok_or("out of memory")?;
        let ok = match o.borrow(gil).value() {
            Value::Ascii(s) => kind == 0 && s.bytes() == text.as_bytes(),
            Value::Str(s) => match s.text() {
                Some(Text::Ucs1(s)) => kind == 1 && matches!(*s, [a, b'x'] if a as u32 == first),
                Some(Text::Ucs2(s)) => kind == 2 && matches!(*s, [a, 0x78] if a as u32 == first),
                Some(Text::Ucs4(s)) => kind == 4 && *s == [first, 0x78],
                Some(Text::Utf8(s)) => kind != 0 && s == text.as_bytes(), // static single characters
                None => false,
            },
            _ => false,
        };
        gil.discard(o);
        if !ok {
            return Err("str layout");
        }
    }
    let o = gil.bytes(b"refcount").ok_or("out of memory")?;
    let count = |o: &Owned<Any>| {
        // SAFETY: R2, attached.
        unsafe { count(o.0.as_ptr()) }
    };
    let before = count(&o);
    let second = o.borrow(gil).to_owned();
    let during = count(&o);
    gil.release(second);
    let ok = (before, during, count(&o)) == (Some(1), Some(2), Some(1));
    gil.release(o);
    // That of an immortal object stays what it is.
    // SAFETY: `None` always exists; this handle is not given up, and stands for no reference.
    let none = ManuallyDrop::new(unsafe { Owned::<Any>::new(&raw mut _Py_NoneStruct) }.ok_or("None")?);
    let before = count(&none);
    let second = none.borrow(gil).to_owned();
    let during = count(&none);
    gil.release(second);
    let grows = cfg!(not(py312)) as u32;
    if ok && (during, count(&none)) == (before.map(|n| n + grows), before) { Ok(()) } else { Err("reference count") }
}
