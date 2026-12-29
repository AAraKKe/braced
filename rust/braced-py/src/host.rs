//! The Python object graph as `braced_core` sees it. No `unsafe`.
#![forbid(unsafe_code)]
use crate::dumps::{Local, TOO_DEEP};
use crate::layout::{DICT_ENTRIES, DictEntry};
use crate::once::Once;
use crate::stack;
#[cfg(gil_disabled)]
use crate::object::numpy::SWAPPED;
use crate::object::numpy::{Data, Found, Types};
use crate::object::{Ascii, BytesMemory, DateTimeTypes, DictLayout, Exc, Gil, Member, Moment, NoMemory, Owned, RecursionCounter, Ref, SharedEntries, Subclass, TypeVersion};
use core::ffi::CStr;
use core::fmt::{self, Write};
use braced_core::flag;
use braced_core::host::{self, Any, Around, Array, ArrayView, Container, Dict, DictPos, Dtype, Fields, HasHost, Host, Kind, List, Locked, Refusal, Scalar, Str, Text};
use braced_core::host::{Numpy, Tuple, Units};
use braced_core::time::Unit;

/// What the module needs from others, looked up when it is imported or on first use.
pub struct Known {
    pub local: Local,
    pub encode_error: Owned<Any>,
    pub fragment: Owned<Any>,
    /// As for `Lazy`. Also, importing `datetime` again after the host has ended and restarted Python
    /// is not supported on 3.12, so braced must not be the one that imports it.
    datetime: Once<DateTimeTypes>,
    uuid: Lazy,
    enum_meta: Lazy,
    numpy: Types,
    /// `dataclasses._FIELD`
    field: Once<FieldTypes>,
    names: Names,
    dict_layout: Option<DictLayout>,
    /// Before 3.12: whether the owed references can be kept when entering a container.
    recursion: Option<RecursionCounter>,
}

/// What `find` gives for 0, 1, and so on. `None`: a Python exception is set, and what had been found
/// is released.
fn all<const N: usize>(gil: &mut Gil, mut find: impl FnMut(&mut Gil, usize) -> Option<Owned<Any>>) -> Option<[Owned<Any>; N]> {
    let mut found = [const { None }; N];
    for i in 0..N {
        found[i] = find(gil, i);
        if found[i].is_none() {
            discard_all(gil, found.into_iter().flatten());
            return None;
        }
    }
    Some(found.map(|v| v.expect("checked above")))
}

/// Releases them. A current exception stays.
fn discard_all(gil: &mut Gil, objects: impl IntoIterator<Item = Owned<Any>>) {
    let e = gil.take_error();
    objects.into_iter().for_each(|v| gil.discard(v));
    if let Some(e) = e {
        gil.raise_again(e);
    }
}

macro_rules! names {
    ($($field:ident = $text:literal,)*) => {
        struct Names { $($field: Owned<Any>,)* }
        impl Names {
            fn new(gil: &mut Gil) -> Option<Self> {
                let [$($field),*] = all(gil, |gil, i| gil.intern([$($text),*][i]))?;
                Some(Names { $($field),* })
            }
            fn into_array(self) -> [Owned<Any>; [$($text),*].len()] {
                [$(self.$field),*]
            }
        }
    };
}
/// With names that only some builds need. Others would have a larger `Known` for nothing.
macro_rules! names_and {
    ($($more:tt)*) => {
        names! {
            value = c"value",
            int = c"int",
            contents = c"contents",
            utcoffset = c"utcoffset",
            convert = c"convert",
            normalize = c"normalize",
            dst = c"dst",
            dict = c"__dict__",
            slots = c"__slots__",
            dataclass_fields = c"__dataclass_fields__",
            field_type = c"_field_type",
            regular_field = c"_FIELD",
            field = c"Field",
            datetime = c"_datetime",
            datetime_capi = c"datetime_CAPI",
            dtype = c"dtype",
            str = c"str",
            $($more)*
        }
    };
}
#[cfg(not(gil_disabled))]
names_and! {}
#[cfg(gil_disabled)]
names_and! {
    view = c"view",
    i8 = c"i8",
}

/// From the module `dataclasses`.
struct FieldTypes {
    /// The `_field_type` of regular fields, not `ClassVar` or `InitVar`.
    regular: Owned<Any>,
    /// The attribute `_field_type` of `Field`.
    kind: Option<Member>,
}

/// An attribute of a module, read once the module has been imported. Before that there are no
/// instances to recognise, and importing it would slow down the first `import braced`.
struct Lazy {
    module: Owned<Any>,
    attr: Owned<Any>,
    value: Once<Owned<Any>>,
}

impl Lazy {
    fn new(module: Owned<Any>, attr: Owned<Any>) -> Self {
        Lazy { module, attr, value: Once::new() }
    }
    #[inline(always)]
    fn get(&self, gil: &mut Gil) -> Result<Option<&Owned<Any>>, NoMemory> {
        match self.value.get(gil) {
            None => self.find(gil),
            v => Ok(v),
        }
    }
    fn into_array(self) -> [Option<Owned<Any>>; 3] {
        [Some(self.module), Some(self.attr), self.value.into_inner()]
    }
    #[cold]
    fn find(&self, gil: &mut Gil) -> Result<Option<&Owned<Any>>, NoMemory> {
        let Some(module) = gil.imported(&self.module)? else { return Ok(None) };
        let value = gil.get_attr(&module, &self.attr);
        let failed = match value {
            Some(v) => {
                if let Err(v) = self.value.set(gil, v) {
                    gil.discard(v);
                }
                Ok(())
            }
            None => gil.forgive(), // still being imported
        };
        gil.discard(module);
        failed?;
        Ok(self.value.get(gil))
    }
}

impl Known {
    #[inline(always)]
    fn datetime(&self, gil: &mut Gil) -> Result<Option<&DateTimeTypes>, NoMemory> {
        match self.datetime.get(gil) {
            None => self.find_datetime(gil),
            v => Ok(v),
        }
    }
    #[cold]
    fn find_datetime(&self, gil: &mut Gil) -> Result<Option<&DateTimeTypes>, NoMemory> {
        // the module that has the types; `datetime` itself may still be in the middle of its import
        let Some(module) = gil.imported(&self.names.datetime)? else { return Ok(None) };
        let capsule = gil.get_attr(&module, &self.names.datetime_capi);
        let types = capsule.as_ref().and_then(|c| gil.datetime_types(c));
        let failed = match types {
            Some(v) => {
                if let Err(v) = self.datetime.set(gil, v) {
                    v.into_array().into_iter().for_each(|v| gil.discard(v));
                }
                Ok(())
            }
            None => gil.forgive(), // a Python version of the module
        };
        capsule.into_iter().chain([module]).for_each(|v| gil.discard(v));
        failed?;
        Ok(self.datetime.get(gil))
    }

    /// `None`: a Python exception is set.
    pub fn new(gil: &mut Gil) -> Option<Self> {
        let names = Names::new(gil)?;
        let Some((others, dict_layout, recursion)) = Self::others(gil, &names) else {
            discard_all(gil, names.into_array());
            return None;
        };
        let [encode_error, fragment, uuid, uuid_type, enum_, enum_meta] = others;
        Some(Known {
            local: Local::new(),
            encode_error,
            fragment,
            datetime: Once::new(),
            uuid: Lazy::new(uuid, uuid_type),
            enum_meta: Lazy::new(enum_, enum_meta),
            numpy: Types::new(),
            field: Once::new(),
            names,
            dict_layout,
            recursion,
        })
    }
    /// Two types, and the names for the two `Lazy`. `None`: a Python exception is set.
    #[allow(clippy::type_complexity)]
    fn others(gil: &mut Gil, names: &Names) -> Option<([Owned<Any>; 6], Option<DictLayout>, Option<RecursionCounter>)> {
        // one exception type and one Fragment type for both extension modules
        let module = gil.import(c"braced._braced")?;
        let layout = Self::find_layout(gil, &module, names);
        let found = layout.and_then(|layout| {
            let recursion = Self::recursion_counter(gil, &module)?;
            let found = all(gil, |gil, i| match i {
                0 | 1 => Self::get(gil, &module, [c"JSONEncodeError", c"Fragment"][i]),
                _ => gil.intern([c"uuid", c"UUID", c"enum", c"EnumMeta"][i - 2]),
            });
            Some((found?, layout, recursion))
        });
        discard_all(gil, [module]);
        found
    }
    /// How dicts can be read directly, if they can. `None`: a Python exception is set.
    fn find_layout(gil: &mut Gil, module: &Owned<Any>, names: &Names) -> Option<Option<DictLayout>> {
        let [fast, dict] = all(gil, |gil, i| Self::get(gil, module, [c"fast_objects", c"__dict__"][i]))?;
        // Usually an instance of a class written in Python. Without one, only dicts with keys of their own are read
        // directly.
        let spec = Self::get(gil, module, c"__spec__");
        let attributes = spec.as_ref().and_then(|spec| gil.get_attr(spec, &names.dict));
        let failed = attributes.is_none() && gil.no_memory();
        if !failed {
            gil.clear_error();
        }
        let layout = DictLayout::check(gil, &fast, &dict, attributes.as_ref());
        discard_all(gil, [Some(fast), Some(dict), spec, attributes].into_iter().flatten());
        if failed { None } else { Some(layout) }
    }
    /// What `_braced` says about this release, this build and the environment. `None`: a Python exception is set.
    #[cfg(not(py312))]
    fn layouts_allowed(gil: &mut Gil, module: &Owned<Any>) -> Option<bool> {
        let allowed = Self::get(gil, module, c"layouts_allowed")?;
        let is_true = allowed.borrow(gil).as_const() == Some(1);
        gil.discard(allowed);
        Some(is_true)
    }
    /// `None`: a Python exception is set.
    #[cfg(py312)]
    fn recursion_counter(_: &mut Gil, _: &Owned<Any>) -> Option<Option<RecursionCounter>> {
        Some(None)
    }
    /// `None`: a Python exception is set.
    #[cfg(not(py312))]
    fn recursion_counter(gil: &mut Gil, module: &Owned<Any>) -> Option<Option<RecursionCounter>> {
        Some(if Self::layouts_allowed(gil, module)? { RecursionCounter::check(gil) } else { None })
    }
    fn get(gil: &mut Gil, module: &Owned<Any>, name: &CStr) -> Option<Owned<Any>> {
        let name = gil.intern(name)?;
        let v = gil.get_attr(module, &name);
        discard_all(gil, [name]);
        v
    }

    /// The attributes `fast_dicts`, `fast_attributes` and `fast_recursion` of the module.
    pub fn uses_layouts(&self) -> [bool; 3] {
        let dicts = self.dict_layout.as_ref();
        [dicts.is_some(), dicts.is_some_and(DictLayout::reads_shared), self.recursion.is_some()]
    }

    pub fn release(self, gil: &mut Gil) {
        let Known { local: _, encode_error, fragment, datetime, uuid, enum_meta, numpy: _, field, names, dict_layout: _, recursion: _ } = self;
        let (regular, kind) = field.into_inner().map_or((None, None), |f| (Some(f.regular), f.kind));
        let field = [regular, kind.map(Member::into_type), None];
        let optional = [[Some(encode_error), Some(fragment), None], field, uuid.into_array(), enum_meta.into_array()];
        optional.into_iter().flatten().flatten().for_each(|v| gil.discard(v));
        names.into_array().into_iter().for_each(|v| gil.discard(v));
        datetime.into_inner().into_iter().flat_map(DateTimeTypes::into_array).for_each(|v| gil.discard(v));
    }
}

/// Exceptions are taken off the thread at once, so that giving up references on the way out runs
/// Python code without one pending.
pub enum HostError {
    /// Goes to the caller as it is. `None`: memory ran out. That has no variant of its own because the
    /// compiler puts the numbers of the variants into the loops over lists and dicts, next to a limit
    /// for integers, and the loops got slower.
    Raised(Option<Owned<Any>>),
    /// JSONEncodeError with this message and cause.
    Encode(String, Option<Owned<Any>>),
}
impl From<NoMemory> for HostError {
    fn from(_: NoMemory) -> Self {
        HostError::Raised(None)
    }
}

/// `format!`, which would end the process if there is no memory for the text.
pub fn format(text: fmt::Arguments) -> Result<String, NoMemory> {
    struct Fallible(String);
    impl Write for Fallible {
        fn write_str(&mut self, s: &str) -> fmt::Result {
            self.0.try_reserve(s.len()).map_err(|_| fmt::Error)?;
            self.0.push_str(s);
            Ok(())
        }
    }
    let mut to = Fallible(String::new());
    to.write_fmt(text).map_err(|_| NoMemory)?;
    Ok(to.0)
}

const TIMEZONE: &str = "datetime's timezone library is not supported: \
                        use datetime.timezone.utc, pendulum, pytz, or dateutil";

pub struct PyHost {
    gil: Gil,
    known: &'static Known,
    default: Option<Owned<Any>>,
    entered: usize,
    /// The last type that `classify` found to be a dataclass, if it would with any flags.
    dataclass: Option<TypeVersion>,
    /// What `fields` found out about the types of this call. Most instances in a document are of the same few
    /// types, and then need few lookups. Filled in by the first one, because most calls have none.
    classes: Option<[Option<(TypeVersion, Class)>; CLASSES]>,
    /// How many containers are locked, to check that only the last one is read.
    #[cfg(debug_assertions)]
    locked: usize,
}

#[cfg(debug_assertions)]
impl Drop for PyHost {
    fn drop(&mut self) {
        debug_assert!(self.locked == 0 || std::thread::panicking());
    }
}

const CLASSES: usize = 4;

#[derive(Clone, Copy, PartialEq)]
enum Class {
    /// Instances are written from their `__dict__` if they have one.
    WithDict,
    /// They have no `__dict__`, or `__slots__` excludes it: `__dataclass_fields__` says what is written.
    ByField,
}

impl PyHost {
    #[inline(always)]
    pub fn new(gil: Gil, known: &'static Known) -> Self {
        PyHost { gil, known, default: None, entered: 0, dataclass: None, classes: None, #[cfg(debug_assertions)] locked: 0 }
    }
    /// To read a container.
    #[inline(always)]
    fn inside<'q, K>(&'q self, c: &'q Locked<'_, Self, K>) -> Ref<'q, K> {
        #[cfg(debug_assertions)]
        debug_assert_eq!(c.number(), self.locked, "not the container that was locked last");
        c.held().borrow(&self.gil)
    }
    /// Runs `f` with this host, and `default` if there is one. Used in place: moving a host that
    /// was just filled in field by field takes longer than writing a small document.
    #[inline(always)]
    pub fn run<R>(&mut self, default: Option<Owned<Any>>, f: impl FnOnce(&mut Self) -> R) -> R {
        self.default = default;
        let r = f(self);
        while self.entered > 0 {
            self.leave_native();
        }
        if let Some(f) = self.default.take() {
            self.gil.release(f);
        }
        r
    }
    #[inline(always)]
    pub fn gil(&mut self) -> &mut Gil {
        &mut self.gil
    }

    /// For when `obj` cannot be serialised because of the current exception, if there is one.
    /// Goes to the caller as it is if it is a `MemoryError`: that has nothing to do with `obj`.
    #[cold]
    fn unsupported(&mut self, obj: &Owned<Any>) -> HostError {
        if self.gil.no_memory() {
            return HostError::Raised(self.gil.take_error());
        }
        self.unsupported_for(obj)
    }
    /// The same whatever the exception is, for one that comes from `default`.
    #[cold]
    fn unsupported_for(&mut self, obj: &Owned<Any>) -> HostError {
        let cause = self.gil.take_error();
        let name = obj.borrow(&self.gil).type_name();
        let text = format(format_args!("Type is not JSON serializable: {name}"));
        self.encode(text, cause)
    }

    #[cold]
    fn encode(&mut self, text: Result<String, NoMemory>, cause: Option<Owned<Any>>) -> HostError {
        match text {
            Ok(text) => HostError::Encode(text, cause),
            Err(e) => {
                if let Some(cause) = cause {
                    self.gil.discard(cause);
                }
                e.into()
            }
        }
    }

    fn attr(&mut self, obj: &Owned<Any>, name: &Owned<Any>) -> Result<Owned<Any>, HostError> {
        match self.gil.get_attr(obj, name) {
            Some(v) => Ok(v),
            None => Err(self.unsupported(obj)),
        }
    }

    /// The data type of an array, the units if it is `datetime64`, and whether it says that the byte order is not that of this
    /// machine. See `numpy`, which has the same for the other builds.
    #[cfg(gil_disabled)]
    fn units(&mut self, obj: &Owned<Any>) -> Result<(Owned<Any>, Option<(Unit, i32)>, bool), HostError> {
        let dtype = self.attr(obj, &self.known.names.dtype)?;
        let Some(text) = self.gil.get_attr(&dtype, &self.known.names.str) else {
            let e = self.unsupported(obj);
            self.gil.discard(dtype);
            return Err(e);
        };
        let units = match text.borrow(&self.gil).as_str().map(Ref::text) {
            Some(Some(Text::Utf8(s))) => Ok((units(s), s.first() == Some(&SWAPPED))),
            Some(None) => Err(NoMemory),
            _ => Ok((None, false)),
        };
        self.gil.discard(text);
        match units {
            Ok((units, swapped)) => Ok((dtype, units, swapped)),
            Err(NoMemory) => {
                self.gil.discard(dtype);
                Err(NoMemory.into())
            }
        }
    }

    /// An array without the GIL, see [`Export`](crate::object::numpy::Export).
    #[cfg(gil_disabled)]
    fn export(&mut self, obj: &Owned<Any>) -> Result<Numpy<Self>, HostError> {
        let types = &self.known.numpy;
        match types.export(&mut self.gil, obj, None) {
            Ok(Some(array)) => return Ok(Numpy::Array(array, None)),
            Ok(None) => {}
            Err(e) => return Err(e.into()),
        }
        // `datetime64`, or something that is refused
        let (dtype, units, swapped) = self.units(obj)?;
        let Some((unit, multiple)) = units else {
            self.gil.discard(dtype);
            let why = match (self.gil.is_contiguous(obj)?, swapped) {
                (Some(false), _) => Refusal::Contiguity,
                (_, true) => Refusal::ByteOrder,
                (_, false) => Refusal::Dtype,
            };
            return Ok(Numpy::Array(self.gil.refused(why)?, None));
        };
        // the same elements as integers, which NumPy exports
        let Some(integers) = self.gil.call_method(obj, &self.known.names.view, Some(&self.known.names.i8)) else {
            // another thread has changed the data type or the shape
            let failed = self.gil.forgive();
            self.gil.discard(dtype);
            failed?;
            return Ok(Numpy::Array(self.gil.refused(Refusal::Dtype)?, None));
        };
        let array = types.export(&mut self.gil, &integers, Some(swapped));
        self.gil.discard(integers);
        let array = match array {
            Ok(array) => array,
            Err(e) => {
                self.gil.discard(dtype);
                return Err(e.into());
            }
        };
        // whether the units are still those of the elements
        let same = match self.attr(obj, &self.known.names.dtype) {
            Ok(now) => {
                let same = dtype.borrow(&self.gil).is(&now);
                self.gil.discard(now);
                Ok(same)
            }
            Err(e) => Err(e),
        };
        match (array, &same) {
            (Some(array), Ok(true)) => return Ok(Numpy::Array(array, Some(Units { unit, multiple, dtype }))),
            (Some(array), _) => self.gil.discard(array),
            (None, _) => {}
        }
        self.gil.discard(dtype);
        same?;
        Ok(Numpy::Array(self.gil.refused(Refusal::Dtype)?, None))
    }

    /// Whether the type of `obj` itself, not a base, defines `name`.
    fn type_has(&mut self, obj: &Owned<Any>, name: &Owned<Any>) -> Result<bool, NoMemory> {
        // The lookup can run `__eq__` of a key in the namespace, so it needs a reference.
        let Some(dict) = obj.borrow(&self.gil).type_of().dict().map(Ref::to_owned) else { return Ok(false) };
        let r = self.gil.contains(&dict, name);
        self.gil.discard(dict);
        r
    }

    #[inline(always)]
    fn is_enum(&mut self, obj: &Owned<Any>) -> Result<bool, NoMemory> {
        let meta = self.known.enum_meta.get(&mut self.gil)?;
        Ok(meta.is_some_and(|meta| obj.borrow(&self.gil).type_of().type_of().is(meta)))
    }

    /// What is known about the type of `obj` as it is now, except for its metaclass.
    #[inline(always)]
    fn class_of(&self, obj: &Owned<Any>) -> Option<Class> {
        let classes = self.classes.as_ref()?;
        let version = obj.borrow(&self.gil).type_of().version()?;
        let (v, class) = classes[version.slot() % CLASSES]?;
        (v == version).then_some(class)
    }
    /// Only if the type is still as `classify` saw it: everything that Python code could have changed since then
    /// gives it another version.
    fn learn(&mut self, obj: &Owned<Any>, class: Class) {
        let version = obj.borrow(&self.gil).type_of().version();
        if let Some(v) = version
            && version == self.dataclass
        {
            self.classes.get_or_insert([None; CLASSES])[v.slot() % CLASSES] = Some((v, class));
        }
    }

    /// Reads `Known::field`.
    #[cold]
    fn field_types(&mut self, obj: &Owned<Any>) -> Result<&'static FieldTypes, HostError> {
        let known = self.known;
        let module = self.gil.import(c"dataclasses").ok_or_else(|| self.unsupported(obj))?;
        let regular = self.attr(&module, &known.names.regular_field);
        let class = self.gil.get_attr(&module, &known.names.field);
        self.gil.discard(module);
        let kind = match class {
            Some(class) => self.gil.member(class, &known.names.field_type),
            None => self.gil.forgive().map(|()| None),
        };
        let types = match (regular, kind) {
            (Ok(regular), Ok(kind)) => FieldTypes { regular, kind },
            (Ok(regular), Err(e)) => {
                self.gil.discard(regular);
                return Err(e.into());
            }
            (Err(e), kind) => {
                kind.into_iter().flatten().for_each(|m| self.gil.discard(m.into_type()));
                return Err(e);
            }
        };
        if let Err(extra) = known.field.set(&mut self.gil, types) {
            self.gil.discard(extra.regular);
            extra.kind.into_iter().for_each(|m| self.gil.discard(m.into_type()));
        }
        known.field.get(&self.gil).ok_or_else(|| self.unsupported(obj))
    }

    /// The result of `utcoffset`, if it was called. An exception stays set.
    fn offset_delta(&mut self, obj: &Owned<Any>) -> Result<Option<Owned<Any>>, NoMemory> {
        let gil = &mut self.gil;
        let tz = self.known.datetime.get(gil).and_then(|types| types.zone(obj.borrow(gil))).map(Ref::to_owned);
        let Some(tz) = tz else { return Ok(None) };
        let r = self.offset_by(&tz, obj);
        let gil = &mut self.gil;
        let error = if matches!(r, Ok(None)) { gil.take_error() } else { None };
        gil.discard(tz);
        if let Some(e) = error {
            gil.raise_again(e);
        }
        r
    }
    fn offset_by(&mut self, tz: &Owned<Any>, obj: &Owned<Any>) -> Result<Option<Owned<Any>>, NoMemory> {
        let names = &self.known.names;
        let gil = &mut self.gil;
        Ok(if gil.has_attr(tz, &names.convert)? {
            // pendulum
            gil.call_method(obj, &names.utcoffset, None)
        } else if gil.has_attr(tz, &names.normalize)? {
            // pytz
            gil.call_method(tz, &names.normalize, Some(obj)).and_then(|dt| {
                let r = gil.call_method(&dt, &names.utcoffset, None);
                let error = if r.is_none() { gil.take_error() } else { None };
                gil.discard(dt);
                if let Some(e) = error {
                    gil.raise_again(e);
                }
                r
            })
        } else if gil.has_attr(tz, &names.dst)? {
            // zoneinfo, dateutil, datetime.timezone
            gil.call_method(tz, &names.utcoffset, Some(obj))
        } else {
            None
        })
    }
}

/// Those in `dtype.str` of a `datetime64`, such as `<M8[25s]`.
fn units(text: &[u8]) -> Option<(Unit, i32)> {
    let [_, b'M', b'8', rest @ ..] = text else { return None };
    if rest.is_empty() {
        return Some((Unit::Generic, 1));
    }
    let rest = rest.strip_prefix(b"[")?.strip_suffix(b"]")?;
    let digits = rest.iter().take_while(|c| c.is_ascii_digit()).count();
    let (number, unit) = rest.split_at(digits);
    let multiple = match number {
        [] => 1,
        _ => number.iter().try_fold(0i32, |n, c| n.checked_mul(10)?.checked_add((c - b'0') as i32))?,
    };
    let unit = match unit {
        b"Y" => Unit::Year,
        b"M" => Unit::Month,
        b"W" => Unit::Week,
        b"D" => Unit::Day,
        b"h" => Unit::Hour,
        b"m" => Unit::Minute,
        b"s" => Unit::Second,
        b"ms" => Unit::Milli,
        b"us" => Unit::Micro,
        b"ns" => Unit::Nano,
        b"ps" => Unit::Pico,
        b"fs" => Unit::Femto,
        b"as" => Unit::Atto,
        _ => return None,
    };
    Some((unit, multiple))
}

impl Host for PyHost {
    type Ref<'q, K: 'q>
        = Ref<'q, K>
    where
        Self: 'q;
    type Held<K> = Owned<K>;
    type Entry<'q> = DictEntry<Option<Ref<'q, Any>>>;
    type SharedEntries<'q> = SharedEntries<'q>;
    type Ascii<'q>
        = Ascii<'q>
    where
        Self: 'q;
    type Elements<'q>
        = Data<'q>
    where
        Self: 'q;
    type Error = HostError;
    type Memory = BytesMemory;
    const PARALLEL: bool = cfg!(gil_disabled);

    #[inline(always)]
    fn value<'q>(&'q self, r: Ref<'q, Any>) -> host::Value<'q, Self> {
        r.value()
    }
    #[inline(always)]
    fn container<'q>(&'q self, r: Ref<'q, Any>) -> Option<host::Value<'q, Self>> {
        r.container()
    }
    #[inline(always)]
    fn text<'q>(&'q self, r: Ref<'q, Str>) -> Option<Text<'q>> {
        r.text()
    }
    #[inline(always)]
    fn hold<'q, K>(&'q self, r: Ref<'q, K>) -> Owned<K> {
        self.gil.hold(r)
    }
    #[inline(always)]
    fn borrow<'q, K>(&'q self, h: &'q Owned<K>) -> Ref<'q, K> {
        h.borrow(&self.gil)
    }
    #[inline(always)]
    fn list_len(&self, list: &Locked<'_, Self, List>) -> usize {
        self.inside(list).len()
    }
    #[inline(always)]
    fn list_items<'q>(&'q self, list: &'q Locked<'_, Self, List>) -> &'q [Option<Ref<'q, Any>>] {
        self.inside(list).items()
    }
    #[inline(always)]
    fn items<'q>(&'q self, r: Ref<'q, List>) -> &'q [Option<Ref<'q, Any>>] {
        debug_assert!(!Self::PARALLEL, "a list that is not locked");
        if Self::PARALLEL { &[] } else { r.items() }
    }
    #[inline(always)]
    fn list_item<'q>(&'q self, list: &'q Locked<'_, Self, List>, i: usize) -> Option<Ref<'q, Any>> {
        self.inside(list).get(i)
    }
    #[inline(always)]
    fn tuple_item<'q>(&'q self, tuple: &'q Owned<Tuple>, i: usize) -> Option<Ref<'q, Any>> {
        tuple.borrow(&self.gil).get(i)
    }
    #[inline(always)]
    fn dict_len(&self, dict: &Locked<'_, Self, Dict>) -> usize {
        self.inside(dict).len()
    }
    #[inline(always)]
    fn dict_next<'q>(&'q self, dict: &'q Locked<'_, Self, Dict>, pos: &mut DictPos) -> Option<(Ref<'q, Any>, Ref<'q, Any>)> {
        self.inside(dict).next(pos)
    }
    #[inline(always)]
    fn dict_entries<'q>(&'q self, dict: &'q Locked<'_, Self, Dict>) -> Option<host::Entries<'q, Self>> {
        if !DICT_ENTRIES {
            return None; // known to the compiler, unlike the rest
        }
        self.inside(dict).entries(self.known.dict_layout.as_ref()?)
    }
    #[inline(always)]
    fn entry<'q>(entry: &Self::Entry<'q>) -> [Option<Ref<'q, Any>>; 2] {
        entry.item
    }
    #[inline(always)]
    fn shared_next<'q>(entries: &Self::SharedEntries<'q>, pos: &mut DictPos) -> Option<(Ref<'q, Any>, Ref<'q, Any>)> {
        entries.next(pos)
    }
    #[inline(always)]
    fn fetch(r: Ref<'_, Any>) {
        r.fetch()
    }
    #[inline(always)]
    fn dict_shared<'q>(&'q self, dict: &'q Locked<'_, Self, Dict>) -> Option<SharedEntries<'q>> {
        self.inside(dict).shared(self.known.dict_layout.as_ref()?)
    }
    #[inline(always)]
    fn str_value<'q>(&'q self, r: Ref<'q, Str>) -> host::Value<'q, Self> {
        r.value()
    }
    #[inline(always)]
    fn as_str<'q>(&'q self, r: Ref<'q, Any>) -> Option<Ref<'q, Str>> {
        r.as_str()
    }
    #[inline(always)]
    fn as_const(&self, r: Ref<'_, Any>) -> Option<u32> {
        r.as_const()
    }
    #[inline(always)]
    fn as_float(&self, r: Ref<'_, Any>) -> Option<f64> {
        r.as_float()
    }
    #[inline(always)]
    fn as_list<'q>(&'q self, r: Ref<'q, Any>) -> Option<Ref<'q, List>> {
        r.as_list()
    }
    #[inline(always)]
    fn as_i64(&self, r: Ref<'_, Any>) -> Option<i64> {
        r.as_i64()
    }
    fn bytes<'q>(&'q self, r: Ref<'q, Any>) -> Option<&'q [u8]> {
        r.as_bytes()
    }
    #[inline(always)]
    fn scalar<'q>(&'q self, r: Ref<'q, Any>) -> Option<Scalar> {
        self.known.numpy.scalar(&self.gil, r)
    }
    fn array<'q>(&'q self, array: &'q Owned<Array>, dtype: Option<&Owned<Any>>) -> Result<ArrayView<'q, Self>, Refusal> {
        let r = array.borrow(&self.gil);
        let view = r.view()?;
        // `dtype` is kept alive, so it is not another one at the same address
        #[cfg(not(gil_disabled))]
        if view.dtype == Dtype::Moment && !dtype.is_some_and(|d| r.dtype().is_some_and(|r| r.is(d))) {
            return Err(Refusal::Dtype);
        }
        // without the GIL a view does not change, and the units were read when it was made
        #[cfg(gil_disabled)]
        if view.dtype == Dtype::Moment && dtype.is_none() {
            return Err(Refusal::Dtype);
        }
        Ok(view)
    }
    fn has_default(&self) -> bool {
        self.default.is_some()
    }

    #[inline(always)]
    fn locked<O: HasHost<Host = Self>, K: Container, R>(
        owner: &mut O,
        h: &Owned<K>,
        around: Around<'_>,
        f: impl FnOnce(&mut O, Locked<'_, Self, K>) -> R,
    ) -> R {
        let number = 0;
        #[cfg(debug_assertions)]
        let number = {
            owner.host().locked += 1;
            number + owner.host().locked
        };
        let r = Gil::locked(owner, |o| &mut o.host().gil, h, #[inline(always)] |o| f(o, Locked::new(h, around, number)));
        #[cfg(debug_assertions)]
        {
            owner.host().locked -= 1;
        }
        r
    }
    #[inline(always)]
    fn release<K>(&mut self, h: Owned<K>) {
        self.gil.release(h)
    }

    fn cache_utf8(&mut self, s: &Owned<Str>) {
        self.gil.cache_utf8(s)
    }

    /// The order decides which rule wins for a type that fits several; it is the same as in orjson.
    #[inline(never)]
    fn classify(&mut self, obj: &Owned<Any>, flags: u32) -> Result<Kind<Self>, HostError> {
        let known = self.known;
        // Another metaclass is the one change of a type that leaves its version as it is. The search for `EnumMeta`
        // can run Python code, so it comes before the version is compared.
        if self.classes.is_some() && !self.is_enum(obj)? && self.class_of(obj).is_some() {
            return Ok(Kind::Dataclass); // OPT_PASSTHROUGH_DATACLASS is not set, or there would be no class
        }
        let version = obj.borrow(&self.gil).type_of().version();
        let is_uuid = |gil: &Gil, uuid: &Owned<Any>| obj.borrow(gil).type_of().is(uuid);

        if let Some(types) = known.datetime(&mut self.gil)?
            && let Some(m) = types.read(obj.borrow(&self.gil))
        {
            return Ok(match m {
                _ if flags & flag::PASSTHROUGH_DATETIME != 0 => Kind::Unknown,
                Moment::Date(d) => Kind::Date(d),
                Moment::Time(t, tz) => Kind::Time(t, tz),
                Moment::DateTime(d, t, zone) => Kind::DateTime(d, t, zone),
            });
        }
        if let Some(uuid) = known.uuid.get(&mut self.gil)?
            && is_uuid(&self.gil, uuid)
        {
            return Ok(Kind::Uuid);
        }
        if flags & flag::SERIALIZE_NUMPY != 0
            && !matches!(known.numpy.find(&self.gil, obj.borrow(&self.gil)), Found::No)
        {
            return Ok(Kind::Numpy);
        }
        let r = obj.borrow(&self.gil);
        if r.type_of().is(&known.fragment) {
            return Ok(Kind::Fragment);
        }
        if flags & flag::PASSTHROUGH_SUBCLASS == 0
            && let Some(s) = r.subclass()
        {
            return Ok(match s {
                Subclass::Str(r) => Kind::Str(r.to_owned()),
                Subclass::Int(r) => Kind::Int(r.number()),
                Subclass::List(r) => Kind::List(r.to_owned()),
                Subclass::Dict(r) => Kind::Dict(r.to_owned()),
            });
        }
        if self.is_enum(obj)? {
            return Ok(Kind::Enum);
        }
        if flags & flag::PASSTHROUGH_DATACLASS == 0 && self.type_has(obj, &known.names.dataclass_fields)? {
            // What a subclass of `str` or `int` is depends on the flags, which are others for keys.
            let always = obj.borrow(&self.gil).subclass().is_none();
            self.dataclass = if always { version } else { None };
            return Ok(Kind::Dataclass);
        }
        Ok(Kind::Unknown)
    }

    #[inline(never)]
    fn numpy(&mut self, obj: &Owned<Any>) -> Result<Numpy<Self>, HostError> {
        let types = &self.known.numpy;
        if let Found::New(class) = types.find(&self.gil, obj.borrow(&self.gil))
            && types.verify(&mut self.gil, obj, class).is_none()
        {
            return Err(self.unsupported(obj));
        }
        #[cfg(gil_disabled)]
        {
            match types.find(&self.gil, obj.borrow(&self.gil)) {
                Found::Scalar(v) => Ok(Numpy::Scalar(v)),
                Found::Array(_) => self.export(obj),
                Found::No | Found::New(_) => Ok(Numpy::No),
            }
        }
        #[cfg(not(gil_disabled))]
        {
            let array = match types.find(&self.gil, obj.borrow(&self.gil)) {
                Found::Scalar(v) => return Ok(Numpy::Scalar(v)),
                Found::Array(a) => a,
                Found::No | Found::New(_) => return Ok(Numpy::No),
            };
            // Arrays that are refused are found out again when they are to be written.
            if !matches!(array.view(), Ok(v) if v.dtype == Dtype::Moment) {
                return Ok(Numpy::Array(self.gil.hold(array), None));
            }
            // The fields with the units differ between NumPy 1 and 2. The text is the same.
            let dtype = self.attr(obj, &self.known.names.dtype)?;
            let Some(text) = self.gil.get_attr(&dtype, &self.known.names.str) else {
                let e = self.unsupported(obj);
                self.gil.discard(dtype);
                return Err(e);
            };
            let units = match text.borrow(&self.gil).as_str().map(Ref::text) {
                Some(Some(Text::Utf8(s))) => Ok(units(s)),
                Some(None) => Err(NoMemory),
                _ => Ok(None),
            };
            self.gil.discard(text);
            let units = match units {
                Ok(units) => units,
                Err(NoMemory) => {
                    self.gil.discard(dtype);
                    return Err(NoMemory.into());
                }
            };
            let units = match units {
                Some((unit, multiple)) => Some(Units { unit, multiple, dtype }),
                None => {
                    self.gil.discard(dtype);
                    None
                }
            };
            match types.find(&self.gil, obj.borrow(&self.gil)) {
                Found::Array(a) => Ok(Numpy::Array(self.gil.hold(a), units)),
                _ => {
                    if let Some(units) = units {
                        self.gil.discard(units.dtype);
                    }
                    Ok(Numpy::No)
                }
            }
        }
    }

    #[cold]
    fn call_default(&mut self, obj: &Owned<Any>) -> Result<Owned<Any>, HostError> {
        if self.default.is_none() {
            return Err(self.unsupported(obj));
        }
        self.enter_native()?;
        let r = self.default.as_ref().and_then(|f| self.gil.call(f, obj));
        let r = r.ok_or_else(|| self.unsupported_for(obj));
        self.leave_native();
        r
    }

    fn enum_value(&mut self, obj: &Owned<Any>) -> Result<Owned<Any>, HostError> {
        self.attr(obj, &self.known.names.value)
    }

    fn utcoffset(&mut self, obj: &Owned<Any>) -> Result<i32, HostError> {
        let delta = self.offset_delta(obj)?;
        let parts = delta.as_ref().and_then(|d| self.known.datetime.get(&self.gil)?.delta(d.borrow(&self.gil)));
        let no_memory = delta.is_none() && self.gil.no_memory();
        let error = if delta.is_none() { self.gil.take_error() } else { None };
        if let Some(d) = delta {
            self.gil.discard(d);
        }
        const DAY: i64 = 86_400;
        match parts.map(|(days, seconds)| days as i64 * DAY + seconds as i64) {
            Some(v) if -DAY < v && v < DAY => Ok(v as i32),
            _ if no_memory => Err(HostError::Raised(error)),
            _ => Err(self.encode(format(format_args!("{TIMEZONE}")), error)),
        }
    }

    fn uuid(&mut self, obj: &Owned<Any>) -> Result<u128, HostError> {
        let int = self.attr(obj, &self.known.names.int)?;
        let v = int.borrow(&self.gil).as_int().and_then(Ref::to_u128);
        self.gil.discard(int);
        v.ok_or_else(|| self.unsupported(obj))
    }

    fn fragment(&mut self, obj: &Owned<Any>) -> Result<Owned<Any>, HostError> {
        self.attr(obj, &self.known.names.contents)
    }

    fn fields(&mut self, obj: &Owned<Any>) -> Result<Fields<Self>, HostError> {
        let names = &self.known.names;
        match self.gil.get_optional_attr(obj, &names.dict) {
            None => self.gil.forgive()?, // none, or an exception
            Some(dict) => {
                let typed = dict.borrow(&self.gil).as_dict().map(Ref::to_owned);
                self.gil.discard(dict);
                if let Some(d) = typed {
                    if self.class_of(obj) == Some(Class::WithDict) {
                        return Ok(Fields::Instance(d));
                    }
                    let slots = self.type_has(obj, &names.slots);
                    if let Ok(false) = slots {
                        self.learn(obj, Class::WithDict);
                        return Ok(Fields::Instance(d));
                    }
                    self.gil.discard(d);
                    slots?;
                }
            }
        }
        if self.class_of(obj).is_none() {
            self.learn(obj, Class::ByField);
        }
        let dict = self.attr(obj, &names.dataclass_fields)?;
        let typed = dict.borrow(&self.gil).as_dict().map(Ref::to_owned);
        self.gil.discard(dict);
        typed.map(Fields::Class).ok_or_else(|| self.unsupported(obj))
    }

    fn field_value(
        &mut self,
        obj: &Owned<Any>,
        name: &Owned<Str>,
        field: &Owned<Any>,
    ) -> Result<Option<Owned<Any>>, HostError> {
        let known = self.known;
        let types = match known.field.get(&self.gil) {
            Some(types) => types,
            None => self.field_types(obj)?,
        };
        let regular = types.kind.as_ref().and_then(|m| field.borrow(&self.gil).has(m, &types.regular));
        let regular = match regular {
            Some(regular) => regular,
            None => {
                let kind = self.gil.get_attr(field, &known.names.field_type);
                let Some(kind) = kind else { return Err(self.unsupported(obj)) };
                let regular = kind.borrow(&self.gil).is(&types.regular);
                self.gil.discard(kind);
                regular
            }
        };
        if !regular {
            return Ok(None);
        }
        match self.gil.get_attr(obj, name) {
            Some(v) => Ok(Some(v)),
            None => Err(self.unsupported(obj)),
        }
    }

    fn enter_native(&mut self) -> Result<(), HostError> {
        if stack::low()? {
            self.gil.raise(Exc::Recursion, TOO_DEEP, None);
            return Err(HostError::Raised(self.gil.take_error()));
        }
        if !self.gil.enter_recursive(self.known.recursion.as_ref()) {
            return Err(HostError::Raised(self.gil.take_error()));
        }
        self.entered += 1;
        Ok(())
    }
    fn leave_native(&mut self) {
        self.entered -= 1;
        self.gil.leave_recursive()
    }
}
