//! The Python object graph as `braced_core` sees it. No `unsafe`.
#![forbid(unsafe_code)]
use crate::dumps::TOO_DEEP;
use crate::layout::DICT_ENTRIES;
use crate::stack;
use crate::object::numpy::{Data, Found, Types};
use crate::object::{Ascii, BytesMemory, DateTimeTypes, DictLayout, Exc, Gil, Moment, Once, Owned, Ref, Subclass};
use core::ffi::CStr;
use braced_core::flag;
use braced_core::host::{self, Any, Array, ArrayView, Dict, DictPos, Dtype, Fields, Host, Kind, List, Refusal, Scalar, Str, Text};
use braced_core::host::{Numpy, Tuple, Units};
use braced_core::time::Unit;

/// What the module needs from others, looked up when it is imported or on first use.
pub struct Known {
    pub encode_error: Owned<Any>,
    pub fragment: Owned<Any>,
    /// As for `Lazy`. Also, importing `datetime` again after the host has ended and restarted Python
    /// is not supported on 3.12, so braced must not be the one that imports it.
    datetime: Once<DateTimeTypes>,
    uuid: Lazy,
    enum_meta: Lazy,
    numpy: Types,
    /// `dataclasses._FIELD`
    regular_field: Once<Owned<Any>>,
    names: Names,
    dict_layout: Option<DictLayout>,
}

macro_rules! names {
    ($($field:ident = $text:literal,)*) => {
        struct Names { $($field: Owned<Any>,)* }
        impl Names {
            fn new(gil: &mut Gil) -> Option<Self> {
                Some(Names { $($field: gil.intern($text)?,)* })
            }
            fn into_array(self) -> [Owned<Any>; [$($text),*].len()] {
                [$(self.$field),*]
            }
        }
    };
}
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
    field = c"_FIELD",
    datetime = c"_datetime",
    dtype = c"dtype",
    str = c"str",
}

/// An attribute of a module, read once the module has been imported. Before that there are no
/// instances to recognise, and importing it would slow down the first `import braced`.
struct Lazy {
    module: Owned<Any>,
    attr: Owned<Any>,
    value: Once<Owned<Any>>,
}

impl Lazy {
    fn new(gil: &mut Gil, module: &CStr, attr: &CStr) -> Option<Self> {
        Some(Lazy { module: gil.intern(module)?, attr: gil.intern(attr)?, value: Once::new() })
    }
    #[inline(always)]
    fn get(&self, gil: &mut Gil) -> Option<&Owned<Any>> {
        match self.value.get(gil) {
            None => self.find(gil),
            v => v,
        }
    }
    fn into_array(self) -> [Option<Owned<Any>>; 3] {
        [Some(self.module), Some(self.attr), self.value.into_inner()]
    }
    #[cold]
    fn find(&self, gil: &mut Gil) -> Option<&Owned<Any>> {
        let module = gil.imported(&self.module)?;
        let value = gil.get_attr(&module, &self.attr);
        gil.discard(module);
        match value {
            Some(v) => {
                if let Err(v) = self.value.set(gil, v) {
                    gil.discard(v);
                }
            }
            None => gil.clear_error(), // still being imported
        }
        self.value.get(gil)
    }
}

impl Known {
    #[inline(always)]
    fn datetime(&self, gil: &mut Gil) -> Option<&DateTimeTypes> {
        match self.datetime.get(gil) {
            None => self.find_datetime(gil),
            v => v,
        }
    }
    #[cold]
    fn find_datetime(&self, gil: &mut Gil) -> Option<&DateTimeTypes> {
        // the module that has the types; `datetime` itself may still be in the middle of its import
        let module = gil.imported(&self.names.datetime)?;
        gil.discard(module);
        match gil.datetime_types() {
            Some(v) => {
                if let Err(v) = self.datetime.set(gil, v) {
                    v.into_array().into_iter().for_each(|v| gil.discard(v));
                }
            }
            None => gil.clear_error(), // a Python version of the module
        }
        self.datetime.get(gil)
    }

    /// `None`: a Python exception is set.
    pub fn new(gil: &mut Gil) -> Option<Self> {
        let names = Names::new(gil)?;
        // one exception type and one Fragment type for both extension modules
        let module = gil.import(c"braced._braced")?;
        let mut get = |name| {
            let name = gil.intern(name)?;
            let v = gil.get_attr(&module, &name);
            gil.discard(name);
            v
        };
        let (encode_error, fragment) = (get(c"JSONEncodeError")?, get(c"Fragment")?);
        let (fast, dict) = (get(c"fast_objects")?, get(c"__dict__")?);
        // Usually an instance of a class written in Python. Without one, only dicts with keys of their own are read
        // directly.
        let spec = get(c"__spec__");
        let attributes = spec.as_ref().and_then(|spec| gil.get_attr(spec, &names.dict));
        if attributes.is_none() {
            gil.clear_error();
        }
        let dict_layout = DictLayout::check(fast.borrow(gil), dict.borrow(gil), attributes.as_ref().map(|d| d.borrow(gil)));
        [Some(fast), Some(dict), spec, attributes].into_iter().flatten().for_each(|v| gil.discard(v));
        gil.discard(module);
        let uuid = Lazy::new(gil, c"uuid", c"UUID")?;
        let enum_meta = Lazy::new(gil, c"enum", c"EnumMeta")?;
        Some(Known { encode_error, fragment, datetime: Once::new(), uuid, enum_meta, numpy: Types::new(), regular_field: Once::new(), names, dict_layout })
    }

    /// The attributes `fast_dicts` and `fast_attributes` of the module.
    pub fn reads_dicts(&self) -> [bool; 2] {
        self.dict_layout.as_ref().map_or([false; 2], |l| [true, l.reads_shared()])
    }

    pub fn release(self, gil: &mut Gil) {
        let Known { encode_error, fragment, datetime, uuid, enum_meta, numpy: _, regular_field, names, dict_layout: _ } = self;
        let optional = [[Some(encode_error), Some(fragment), regular_field.into_inner()], uuid.into_array(), enum_meta.into_array()];
        optional.into_iter().flatten().flatten().for_each(|v| gil.discard(v));
        names.into_array().into_iter().for_each(|v| gil.discard(v));
        datetime.into_inner().into_iter().flat_map(DateTimeTypes::into_array).for_each(|v| gil.discard(v));
    }
}

/// Exceptions are taken off the thread at once, so that giving up references on the way out runs
/// Python code without one pending.
pub enum HostError {
    /// Goes to the caller as it is.
    Raised(Option<Owned<Any>>),
    /// JSONEncodeError with this message and cause.
    Encode(String, Option<Owned<Any>>),
}

const TIMEZONE: &str = "datetime's timezone library is not supported: \
                        use datetime.timezone.utc, pendulum, pytz, or dateutil";

pub struct PyHost {
    gil: Gil,
    known: &'static Known,
    default: Option<Owned<Any>>,
    entered: usize,
}

impl PyHost {
    #[inline(always)]
    pub fn new(gil: Gil, known: &'static Known) -> Self {
        PyHost { gil, known, default: None, entered: 0 }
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
    #[cold]
    fn unsupported(&mut self, obj: &Owned<Any>) -> HostError {
        let cause = self.gil.take_error();
        let name = obj.borrow(&self.gil).type_name();
        HostError::Encode(["Type is not JSON serializable: ", &name].concat(), cause)
    }

    fn attr(&mut self, obj: &Owned<Any>, name: &Owned<Any>) -> Result<Owned<Any>, HostError> {
        match self.gil.get_attr(obj, name) {
            Some(v) => Ok(v),
            None => Err(self.unsupported(obj)),
        }
    }

    /// Whether the type of `obj` itself, not a base, defines `name`.
    fn type_has(&mut self, obj: &Owned<Any>, name: &Owned<Any>) -> bool {
        // The lookup can run `__eq__` of a key in the namespace, so it needs a reference.
        let Some(dict) = obj.borrow(&self.gil).type_of().dict().map(Ref::to_owned) else { return false };
        let r = self.gil.contains(&dict, name);
        self.gil.discard(dict);
        r
    }

    /// The result of `utcoffset`, if it was called.
    fn offset_delta(&mut self, obj: &Owned<Any>) -> Option<Owned<Any>> {
        let names = &self.known.names;
        let gil = &mut self.gil;
        let tz = self.known.datetime.get(gil)?.zone(obj.borrow(gil))?.to_owned();
        let r = if gil.has_attr(&tz, &names.convert) {
            // pendulum
            gil.call_method(obj, &names.utcoffset, None)
        } else if gil.has_attr(&tz, &names.normalize) {
            // pytz
            gil.call_method(&tz, &names.normalize, Some(obj)).and_then(|dt| {
                let r = gil.call_method(&dt, &names.utcoffset, None);
                gil.discard(dt);
                r
            })
        } else if gil.has_attr(&tz, &names.dst) {
            // zoneinfo, dateutil, datetime.timezone
            gil.call_method(&tz, &names.utcoffset, Some(obj))
        } else {
            None
        };
        // an exception stays set while the timezone goes away, as in C code
        let error = if r.is_none() { gil.take_error() } else { None };
        gil.discard(tz);
        if let Some(e) = error {
            gil.raise_again(e);
        }
        r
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

    #[inline(always)]
    fn value<'q>(&'q self, r: Ref<'q, Any>) -> host::Value<'q, Self> {
        r.value()
    }
    #[inline(always)]
    fn container<'q>(&'q self, r: Ref<'q, Any>) -> Option<host::Value<'q, Self>> {
        r.container()
    }
    #[inline(always)]
    fn text<'q>(&'q self, r: Ref<'q, Str>) -> Text<'q> {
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
    fn list_len(&self, list: &Owned<List>) -> usize {
        list.borrow(&self.gil).len()
    }
    #[inline(always)]
    fn list_items<'q>(&'q self, list: &'q Owned<List>) -> &'q [Option<Ref<'q, Any>>] {
        list.borrow(&self.gil).items()
    }
    #[inline(always)]
    fn list_item<'q>(&'q self, list: &'q Owned<List>, i: usize) -> Option<Ref<'q, Any>> {
        list.borrow(&self.gil).get(i)
    }
    #[inline(always)]
    fn tuple_item<'q>(&'q self, tuple: &'q Owned<Tuple>, i: usize) -> Option<Ref<'q, Any>> {
        tuple.borrow(&self.gil).get(i)
    }
    #[inline(always)]
    fn dict_len(&self, dict: &Owned<Dict>) -> usize {
        dict.borrow(&self.gil).len()
    }
    #[inline(always)]
    fn dict_next<'q>(&'q self, dict: &'q Owned<Dict>, pos: &mut DictPos) -> Option<(Ref<'q, Any>, Ref<'q, Any>)> {
        dict.borrow(&self.gil).next(pos)
    }
    #[inline(always)]
    fn dict_entries<'q>(&'q self, dict: &'q Owned<Dict>) -> Option<host::Entries<'q, Self>> {
        if !DICT_ENTRIES {
            return None; // known to the compiler, unlike the rest
        }
        dict.borrow(&self.gil).entries(self.known.dict_layout.as_ref()?)
    }
    #[inline(always)]
    fn dict_shared<'q>(&'q self, dict: &'q Owned<Dict>) -> Option<host::Shared<'q, Self>> {
        dict.borrow(&self.gil).shared(self.known.dict_layout.as_ref()?)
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
    fn raw<'q>(&'q self, r: Ref<'q, Any>) -> Option<Text<'q>> {
        match r.as_bytes() {
            Some(b) => Some(Text::Utf8(b)),
            None => r.as_str().map(Ref::text),
        }
    }
    #[inline(always)]
    fn scalar<'q>(&'q self, r: Ref<'q, Any>) -> Option<Scalar> {
        self.known.numpy.scalar(&self.gil, r)
    }
    fn array<'q>(&'q self, array: &'q Owned<Array>, dtype: Option<&Owned<Any>>) -> Result<ArrayView<'q, Self>, Refusal> {
        let r = array.borrow(&self.gil);
        let view = r.view()?;
        // `dtype` is kept alive, so it is not another one at the same address
        if view.dtype == Dtype::Moment && !dtype.is_some_and(|d| r.dtype().is_some_and(|r| r.is(d))) {
            return Err(Refusal::Dtype);
        }
        Ok(view)
    }
    fn has_default(&self) -> bool {
        self.default.is_some()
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
        let is_uuid = |gil: &Gil, uuid: &Owned<Any>| obj.borrow(gil).type_of().is(uuid);

        if let Some(types) = known.datetime(&mut self.gil)
            && let Some(m) = types.read(obj.borrow(&self.gil))
        {
            return Ok(match m {
                _ if flags & flag::PASSTHROUGH_DATETIME != 0 => Kind::Unknown,
                Moment::Date(d) => Kind::Date(d),
                Moment::Time(t, tz) => Kind::Time(t, tz),
                Moment::DateTime(d, t, zone) => Kind::DateTime(d, t, zone),
            });
        }
        if let Some(uuid) = known.uuid.get(&mut self.gil)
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
        if let Some(meta) = known.enum_meta.get(&mut self.gil)
            && obj.borrow(&self.gil).type_of().type_of().is(meta)
        {
            return Ok(Kind::Enum);
        }
        if flags & flag::PASSTHROUGH_DATACLASS == 0 && self.type_has(obj, &known.names.dataclass_fields) {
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
            Some(Text::Utf8(s)) => units(s),
            _ => None,
        };
        self.gil.discard(text);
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

    #[cold]
    fn call_default(&mut self, obj: &Owned<Any>) -> Result<Owned<Any>, HostError> {
        if self.default.is_none() {
            return Err(self.unsupported(obj));
        }
        self.enter_native()?;
        let r = self.default.as_ref().and_then(|f| self.gil.call(f, obj));
        let r = r.ok_or_else(|| self.unsupported(obj));
        self.leave_native();
        r
    }

    fn enum_value(&mut self, obj: &Owned<Any>) -> Result<Owned<Any>, HostError> {
        self.attr(obj, &self.known.names.value)
    }

    fn utcoffset(&mut self, obj: &Owned<Any>) -> Result<i32, HostError> {
        let delta = self.offset_delta(obj);
        let parts = delta.as_ref().and_then(|d| self.known.datetime.get(&self.gil)?.delta(d.borrow(&self.gil)));
        let error = if delta.is_none() { self.gil.take_error() } else { None };
        if let Some(d) = delta {
            self.gil.discard(d);
        }
        const DAY: i64 = 86_400;
        match parts.map(|(days, seconds)| days as i64 * DAY + seconds as i64) {
            Some(v) if -DAY < v && v < DAY => Ok(v as i32),
            _ => Err(HostError::Encode(TIMEZONE.into(), error)),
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
        match self.gil.get_attr(obj, &names.dict) {
            None => self.gil.clear_error(), // no __dict__
            Some(dict) => {
                let typed = dict.borrow(&self.gil).as_dict().map(Ref::to_owned);
                self.gil.discard(dict);
                if let Some(d) = typed {
                    if !self.type_has(obj, &names.slots) {
                        return Ok(Fields::Instance(d));
                    }
                    self.gil.discard(d);
                }
            }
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
        if known.regular_field.get(&self.gil).is_none() {
            let module = self.gil.import(c"dataclasses").ok_or_else(|| self.unsupported(obj))?;
            let marker = self.attr(&module, &self.known.names.field);
            self.gil.discard(module);
            if let Err(extra) = known.regular_field.set(&mut self.gil, marker?) {
                self.gil.discard(extra);
            }
        }
        let ty = match self.gil.get_attr(field, &self.known.names.field_type) {
            Some(ty) => ty,
            None => return Err(self.unsupported(obj)),
        };
        let regular = known.regular_field.get(&self.gil).is_some_and(|r| ty.borrow(&self.gil).is(r));
        self.gil.discard(ty);
        if !regular {
            return Ok(None);
        }
        match self.gil.get_attr(obj, name) {
            Some(v) => Ok(Some(v)),
            None => Err(self.unsupported(obj)),
        }
    }

    fn enter_native(&mut self) -> Result<(), HostError> {
        if stack::low() {
            self.gil.raise(Exc::Recursion, TOO_DEEP, None);
            return Err(HostError::Raised(self.gil.take_error()));
        }
        if !self.gil.enter_recursive() {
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
