//! The object graph being serialised, as seen by the traversal.
use crate::out::Memory;
use core::marker::PhantomData;
use crate::time::{Date, Time, Unit};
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
/// What other threads can change while it is read, see [`Host::locked`].
pub trait Container {}
impl Container for List {}
impl Container for Dict {}
/// A NumPy array.
pub enum Array {}

/// The containers around the value that is written now. Whoever has this can lock another one, see [`Host::locked`].
///
/// It has no contents: it borrows those containers, so that they cannot be read meanwhile.
pub struct Around<'a>(PhantomData<&'a mut ()>);

impl Around<'_> {
    /// Where nothing is locked.
    pub(crate) fn nothing() -> Self {
        Around(PhantomData)
    }
    /// The same for a shorter time.
    #[inline(always)]
    pub fn again(&mut self) -> Around<'_> {
        Around(PhantomData)
    }
}

/// What contains a [`Host`]. [`Host::locked`] passes it on, because a function cannot use the host and the rest of the state
/// that the host is a part of.
pub trait HasHost {
    type Host: Host;
    fn host(&mut self) -> &mut Self::Host;
}

/// A list or dict that no other thread changes while the host is borrowed, see [`Host::locked`].
pub struct Locked<'a, H: Host + ?Sized, K> {
    held: &'a H::Held<K>,
    /// How many are locked, including this one.
    #[cfg(debug_assertions)]
    number: usize,
    around: Around<'a>,
}

impl<'a, H: Host + ?Sized, K> Locked<'a, H, K> {
    /// For [`Host::locked`]. `number`: how many containers are locked now. It is only kept in debug builds, in which the host
    /// can check that only the last one is read.
    #[inline(always)]
    pub fn new(held: &'a H::Held<K>, around: Around<'a>, number: usize) -> Self {
        let _ = number;
        Locked {
            held,
            #[cfg(debug_assertions)]
            number,
            around,
        }
    }
    #[inline(always)]
    pub fn held(&self) -> &'a H::Held<K> {
        self.held
    }
    #[cfg(debug_assertions)]
    pub fn number(&self) -> usize {
        self.number
    }
    /// The same for a shorter time.
    #[inline(always)]
    pub fn again(&mut self) -> Locked<'_, H, K> {
        Locked {
            held: self.held,
            #[cfg(debug_assertions)]
            number: self.number,
            around: self.around.again(),
        }
    }
    /// To lock a container that is in this one. Until that is unlocked, this one cannot be read.
    #[inline(always)]
    pub fn around(&mut self) -> Around<'_> {
        self.around.again()
    }
}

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

    /// Only with the flag for NumPy objects. See [`Host::numpy`], which keeps what that takes out of
    /// here: a larger `Kind` makes every object slower that needs one.
    Numpy,
}

/// What a [`Kind::Numpy`] is.
pub enum Numpy<H: Host + ?Sized> {
    Scalar(Scalar),
    /// With units if its elements are [`Dtype::Moment`]. See [`Host::array`].
    Array(H::Held<Array>, Option<Units<H>>),
    /// Something else after all. `classify` knows that from now on.
    No,
}

/// The value of a NumPy scalar.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Scalar {
    Bool(bool),
    Int(i64),
    Big(u64),
    Float(f64),
    Float32(f32),
    /// A `datetime64`: a number of multiples of a unit.
    Moment(i64, Unit, i32),
}

/// How the elements of an array of `datetime64` count.
pub struct Units<H: Host + ?Sized> {
    pub unit: Unit,
    pub multiple: i32,
    /// The data type of the array that this was read from.
    pub dtype: H::Held<Any>,
}

/// Type of the elements of an array.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Dtype {
    Bool,
    I8,
    I16,
    I32,
    I64,
    U8,
    U16,
    U32,
    U64,
    F16,
    F32,
    F64,
    /// `datetime64`
    Moment,
}
impl Dtype {
    /// In bytes.
    pub const fn size(self) -> usize {
        match self {
            Dtype::Bool | Dtype::I8 | Dtype::U8 => 1,
            Dtype::I16 | Dtype::U16 | Dtype::F16 => 2,
            Dtype::I32 | Dtype::U32 | Dtype::F32 => 4,
            Dtype::I64 | Dtype::U64 | Dtype::F64 | Dtype::Moment => 8,
        }
    }
}

/// The bytes of the elements of an array, in C order without gaps and in the byte order of this machine.
///
/// Not a slice, because other threads can write to the array at any time: NumPy does its work
/// without the GIL. A copy does not change any more, so what was checked is what gets written.
/// Every combination of bytes is a valid element.
pub trait Elements: Copy {
    /// Copies the bytes from `at` on. Panics if not all of them are in the array.
    fn read(self, at: usize, to: &mut [u8]);
}

/// An array as it is now. `elements` has as many as `shape` tells, which do not exceed the address space.
pub struct ArrayView<'q, H: Host + ?Sized + 'q> {
    pub dtype: Dtype,
    /// 1 to [`MAX_DIMENSIONS`] numbers.
    pub shape: &'q [usize],
    pub elements: H::Elements<'q>,
}
/// NumPy's own limit.
pub const MAX_DIMENSIONS: usize = 64;

/// Why an array cannot be written.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Refusal {
    Dtype,
    /// It has none.
    Dimensions,
    Contiguity,
    ByteOrder,
    /// Other threads can free its memory at any time.
    Unprotected,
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
/// * [`Locked<K>`](Locked) is a list or dict that no other thread changes while the host is borrowed. Only
///   through it can the contents be read.
///
/// In a Python without the global interpreter lock, waiting for a lock is like a callback: Python gives up the locks of all
/// containers around while it waits, at the beginning and at the end. So [`Host::locked`] takes the host by `&mut`, and
/// afterwards the containers around are read again. **Only the container that was locked last, and is still locked, may be read**, because
/// Python does not promise the others. The types say this, too: to lock a container takes an [`Around`], which borrows the one
/// around it.
///
/// Using a list item after a callback that may have freed it is a borrow error:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Host, List, Locked, Value};
/// fn bad<H: Host>(host: &mut H, list: &Locked<'_, H, List>, arg: &H::Held<Any>) -> bool {
///     let item = host.list_item(list, 1);     // borrowed from the host
///     let _ = host.call_default(arg);         // may run `list.clear()`
///     item.is_some_and(|r| matches!(host.value(r), Value::Int(_)))
/// }
/// ```
///
/// Re-reading the item afterwards compiles:
///
/// ```
/// use braced_core::host::{Any, Host, List, Locked, Value};
/// fn good<H: Host>(host: &mut H, list: &Locked<'_, H, List>, arg: &H::Held<Any>) -> bool {
///     let _ = host.call_default(arg);
///     let item = host.list_item(list, 1);
///     item.is_some_and(|r| matches!(host.value(r), Value::Int(_)))
/// }
/// ```
///
/// Dropping the last reference runs finalisers, so it is covered by the same rule:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Host, List, Locked, Value};
/// fn bad<H: Host>(host: &mut H, list: &Locked<'_, H, List>, child: H::Held<Any>) -> bool {
///     let item = host.list_item(list, 1);
///     host.release(child);                    // may run `__del__`, which may clear the list
///     item.is_some_and(|r| matches!(host.value(r), Value::Int(_)))
/// }
/// ```
///
/// The same holds for all items at once, which a loop would go through:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Host, List, Locked};
/// fn bad<H: Host>(host: &mut H, list: &Locked<'_, H, List>, arg: &H::Held<Any>) {
///     for _ in host.list_items(list) {
///         let _ = host.call_default(arg);     // may run `list.clear()`
///     }
/// }
/// ```
///
/// Nor can the items of a list that is only borrowed be used after a reference was given up:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Host, List, Locked, Value};
/// fn bad<H: Host>(host: &mut H, list: &Locked<'_, H, List>, other: H::Held<Any>) {
///     let Some(Some(Value::List(row))) = host.list_item(list, 0).map(|r| host.container(r)) else { return };
///     let items = host.items(row);
///     host.release(other);                    // may run `__del__`, which may clear the list
///     let _ = items.len();
/// }
/// ```
///
/// And for the entries of a dict:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Dict, Host, Locked};
/// fn bad<H: Host>(host: &mut H, dict: &Locked<'_, H, Dict>, arg: &H::Held<Any>) {
///     for _ in host.dict_entries(dict).into_iter().flatten() {
///         let _ = host.call_default(arg);     // may run `dict.clear()`
///     }
/// }
/// ```
///
/// Nor can an array be read after something that may have changed its shape or freed its memory:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Array, Elements, Host};
/// fn bad<H: Host>(host: &mut H, array: &H::Held<Array>, arg: &H::Held<Any>) {
///     let Ok(view) = host.array(array, None) else { return };
///     let _ = host.call_default(arg);         // may run `array.resize(...)`
///     view.elements.read(0, &mut [0; 8]);
/// }
/// ```
///
/// Locking another container ends all borrows, too, as other threads can run in the meantime:
///
/// ```compile_fail,E0502
/// use braced_core::host::{Any, Around, Host, List, Locked, Value};
/// use braced_core::host::HasHost;
/// fn bad<H: Host + HasHost<Host = H>>(host: &mut H, list: &Locked<'_, H, List>, row: &H::Held<List>, around: Around) -> bool {
///     let item = host.list_item(list, 1);
///     H::locked(host, row, around, |_, _| ());    // another thread may run `list.clear()`
///     item.is_some_and(|r| matches!(host.value(r), Value::Int(_)))
/// }
/// ```
///
/// And the containers around cannot be read before the inner one is unlocked:
///
/// ```compile_fail,E0502
/// use braced_core::host::{HasHost, Host, List, Locked};
/// fn bad<H: Host + HasHost<Host = H>>(host: &mut H, mut list: Locked<'_, H, List>, row: &H::Held<List>) -> usize {
///     H::locked(host, row, list.around(), |host, _| host.list_len(&list))     // Python may have given up its lock
/// }
/// ```
///
/// This way it compiles:
///
/// ```
/// use braced_core::host::{HasHost, Host, List, Locked};
/// fn good<H: Host + HasHost<Host = H>>(host: &mut H, mut list: Locked<'_, H, List>, row: &H::Held<List>) -> usize {
///     let n = H::locked(host, row, list.around(), |host, row| host.list_len(&row));
///     n + host.list_len(&list)
/// }
/// ```
///
/// A container cannot leave the call in which it is locked:
///
/// ```compile_fail
/// use braced_core::host::{Around, HasHost, Host, List, Locked};
/// fn bad<H: Host + HasHost<Host = H>>(host: &mut H, row: &H::Held<List>, around: Around) -> usize {
///     let row = H::locked(host, row, around, |_, row| row);
///     host.list_len(&row)
/// }
/// ```
///
/// Nor can the reference to it be given up there:
///
/// ```compile_fail,E0505
/// use braced_core::host::{Around, HasHost, Host, List};
/// fn bad<H: Host + HasHost<Host = H>>(host: &mut H, row: H::Held<List>, around: Around) {
///     H::locked(host, &row, around, |host, _| host.release(row))
/// }
/// ```
///
/// What is in a list or dict cannot be read without locking it:
///
/// ```compile_fail,E0308
/// use braced_core::host::{Host, List};
/// fn bad<H: Host>(host: &H, list: &H::Held<List>) -> usize {
///     host.list_len(list)
/// }
/// ```
///
/// Treating one kind of object as another is a type error:
///
/// ```compile_fail,E0308
/// use braced_core::host::{Dict, Host, Locked};
/// fn bad<H: Host>(host: &H, dict: &Locked<'_, H, Dict>) -> usize {
///     host.list_len(dict)
/// }
/// ```
pub trait Host {
    type Ref<'q, K: 'q>: Copy
    where
        Self: 'q;
    type Held<K>;
    /// An entry of the table of a dict, see [`Host::dict_entries`].
    type Entry<'q>;
    /// The entries of a dict whose keys belong to several dicts, such as the attributes of the instances of a class.
    type SharedEntries<'q>: Copy;
    type Ascii<'q>: AsciiStr
    where
        Self: 'q;
    type Elements<'q>: Elements
    where
        Self: 'q;
    /// Why a callback failed, or which object is not serialisable.
    type Error;
    /// Where the output goes.
    type Memory: Memory;
    /// Whether other threads can run at the same time, so that [`Host::locked`] locks something.
    const PARALLEL: bool;

    /* Cannot run foreign code. */

    fn value<'q>(&'q self, r: Self::Ref<'q, Any>) -> Value<'q, Self>;
    /// The same if `r` is a list or a dict, and otherwise `None`. Finds out sooner than `value`.
    fn container<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<Value<'q, Self>>;
    /// `None`: there is no memory for the form in which the text can be read.
    fn text<'q>(&'q self, r: Self::Ref<'q, Str>) -> Option<Text<'q>>;
    fn hold<'q, K>(&'q self, r: Self::Ref<'q, K>) -> Self::Held<K>;
    /// The same if there is room to note the reference, and otherwise `None`.
    fn hold_if_room<'q, K>(&'q self, r: Self::Ref<'q, K>) -> Option<Self::Held<K>>;
    fn borrow<'q, K>(&'q self, h: &'q Self::Held<K>) -> Self::Ref<'q, K>;
    fn list_len(&self, list: &Locked<'_, Self, List>) -> usize;
    /// What the list holds now. This borrows the host, so the end of the last use comes before
    /// anything that could change the list.
    fn list_items<'q>(&'q self, list: &'q Locked<'_, Self, List>) -> &'q [Option<Self::Ref<'q, Any>>];
    /// The same for a list without a reference of our own. As long as the host is borrowed, no foreign code runs, so
    /// nothing can change the container that `r` was read from, and that keeps the list alive.
    ///
    /// Not if [`Host::PARALLEL`]: other threads could change the list, so it has to be locked. Then this is always empty.
    /// (Not an `Option`: with one, the loop for rows of numbers was compiled in another way and became slower.)
    fn items<'q>(&'q self, r: Self::Ref<'q, List>) -> &'q [Option<Self::Ref<'q, Any>>];
    /// `None` past the *current* end.
    fn list_item<'q>(&'q self, list: &'q Locked<'_, Self, List>, i: usize) -> Option<Self::Ref<'q, Any>>;
    fn tuple_item<'q>(&'q self, tuple: &'q Self::Held<Tuple>, i: usize) -> Option<Self::Ref<'q, Any>>;
    fn dict_len(&self, dict: &Locked<'_, Self, Dict>) -> usize;
    /// The entry after `pos`, which starts at `Default::default()`. Any position is valid for any
    /// state of the dict; if the dict changed in between, entries may be skipped or repeated.
    #[allow(clippy::type_complexity)]
    fn dict_next<'q>(
        &'q self,
        dict: &'q Locked<'_, Self, Dict>,
        pos: &mut DictPos,
    ) -> Option<(Self::Ref<'q, Any>, Self::Ref<'q, Any>)>;

    /// The entries as they are now, with `None` where one was deleted; like [`Host::list_items`]. The index
    /// after an entry is the [`DictPos`] after it. Not for every dict, but those without are read by [`Host::dict_next`].
    fn dict_entries<'q>(&'q self, dict: &'q Locked<'_, Self, Dict>) -> Option<Entries<'q, Self>>;
    /// The key and the value of an entry.
    fn entry<'q>(entry: &Self::Entry<'q>) -> [Option<Self::Ref<'q, Any>>; 2];
    /// The same for a dict that shares its keys with others, for which [`Host::dict_entries`] is `None`.
    fn dict_shared<'q>(&'q self, dict: &'q Locked<'_, Self, Dict>) -> Option<Self::SharedEntries<'q>>;
    /// [`Host::dict_next`] for these. There is no slice, because the table of the keys also has entries that are not of this
    /// dict, and other threads may be adding some.
    fn shared_next<'q>(entries: &Self::SharedEntries<'q>, pos: &mut DictPos) -> Option<(Self::Ref<'q, Any>, Self::Ref<'q, Any>)>;
    /// Asks the processor to fetch an object that is needed soon. A hint: it reads nothing, and may do nothing.
    fn fetch(r: Self::Ref<'_, Any>);

    /// `Ascii` or `Str`.
    fn str_value<'q>(&'q self, r: Self::Ref<'q, Str>) -> Value<'q, Self>;
    /// The same object if it is a string (not a subclass).
    fn as_str<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<Self::Ref<'q, Str>>;
    /// The contents of `bytes`. `None` for other objects.
    fn bytes<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<&'q [u8]>;
    /// The number if [`Host::value`] is a `Const`.
    fn as_const(&self, r: Self::Ref<'_, Any>) -> Option<u32>;
    /// The number if [`Host::value`] is a `Float`.
    fn as_float(&self, r: Self::Ref<'_, Any>) -> Option<f64>;
    /// The same object if it is a list (not a subclass), also an empty one, for which [`Host::container`] gives `Empty`.
    fn as_list<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<Self::Ref<'q, List>>;
    /// The number if [`Host::value`] is an `Int`.
    fn as_i64(&self, r: Self::Ref<'_, Any>) -> Option<i64>;
    /// The value of a NumPy scalar. `None` for other objects, and for some scalars until `numpy` has
    /// seen one of their type.
    fn scalar<'q>(&'q self, r: Self::Ref<'q, Any>) -> Option<Scalar>;
    /// `dtype`: that of the [`Units`], if the elements are [`Dtype::Moment`]. An array that has another
    /// one by now is refused.
    fn array<'q>(
        &'q self,
        array: &'q Self::Held<Array>,
        dtype: Option<&Self::Held<Any>>,
    ) -> Result<ArrayView<'q, Self>, Refusal>;
    /// Whether [`Host::call_default`] has something to call.
    fn has_default(&self) -> bool;

    /* May run foreign code, or other threads. */

    /// Runs `f`, and keeps other threads from changing the container meanwhile. If threads do not run in parallel, this
    /// does nothing else. `around`: see [`Locked::around`].
    ///
    /// The container is unlocked in here, however `f` ends, also with a panic. So nobody can forget it, and `h` is borrowed for
    /// all that time.
    fn locked<O: HasHost<Host = Self>, K: Container, R>(
        owner: &mut O,
        h: &Self::Held<K>,
        around: Around<'_>,
        f: impl FnOnce(&mut O, Locked<'_, Self, K>) -> R,
    ) -> R
    where
        Self: Sized;
    /// Gives up a reference. The last one runs finalisers.
    fn release<K>(&mut self, h: Self::Held<K>);
    /// Stores the UTF-8 form of a string that is not ASCII in the string itself, so that
    /// [`Host::text`] returns that from now on. Not for strings with surrogates. Without effect if memory runs out.
    fn cache_utf8(&mut self, s: &Self::Held<Str>);
    /// What a [`Value::Other`] is, under the `PASSTHROUGH_*` and `SERIALIZE_NUMPY` bits of `flags`.
    fn classify(&mut self, obj: &Self::Held<Any>, flags: u32) -> Result<Kind<Self>, Self::Error>;
    fn numpy(&mut self, obj: &Self::Held<Any>) -> Result<Numpy<Self>, Self::Error>;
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
pub type Entries<'q, H> = &'q [<H as Host>::Entry<'q>];

#[derive(Default)]
pub struct DictPos(pub isize);
