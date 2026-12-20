//! The object graph being serialised, as seen by the traversal.
use crate::out::Memory;
use crate::time::{Date, Time};
use braced_simd::U8x16;

/// An ASCII string with O(1) access to its last 16 bytes.
pub trait AsciiStr: Copy {
    fn len(&self) -> usize;
    fn bytes(&self) -> &[u8];
    /// For `len() <= 16`: the string in the top `len()` lanes. The other lanes are arbitrary.
    fn tail16(&self) -> U8x16;
}

/// Kinds of object reference. A `Ref<'q, List>` is known to be a list.
pub enum Any {}
pub enum List {}
pub enum Tuple {}
pub enum Dict {}
pub enum Str {}

/// Contents of a string that is not ASCII.
pub enum Text<'q> {
    Utf8(&'q [u8]),
    Ucs1(&'q [u8]),
    Ucs2(&'q [u16]),
    Ucs4(&'q [u32]),
}

/// What an object is, with leaf values already read out.
pub enum Value<'q, H: Host + ?Sized + 'q> {
    Ascii(H::Ascii<'q>),
    Int(i64),
    /// 0: null, 1: true, 2: false.
    Const(u32),
    Float(f64),
    /// An empty container, as JSON. (Containers below may be empty, too.)
    Empty([u8; 2]),
    List(H::Ref<'q, List>),
    Dict(H::Ref<'q, Dict>),
    Tuple(H::Ref<'q, Tuple>),
    /// Not ASCII; see [`Host::text`].
    Str(H::Ref<'q, Str>),
    BigInt(u64),
    /// Outside `i64::MIN..=u64::MAX`.
    HugeInt,
    /// See [`Host::classify`].
    Other,
}

/// What a [`Value::Other`] is.
pub enum Kind<H: Host + ?Sized> {
    /// Subclasses of the basic types.
    Str(H::Held<Str>),
    Int(Number),
    List(H::Held<List>),
    Dict(H::Held<Dict>),

    Date(Date),
    /// The flag: has a timezone.
    Time(Time, bool),
    DateTime(Date, Time, Zone),
    Uuid,
    Enum,
    Dataclass,
    Fragment,
    Unknown,
}

pub enum Number {
    Int(i64),
    Big(u64),
    Huge,
}
impl Number {
    /// Whether it is negative, and the absolute value. `None`: more than 64 bits.
    pub fn parts(self) -> Option<(bool, u64)> {
        match self {
            Number::Int(v) => Some((v < 0, v.unsigned_abs())),
            Number::Big(v) => Some((false, v)),
            Number::Huge => None,
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub enum Zone {
    Naive,
    Utc,
    /// See [`Host::utcoffset`].
    Other,
}

/// Where the fields of a dataclass instance are.
pub enum Fields<H: Host + ?Sized> {
    /// The instance's `__dict__`.
    Instance(H::Held<Dict>),
    /// The class's `__dataclass_fields__`; see [`Host::field_value`].
    Class(H::Held<Dict>),
}

/// Access to the objects being serialised.
///
/// The rule: **an object reference that is merely borrowed does not survive a call that may run
/// foreign code** (a `default` callback, an attribute lookup, a finaliser), because that code may free the object or
/// mutate its container. The signatures enforce it:
///
/// * [`Ref<'q, K>`](Host::Ref) is a borrowed reference. It is only handed out together with a
///   shared borrow of the host for `'q`.
/// * Everything that may run foreign code takes `&mut self`, and therefore ends `'q`.
/// * [`Held<K>`](Host::Held) owns a reference. It has no lifetime and can cross such calls, but
///   its contents can only be reached through `&self` again, which re-reads them.
///
/// Using a list item after a callback that may have freed it is a borrow error:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Host, List, Value};
/// fn bad<H: Host>(host: &mut H, list: &H::Held<List>, arg: &H::Held<Any>) -> bool {
///     let item = host.list_item(list, 1);     // borrowed from the host
///     let _ = host.call_default(arg);         // may run `list.clear()`
///     item.is_some_and(|r| matches!(host.value(r), Value::Int(_)))
/// }
/// ```
///
/// Re-reading the item afterwards compiles:
///
/// ```
/// use braced_core::host::{Any, Host, List, Value};
/// fn good<H: Host>(host: &mut H, list: &H::Held<List>, arg: &H::Held<Any>) -> bool {
///     let _ = host.call_default(arg);
///     let item = host.list_item(list, 1);
///     item.is_some_and(|r| matches!(host.value(r), Value::Int(_)))
/// }
/// ```
///
/// Dropping the last reference runs finalisers, so it is covered by the same rule:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Host, List, Value};
/// fn bad<H: Host>(host: &mut H, list: &H::Held<List>, child: H::Held<Any>) -> bool {
///     let item = host.list_item(list, 1);
///     host.release(child);                    // may run `__del__`, which may clear the list
///     item.is_some_and(|r| matches!(host.value(r), Value::Int(_)))
/// }
/// ```
///
/// The same holds for all items at once, which a loop would go through:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Host, List};
/// fn bad<H: Host>(host: &mut H, list: &H::Held<List>, arg: &H::Held<Any>) {
///     for _ in host.list_items(list) {
///         let _ = host.call_default(arg);     // may run `list.clear()`
///     }
/// }
/// ```
///
/// And for the entries of a dict:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Dict, Host};
/// fn bad<H: Host>(host: &mut H, dict: &H::Held<Dict>, arg: &H::Held<Any>) {
///     for _ in host.dict_entries(dict).into_iter().flatten() {
///         let _ = host.call_default(arg);     // may run `dict.clear()`
///     }
/// }
/// ```
///
/// Treating one kind of object as another is a type error:
///
/// ```compile_fail,E0308
/// use braced_core::host::{Dict, Host};
/// fn bad<H: Host>(host: &H, dict: &H::Held<Dict>) -> usize {
///     host.list_len(dict)
/// }
/// ```
pub trait Host {
    type Ref<'q, K: 'q>: Copy
    where
        Self: 'q;
    type Held<K>;
    type Ascii<'q>: AsciiStr
    where
        Self: 'q;
    /// Why a callback failed, or which object is not serialisable.
    type Error;
    /// Where the output goes.
    type Memory: Memory;

    /* Cannot run foreign code. */

    fn value<'q>(&'q self, r: Self::Ref<'q, Any>) -> Value<'q, Self>;
    /// The same if `r` is a list or a dict, and otherwise `None`. Finds out sooner than `value`.
    fn container<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<Value<'q, Self>>;
    fn text<'q>(&'q self, r: Self::Ref<'q, Str>) -> Text<'q>;
    fn hold<'q, K>(&'q self, r: Self::Ref<'q, K>) -> Self::Held<K>;
    fn borrow<'q, K>(&'q self, h: &'q Self::Held<K>) -> Self::Ref<'q, K>;
    fn list_len(&self, list: &Self::Held<List>) -> usize;
    /// What the list holds now. This borrows the host, so the end of the last use comes before
    /// anything that could change the list.
    fn list_items<'q>(&'q self, list: &'q Self::Held<List>) -> &'q [Option<Self::Ref<'q, Any>>];
    /// `None` past the *current* end.
    fn list_item<'q>(&'q self, list: &'q Self::Held<List>, i: usize) -> Option<Self::Ref<'q, Any>>;
    fn tuple_item<'q>(&'q self, tuple: &'q Self::Held<Tuple>, i: usize) -> Option<Self::Ref<'q, Any>>;
    fn dict_len(&self, dict: &Self::Held<Dict>) -> usize;
    /// The entry after `pos`, which starts at `Default::default()`. Any position is valid for any
    /// state of the dict; if the dict changed in between, entries may be skipped or repeated.
    #[allow(clippy::type_complexity)]
    fn dict_next<'q>(
        &'q self,
        dict: &'q Self::Held<Dict>,
        pos: &mut DictPos,
    ) -> Option<(Self::Ref<'q, Any>, Self::Ref<'q, Any>)>;

    /// The entries as they are now, with `None` where one was deleted; like [`Host::list_items`]. The index
    /// after an entry is the [`DictPos`] after it. Not for every dict, but those without are read by [`Host::dict_next`].
    fn dict_entries<'q>(&'q self, dict: &'q Self::Held<Dict>) -> Option<Entries<'q, Self>>;
    /// The same for a dict that shares its keys with others, for which [`Host::dict_entries`] is `None`.
    fn dict_shared<'q>(&'q self, dict: &'q Self::Held<Dict>) -> Option<Shared<'q, Self>>;

    /// `Ascii` or `Str`.
    fn str_value<'q>(&'q self, r: Self::Ref<'q, Str>) -> Value<'q, Self>;
    /// The same object if it is a string (not a subclass).
    fn as_str<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<Self::Ref<'q, Str>>;
    /// The number if [`Host::value`] is a `Const`.
    fn as_const(&self, r: Self::Ref<'_, Any>) -> Option<u32>;
    /// The number if [`Host::value`] is a `Float`.
    fn as_float(&self, r: Self::Ref<'_, Any>) -> Option<f64>;
    /// The contents of `bytes`, or of a string (no subclasses).
    fn raw<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<Text<'q>>;

    /* May run foreign code. */

    /// Gives up a reference. The last one runs finalisers.
    fn release<K>(&mut self, h: Self::Held<K>);
    /// Stores the UTF-8 form of a string that is not ASCII in the string itself, so that
    /// [`Host::text`] returns that from now on. Not for strings with surrogates. Without effect if memory runs out.
    fn cache_utf8(&mut self, s: &Self::Held<Str>);
    /// What a [`Value::Other`] is, under the `PASSTHROUGH_*` bits of `flags`.
    fn classify(&mut self, obj: &Self::Held<Any>, flags: u32) -> Result<Kind<Self>, Self::Error>;
    fn call_default(&mut self, obj: &Self::Held<Any>) -> Result<Self::Held<Any>, Self::Error>;
    /// Of a [`Kind::Enum`].
    fn enum_value(&mut self, obj: &Self::Held<Any>) -> Result<Self::Held<Any>, Self::Error>;
    /// Seconds east of UTC of a [`Kind::DateTime`], less than a day either way.
    fn utcoffset(&mut self, obj: &Self::Held<Any>) -> Result<i32, Self::Error>;
    /// Of a [`Kind::Uuid`].
    fn uuid(&mut self, obj: &Self::Held<Any>) -> Result<u128, Self::Error>;
    /// Contents of a [`Kind::Fragment`].
    fn fragment(&mut self, obj: &Self::Held<Any>) -> Result<Self::Held<Any>, Self::Error>;
    /// Of a [`Kind::Dataclass`].
    fn fields(&mut self, obj: &Self::Held<Any>) -> Result<Fields<Self>, Self::Error>;
    /// The attribute `name` of `obj`, if the entry `field` of [`Fields::Class`] describes a
    /// regular field.
    fn field_value(
        &mut self,
        obj: &Self::Held<Any>,
        name: &Self::Held<Str>,
        field: &Self::Held<Any>,
    ) -> Result<Option<Self::Held<Any>>, Self::Error>;
    /// Accounts for 16 more levels of native recursion.
    fn enter_native(&mut self) -> Result<(), Self::Error>;
    fn leave_native(&mut self);
}

/// Keys and values, see [`Host::dict_entries`].
pub type Entries<'q, H> = &'q [[Option<<H as Host>::Ref<'q, Any>>; 2]];

/// The entries of a dict whose keys belong to several dicts, such as the attributes of the instances of a class.
/// The entry at position i has the key `keys[order[i]][0]` and the value `values[order[i]]`.
pub struct Shared<'q, H: Host + ?Sized + 'q> {
    pub keys: Entries<'q, H>,
    pub values: &'q [Option<H::Ref<'q, Any>>],
    pub order: &'q [u8],
}

#[derive(Default)]
pub struct DictPos(pub isize);
