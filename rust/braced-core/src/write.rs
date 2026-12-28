//! Traversal.
use crate::Aligned;
use core::mem::ManuallyDrop;
use crate::float::{MAX_FLOAT, float, put_float, put_float32};
use crate::host::{self, Any, Around, AsciiStr, DictPos, Fields, HasHost, Host, Kind, Locked, Number, Numpy, Refusal, Scalar, Text, Units, Value, Zone};
use crate::int::{MAX_INT, int, put_i64};
use crate::out::{Fail, Free, Out, Step, Storage, token};
use crate::string::{self, Unit};
use crate::time::{self, Short, Ticks};

/// Open containers.
pub const MAX_DEPTH: u32 = 254;
/// Nested results of `default`, and of enum members whose value is an enum member.
const MAX_CHAIN: u32 = 255;

/// `OPT_*`, with orjson's values.
pub mod flag {
    pub const INDENT_2: u32 = 1 << 0;
    pub const NAIVE_UTC: u32 = 1 << 1;
    pub const NON_STR_KEYS: u32 = 1 << 2;
    pub const OMIT_MICROSECONDS: u32 = 1 << 3;
    pub const SERIALIZE_NUMPY: u32 = 1 << 4;
    pub const SORT_KEYS: u32 = 1 << 5;
    pub const STRICT_INTEGER: u32 = 1 << 6;
    pub const UTC_Z: u32 = 1 << 7;
    pub const PASSTHROUGH_SUBCLASS: u32 = 1 << 8;
    pub const PASSTHROUGH_DATETIME: u32 = 1 << 9;
    pub const APPEND_NEWLINE: u32 = 1 << 10;
    pub const PASSTHROUGH_DATACLASS: u32 = 1 << 11;
    /// Not in orjson: store the UTF-8 form of strings that are not ASCII inside them.
    pub const CACHE_UTF8: u32 = 1 << 24;
    /// The other bits are errors.
    pub const ALL: u32 = (1 << 12) - 1 | CACHE_UTF8;
}

#[derive(Debug, PartialEq)]
pub enum Error<E> {
    Host(E),
    Memory,
    Depth,
    DefaultDepth,
    IntRange,
    IntRange53,
    Surrogate,
    /// Not a string, without `NON_STR_KEYS`.
    KeyType,
    /// Not usable as a key with `NON_STR_KEYS`.
    KeyKind,
    KeyIntRange,
    TimeWithZone,
    FragmentType,
    DictResized,
    Array(Refusal),
    /// An array without elements whose text would be large all the same.
    EmptyArray,
    /// Of a `datetime64`: not supported.
    Unit(time::Unit),
    /// A `datetime64` that has no date with a year from 0 to 9999.
    Moment(i64, time::Unit, i32),
}

/// Code size matters here, so only lists and dicts exist twice. `FAST` is the version with what is
/// frequent inline, for when none of the options in [`SLOW`] is set. Everything else exists once,
/// and uses the leaves for `ANY`.
struct State<'b, 'h, H: Host> {
    host: &'h mut H,
    sink: Sink<'b, H>,
    default_calls: u32,
    enums: u32,
    /// Stack of the entries of the open dicts that are not written straight from the dict.
    /// What is left after an error is released at the end.
    entries: Vec<Option<Entry<H>>>,
    /// Stack of the order in which to write them, for `SORT_KEYS`.
    order: Vec<Order>,
    /// Stack of key texts, see [`Key::Text`].
    texts: Vec<u8>,
    /// For [`State::rows`], [`State::containers`] and the rest of a list in [`State::fast_list`]: how many items to write,
    /// and how many of them are written, or [`NOT_OPEN`].
    rest: (usize, usize),
}

/// Options that `FAST` code does not look at.
const SLOW: u32 = flag::INDENT_2 | flag::STRICT_INTEGER;

/// From this length on, a list with two floats in a row is worth the call of [`State::floats`].
const FLOATS: usize = 8;

/// Where a leaf is written: in the fast loops, which have their own copies of what is frequent
/// there, or anywhere else. Long strings are mostly values in dicts, and floats are in lists.
const LIST: u8 = 0;
const DICT: u8 = 1;
const ANY: u8 = 2;

/// Which dict is written: any, but with a fast loop only for the usual ones, which do not share their keys; one that
/// does; or the `__dict__` of a dataclass instance, whose private names are left out.
const ANY_DICT: u8 = 0;
const SHARED: u8 = 1;
const CLASS: u8 = 2;

pub(crate) struct Sink<'b, H: Host> {
    pub out: Out<'b, H::Memory>,
    /// Set before a `Fail` is returned; `None` means that memory ran out.
    error: &'b mut Option<Error<H::Error>>,
    pub flags: u32,
    pub depth: u32,
    /// Written strings whose UTF-8 form is to be stored at the end, for `CACHE_UTF8`. None of them
    /// has surrogates.
    uncached: Vec<H::Held<host::Str>>,
}

/// A value whose serialisation may run foreign code, kept alive by a reference of its own.
enum Nested<H: Host> {
    List(H::Held<host::List>),
    Tuple(H::Held<host::Tuple>),
    Dict(H::Held<host::Dict>),
    Other(H::Held<Any>),
}

enum Sequence<'a, 'c, H: Host> {
    List(Locked<'c, H, host::List>),
    Tuple(&'a H::Held<host::Tuple>, Around<'c>),
}

/// What [`State::locked_row`] wrote.
#[derive(PartialEq)]
enum Row {
    /// All of a row, which has only numbers.
    Numbers,
    /// All of it, and not all are numbers.
    Mixed,
    /// Nothing, as it does not begin with a number.
    Other,
}

enum Key<H: Host> {
    Str(H::Held<host::Str>),
    /// Position and length in `State::texts`.
    Text(usize, usize),
    /// Still to be converted.
    Any(H::Held<Any>),
}

struct Entry<H: Host> {
    key: Key<H>,
    value: H::Held<Any>,
}

/// Serialises `root` into `storage`.
///
/// After an error the host may have more `enter_native` than `leave_native` calls.
#[inline(always)]
pub fn dumps<H: Host>(
    host: &mut H,
    root: &H::Held<Any>,
    flags: u32,
    storage: &mut Storage<H::Memory>,
) -> Result<(), Error<H::Error>> {
    // Not looked at after a success, not even to drop it: loading what was just stored in other
    // units takes longer than writing a small document. `cold` keeps the compiler from doing it.
    #[cold]
    #[inline(never)]
    fn take<E>(error: &mut Option<Error<E>>) -> Error<E> {
        error.take().unwrap_or(Error::Memory)
    }
    let mut error = ManuallyDrop::new(None);
    let r = run(host, root, flags, storage, &mut error);
    r.map_err(|Fail| take(&mut error))
}

#[inline(never)]
fn run<H: Host>(
    host: &mut H,
    root: &H::Held<Any>,
    flags: u32,
    storage: &mut Storage<H::Memory>,
    error: &mut Option<Error<H::Error>>,
) -> Result<(), Fail> {
    let (out, free) = storage.start();
    let sink = Sink::<H> { out, error, flags, depth: 0, uncached: Vec::new() };
    let (entries, order, texts) = (Vec::new(), Vec::new(), Vec::new());
    let mut s = State { host, sink, default_calls: 0, enums: 0, entries, order, texts, rest: (0, 0) };
    let mut r = s.held(free, root, Around::nothing(), b' ');
    if flags & flag::APPEND_NEWLINE != 0 {
        r = r.and_then(|free| s.sink.byte(free, b'\n'));
    }
    if r.is_err() {
        while let Some(e) = s.entries.pop() {
            if let Some(Entry { key, value, .. }) = e {
                s.release_key(key);
                s.release(value);
            }
        }
    }
    if flags & flag::CACHE_UTF8 != 0 {
        s.store_utf8(r.is_ok());
    }
    s.sink.out.finish(r?);
    Ok(())
}

impl<'b, H: Host> Sink<'b, H> {
    #[cold]
    #[inline(never)]
    pub fn fail<T>(&mut self, e: Error<H::Error>) -> Result<T, Fail> {
        *self.error = Some(e);
        Err(Fail)
    }

    #[inline(always)]
    fn check<T>(&mut self, r: Result<T, H::Error>) -> Result<T, Fail> {
        match r {
            Ok(v) => Ok(v),
            Err(e) => self.fail(Error::Host(e)),
        }
    }

    /// Writes one byte.
    #[inline(always)]
    pub fn byte(&mut self, free: Free<'b>, c: u8) -> Step<'b> {
        Ok(token!(self.out, free, 1, |t| {
            *t = [c];
            1
        }))
    }

    #[inline(always)]
    pub fn empty(&mut self, free: Free<'b>, pre: u8, [a, b]: [u8; 2]) -> Step<'b> {
        Ok(token!(self.out, free, 3, |t| {
            *t = [pre, a, b];
            3
        }))
    }

    /// Writes `a`, a run of spaces and `b`.
    #[inline(never)]
    pub fn line(&mut self, mut free: Free<'b>, a: &[u8], spaces: usize, b: &[u8]) -> Step<'b> {
        let size = a.len() + spaces + b.len();
        if free.len() < size {
            free = self.out.grow(free, size)?;
        }
        let (t, free) = free.split_at_mut_checked(size).ok_or(Fail)?;
        let (t, end) = t.split_at_mut(size - b.len());
        let (start, t) = t.split_at_mut(a.len());
        start.copy_from_slice(a);
        t.fill(b' ');
        end.copy_from_slice(b);
        Ok(free)
    }

    /* Layout of containers. In compact form the opening bracket or the comma is the byte that the
     * next token writes in front of itself; with INDENT_2 that byte is the last space. */

    #[inline(always)]
    pub fn pretty(&self) -> bool {
        self.flags & flag::INDENT_2 != 0
    }

    /// Before an element: `c` is the opening bracket or a comma. Returns the element's prefix.
    #[inline]
    pub fn item(&mut self, free: Free<'b>, c: u8) -> Result<(Free<'b>, u8), Fail> {
        if self.pretty() {
            let spaces = 2 * self.depth as usize - 1;
            if spaces > 32 {
                return Ok((self.line(free, &[c, b'\n'], spaces, b"")?, b' '));
            }
            let free = token!(self.out, free, 34, |t| {
                *t = [b' '; 34];
                (t[0], t[1]) = (c, b'\n');
                2 + spaces
            });
            return Ok((free, b' '));
        }
        Ok((free, c))
    }

    /// Between a key and its value.
    #[inline]
    fn colon(&mut self, free: Free<'b>) -> Result<(Free<'b>, u8), Fail> {
        if self.pretty() {
            return Ok((self.byte(free, b':')?, b' '));
        }
        Ok((free, b':'))
    }

    /// Ends a container whose level has been left. `c` as for `item`, so it tells whether there
    /// were any elements; a dataclass may have had private fields only. The blank line in the
    /// indented form of that is orjson's.
    #[inline(never)]
    pub fn close(&mut self, mut free: Free<'b>, c: u8, bracket: u8) -> Step<'b> {
        if c != b',' {
            free = if self.pretty() {
                self.line(free, &[c, b'\n'], 2 * self.depth as usize + 2, b"")?
            } else {
                self.byte(free, c)?
            };
        }
        if self.pretty() {
            let spaces = 2 * self.depth as usize;
            if spaces > 32 {
                return self.line(free, b"\n", spaces, &[bracket]);
            }
            return Ok(token!(self.out, free, 34, |t| {
                *t = [b' '; 34];
                t[0] = b'\n';
                t[1 + spaces] = bracket;
                2 + spaces
            }));
        }
        self.byte(free, bracket)
    }

    /// Writes a value that is not a container. Borrows nothing from the host beyond `v`, so no
    /// foreign code can run here.
    #[inline(always)]
    fn leaf<'q, const IN: u8>(&mut self, host: &'q &mut H, free: Free<'b>, v: Value<'q, H>, pre: u8) -> Step<'b> {
        let out = &mut self.out;
        Ok(match v {
            Value::Ascii(s) if IN == DICT => string::ascii::<_, true>(out, free, s, pre)?,
            Value::Ascii(s) => string::ascii::<_, false>(out, free, s, pre)?,
            Value::Int(v) if IN == ANY && self.flags & flag::STRICT_INTEGER != 0 && v.unsigned_abs() >= 1 << 53 => {
                return self.fail(Error::IntRange53);
            }
            Value::Int(v) => token!(out, free, 1 + MAX_INT, |t| {
                t[0] = pre;
                put_i64(t, 1, v)
            }),
            Value::Const(i) => token!(out, free, 9, |t| put_const(t, pre, i)),
            Value::Float(v) if IN != LIST => token!(out, free, 1 + MAX_FLOAT, |t| float(t, pre, v)),
            Value::Float(v) => token!(out, free, 1 + MAX_FLOAT, |t| put_float(t, pre, v)),
            Value::Empty(text) => {
                if self.depth >= MAX_DEPTH {
                    return self.fail(Error::Depth);
                }
                self.empty(free, pre, text)?
            }
            Value::Str(s) => self.text(host, free, s, pre)?,
            Value::BigInt(v) => self.number(free, Number::Big(v), pre)?,
            Value::HugeInt => self.number(free, Number::Huge, pre)?,
            // the callers pass leaves only
            _ => return Err(Fail),
        })
    }

    #[inline(never)]
    pub fn number(&mut self, free: Free<'b>, v: Number, pre: u8) -> Step<'b> {
        let strict = self.flags & flag::STRICT_INTEGER != 0;
        match v.parts() {
            Some((negative, abs)) if !strict || abs < 1 << 53 => Ok(token!(self.out, free, 1 + MAX_INT, |t| {
                let [p, t @ ..] = t;
                *p = pre;
                1 + int(t, negative, abs)
            })),
            _ => self.fail(if strict { Error::IntRange53 } else { Error::IntRange }),
        }
    }

    #[inline(never)]
    pub fn constant(&mut self, free: Free<'b>, i: u8, pre: u8) -> Step<'b> {
        Ok(token!(self.out, free, 9, |t| {
            t[0] = pre;
            t[1..].copy_from_slice(&CONSTS[(i & 3) as usize]);
            5 + (i >> 1) as usize
        }))
    }

    /// A NumPy scalar. On x86-64 through the one copy of the writer: with [`put_float`] in here, these scalars became
    /// slower on x86-64 processors, and elsewhere it saves a call.
    #[inline(never)]
    pub fn float(&mut self, free: Free<'b>, v: f64, pre: u8) -> Step<'b> {
        if cfg!(target_arch = "x86_64") {
            Ok(token!(self.out, free, 1 + MAX_FLOAT, |t| float(t, pre, v)))
        } else {
            Ok(token!(self.out, free, 1 + MAX_FLOAT, |t| put_float(t, pre, v)))
        }
    }

    #[inline(never)]
    pub fn float32(&mut self, free: Free<'b>, v: f32, pre: u8) -> Step<'b> {
        Ok(token!(self.out, free, 1 + MAX_FLOAT, |t| {
            t[0] = pre;
            put_float32(t, 1, v)
        }))
    }

    #[inline(always)]
    fn scalar(&mut self, free: Free<'b>, v: Scalar, pre: u8) -> Step<'b> {
        match v {
            Scalar::Bool(v) => self.constant(free, if v { 1 } else { 2 }, pre),
            Scalar::Int(v) => self.number(free, Number::Int(v), pre),
            Scalar::Big(v) => self.number(free, Number::Big(v), pre),
            Scalar::Float(v) => self.float(free, v, pre),
            Scalar::Float32(v) => self.float32(free, v, pre),
            Scalar::Moment(v, unit, multiple) => self.scalar_moment(free, v, unit, multiple, pre),
        }
    }
    /// A function of its own, because the conversion made the one for all NumPy scalars slower for the other types.
    #[inline(never)]
    fn scalar_moment(&mut self, free: Free<'b>, v: i64, unit: time::Unit, multiple: i32, pre: u8) -> Step<'b> {
        match Ticks::new(unit, multiple) {
            Some(ticks) => self.moment_apart(free, &self.moments(ticks, multiple), v, pre),
            None => self.fail(Error::Unit(unit)),
        }
    }

    /// Writes `pre`, then `s` as it is.
    #[inline(never)]
    fn short(&mut self, free: Free<'b>, s: &Short, pre: u8) -> Step<'b> {
        Ok(token!(self.out, free, 1 + Short::SIZE, |t| {
            let [p, t @ ..] = t;
            *p = pre;
            *t = *s.padded();
            1 + s.bytes().len()
        }))
    }

    #[inline(never)]
    fn text<'q>(&mut self, host: &'q &mut H, free: Free<'b>, s: H::Ref<'q, host::Str>, pre: u8) -> Step<'b> {
        let free = match host.text(s).ok_or(Fail)? {
            Text::Utf8(s) => return self.utf8(free, s, pre),
            Text::Ucs1(s) => self.transcode(free, s, pre),
            Text::Ucs2(s) => self.transcode(free, s, pre),
            Text::Ucs4(s) => self.transcode(free, s, pre),
        }?;
        if self.flags & flag::CACHE_UTF8 != 0 {
            self.cache(host, s);
        }
        Ok(free)
    }

    /// Notes a string without a UTF-8 form that has no surrogates. Not if memory runs out.
    #[cold]
    #[inline(never)]
    fn cache<'q>(&mut self, host: &'q H, s: H::Ref<'q, host::Str>) {
        if self.uncached.try_reserve(1).is_ok() {
            self.uncached.push(host.hold(s));
        }
    }

    #[inline(always)]
    fn utf8(&mut self, free: Free<'b>, s: &[u8], pre: u8) -> Step<'b> {
        string::utf8(&mut self.out, free, s, pre)
    }

    fn transcode<U: Unit>(&mut self, free: Free<'b>, s: &[U], pre: u8) -> Step<'b> {
        match string::transcode(&mut self.out, free, s, pre)? {
            Some(free) => Ok(free),
            None => self.fail(Error::Surrogate),
        }
    }

    #[inline(always)]
    fn key<'q>(&mut self, host: &'q &mut H, free: Free<'b>, k: Value<'q, H>, pre: u8) -> Step<'b> {
        match k {
            Value::Ascii(s) => string::ascii::<_, false>(&mut self.out, free, s, pre),
            Value::Str(s) => self.text(host, free, s, pre),
            _ => self.fail(Error::KeyType),
        }
    }

    /// For everything but the fast loop.
    #[inline(never)]
    fn any_key<'q>(&mut self, host: &'q &mut H, free: Free<'b>, k: Value<'q, H>, pre: u8) -> Step<'b> {
        self.key(host, free, k, pre)
    }

    /// Writes `pre`, then `text` as it is.
    #[inline(never)]
    fn raw(&mut self, free: Free<'b>, text: Text, pre: u8) -> Step<'b> {
        let free = self.byte(free, pre)?;
        if let Text::Utf8(s) = text {
            return string::raw_bytes(&mut self.out, free, s);
        }
        let mut utf8 = Vec::new();
        if !string::append(&mut utf8, text)? {
            return self.fail(Error::Surrogate);
        }
        string::raw_bytes(&mut self.out, free, &utf8)
    }
}

/// Writes `pre` and `None`, `True` or `False` ([`Value::Const`]), and returns the length.
#[inline(always)]
fn put_const(t: &mut [u8; 9], pre: u8, i: u32) -> usize {
    let i = (i & 3) as usize;
    t[0] = pre;
    t[1..].copy_from_slice(&CONSTS[i]);
    5 + (i >> 1)
}

static CONSTS: Aligned<[[u8; 8]; 4]> = Aligned([*b"null\0\0\0\0", *b"true\0\0\0\0", *b"false\0\0\0", [0; 8]]);

/// The same for the numbers from 0 to 2 in [`State::list_of_constants`], with fewer instructions on x86-64 if `i` comes from
/// [`Host::as_const`]. That subtracts one from a sum, and here the sum is the index. In the other functions it saves nothing.
#[inline(always)]
fn put_const_of_sum(t: &mut [u8; 9], pre: u8, i: u32) -> usize {
    let sum = (i.wrapping_add(1) & 3) as usize;
    t[0] = pre;
    t[1..].copy_from_slice(&CONSTS_BY_SUM[sum]);
    5 + ((sum + 1) >> 2)
}

static CONSTS_BY_SUM: Aligned<[[u8; 8]; 4]> =
    Aligned([[0; 8], *b"null\0\0\0\0", *b"true\0\0\0\0", *b"false\0\0\0"]);

impl<'b, H: Host> State<'b, '_, H> {
    /// Writes the value if it is a leaf, otherwise takes a reference to it.
    ///
    /// The item is borrowed, and nothing in here can run foreign code: the host is only available as `&H`. (As a
    /// reference to the reference, because the loops would otherwise load that for every item, although only few need it.)
    #[inline(always)]
    fn start<'q, const IN: u8>(
        host: &'q &mut H,
        sink: &mut Sink<'b, H>,
        free: Free<'b>,
        item: H::Ref<'q, Any>,
        pre: u8,
    ) -> Result<(Free<'b>, Option<Nested<H>>), Fail> {
        let nested = match host.value(item) {
            Value::List(r) => Nested::List(host.hold(r)),
            Value::Dict(r) => Nested::Dict(host.hold(r)),
            Value::Tuple(r) => Nested::Tuple(host.hold(r)),
            Value::Other => Nested::Other(host.hold(item)),
            leaf => return Ok((sink.leaf::<IN>(host, free, leaf, pre)?, None)),
        };
        Ok((free, Some(nested)))
    }

    /// Writes a nested value and gives up the reference to it. May run foreign code. `LOOK`: whether a list of
    /// containers has the loop that is made for it. `DEEP`: this is part of [`State::dict_in_list`]. Without [`JUMPS`], the
    /// way back there would be three calls for each level of nesting, and processors would predict most of the returns
    /// wrong. Then it is part of the function, which leaves one call. Elsewhere that would only make the loops slower.
    #[inline(always)]
    fn descend<const FAST: bool, const LOOK: bool, const DEEP: bool>(
        &mut self,
        free: Free<'b>,
        v: Nested<H>,
        around: Around,
        pre: u8,
    ) -> Step<'b> {
        match v {
            Nested::List(h) => {
                let r = H::locked(self, &h, around, #[inline(always)] |s, list| {
                    if !FAST {
                        s.sequence(free, Sequence::List(list), pre)
                    } else if DEEP && !JUMPS && s.host.list_len(&list) == 1 && s.starts_with_container(&list) {
                        s.one(free, list, pre)
                    } else if LOOK && s.starts_with_container(&list) {
                        s.list_of_containers(free, list, pre)
                    } else if LOOK && s.starts_with_constant(&list) {
                        s.list_of_constants(free, list, pre)
                    } else {
                        s.fast_list::<false>(free, list, pre)
                    }
                });
                self.host.release(h);
                r
            }
            Nested::Dict(h) => {
                let r = if self.sink.flags & (flag::SORT_KEYS | flag::NON_STR_KEYS) != 0 {
                    self.dict_by_entries(free, &h, around, pre)
                } else {
                    H::locked(self, &h, around, #[inline(always)] |s, dict| {
                        if FAST && s.host.dict_shared(&dict).is_some() {
                            s.dict::<FAST, SHARED>(free, dict, pre)
                        } else {
                            s.dict::<FAST, ANY_DICT>(free, dict, pre)
                        }
                    })
                };
                self.host.release(h);
                r
            }
            v => self.rare(free, v, around, pre),
        }
    }

    /// Out of line, for where nobody waits for it.
    #[inline(never)]
    fn release<K>(&mut self, h: H::Held<K>) {
        self.host.release(h)
    }

    /// What is not worth a place in each loop.
    #[inline(never)]
    fn rare(&mut self, free: Free<'b>, v: Nested<H>, around: Around, pre: u8) -> Step<'b> {
        match v {
            Nested::Tuple(h) => {
                let r = self.sequence(free, Sequence::Tuple(&h, around), pre);
                self.release(h);
                r
            }
            Nested::Other(h) => {
                let r = self.other(free, &h, around, pre);
                self.release(h);
                r
            }
            // the callers handle these
            Nested::List(_) | Nested::Dict(_) => Err(Fail),
        }
    }

    /// From code that exists once.
    #[inline(never)]
    fn descend_any(&mut self, free: Free<'b>, v: Nested<H>, around: Around, pre: u8) -> Step<'b> {
        if self.sink.flags & SLOW == 0 {
            self.descend::<true, true, false>(free, v, around, pre)
        } else {
            self.descend::<false, false, false>(free, v, around, pre)
        }
    }

    /// Has the host store the UTF-8 forms that were missing. After an error, only gives up the
    /// references.
    #[cold]
    #[inline(never)]
    fn store_utf8(&mut self, ok: bool) {
        for s in core::mem::take(&mut self.sink.uncached) {
            // the same string can be in a document many times
            if ok && !matches!(self.host.text(self.host.borrow(&s)), Some(Text::Utf8(_))) {
                self.host.cache_utf8(&s);
            }
            self.release(s);
        }
    }

    fn held_text(&mut self, free: Free<'b>, s: &H::Held<host::Str>, pre: u8) -> Step<'b> {
        self.sink.text(&self.host, free, self.host.borrow(s), pre)
    }

    /// Writes any value. May run foreign code.
    #[inline(never)]
    fn held(&mut self, free: Free<'b>, h: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        self.inline_held(free, h, around, pre)
    }
    #[inline(always)]
    fn inline_held(&mut self, free: Free<'b>, h: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        let (free, nested) = Self::start::<ANY>(&self.host, &mut self.sink, free, self.host.borrow(h), pre)?;
        match nested {
            None => Ok(free),
            Some(v) => self.descend_any(free, v, around, pre),
        }
    }

    #[inline(always)]
    fn enter(&mut self) -> Result<(), Fail> {
        let depth = self.sink.depth;
        if depth >= MAX_DEPTH {
            return self.sink.fail(Error::Depth);
        }
        if depth & 15 == 15 {
            let r = self.host.enter_native();
            self.sink.check(r)?;
        }
        self.sink.depth = depth + 1;
        Ok(())
    }

    #[inline(always)]
    fn leave(&mut self) {
        self.sink.depth -= 1;
        if self.sink.depth & 15 == 15 {
            self.host.leave_native();
        }
    }

    /// Writes `x`, the item before `items[i]`, and all floats that follow without another item between them. Returns the
    /// place in the output; the index after the last one is in `end`. (Three values would be returned in memory, and
    /// what follows would wait for it.)
    ///
    /// Each is read before the one in front of it is written: on Intel's processors, reading after that takes longer.
    #[inline(never)]
    fn floats(
        host: &H,
        sink: &mut Sink<'b, H>,
        mut free: Free<'b>,
        items: &[Option<H::Ref<'_, Any>>],
        mut i: usize,
        mut x: f64,
        mut pre: u8,
        end: &mut usize,
    ) -> Step<'b> {
        loop {
            let next = items.get(i).and_then(|&r| host.as_float(r?));
            free = token!(sink.out, free, 1 + MAX_FLOAT, |t| put_float(t, pre, x));
            pre = b',';
            let Some(y) = next else {
                *end = i;
                return Ok(free);
            };
            (x, i) = (y, i + 1);
        }
    }

    /// At most the initial number of elements is written, so a callback that keeps appending
    /// cannot loop forever; a list that shrinks ends early. Without the options in [`SLOW`].
    ///
    /// `REST`: the list is open already, and `State::rest` says where to go on. This is a separate instance because the
    /// speed of the loop depends on what else is in the function.
    #[inline(never)]
    fn fast_list<const REST: bool>(
        &mut self,
        mut free: Free<'b>,
        mut list: Locked<'_, H, host::List>,
        pre: u8,
    ) -> Step<'b> {
        let (n, mut c, mut i);
        if REST {
            ((n, i), c) = (self.rest, pre);
        } else {
            n = self.host.list_len(&list);
            self.enter()?;
            if n == 0 {
                self.leave();
                return self.sink.empty(free, pre, *b"[]");
            }
            free = self.sink.byte(free, pre)?;
            (c, i) = (b'[', 0);
        }
        loop {
            // No foreign code runs between leaves, so until then the list needs no second look.
            let items = self.host.list_items(&list);
            let items = items.get(..n).unwrap_or(items);
            let (v, pre) = loop {
                let Some(&Some(item)) = items.get(i) else {
                    self.leave();
                    if c == b',' {
                        return self.sink.byte(free, b']');
                    }
                    return self.sink.close(free, c, b']');
                };
                i += 1;
                let (host, sink) = (&self.host, &mut self.sink);
                let nested = match host.value(item) {
                    Value::List(r) => Nested::List(host.hold(r)),
                    Value::Dict(r) => Nested::Dict(host.hold(r)),
                    Value::Tuple(r) => Nested::Tuple(host.hold(r)),
                    Value::Other => Nested::Other(host.hold(item)),
                    Value::Float(x)
                        if n >= FLOATS && items.get(i).is_some_and(|&r| r.is_some_and(|r| host.as_float(r).is_some())) =>
                    {
                        let mut end = 0;
                        free = Self::floats(host, sink, free, items, i, x, c, &mut end)?;
                        i = end;
                        c = b',';
                        continue;
                    }
                    leaf => {
                        free = sink.leaf::<LIST>(host, free, leaf, c)?;
                        c = b',';
                        continue;
                    }
                };
                break (nested, c);
            };
            c = b',';
            // More code here would make the loop slower for the items that it is meant for.
            free = self.descend::<true, false, false>(free, v, list.around(), pre)?;
        }
    }

    /// The item of a list that has no other, if [`State::dict_in_list`] can write both.
    #[inline(always)]
    fn only_dict(&self, list: &Locked<'_, H, host::List>) -> Option<H::Held<host::Dict>> {
        let &[Some(item)] = self.host.list_items(list) else { return None };
        if self.sink.flags & (flag::SORT_KEYS | flag::NON_STR_KEYS) != 0 {
            return None;
        }
        match self.host.container(item)? {
            Value::Dict(r) => Some(self.host.hold(r)),
            _ => None,
        }
    }

    #[inline(always)]
    fn starts_with_container(&self, list: &Locked<'_, H, host::List>) -> bool {
        match self.host.list_items(list) {
            &[Some(item), ..] => self.host.container(item).is_some(),
            _ => false,
        }
    }

    /// Not for lists of fewer than four items: the test would cost coordinates more than others could gain.
    #[inline(always)]
    fn starts_with_constant(&self, list: &Locked<'_, H, host::List>) -> bool {
        match self.host.list_items(list) {
            &[Some(item), _, _, _, ..] => self.host.as_const(item).is_some(),
            _ => false,
        }
    }

    /// [`State::fast_list`] for lists of `None`, `True` and `False`. Which one it is cannot be predicted, so nothing
    /// here branches on it. At the first item of another kind the other function goes on.
    #[inline(never)]
    fn list_of_constants(&mut self, mut free: Free<'b>, list: Locked<'_, H, host::List>, pre: u8) -> Step<'b> {
        let n = self.host.list_len(&list);
        self.enter()?;
        free = self.sink.byte(free, pre)?;
        // No foreign code runs here, so the list stays as it is.
        let items = self.host.list_items(&list);
        let (mut c, mut i) = (b'[', 0);
        while let Some(&Some(item)) = items.get(i)
            && let Some(k) = self.host.as_const(item)
        {
            free = token!(self.sink.out, free, 9, |t| put_const_of_sum(t, c, k));
            (c, i) = (b',', i + 1);
        }
        if i == items.len() && i > 0 {
            self.leave();
            return self.sink.byte(free, b']');
        }
        self.rest = (n, i);
        self.fast_list::<true>(free, list, c)
    }

    /// [`State::fast_list`] for lists of lists and dicts. In deeply nested documents and in those with many small lists,
    /// much of the time is spent between the items. Without the code for other items, the compiler has fewer registers
    /// to save and fewer constants to prepare, and the test for a list comes first.
    ///
    /// A list with one item goes to [`State::list_of_one`]. Both are jumped to from here, so that neither the loop nor
    /// the functions that call this are compiled in another way for it.
    ///
    /// The one call goes to a function chosen before it. With a call in each branch, the compiler arranged the loop in
    /// another way, and on Windows x86-64, where the fifth argument is passed on the stack, it made one of the two a real
    /// call: a frame more for each level of nesting. For the same reason the loops begin the list themselves, in
    /// [`State::open`].
    #[inline(never)]
    fn list_of_containers(&mut self, free: Free<'b>, list: Locked<'_, H, host::List>, pre: u8) -> Step<'b> {
        let n = self.host.list_len(&list);
        self.rest = (n, NOT_OPEN);
        let next = if n == 1 { Self::list_of_one } else if self.starts_with_row(&list) { Self::rows } else { Self::containers };
        next(self, free, list, pre)
    }

    /// The same for a list for which [`State::list_of_one`] has no faster way.
    #[inline(always)]
    fn lists(&mut self, free: Free<'b>, list: Locked<'_, H, host::List>, pre: u8) -> Step<'b> {
        self.rest = (self.host.list_len(&list), NOT_OPEN);
        let next = if self.starts_with_row(&list) { Self::rows } else { Self::containers };
        next(self, free, list, pre)
    }

    /// Where [`State::rows`] and [`State::containers`] begin: `State::rest`, after the bracket if it is still to come.
    #[inline(always)]
    fn open(&mut self, mut free: Free<'b>, mut c: u8) -> Result<(Free<'b>, u8, usize, usize), Fail> {
        let (n, mut i) = self.rest;
        if i == NOT_OPEN {
            self.enter()?;
            free = self.sink.byte(free, c)?;
            (c, i) = (b'[', 0);
        }
        Ok((free, c, n, i))
    }

    /// Whether the first item is a list that is empty, or begins and ends with a number.
    #[inline(always)]
    fn starts_with_row(&self, list: &Locked<'_, H, host::List>) -> bool {
        let &[Some(item), ..] = self.host.list_items(list) else { return false };
        let Some(row) = self.host.as_list(item) else { return false };
        if H::PARALLEL {
            return true; // to look, it would have to be locked; `rows` finds out itself
        }
        let row = self.host.items(row);
        if row.is_empty() {
            return true;
        }
        let number = |r| self.host.as_i64(r).is_some() || self.host.as_float(r).is_some();
        matches!((row, row), (&[Some(first), ..], &[.., Some(last)]) if number(first) && number(last))
    }

    /// [`State::containers`] for lists of numbers.
    ///
    /// Many documents have lists of a few numbers: coordinates, pairs, the rows of a table. A reference to each, a level
    /// of nesting and a function that can write anything take longer than the numbers. Nothing here can run foreign code
    /// as long as there are only numbers, so a row needs no reference: it stays in the list around it. Only this function,
    /// [`State::starts_with_row`] and what they call read the items of a list to which `dumps` has no reference.
    ///
    /// If threads run in parallel, a row has to be locked, which takes a reference: then [`State::locked_row`] writes it.
    ///
    /// The first item of another kind ends this. The rest of its row and the rows after it are written as in other
    /// documents. A separate loop, because in that of [`State::containers`] the tests slowed down all other lists.
    #[inline(never)]
    fn rows(&mut self, free: Free<'b>, mut list: Locked<'_, H, host::List>, c: u8) -> Step<'b> {
        let (mut free, mut c, n, mut i) = self.open(free, c)?;
        // At the limit, the general function reports the error.
        while self.sink.depth < MAX_DEPTH {
            let items = self.host.list_items(&list);
            // Never more than the list had at first. Foreign code, which could make it longer, only runs right before
            // the loop is left; this does not rely on it.
            let items = items.get(..n).unwrap_or(items);
            let Some(&Some(item)) = items.get(i) else { break };
            let r = match self.host.container(item) {
                Some(Value::List(r)) => r,
                Some(Value::Empty(text)) => {
                    free = self.sink.empty(free, c, text)?;
                    (c, i) = (b',', i + 1);
                    continue;
                }
                _ => break,
            };
            if H::PARALLEL {
                let went;
                let row = self.host.hold(r);
                (free, went) = self.locked_row(free, row, list.around(), c)?;
                if went != Row::Other {
                    (c, i) = (b',', i + 1);
                }
                if went != Row::Numbers {
                    break;
                }
                continue;
            }
            let row = self.host.items(r);
            let mut end = 0;
            free = Self::numbers(&self.host, &mut self.sink, free, row, c, &mut end)?;
            if end == 0 {
                break;
            }
            (c, i) = (b',', i + 1);
            if end == row.len() {
                free = self.sink.byte(free, b']')?;
                continue;
            }
            let h = self.host.hold(r);
            let r = H::locked(self, &h, list.around(), #[inline(always)] |s, row| s.rest_of_list(free, row, end));
            self.host.release(h);
            free = r?;
            break;
        }
        self.rest = (n, i);
        self.containers(free, list, c)
    }

    /// Writes a row for [`State::rows`] if threads run in parallel. Then it has to be locked, which takes a reference, and
    /// may have changed since `rows` saw it.
    #[inline(always)]
    fn locked_row(&mut self, free: Free<'b>, h: H::Held<host::List>, around: Around, pre: u8) -> Result<(Free<'b>, Row), Fail> {
        let r = H::locked(self, &h, around, #[inline(always)] |s, row| {
            let items = s.host.list_items(&row);
            let (n, mut end) = (items.len(), 0);
            if n == 0 {
                return Ok((s.sink.empty(free, pre, *b"[]")?, Row::Numbers));
            }
            let free = Self::numbers(s.host, &mut s.sink, free, items, pre, &mut end)?;
            Ok(match end {
                0 => (free, Row::Other),
                _ if end == n => (s.sink.byte(free, b']')?, Row::Numbers),
                _ => (s.rest_of_list(free, row, end)?, Row::Mixed),
            })
        });
        self.host.release(h);
        r
    }

    /// Writes `pre`, the bracket and the items of `row` up to the first that is not a number. `end` is the index of that
    /// item, or the length. If it is 0, nothing is written.
    #[inline(always)]
    fn numbers(
        host: &H,
        sink: &mut Sink<'b, H>,
        mut free: Free<'b>,
        row: &[Option<H::Ref<'_, Any>>],
        pre: u8,
        end: &mut usize,
    ) -> Step<'b> {
        let mut i = 0;
        while let Some(&Some(item)) = row.get(i) {
            if let Some(x) = host.as_i64(item) {
                free = token!(sink.out, free, 2 + MAX_INT, |t| {
                    if i == 0 {
                        [t[0], t[1]] = [pre, b'['];
                        put_i64(t, 2, x)
                    } else {
                        t[0] = b',';
                        put_i64(t, 1, x)
                    }
                });
                i += 1;
                // Without the test for the first item.
                while let Some(&Some(item)) = row.get(i)
                    && let Some(x) = host.as_i64(item)
                {
                    free = token!(sink.out, free, 1 + MAX_INT, |t| {
                        t[0] = b',';
                        put_i64(t, 1, x)
                    });
                    i += 1;
                }
            } else if let Some(x) = host.as_float(item) {
                let mut c = b',';
                if i == 0 {
                    free = sink.byte(free, pre)?;
                    c = b'[';
                }
                free = Self::floats(host, sink, free, row, i + 1, x, c, end)?;
                i = *end;
            } else {
                break;
            }
        }
        *end = i;
        Ok(free)
    }

    /// The items of an open list from the one at `i` on, and its end.
    #[inline(never)]
    fn rest_of_list(&mut self, free: Free<'b>, list: Locked<'_, H, host::List>, i: usize) -> Step<'b> {
        self.enter()?;
        self.rest = (self.host.list_len(&list), i);
        self.fast_list::<true>(free, list, b',')
    }

    /// A list that has nothing but containers, up to the first other item. `State::rest` says where to go on.
    #[inline(never)]
    fn containers(&mut self, free: Free<'b>, mut list: Locked<'_, H, host::List>, c: u8) -> Step<'b> {
        let (mut free, mut c, n, mut i) = self.open(free, c)?;
        loop {
            let items = self.host.list_items(&list);
            let items = items.get(..n).unwrap_or(items);
            let Some(&Some(item)) = items.get(i) else {
                self.leave();
                if c == b',' {
                    return self.sink.byte(free, b']');
                }
                return self.sink.close(free, c, b']');
            };
            free = match self.host.container(item) {
                Some(Value::List(r)) => {
                    let h = self.host.hold(r);
                    self.descend::<true, true, false>(free, Nested::List(h), list.around(), c)?
                }
                Some(Value::Dict(r)) => {
                    let h = self.host.hold(r);
                    self.descend::<true, true, false>(free, Nested::Dict(h), list.around(), c)?
                }
                Some(Value::Empty(text)) => {
                    if self.sink.depth >= MAX_DEPTH {
                        return self.sink.fail(Error::Depth);
                    }
                    self.sink.empty(free, c, text)?
                }
                _ => {
                    self.rest = (n, i);
                    return self.fast_list::<true>(free, list, c);
                }
            };
            (c, i) = (b',', i + 1);
        }
    }

    /// A list with one item, which is a container. If that is a dict, one call writes both, see
    /// [`State::dict_in_list`]. Out of line, so that the loops that test for it are compiled as without it.
    #[inline(never)]
    fn list_of_one(&mut self, free: Free<'b>, list: Locked<'_, H, host::List>, pre: u8) -> Step<'b> {
        self.one(free, list, pre)
    }

    #[inline(always)]
    fn one(&mut self, free: Free<'b>, mut list: Locked<'_, H, host::List>, pre: u8) -> Step<'b> {
        let Some(only) = self.only_dict(&list) else { return self.lists(free, list, pre) };
        // Attributes of an object have a faster loop, which does not exist for a list and its dict together. Not worth another
        // lock.
        if !H::PARALLEL {
            if H::locked(self, &only, list.around(), #[inline(always)] |s, dict| s.host.dict_shared(&dict).is_some()) {
                self.release(only);
                return self.fast_list::<false>(free, list, pre);
            }
        }
        self.dict_in_list(free, only, list.around(), pre)
    }

    /// Writes a list with `dict` as its only item, and gives up the reference. As that happens here, the callers can jump
    /// to this function and take no part of the stack, and two levels of nesting take one call.
    #[inline(never)]
    fn dict_in_list(&mut self, free: Free<'b>, h: H::Held<host::Dict>, around: Around, pre: u8) -> Step<'b> {
        let r = H::locked(self, &h, around, #[inline(always)] |s, dict| s.write_dict::<true, ANY_DICT, true>(free, dict, pre));
        self.host.release(h);
        r
    }

    /// The same for everything but the fast case.
    #[inline(never)]
    fn sequence(&mut self, mut free: Free<'b>, mut seq: Sequence<H>, pre: u8) -> Step<'b> {
        let n = match &seq {
            Sequence::List(h) => self.host.list_len(h),
            Sequence::Tuple(h, _) if self.host.tuple_item(h, 0).is_none() => 0,
            Sequence::Tuple(..) => usize::MAX,
        };
        self.enter()?;
        if n == 0 {
            self.leave();
            return self.sink.empty(free, pre, *b"[]");
        }
        free = self.sink.byte(free, pre)?;
        let mut c = b'[';
        for i in 0..n {
            let (pre, nested);
            let item = match &seq {
                Sequence::List(h) => self.host.list_item(h, i),
                Sequence::Tuple(h, _) => self.host.tuple_item(h, i),
            };
            let Some(item) = item else { break };
            (free, pre) = self.sink.item(free, c)?;
            (free, nested) = Self::start::<ANY>(&self.host, &mut self.sink, free, item, pre)?;
            if let Some(v) = nested {
                let around = match &mut seq {
                    Sequence::List(h) => h.around(),
                    Sequence::Tuple(_, around) => around.again(),
                };
                free = self.descend_any(free, v, around, pre)?;
            }
            c = b',';
        }
        self.leave();
        self.sink.close(free, c, b']')
    }

    /// [`State::write_dict`] without a list around the dict.
    #[inline(never)]
    fn dict<const FAST: bool, const WHICH: u8>(&mut self, free: Free<'b>, dict: Locked<'_, H, host::Dict>, pre: u8) -> Step<'b> {
        self.write_dict::<FAST, WHICH, false>(free, dict, pre)
    }

    /// `WHICH` is `ANY_DICT`, `SHARED` or `CLASS`.
    ///
    /// The dict is only ever asked for "the entry after this position", so foreign code may do
    /// what it likes to it. As in Python's own iteration, a change of size is an error.
    ///
    /// `IN_LIST`, only with `FAST`: writes a list with this dict as its only item. Processors predict where nested calls
    /// return to only up to some depth, and here two levels take one call. What follows the dict is one bracket,
    /// whatever has happened to the list in the meantime. This is a separate instance because the speed of the loop
    /// depends on what else is in the function.
    #[inline(always)]
    fn write_dict<const FAST: bool, const WHICH: u8, const IN_LIST: bool>(
        &mut self,
        mut free: Free<'b>,
        mut dict: Locked<'_, H, host::Dict>,
        mut pre: u8,
    ) -> Step<'b> {
        const { assert!(FAST || !IN_LIST) };
        if IN_LIST {
            self.enter()?;
            free = self.sink.byte(free, pre)?;
            pre = b'[';
        }
        let n = self.host.dict_len(&dict);
        self.enter()?;
        if n == 0 {
            self.leave();
            if IN_LIST {
                free = self.sink.empty(free, pre, *b"{}")?;
                return self.end_list(free);
            }
            return self.sink.empty(free, pre, *b"{}");
        }
        free = self.sink.byte(free, pre)?;
        let mut c = b'{';
        let mut pos = DictPos::default();
        // No foreign code runs between leaves, so until then the dict needs no second look.
        let mut entries = entries::<H, WHICH>(self.host, &dict);
        for _ in 0..n {
            let (mut pre, mut colon, nested);
            (pre, colon) = (c, b':');
            let Some((key, value)) = next_entry(self.host, &dict, &entries, &mut pos) else { break };
            let key = self.host.value(key);
            if WHICH == CLASS && is_private(self.host, &key)? {
                continue;
            }
            if !FAST {
                (free, pre) = self.sink.item(free, c)?;
                free = self.sink.any_key(&self.host, free, key, pre)?;
                (free, colon) = self.sink.colon(free)?;
            } else {
                free = self.sink.key(&self.host, free, key, pre)?;
            }
            (free, nested) = if FAST {
                Self::start::<DICT>(&self.host, &mut self.sink, free, value, colon)?
            } else {
                Self::start::<ANY>(&self.host, &mut self.sink, free, value, colon)?
            };
            if let Some(v) = nested {
                let around = dict.around();
                free = if FAST {
                    self.descend::<true, true, IN_LIST>(free, v, around, colon)?
                } else {
                    self.descend_any(free, v, around, colon)?
                };
                if self.host.dict_len(&dict) != n {
                    return self.sink.fail(Error::DictResized);
                }
                entries = self::entries::<H, WHICH>(self.host, &dict);
            }
            c = b',';
        }
        self.leave();
        // The instances without `IN_LIST` are compiled as if it did not exist.
        if IN_LIST {
            free = if c == b',' { self.sink.byte(free, b'}')? } else { self.sink.close(free, c, b'}')? };
            return self.end_list(free);
        }
        if FAST && c == b',' {
            return self.sink.byte(free, b'}');
        }
        self.sink.close(free, c, b'}')
    }

    #[inline(always)]
    fn end_list(&mut self, free: Free<'b>) -> Step<'b> {
        self.leave();
        self.sink.byte(free, b']')
    }

    /* Dicts that are not written in their own order or with their own keys. All entries are copied
     * first, with references of their own, so that the dict does not matter afterwards. */

    /// Pushes the entries of `dict`; keys other than strings are an error unless `any_key`.
    #[inline(never)]
    fn copy_entries(&mut self, dict: Locked<'_, H, host::Dict>, any_key: bool) -> Result<(), Fail> {
        let host = &*self.host;
        let n = host.dict_len(&dict);
        self.entries.try_reserve(n).map_err(|_| Fail)?;
        let mut pos = DictPos::default();
        let entries = entries::<H, SHARED>(host, &dict);
        for _ in 0..n {
            let Some((key, value)) = next_entry(host, &dict, &entries, &mut pos) else { break };
            let key = match host.as_str(key) {
                Some(s) => Key::Str(host.hold(s)),
                None if any_key => Key::Any(host.hold(key)),
                None => return self.sink.fail(Error::KeyType),
            };
            self.entries.push(Some(Entry { key, value: host.hold(value) }));
        }
        Ok(())
    }

    /// Opens a level of nesting, writes `pre` and copies the entries of `dict`. The second result is where they begin in
    /// `State::entries`. It is `None` if there are none: then the dict is written. `any_key`: the flags with which the keys need
    /// not be strings.
    ///
    /// The lock ends here, so that no thread waits for the time in which the entries are written. (For a dataclass with
    /// `__slots__`, the dict belongs to the class.)
    #[inline(always)]
    fn open_copy(
        &mut self,
        free: Free<'b>,
        dict: &H::Held<host::Dict>,
        around: Around,
        any_key: u32,
        pre: u8,
    ) -> Result<(Free<'b>, Option<usize>), Fail> {
        self.enter()?;
        H::locked(self, dict, around, #[inline(always)] |s, dict| {
            if s.host.dict_len(&dict) == 0 {
                s.leave();
                return Ok((s.sink.empty(free, pre, *b"{}")?, None));
            }
            let free = s.sink.byte(free, pre)?;
            let first = s.entries.len();
            s.copy_entries(dict, s.sink.flags & any_key != 0)?;
            Ok((free, Some(first)))
        })
    }

    #[inline(never)]
    fn dict_by_entries(&mut self, mut free: Free<'b>, dict: &H::Held<host::Dict>, mut around: Around, pre: u8) -> Step<'b> {
        let first;
        (free, first) = self.open_copy(free, dict, around.again(), flag::NON_STR_KEYS, pre)?;
        let Some(first) = first else { return Ok(free) };
        let (n, texts) = (self.entries.len() - first, self.texts.len());
        if self.sink.flags & flag::NON_STR_KEYS != 0 {
            self.convert_keys(first)?;
        }
        let sorted = self.sink.flags & flag::SORT_KEYS != 0;
        let order = self.order.len();
        if sorted {
            self.sort_entries(first)?;
        }
        let mut c = b'{';
        for i in 0..n {
            let pre;
            let i = if sorted { self.order.get(order + i).map_or(usize::MAX, |o| o.entry) } else { first + i };
            let Some(Entry { key, value, .. }) = self.entries.get_mut(i).and_then(Option::take) else { break };
            (free, pre) = self.sink.item(free, c)?;
            let r = match &key {
                Key::Text(at, len) => {
                    let text = self.texts.get(*at..at + len).unwrap_or(&[]);
                    self.sink.utf8(free, text, pre)
                }
                Key::Str(s) => self.sink.any_key(&self.host, free, self.host.str_value(self.host.borrow(s)), pre),
                Key::Any(_) => self.sink.fail(Error::KeyKind),
            };
            self.release_key(key);
            let r = r.and_then(|free| self.sink.colon(free));
            let r = r.and_then(|(free, colon)| self.inline_held(free, &value, around.again(), colon));
            self.host.release(value);
            free = r?;
            c = b',';
        }
        self.entries.truncate(first);
        self.order.truncate(order);
        self.texts.truncate(texts);
        self.leave();
        self.sink.close(free, c, b'}')
    }

    #[inline(never)]
    fn release_key(&mut self, key: Key<H>) {
        match key {
            Key::Str(h) => self.release(h),
            Key::Any(h) => self.release(h),
            Key::Text(..) => {}
        }
    }

    fn push_text(&mut self, s: &[u8]) -> Result<Key<H>, Fail> {
        let at = self.texts.len();
        self.texts.try_reserve(s.len()).map_err(|_| Fail)?;
        self.texts.extend_from_slice(s);
        Ok(Key::Text(at, s.len()))
    }

    /// Replaces [`Key::Any`] in `entries[first..]`. May run foreign code.
    fn convert_keys(&mut self, first: usize) -> Result<(), Fail> {
        for i in first..self.entries.len() {
            let Some(Some(e)) = self.entries.get_mut(i) else { break };
            let key = core::mem::replace(&mut e.key, Key::Text(0, 0));
            let key = match key {
                Key::Any(mut h) => {
                    let r = self.convert_key(&mut h);
                    self.release(h);
                    r?
                }
                key => key,
            };
            match self.entries.get_mut(i) {
                Some(Some(e)) => e.key = key,
                _ => self.release_key(key),
            }
        }
        Ok(())
    }

    /// `key` becomes the value of an enum member. Passthrough options do not apply to keys, and
    /// NumPy objects cannot be keys.
    fn convert_key(&mut self, key: &mut H::Held<Any>) -> Result<Key<H>, Fail> {
        const NOT_FOR_KEYS: u32 = flag::PASSTHROUGH_SUBCLASS
            | flag::PASSTHROUGH_DATETIME
            | flag::PASSTHROUGH_DATACLASS
            | flag::SERIALIZE_NUMPY;
        for _ in 0..=MAX_CHAIN {
            if let Some(s) = self.host.as_str(self.host.borrow(key)) {
                return Ok(Key::Str(self.host.hold(s)));
            }
            let number = match self.host.value(self.host.borrow(key)) {
                Value::Const(i) => {
                    return self.push_text([&b"null"[..], b"true", b"false"].get(i as usize).unwrap_or(&&b""[..]));
                }
                Value::Int(v) => Number::Int(v),
                Value::BigInt(v) => Number::Big(v),
                Value::HugeInt => Number::Huge,
                Value::Float(v) => return self.push_text(Short::float(v).bytes()),
                Value::Other => {
                    let r = self.host.classify(key, self.sink.flags & !NOT_FOR_KEYS);
                    match self.sink.check(r)? {
                        Kind::Str(s) => return Ok(Key::Str(s)),
                        Kind::Int(v) => v,
                        Kind::Enum => {
                            let r = self.host.enum_value(key);
                            let value = self.sink.check(r)?;
                            self.release(core::mem::replace(key, value));
                            continue;
                        }
                        Kind::List(h) => {
                            self.release(h);
                            return self.sink.fail(Error::KeyKind);
                        }
                        Kind::Dict(h) => {
                            self.release(h);
                            return self.sink.fail(Error::KeyKind);
                        }
                        Kind::Dataclass | Kind::Fragment | Kind::Unknown | Kind::Numpy => return self.sink.fail(Error::KeyKind),
                        kind => {
                            let text = self.short(key, kind)?;
                            return self.push_text(text.unquoted());
                        }
                    }
                }
                _ => return self.sink.fail(Error::KeyKind),
            };
            return match Short::number(number) {
                Some(text) => self.push_text(text.bytes()),
                None => self.sink.fail(Error::KeyIntRange),
            };
        }
        self.sink.fail(Error::Depth)
    }

    /// Pushes the order of `entries[first..]` by UTF-8 text, which is also the order of code points.
    /// Foreign code can only run before the sorting, while the keys get their UTF-8 forms.
    fn sort_entries(&mut self, first: usize) -> Result<(), Fail> {
        // Every key needs a UTF-8 form to compare. It is only stored in the str object, which
        // grows the caller's data, if that was asked for.
        let start = self.order.len();
        self.order.try_reserve(2 * (self.entries.len() - first)).map_err(|_| Fail)?;
        for i in first..self.entries.len() {
            let Some(Some(Entry { key, .. })) = self.entries.get(i) else { break };
            if let Key::Str(s) = key {
                let text = self.host.text(self.host.borrow(s)).ok_or(Fail)?;
                if !matches!(text, Text::Utf8(_)) {
                    let at = self.texts.len();
                    if !string::append(&mut self.texts, text)? {
                        return self.sink.fail(Error::Surrogate);
                    }
                    if self.sink.flags & flag::CACHE_UTF8 != 0 {
                        self.sink.cache(self.host, self.host.borrow(s));
                    }
                    let len = self.texts.len() - at;
                    if let Some(Some(e)) = self.entries.get_mut(i) {
                        let old = core::mem::replace(&mut e.key, Key::Text(at, len));
                        self.release_key(old);
                    }
                }
            }
            self.order.push(Order { prefix: prefix(self.key_bytes(i)), entry: i });
        }
        let mut order = core::mem::take(&mut self.order);
        let n = order.len();
        if n - start > RUN {
            // In a large dict the prefix had better tell them apart, so it is taken after what all
            // keys begin with.
            let a = self.key_bytes(first);
            let mut common = a.len();
            for o in &order[start..] {
                let b = self.key_bytes(o.entry);
                common = common.min(b.len());
                if a[..common] != b[..common] {
                    common = a.iter().zip(b).take_while(|(a, b)| a == b).count();
                }
                if common == 0 {
                    break;
                }
            }
            if common > 0 {
                for o in &mut order[start..] {
                    o.prefix = prefix(&self.key_bytes(o.entry)[common..]);
                }
            }
        }
        if n - start > RUN {
            order.extend_from_within(start..); // room for the merging
        }
        let (v, spare) = order.split_at_mut(n);
        sort(&mut v[start..], spare, |a, b| {
            a.prefix < b.prefix || a.prefix == b.prefix && self.key_bytes(a.entry) < self.key_bytes(b.entry)
        });
        order.truncate(n);
        self.order = order;
        Ok(())
    }

    /// The text of the key of an entry that has got to the sorting.
    #[inline(always)]
    fn key_bytes(&self, entry: usize) -> &[u8] {
        match self.entries.get(entry) {
            Some(Some(Entry { key: Key::Text(at, len), .. })) => self.texts.get(*at..at + len).unwrap_or(&[]),
            Some(Some(Entry { key: Key::Str(s), .. })) => match self.host.text(self.host.borrow(s)) {
                Some(Text::Utf8(s)) => s,
                _ => &[],
            },
            _ => &[],
        }
    }

    /* Everything that is not an exact basic type. */

    /// Two functions, so that nobody without the flag for NumPy pays for it.
    #[inline(always)]
    fn other(&mut self, free: Free<'b>, obj: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        if self.sink.flags & flag::SERIALIZE_NUMPY != 0 {
            self.scalar_or_classified(free, obj, around, pre)
        } else {
            self.classified(free, obj, around, pre)
        }
    }

    /// Most NumPy scalars do not need to be classified.
    #[inline(never)]
    fn scalar_or_classified(&mut self, free: Free<'b>, obj: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        match self.host.scalar(self.host.borrow(obj)) {
            Some(v) => self.sink.scalar(free, v, pre),
            None => self.classified(free, obj, around, pre),
        }
    }

    #[inline(never)]
    fn classified(&mut self, free: Free<'b>, obj: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        let kind = self.host.classify(obj, self.sink.flags);
        match self.sink.check(kind)? {
            Kind::Str(h) => {
                let r = self.held_text(free, &h, pre);
                self.release(h);
                r
            }
            Kind::Int(v) => self.sink.number(free, v, pre),
            Kind::List(h) => self.descend_any(free, Nested::List(h), around, pre),
            Kind::Dict(h) => self.descend_any(free, Nested::Dict(h), around, pre),
            Kind::Enum => {
                if self.enums == MAX_CHAIN {
                    return self.sink.fail(Error::Depth);
                }
                let value = self.host.enum_value(obj);
                let value = self.sink.check(value)?;
                // members whose values are members nest without opening a container
                let r = self.host.enter_native();
                let r = self.sink.check(r).and_then(|()| {
                    self.enums += 1;
                    let r = self.held(free, &value, around, pre);
                    self.enums -= 1;
                    self.host.leave_native();
                    r
                });
                self.release(value);
                r
            }
            Kind::Dataclass => self.dataclass(free, obj, around, pre),
            Kind::Fragment => {
                let contents = self.host.fragment(obj);
                let contents = self.sink.check(contents)?;
                let r = self.fragment(free, &contents, pre);
                if self.sink.flags & flag::CACHE_UTF8 != 0
                    && r.is_ok()
                    && let Some(s) = self.host.as_str(self.host.borrow(&contents))
                {
                    self.sink.cache(self.host, s);
                }
                self.release(contents);
                r
            }
            Kind::Unknown => self.unknown(free, obj, around, pre),
            Kind::Numpy => self.numpy(free, obj, around, pre),
            kind => {
                let text = self.short(obj, kind)?;
                self.sink.short(free, &text, pre)
            }
        }
    }

    #[inline(never)]
    fn numpy(&mut self, free: Free<'b>, obj: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        let found = self.host.numpy(obj);
        match self.sink.check(found)? {
            Numpy::Scalar(v) => self.sink.scalar(free, v, pre),
            Numpy::Array(h, units) => {
                let r = self.array(free, obj, &h, units.as_ref(), around, pre);
                if let Some(units) = units {
                    self.release(units.dtype);
                }
                self.release(h);
                r
            }
            Numpy::No => self.classified(free, obj, around, pre),
        }
    }

    fn array(
        &mut self,
        free: Free<'b>,
        obj: &H::Held<Any>,
        array: &H::Held<host::Array>,
        units: Option<&Units<H>>,
        around: Around,
        pre: u8,
    ) -> Step<'b> {
        let refusal = match self.host.array(array, units.map(|u| &u.dtype)) {
            Ok(view) => return self.sink.array(free, &view, units.map(|u| (u.unit, u.multiple)), pre),
            Err(refusal) => refusal,
        };
        if refusal == Refusal::ByteOrder || !self.host.has_default() {
            return self.sink.fail(Error::Array(refusal));
        }
        self.unknown(free, obj, around, pre)
    }

    /// A date, time or UUID, in quotes.
    fn short(&mut self, obj: &H::Held<Any>, kind: Kind<H>) -> Result<Short, Fail> {
        let flags = self.sink.flags;
        let micros = flags & flag::OMIT_MICROSECONDS == 0;
        let mut s = Short::new();
        match kind {
            Kind::Date(d) => s.date(b'"', d),
            Kind::Time(_, true) => return self.sink.fail(Error::TimeWithZone),
            Kind::Time(t, false) => s.time(b'"', t, micros),
            Kind::DateTime(d, t, zone) => {
                let offset = match zone {
                    Zone::Naive if flags & flag::NAIVE_UTC == 0 => None,
                    Zone::Naive | Zone::Utc => Some(0),
                    Zone::Other => {
                        let r = self.host.utcoffset(obj);
                        Some(self.sink.check(r)?)
                    }
                };
                s.date(b'"', d);
                s.time(b'T', t, micros);
                if let Some(v) = offset {
                    s.offset(v, flags & flag::UTC_Z != 0);
                }
            }
            Kind::Uuid => {
                let r = self.host.uuid(obj);
                return Ok(Short::uuid(self.sink.check(r)?));
            }
            // the callers pass the kinds above only
            _ => return Err(Fail),
        }
        s.put([b'"']);
        Ok(s)
    }

    fn fragment(&mut self, free: Free<'b>, contents: &H::Held<Any>, pre: u8) -> Step<'b> {
        let contents = self.host.borrow(contents);
        let text = match (self.host.bytes(contents), self.host.as_str(contents)) {
            (Some(s), _) => Text::Utf8(s),
            (None, Some(s)) => self.host.text(s).ok_or(Fail)?,
            (None, None) => return self.sink.fail(Error::FragmentType),
        };
        self.sink.raw(free, text, pre)
    }

    #[inline(never)]
    fn unknown(&mut self, free: Free<'b>, obj: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        if self.default_calls == MAX_CHAIN {
            return self.sink.fail(Error::DefaultDepth);
        }
        let result = self.host.call_default(obj);
        let result = self.sink.check(result)?;
        let r = self.host.enter_native();
        let r = self.sink.check(r).and_then(|()| {
            self.default_calls += 1;
            let r = self.held(free, &result, around, pre);
            self.default_calls -= 1;
            self.host.leave_native();
            r
        });
        self.release(result);
        r
    }

    #[inline(never)]
    fn dataclass(&mut self, free: Free<'b>, obj: &H::Held<Any>, around: Around, pre: u8) -> Step<'b> {
        let fields = self.host.fields(obj);
        match self.sink.check(fields)? {
            Fields::Instance(h) => {
                let r = H::locked(self, &h, around, #[inline(always)] |s, dict| {
                    if s.sink.flags & SLOW == 0 {
                        s.dict::<true, CLASS>(free, dict, pre)
                    } else {
                        s.dict::<false, CLASS>(free, dict, pre)
                    }
                });
                self.release(h);
                r
            }
            Fields::Class(h) => {
                let r = self.class_fields(free, obj, &h, around, pre);
                self.release(h);
                r
            }
        }
    }

    fn class_fields(
        &mut self,
        mut free: Free<'b>,
        obj: &H::Held<Any>,
        fields: &H::Held<host::Dict>,
        mut around: Around,
        pre: u8,
    ) -> Step<'b> {
        let first;
        (free, first) = self.open_copy(free, fields, around.again(), 0, pre)?;
        let Some(first) = first else { return Ok(free) };
        let mut c = b'{';
        for i in first..self.entries.len() {
            let Some(Entry { key, value: field, .. }) = self.entries.get_mut(i).and_then(Option::take) else { break };
            let r = match &key {
                Key::Str(name) => self.class_field(free, obj, name, &field, around.again(), c),
                _ => self.sink.fail(Error::KeyType),
            };
            self.release_key(key);
            self.release(field);
            (free, c) = r?;
        }
        self.entries.truncate(first);
        self.leave();
        self.sink.close(free, c, b'}')
    }

    /// Returns the separator before the next field.
    fn class_field(
        &mut self,
        free: Free<'b>,
        obj: &H::Held<Any>,
        name: &H::Held<host::Str>,
        field: &H::Held<Any>,
        around: Around,
        c: u8,
    ) -> Result<(Free<'b>, u8), Fail> {
        if first_unit(self.host.text(self.host.borrow(name)).ok_or(Fail)?) == Some(b'_' as u32) {
            return Ok((free, c));
        }
        let value = self.host.field_value(obj, name, field);
        let Some(value) = self.sink.check(value)? else { return Ok((free, c)) };
        let r = self.sink.item(free, c);
        let r = r.and_then(|(free, pre)| self.held_text(free, name, pre));
        let r = r.and_then(|free| self.sink.colon(free));
        let r = r.and_then(|(free, colon)| self.held(free, &value, around, colon));
        self.release(value);
        Ok((r?, b','))
    }
}

type Entries<'q, H> = (Option<host::Entries<'q, H>>, Option<<H as Host>::SharedEntries<'q>>);

/// In `State::rest`, the place of the next item in a list whose bracket is not written yet.
const NOT_OPEN: usize = usize::MAX;

/// Whether a function can end with a jump to one with the same arguments. On Windows with x86-64 only four arguments are
/// in registers. The others are on the stack, and the compiler makes it a call. So it does in position-independent code for
/// 32-bit x86, where it has no register left for a jump.
const JUMPS: bool = !cfg!(any(all(windows, target_arch = "x86_64"), target_arch = "x86"));

/// What [`next_entry`] reads, as it is now. At most one of the two is there.
#[inline(always)]
fn entries<'q, H: Host, const WHICH: u8>(host: &'q H, dict: &'q Locked<'_, H, host::Dict>) -> Entries<'q, H> {
    (host.dict_entries(dict), if WHICH == ANY_DICT { None } else { host.dict_shared(dict) })
}

/// How many entries ahead the keys and values of a dict are fetched; 0 for never. The entries lie side by side, but the
/// objects anywhere, and in a large dict most of them have to come from memory. On the 64-bit Arm processors that were
/// measured it makes no difference. In lists it made some documents slower.
const FETCH_AHEAD: usize = if cfg!(target_arch = "x86_64") { 12 } else { 0 };

/// The next entry of `dict`; `entries` is what [`entries`] returns for it now.
#[inline(always)]
#[allow(clippy::type_complexity)]
fn next_entry<'q, H: Host>(
    host: &'q H,
    dict: &'q Locked<'_, H, host::Dict>,
    entries: &Entries<'q, H>,
    pos: &mut DictPos,
) -> Option<(H::Ref<'q, Any>, H::Ref<'q, Any>)> {
    if let (_, Some(shared)) = entries {
        return H::shared_next(shared, pos);
    }
    let Some(entries) = entries.0 else { return host.dict_next(dict, pos) };
    loop {
        let [key, value] = H::entry(entries.get(pos.0 as usize)?);
        if FETCH_AHEAD > 0 {
            if let Some(later) = entries.get(pos.0 as usize + FETCH_AHEAD) {
                H::entry(later).into_iter().flatten().for_each(H::fetch);
            }
        }
        pos.0 += 1;
        if let (Some(key), Some(value)) = (key, value) {
            return Some((key, value));
        }
    }
}

fn first_unit(s: Text) -> Option<u32> {
    match s {
        Text::Utf8(s) => s.first().map(|&c| c as u32),
        Text::Ucs1(s) => s.first().map(|&c| c as u32),
        Text::Ucs2(s) => s.first().map(|&c| c as u32),
        Text::Ucs4(s) => s.first().copied(),
    }
}

#[inline(always)]
fn is_private<'q, H: Host>(host: &'q H, name: &Value<'q, H>) -> Result<bool, Fail> {
    Ok(match name {
        Value::Ascii(s) => s.bytes().first() == Some(&b'_'),
        Value::Str(s) => first_unit(host.text(*s).ok_or(Fail)?) == Some(b'_' as u32),
        _ => false, // reported when it is written
    })
}

/// Where an entry goes: 8 bytes of its key, after what all keys of the dict begin with, and its index.
#[derive(Clone, Copy)]
struct Order {
    prefix: u64,
    entry: usize,
}

const RUN: usize = 8;

#[inline(always)]
fn prefix(s: &[u8]) -> u64 {
    match s.first_chunk() {
        Some(s) => u64::from_be_bytes(*s),
        None => s.iter().fold(0, |v, &b| v << 8 | b as u64) << (64 - 8 * s.len() as u32).min(63),
    }
}

/// Merge sort, a tenth of the code of `sort_unstable` and not slower for these small items. Stable,
/// so that the order of equal keys is the original one. `spare` is as long as `v` if that is more
/// than [`RUN`].
fn sort(v: &mut [Order], spare: &mut [Order], less: impl Fn(&Order, &Order) -> bool) {
    for run in v.chunks_mut(RUN) {
        for i in 1..run.len() {
            for j in (1..=i).rev() {
                if !less(&run[j], &run[j - 1]) {
                    break;
                }
                run.swap(j, j - 1);
            }
        }
    }
    let n = v.len();
    if n <= RUN || v.windows(2).all(|w| !less(&w[1], &w[0])) {
        return;
    }
    let (mut from, mut to, mut width, mut swapped) = (&mut *v, &mut *spare, RUN, false);
    while width < n {
        for (a, out) in from.chunks(2 * width).zip(to.chunks_mut(2 * width)) {
            let (a, b) = a.split_at(width.min(a.len()));
            let (mut i, mut j) = (0, 0);
            // no branch on the result of a comparison, which nobody could predict
            while let (Some(x), Some(y), Some(o)) = (a.get(i), b.get(j), out.get_mut(i + j)) {
                let right = less(y, x);
                *o = *if right { y } else { x };
                i += !right as usize;
                j += right as usize;
            }
            let rest = if i < a.len() { &a[i..] } else { &b[j..] };
            out[i + j..].copy_from_slice(rest);
        }
        (from, to, width, swapped) = (to, from, 2 * width, !swapped);
    }
    if swapped {
        to.copy_from_slice(from);
    }
}

impl<H: Host> HasHost for State<'_, '_, H> {
    type Host = H;
    #[inline(always)]
    fn host(&mut self) -> &mut H {
        self.host
    }
}
