//! NumPy's arrays and scalars. braced neither needs nor imports NumPy; it looks at the type of the object.
//!
//! One more invariant for the `unsafe` blocks, besides those in `object.rs`:
//! * **R5** The types in [`Types`] are NumPy's own, and their instances have the layouts in `layout.rs`.
//!
//! What establishes it, the first time that an object of such a type is seen:
//! * The type is not a heap type. Python code can only make heap types, and it can neither change the
//!   name of others nor give an object one of them as its `__class__`. Hence an object that merely
//!   claims to be an array, through attributes, its name or a buffer, is not looked into at all.
//! * The type has the name of one of NumPy's, and its instances are large enough.
//! * [`Types::verify`] has the type make an object with known contents and finds them where they should be.
//!
//! The fields of an array change when Python code reshapes or resizes it, so like everything else
//! they are read anew after that. An array that NumPy itself was told to place on memory that does not
//! exist (`as_strided`, `__array_interface__` with any address) cannot be told from others.
use super::*;
use crate::once::Once;
use braced_core::host::{Array, ArrayView, Dtype, Elements, MAX_DIMENSIONS, Refusal, Scalar};
use braced_core::time::Unit;
use core::ffi::c_int;
#[cfg(not(gil_disabled))]
use core::ffi::{c_long, c_longlong, c_short};

/// How the text of a data type begins if the byte order is not that of this machine.
pub const SWAPPED: u8 = if cfg!(target_endian = "little") { b'>' } else { b'<' };

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Class {
    Array,
    /// A single number, bool or `datetime64`.
    Scalar(Dtype),
}

impl Class {
    /// By the name of the type.
    fn named(name: &[u8]) -> Option<Self> {
        Some(Class::Scalar(match name.strip_prefix(b"numpy.")? {
            b"ndarray" => return Some(Class::Array),
            b"bool" | b"bool_" => Dtype::Bool, // NumPy 2 and 1
            b"int8" => Dtype::I8,
            b"int16" => Dtype::I16,
            b"int32" => Dtype::I32,
            b"int64" => Dtype::I64,
            b"uint8" => Dtype::U8,
            b"uint16" => Dtype::U16,
            b"uint32" => Dtype::U32,
            b"uint64" => Dtype::U64,
            b"float16" => Dtype::F16,
            b"float32" => Dtype::F32,
            b"float64" => Dtype::F64,
            b"datetime64" => Dtype::Moment,
            _ => return None,
        }))
    }

    /// Whether instances of `size` bytes have room for what is read.
    fn fits(self, size: usize) -> bool {
        match self {
            Class::Array => size >= size_of::<ArrayObject>(),
            Class::Scalar(Dtype::Moment) => size == size_of::<MomentObject>(),
            Class::Scalar(dtype) => match dtype.size() {
                1 => size == size_of::<ScalarObject<u8>>(),
                2 => size == size_of::<ScalarObject<u16>>(),
                4 => size == size_of::<ScalarObject<u32>>(),
                _ => size == size_of::<ScalarObject<u64>>(),
            },
        }
    }
}

/// The types that were found to be NumPy's, in the order in which they were, and some that were not.
/// They are static, so they outlive all this. More types than NumPy has names for are not supported.
pub struct Types([Once<(usize, Option<Class>)>; 16]);

/// An array of NumPy's. With the GIL that is what the core gets, without it an [`Export`].
#[cfg(not(gil_disabled))]
pub type NdArray = Array;
#[cfg(gil_disabled)]
pub enum NdArray {}

/// What an object is.
pub enum Found<'q> {
    /// Nothing of NumPy that is supported.
    No,
    /// To be verified.
    New(Class),
    /// Without the GIL, nothing looks into it.
    Array(#[cfg_attr(gil_disabled, expect(dead_code))] Ref<'q, NdArray>),
    Scalar(Scalar),
}

impl Types {
    pub const fn new() -> Self {
        Types([const { Once::new() }; 16])
    }

    #[inline]
    pub fn find<'q>(&self, gil: &'q Gil, o: Ref<'q, Any>) -> Found<'q> {
        let ty = o.type_of();
        if ty.flags() & FLAG_HEAPTYPE != 0 {
            return Found::No;
        }
        for slot in &self.0 {
            match slot.get(gil) {
                Some((address, class)) if *address == o.ty().addr() => {
                    return match *class {
                        // R5 for all of them
                        Some(Class::Array) => Found::Array(o.kind()),
                        // SAFETY: R5.
                        Some(Class::Scalar(dtype)) => Found::Scalar(unsafe { o.scalar(dtype) }),
                        None => Found::No,
                    };
                }
                Some(_) => {}
                None => return ty.class().map_or(Found::No, Found::New),
            }
        }
        Found::No
    }

    /// The value of a scalar of a type that is known.
    #[inline(always)]
    pub fn scalar(&self, gil: &Gil, o: Ref<Any>) -> Option<Scalar> {
        if o.type_of().flags() & FLAG_HEAPTYPE != 0 {
            return None; // made by Python code, like most other types that get here
        }
        let address = o.ty().addr();
        for slot in &self.0 {
            match slot.get(gil) {
                // SAFETY: R5.
                Some(&(a, Some(Class::Scalar(dtype)))) if a == address => return Some(unsafe { o.scalar(dtype) }),
                Some(&(a, _)) if a != address => {}
                _ => break,
            }
        }
        None
    }

    /// Finds out whether a type of the given class is what it seems, and notes that. `o` is an instance.
    /// `None`: a Python exception is set.
    #[cold]
    pub fn verify(&self, gil: &mut Gil, o: &Owned<Any>, class: Class) -> Option<()> {
        let ty = o.borrow(gil).type_of().kind::<Any>().to_owned();
        let r = Self::matches(gil, &ty, class);
        let address = ty.0.as_ptr().addr();
        gil.discard(ty);
        self.note(gil, address, r?.then_some(class));
        Some(())
    }

    /// Uses the first free place, unless the type has one: looking at it may have run Python code, and with it a nested
    /// `dumps`, and another thread can note the same type at the same time.
    fn note(&self, gil: &mut Gil, address: usize, class: Option<Class>) {
        let mut v = (address, class);
        for slot in &self.0 {
            let Err(same) = slot.set(gil, v) else { return };
            if slot.get(gil).is_some_and(|known| known.0 == address) {
                return;
            }
            v = same;
        }
    }

    /// Whether what `ty` makes has the expected layout.
    fn matches(gil: &mut Gil, ty: &Owned<Any>, class: Class) -> Option<bool> {
        let n = gil.int(PROBE)?;
        let unit = match class {
            Class::Array => Some(gil.intern(c"M8[25s]")),
            Class::Scalar(Dtype::Moment) => Some(gil.intern(c"25s")),
            _ => None,
        };
        let unit = match unit {
            Some(None) => {
                gil.discard(n);
                return None;
            }
            Some(unit) => unit,
            None => None,
        };
        let probe = gil.call2(ty, &n, unit.as_ref());
        gil.discard(n);
        if let Some(unit) = unit {
            gil.discard(unit);
        }
        let probe = probe?;
        let r = match class {
            _ if !probe.borrow(gil).type_of().is(ty) => Some(false),
            Class::Array => match gil.probe_array(&probe) {
                #[cfg(gil_disabled)]
                Some(true) => gil.numpy_locks().map_err(|NoMemory| gil.raise_no_memory()).ok(),
                r => r,
            },
            // SAFETY: the type has the size that this needs, see `Class::fits`.
            Class::Scalar(Dtype::Bool) => Some(unsafe { (*probe.borrow(gil).cast::<ScalarObject<u8>>()).value } == 1),
            // SAFETY: as above.
            Class::Scalar(dtype) => Some(match unsafe { probe.borrow(gil).scalar(dtype) } {
                Scalar::Bool(_) => false, // see above
                Scalar::Int(v) => v == PROBE,
                Scalar::Big(v) => v == PROBE as u64,
                Scalar::Float(v) => v == PROBE as f64,
                Scalar::Float32(v) => v == PROBE as f32,
                Scalar::Moment(v, unit, multiple) => (v, unit, multiple) == (PROBE, Unit::Second, 25),
            }),
        };
        // an exception stays set
        let error = if r.is_none() { gil.take_error() } else { None };
        gil.discard(probe);
        if let Some(e) = error {
            gil.raise_again(e);
        }
        r
    }
}

/// The value of a scalar, or the length of an array, that a type is asked for to verify it.
const PROBE: i64 = 77;

impl<'q> Ref<'q, TypeObject> {
    /// That of a type that has yet to be verified.
    fn class(self) -> Option<Class> {
        // SAFETY: R1, R3; the name is a NUL-terminated string that stays during 'q, see `Ref::type_name`.
        let (name, size) = unsafe { (CStr::from_ptr((*self.cast::<Type>()).name), (*self.cast::<Type>()).basicsize) };
        Class::named(name.to_bytes()).filter(|c| usize::try_from(size).is_ok_and(|size| c.fits(size)))
    }
}

impl Gil {
    /// `None`: a Python exception is set.
    fn int(&mut self, v: i64) -> Option<Owned<Any>> {
        self.settle();
        // SAFETY: attached.
        unsafe { Owned::new(PyLong_FromLongLong(v)) }
    }

    /// `f(a)` or `f(a, b)`
    fn call2(&mut self, f: &Owned<Any>, a: &Owned<Any>, b: Option<&Owned<Any>>) -> Option<Owned<Any>> {
        let at = self.settle();
        // SAFETY: R2 for all; no `Ref` exists because `self` is borrowed mutably.
        unsafe { Owned::new(call2(f.ptr(&at), a.ptr(&at), b.map_or(null_mut(), |b| b.ptr(&at)))) }
    }

    /// `None`: a Python exception is set.
    fn attr_named(&mut self, o: &Owned<Any>, name: &CStr) -> Option<Owned<Any>> {
        let name = self.intern(name)?;
        let v = self.get_attr(o, &name);
        self.discard(name);
        v
    }

    /// Whether `ndarray(77, "M8[25s]")` is laid out as expected. Its type is one that passed
    /// `Class::fits`. `None`: a Python exception is set.
    fn probe_array(&mut self, probe: &Owned<Any>) -> Option<bool> {
        let dtype = self.attr_named(probe, c"dtype")?;
        let Some(capsule) = self.attr_named(probe, c"__array_struct__") else {
            let error = self.take_error();
            self.discard(dtype);
            if let Some(e) = error {
                self.raise_again(e);
            }
            return None;
        };
        let at = self.settle();
        // SAFETY: attached, R2. This runs no Python code but for making an exception, which is null.
        let interface = unsafe { PyCapsule_GetPointer(capsule.ptr(&at), null()) }.cast::<ArrayInterface>();
        let r = (!interface.is_null() && interface.is_aligned()).then(|| {
            // SAFETY: a capsule without a name from `__array_struct__` of a static type holds a
            // `PyArrayInterface`, whose first member is 2. It lives as long as the capsule.
            let i = unsafe { &*interface };
            // SAFETY: the type has room for an `ArrayObject`.
            let a = unsafe { &*probe.borrow(self).cast::<ArrayObject>() };
            // These enclose the pointers that are followed next, so those are at their places, too.
            i.two == 2
                && (i.nd, i.typekind, i.itemsize) == (1, b'M', 8)
                && a.nd == 1
                && !a.data.is_null()
                && a.data == i.data
                && a.base.is_null()
                && a.descr.cast() == dtype.0.as_ptr()
                && a.flags & ARRAY_FLAGS == ARRAY_FLAGS
                && i.flags & ARRAY_FLAGS == ARRAY_FLAGS
                && [a.dimensions, a.strides].iter().all(|p| !p.is_null() && p.is_aligned())
                // SAFETY: for one dimension, both point to one number.
                && unsafe { (*a.dimensions, *a.strides) } == (PROBE as isize, 8)
                // SAFETY: `dtype` is an object, and it is only read if it is large enough.
                && unsafe {
                    (*(*dtype.0.as_ptr()).ty).basicsize >= size_of::<Descr>() as isize
                        && ((*a.descr).type_num, (*a.descr).kind, (*a.descr).byteorder) == (TYPE_NUM_DATETIME, b'M', b'=')
                }
        });
        if r.is_none() {
            self.clear_error(); // something else than such a capsule
        }
        self.discard(capsule);
        self.discard(dtype);
        Some(r.unwrap_or(false))
    }

    /// Whether NumPy takes a lock when it exports an array, and never resizes one that something else has a reference to.
    /// Then others can export the same array at the same time, and the memory stays while there is an export.
    #[cfg(gil_disabled)]
    fn numpy_locks(&mut self) -> Result<bool, NoMemory> {
        let Some(name) = self.intern(c"numpy") else { return self.forgive().map(|()| false) };
        let module = self.imported(&name);
        self.discard(name);
        let Some(module) = module? else { return Ok(false) };
        let version = self.attr_named(&module, c"__version__");
        let failed = if version.is_none() { self.forgive() } else { Ok(()) };
        self.discard(module);
        failed?;
        let Some(version) = version else { return Ok(false) };
        let r = match version.borrow(self).as_str().map(Ref::text) {
            Some(Some(Text::Utf8(s))) => Ok(at_least(s, NUMPY_LOCKS)),
            Some(None) => Err(NoMemory),
            _ => Ok(false),
        };
        self.discard(version);
        r
    }

    /// Whether NumPy says that an array has no gaps and is in C order. Only to choose a message: another thread can change
    /// that at any time. `None`: it does not say.
    #[cfg(gil_disabled)]
    pub fn is_contiguous(&mut self, o: &Owned<Any>) -> Result<Option<bool>, NoMemory> {
        let Some(flags) = self.attr_named(o, c"flags") else { return self.forgive().map(|()| None) };
        let v = self.attr_named(&flags, c"c_contiguous");
        let failed = if v.is_none() { self.forgive() } else { Ok(()) };
        self.discard(flags);
        failed?;
        Ok(v.map(|v| {
            let is_true = v.0.as_ptr() == &raw mut _Py_TrueStruct;
            self.discard(v);
            is_true
        }))
    }
}

/// The first version of NumPy for which `Gil::numpy_locks` is true.
#[cfg(gil_disabled)]
const NUMPY_LOCKS: [u32; 3] = [2, 4, 2];

/// Whether a version such as `2.4.2` or `2.5.0.dev0` is not older than `wanted`.
#[cfg(gil_disabled)]
fn at_least(version: &[u8], wanted: [u32; 3]) -> bool {
    let number = |part: &[u8]| {
        let digits = part.iter().take_while(|c| c.is_ascii_digit());
        digits.fold(0u32, |n, c| n.saturating_mul(10).saturating_add((c - b'0') as u32))
    };
    let mut parts = version.split(|&c| c == b'.').map(number);
    [(); 3].map(|()| parts.next().unwrap_or(0)) >= wanted
}

impl Ref<'_, Any> {
    /// # Safety
    /// The type of the object passes `Class::fits` for this `dtype`. (Whether the value is at the place
    /// where it is read is another matter.)
    #[inline(always)]
    unsafe fn scalar(self, dtype: Dtype) -> Scalar {
        /// # Safety
        /// `o` has the size of a `ScalarObject<T>`.
        unsafe fn value<T: Copy>(o: Ref<Any>) -> T {
            // SAFETY: R1 and given. All of `T` are valid for any bytes.
            unsafe { (*o.cast::<ScalarObject<T>>()).value }
        }
        // SAFETY: given.
        unsafe {
            match dtype {
                Dtype::Bool => Scalar::Bool(value::<u8>(self) != 0),
                Dtype::I8 => Scalar::Int(value::<i8>(self) as i64),
                Dtype::I16 => Scalar::Int(value::<i16>(self) as i64),
                Dtype::I32 => Scalar::Int(value::<i32>(self) as i64),
                Dtype::I64 => Scalar::Int(value::<i64>(self)),
                Dtype::U8 => Scalar::Int(value::<u8>(self) as i64),
                Dtype::U16 => Scalar::Int(value::<u16>(self) as i64),
                Dtype::U32 => Scalar::Int(value::<u32>(self) as i64),
                Dtype::U64 => Scalar::Big(value::<u64>(self)),
                Dtype::F16 => Scalar::Float32(braced_core::widen(value::<u16>(self))),
                Dtype::F32 => Scalar::Float32(value::<f32>(self)),
                Dtype::F64 => Scalar::Float(value::<f64>(self)),
                Dtype::Moment => {
                    let p = &*self.cast::<MomentObject>();
                    Scalar::Moment(p.value, unit_numbered(p.unit), p.multiple)
                }
            }
        }
    }
}

/// `NPY_DATETIMEUNIT`
fn unit_numbered(n: c_int) -> Unit {
    match n {
        0 => Unit::Year,
        1 => Unit::Month,
        2 => Unit::Week,
        4 => Unit::Day,
        5 => Unit::Hour,
        6 => Unit::Minute,
        7 => Unit::Second,
        8 => Unit::Milli,
        9 => Unit::Micro,
        10 => Unit::Nano,
        11 => Unit::Pico,
        12 => Unit::Femto,
        13 => Unit::Atto,
        _ => Unit::Generic,
    }
}

/// `NPY_TYPES`: the numbers of NumPy's own data types. Not by kind and size, which others may share.
#[cfg(not(gil_disabled))]
fn dtype_numbered(n: c_int) -> Option<Dtype> {
    const fn signed(size: usize) -> Dtype {
        match size {
            1 => Dtype::I8,
            2 => Dtype::I16,
            4 => Dtype::I32,
            8 => Dtype::I64,
            _ => unreachable!(),
        }
    }
    const fn unsigned(size: usize) -> Dtype {
        match size {
            1 => Dtype::U8,
            2 => Dtype::U16,
            4 => Dtype::U32,
            8 => Dtype::U64,
            _ => unreachable!(),
        }
    }
    Some(match n {
        0 => Dtype::Bool,
        1 => Dtype::I8,
        2 => Dtype::U8,
        3 => const { signed(size_of::<c_short>()) },
        4 => const { unsigned(size_of::<c_short>()) },
        5 => const { signed(size_of::<c_int>()) },
        6 => const { unsigned(size_of::<c_int>()) },
        7 => const { signed(size_of::<c_long>()) },
        8 => const { unsigned(size_of::<c_long>()) },
        9 => const { signed(size_of::<c_longlong>()) },
        10 => const { unsigned(size_of::<c_longlong>()) },
        11 => Dtype::F32,
        12 => Dtype::F64,
        13 if LONG_DOUBLE_IS_DOUBLE => Dtype::F64,
        TYPE_NUM_DATETIME => Dtype::Moment,
        23 => Dtype::F16,
        _ => return None,
    })
}

/// Number of bytes of an array without gaps, in C order. An array without elements is always one, and
/// strides of dimensions of 1 do not matter; the same rule as NumPy's.
///
/// # Safety
/// `strides` points to as many numbers as `shape` has, unless there are no elements.
unsafe fn contiguous(shape: &[usize], strides: *const isize, item: usize) -> Result<usize, Refusal> {
    if shape.contains(&0) {
        return Ok(0);
    }
    let mut size = item;
    for (i, &n) in shape.iter().enumerate().rev() {
        // SAFETY: given.
        if n != 1 && unsafe { *strides.add(i) } != size as isize {
            return Err(Refusal::Contiguity);
        }
        size = size.checked_mul(n).filter(|&s| isize::try_from(s).is_ok()).ok_or(Refusal::Dtype)?;
    }
    Ok(size)
}

#[cfg(not(gil_disabled))]
impl<'q> Ref<'q, Array> {
    /// The data type, which the array owns.
    pub fn dtype(self) -> Option<Ref<'q, Any>> {
        // SAFETY: R1, R5.
        unsafe { Ref::new((*self.cast::<ArrayObject>()).descr.cast()) }
    }

    /// The checks have the order of orjson's, which shows if there is more than one reason to refuse.
    pub fn view(self) -> Result<ArrayView<'q, PyHost>, Refusal> {
        // SAFETY: R1, R5.
        let a = unsafe { &*self.cast::<ArrayObject>() };
        // SAFETY: as above, and the array owns a reference to its data type.
        let (number, byteorder) = match unsafe { a.descr.as_ref() } {
            Some(d) => (d.type_num, d.byteorder),
            None => return Err(Refusal::Dtype),
        };
        let nd = usize::try_from(a.nd).ok().filter(|&n| n <= MAX_DIMENSIONS).ok_or(Refusal::Dtype)?;
        let shape = if nd == 0 {
            &[]
        } else {
            let shape = NonNull::new(a.dimensions.cast_mut().cast::<usize>()).ok_or(Refusal::Dtype)?;
            // SAFETY: R1, R5: `nd` numbers, which only Python code can replace. `usize` has the same
            // layout as `isize`.
            unsafe { slice::from_raw_parts(shape.as_ptr(), nd) }
        };
        // none is negative, if NumPy made them
        if a.strides.is_null() && nd != 0 || shape.iter().any(|&n| isize::try_from(n).is_err()) {
            return Err(Refusal::Dtype);
        }
        let dtype = dtype_numbered(number);
        let size = match dtype {
            // SAFETY: R5: `nd` strides.
            Some(dtype) => unsafe { contiguous(shape, a.strides, dtype.size()) }?,
            // nothing is read, so the flag is good enough to choose the message
            None if a.flags & ARRAY_C_CONTIGUOUS == 0 => return Err(Refusal::Contiguity),
            None => 0,
        };
        if byteorder == SWAPPED {
            return Err(Refusal::ByteOrder);
        }
        if nd == 0 && dtype.is_some() {
            return Err(Refusal::Dimensions);
        }
        let dtype = dtype.filter(|_| size == 0 || !a.data.is_null()).ok_or(Refusal::Dtype)?;
        Ok(ArrayView { dtype, shape, elements: Data(a.data, size, PhantomData) })
    }
}

/// An array without the GIL: what its handle, a capsule, points to.
///
/// NumPy changes arrays without a lock, so the fields of one that other threads know are never read. NumPy makes the export
/// of the buffer, which has a shape, strides and format of its own, and everything is taken from there. While it exists,
/// NumPy keeps the memory of the elements where it is, and other threads can only change what is in it. The exceptions are
/// calls that NumPy's documentation rules out for arrays in use: `resize(refcheck=False)`, `__setstate__`, and setting the
/// shape, strides or data type of an array while the export is made. See "Limits" in `docs/security.md`.
#[cfg(gil_disabled)]
pub struct Export {
    /// Has no owner if there is nothing to read.
    buffer: Buffer,
    found: Result<Dtype, Refusal>,
}

#[cfg(gil_disabled)]
impl Export {
    /// What `b` holds, by the letter that NumPy has for its data types and by the size. `moment`: it is `datetime64`, seen
    /// as integers, and whether those are swapped. The checks have the same order as those of the other builds.
    ///
    /// # Safety
    /// NumPy has filled `b`.
    unsafe fn check(b: &Buffer, moment: Option<bool>) -> Result<Dtype, Refusal> {
        let nd = usize::try_from(b.nd).ok().filter(|&n| n <= MAX_DIMENSIONS).ok_or(Refusal::Dtype)?;
        if nd != 0 && (b.shape.is_null() || b.strides.is_null()) || b.format.is_null() {
            return Err(Refusal::Dtype);
        }
        // SAFETY: given: a string.
        let format = unsafe { CStr::from_ptr(b.format) }.to_bytes();
        // SAFETY: given: `nd` numbers, or none.
        let shape = unsafe { shape(b.shape, nd) };
        if shape.iter().any(|&n| isize::try_from(n).is_err()) {
            return Err(Refusal::Dtype);
        }
        let (swapped, letter) = match format {
            [c @ (b'<' | b'>'), rest @ ..] => (*c == SWAPPED, rest),
            [b'@' | b'=' | b'^', rest @ ..] => (false, rest),
            rest => (false, rest),
        };
        let dtype = lettered(letter, b.itemsize).filter(|&d| moment.is_none() || d == Dtype::I64);
        // SAFETY: given: `nd` strides.
        let size = unsafe { contiguous(shape, b.strides, usize::try_from(b.itemsize).unwrap_or(0)) }?;
        if moment.unwrap_or(swapped) {
            return Err(Refusal::ByteOrder);
        }
        let dtype = dtype.ok_or(Refusal::Dtype)?;
        if nd == 0 {
            return Err(Refusal::Dimensions);
        }
        if usize::try_from(b.len) != Ok(size) || size != 0 && b.data.is_null() {
            return Err(Refusal::Dtype);
        }
        Ok(if moment.is_some() { Dtype::Moment } else { dtype })
    }
}

/// The data type for the letter of a format, without the byte order. Sizes differ between systems.
#[cfg(gil_disabled)]
fn lettered(letter: &[u8], size: isize) -> Option<Dtype> {
    let dtype = match (letter, size) {
        (b"?", _) => Dtype::Bool,
        (b"b" | b"h" | b"i" | b"l" | b"q", 1) => Dtype::I8,
        (b"b" | b"h" | b"i" | b"l" | b"q", 2) => Dtype::I16,
        (b"b" | b"h" | b"i" | b"l" | b"q", 4) => Dtype::I32,
        (b"b" | b"h" | b"i" | b"l" | b"q", 8) => Dtype::I64,
        (b"B" | b"H" | b"I" | b"L" | b"Q", 1) => Dtype::U8,
        (b"B" | b"H" | b"I" | b"L" | b"Q", 2) => Dtype::U16,
        (b"B" | b"H" | b"I" | b"L" | b"Q", 4) => Dtype::U32,
        (b"B" | b"H" | b"I" | b"L" | b"Q", 8) => Dtype::U64,
        (b"e", _) => Dtype::F16,
        (b"f", _) => Dtype::F32,
        (b"d", _) => Dtype::F64,
        (b"g", _) if LONG_DOUBLE_IS_DOUBLE => Dtype::F64,
        _ => return None,
    };
    (usize::try_from(size) == Ok(dtype.size())).then_some(dtype)
}

/// # Safety
/// `p` points to `nd` numbers, which stay the same during `'q`, unless `nd` is 0.
#[cfg(gil_disabled)]
unsafe fn shape<'q>(p: *const isize, nd: usize) -> &'q [usize] {
    if nd == 0 {
        return &[];
    }
    // SAFETY: given. `usize` has the same layout as `isize`.
    unsafe { slice::from_raw_parts(p.cast::<usize>(), nd) }
}

/// Whoever drops one is attached, has no `Ref`, and owns a reference to the array or does not mind that it goes.
#[cfg(gil_disabled)]
impl Drop for Export {
    fn drop(&mut self) {
        // SAFETY: attached, as only the functions below and the end of the capsule drop one. A buffer without an owner is
        // left alone.
        unsafe { PyBuffer_Release(&mut self.buffer) }
    }
}

/// # Safety
/// CPython calls it, for a capsule of `Gil::capsule`.
#[cfg(gil_disabled)]
unsafe extern "C" fn end(capsule: Ptr) {
    // SAFETY: given: the pointer is that of a box which the capsule owns.
    drop(unsafe { Box::from_raw(PyCapsule_GetPointer(capsule, core::ptr::null()).cast::<[Export; 1]>()) });
}

#[cfg(gil_disabled)]
impl Types {
    /// The handle of an array, which tells why if the array cannot be written. `Ok(None)`: `o` is not an array of NumPy's, or
    /// NumPy does not export those of this data type. `moment`: `o` has the elements of an array of `datetime64` as integers;
    /// whether they are swapped.
    pub fn export(&self, gil: &mut Gil, o: &Owned<Any>, moment: Option<bool>) -> Result<Option<Owned<Array>>, NoMemory> {
        if !matches!(self.find(gil, o.borrow(gil)), Found::Array(_)) {
            return Ok(None); // anything can be in the buffer of another object
        }
        let mut export = gil.nothing(Refusal::Dtype)?;
        if !gil.fill(&mut export[0], o, moment) {
            let no_memory = gil.no_memory();
            gil.clear_error();
            return if no_memory { Err(NoMemory) } else { Ok(None) };
        }
        gil.capsule(export).map(Some)
    }
}

#[cfg(gil_disabled)]
impl Gil {
    /// The handle of an array that is not written.
    pub fn refused(&mut self, why: Refusal) -> Result<Owned<Array>, NoMemory> {
        let export = self.nothing(why)?;
        self.capsule(export)
    }

    /// Has NumPy export the array `o`, and notes what that is. `moment`: see [`Types::export`]. `false`: an exception is set.
    fn fill(&mut self, export: &mut Export, o: &Owned<Any>, moment: Option<bool>) -> bool {
        let at = self.settle();
        // SAFETY: attached, R2; there is room for a buffer, and none in it yet.
        if unsafe { PyObject_GetBuffer(o.ptr(&at), &mut export.buffer, BUFFER_RECORDS_RO) } != 0 {
            return false;
        }
        // SAFETY: NumPy has filled it, as `o` is an array of NumPy's.
        export.found = unsafe { Export::check(&export.buffer, moment) };
        true
    }

    fn nothing(&self, why: Refusal) -> Result<Box<[Export; 1]>, NoMemory> {
        use core::ptr::null;
        let buffer = Buffer {
            data: null(),
            owner: null_mut(),
            len: 0,
            itemsize: 0,
            readonly: 1,
            nd: 0,
            format: null(),
            shape: null(),
            strides: null(),
            rest: [null(); 2],
        };
        braced_core::boxed(core::iter::once(Export { buffer, found: Err(why) })).ok_or(NoMemory)
    }

    /// An object that the garbage collector does not know, and so does not show to other threads.
    fn capsule(&mut self, export: Box<[Export; 1]>) -> Result<Owned<Array>, NoMemory> {
        self.settle();
        let p = Box::into_raw(export);
        // SAFETY: attached. If this succeeds, the capsule owns the box.
        match NonNull::new(unsafe { PyCapsule_New(p.cast(), core::ptr::null(), Some(end)) }) {
            Some(capsule) => Ok(Owned(capsule, PhantomData)),
            None => {
                self.clear_error();
                // SAFETY: it still belongs to this function.
                drop(unsafe { Box::from_raw(p) });
                Err(NoMemory)
            }
        }
    }
}

#[cfg(gil_disabled)]
impl<'q> Ref<'q, Array> {
    /// What was found when the export was made. It does not change, whatever other threads do.
    pub fn view(self) -> Result<ArrayView<'q, PyHost>, Refusal> {
        // SAFETY: R1: every handle of an array is a capsule of `Gil::capsule`, which keeps the box. Runs no Python code, as the
        // object is a capsule and has no name.
        let export = unsafe { &(*PyCapsule_GetPointer(self.0.as_ptr(), core::ptr::null()).cast::<[Export; 1]>())[0] };
        let dtype = export.found?;
        let b = &export.buffer;
        // SAFETY: checked in `Export::check`. The numbers belong to the export, which lives as long as the capsule.
        let shape = unsafe { shape(b.shape, b.nd as usize) };
        Ok(ArrayView { dtype, shape, elements: Data(b.data, b.len as usize, PhantomData) })
    }
}

/// The elements of an array: address and number of bytes. Not a slice, see [`Elements`].
#[derive(Clone, Copy)]
pub struct Data<'q>(*const u8, usize, PhantomData<&'q Object>);

impl Elements for Data<'_> {
    /// Not inline, so that the compiler cannot replace uses of the copy with further reads of the array:
    /// it assumes that memory does not change on its own.
    #[inline(never)]
    fn read(self, at: usize, to: &mut [u8]) {
        assert!(at <= self.1 && to.len() <= self.1 - at);
        if to.is_empty() {
            return; // the address may be null
        }
        // SAFETY: R1, R5: a contiguous array has that many bytes at `data`, and only Python code can free or move them;
        // without the GIL, NumPy does not while there is an `Export`. `to` is not part of them. Copying bytes needs no
        // alignment.
        // Not covered by Rust's rules: other threads can write to the array at the same time, in every build, as NumPy works
        // without the GIL. That is a data race. NumPy's own loops have the same one in C. This relies on the copy being
        // compiled to plain loads, which give old or new bytes, and on nothing here being derived from the array but the
        // copy. The latter is what the function boundary is for. Volatile reads of whole elements take up to 25 % longer.
        unsafe { self.0.add(at).copy_to_nonoverlapping(to.as_mut_ptr(), to.len()) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Threads that find the same types at the same time use one place for each.
    #[test]
    fn types_noted_by_six_threads() {
        const TYPES: usize = 5;
        for _ in 0..if cfg!(miri) { 3 } else { 200 } {
            let types = Types::new();
            let start = std::sync::Barrier::new(6);
            let note = |thread: usize| {
                let room = Room::new();
                // SAFETY: nothing here touches Python.
                let gil = &mut unsafe { Gil::assume(&room) };
                start.wait();
                (0..TYPES).for_each(|i| types.note(gil, 8 * (1 + (i + thread) % TYPES), Some(Class::Array)));
            };
            let note = &note;
            std::thread::scope(|s| (0..6).for_each(|i| drop(s.spawn(move || note(i)))));
            let mut found: Vec<_> = types.0.into_iter().filter_map(Once::into_inner).map(|v| v.0).collect();
            found.sort();
            assert_eq!(found, [8, 16, 24, 32, 40]);
        }
    }

    /// Without the GIL, arrays are written only if NumPy takes a lock to export them.
    #[cfg(gil_disabled)]
    #[test]
    fn numpy_versions() {
        use crate::sys::{NUMPY_VERSION, array, descr};
        let _s = crate::tests::Session::new();
        let room = Room::new();
        // SAFETY: the session is that of this thread.
        let gil = &mut unsafe { Gil::assume(&room) };
        // SAFETY: a new object.
        let o = unsafe { Owned::<Any>::new(array(&[1], &[8], descr("<i8", 9), &[0; 8])) }.unwrap();
        let before = NUMPY_VERSION.get();
        for (version, locks) in [
            (Some("2.4.2"), true),
            (Some("2.4.10"), true),
            (Some("2.5.0.dev0+git20260101.abcdef0"), true),
            (Some("2.10.0rc1"), true),
            (Some("3"), true),
            (Some("99999999999999999999.0"), true),
            (Some("2.4.1"), false),
            (Some("2.4"), false),
            (Some("2.3.10"), false),
            (Some("1.26.4"), false),
            (Some("x.y.z"), false),
            (Some(""), false),
            (Some("not a string"), false),
            (None, false), // no module
        ] {
            NUMPY_VERSION.set(version);
            let types = Types::new(); // as in a new process
            types.verify(gil, &o, Class::Array).expect("no exception");
            match types.find(gil, o.borrow(gil)) {
                Found::Array(_) => assert!(locks, "{version:?}"),
                Found::No => assert!(!locks, "{version:?}"),
                _ => panic!("not verified"),
            }
        }
        NUMPY_VERSION.set(before);
        gil.discard(o);
    }

    #[test]
    fn contiguity() {
        // SAFETY: as many strides as dimensions.
        let check = |shape: &[usize], strides: &[isize]| unsafe {
            assert_eq!(shape.len(), strides.len());
            contiguous(shape, strides.as_ptr(), 8)
        };
        let no = Err(Refusal::Contiguity);
        let half = isize::MAX as usize / 2 + 1;
        assert_eq!(check(&[3], &[8]), Ok(24));
        assert_eq!(check(&[2, 3], &[24, 8]), Ok(48));
        assert_eq!(check(&[2, 3], &[8, 16]), no);
        assert_eq!(check(&[3], &[-8]), no);
        assert_eq!(check(&[3], &[0]), no);
        assert_eq!(check(&[3], &[4]), no);
        assert_eq!(check(&[2, 3], &[32, 8]), no);
        assert_eq!(check(&[1, 3, 1], &[-5, 8, 999]), Ok(24));
        assert_eq!(check(&[1], &[0]), Ok(8));
        assert_eq!(check(&[0, 5], &[1, 2]), Ok(0));
        assert_eq!(check(&[5, half, half, 0], &[0; 4]), Ok(0));
        // more than the address space, with strides that went along
        assert_eq!(check(&[2, half / 4], &[(half as isize).wrapping_mul(2), 8]), Err(Refusal::Dtype));
        assert_eq!(check(&[half, half], &[0, 8]), Err(Refusal::Dtype));
    }
}
