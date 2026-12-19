//! Traversal.
use crate::Aligned;
use core::mem::ManuallyDrop;
use crate::float::{MAX_FLOAT, float, put_float};
use crate::host::{self, Any, AsciiStr, DictPos, Fields, Host, Kind, Number, Text, Value, Zone};
use crate::int::{MAX_INT, int, put_i64};
use crate::out::{Fail, Free, Out, Step, Storage, token};
use crate::string::{self, Unit};
use crate::time::Short;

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
}

/// Options that `FAST` code does not look at.
const SLOW: u32 = flag::INDENT_2 | flag::STRICT_INTEGER;

/// Options with which a dict is not written in its own order or with its own keys.
const BY_ENTRIES: u32 = flag::SORT_KEYS | flag::NON_STR_KEYS;

/// Where a leaf is written: in the fast loops, which have their own copies of what is frequent
/// there, or anywhere else. Long strings are mostly values in dicts, and floats are in lists.
const LIST: u8 = 0;
const DICT: u8 = 1;
const ANY: u8 = 2;

struct Sink<'b, H: Host> {
    out: Out<'b, H::Memory>,
    /// Set before a `Fail` is returned; `None` means that memory ran out.
    error: &'b mut Option<Error<H::Error>>,
    flags: u32,
    depth: u32,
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

/// A container that [`State::deep`] is writing.
enum Open<H: Host> {
    List(H::Held<host::List>),
    Dict(H::Held<host::Dict>),
}
impl<H: Host> Open<H> {
    #[inline(always)]
    fn brackets(&self) -> [u8; 2] {
        match self {
            Open::List(_) => *b"[]",
            Open::Dict(_) => *b"{}",
        }
    }
}

/// Containers that one call of [`State::deep`] keeps besides the one it is writing. A power of two.
const LEVELS: usize = 16;

/// Open containers from which on [`State::deep`] takes over. One less than a multiple of 16.
const DEEP: u32 = 31;

/// The containers around the one that [`State::deep`] is writing.
///
/// In separate arrays, so that all is stored and loaded in single words. Loading several with one
/// instruction right after they were stored one by one has to wait until they are in the cache.
struct Outer<H: Host> {
    lists: [Option<H::Held<host::List>>; LEVELS],
    dicts: [Option<H::Held<host::Dict>>; LEVELS],
    /// Elements at the beginning, how many of them are written, and the position in a dict.
    state: [(usize, usize, isize); LEVELS],
}
impl<H: Host> Outer<H> {
    #[inline(always)]
    fn new() -> Self {
        Outer { lists: [const { None }; LEVELS], dicts: [const { None }; LEVELS], state: [(0, 0, 0); LEVELS] }
    }
    #[inline(always)]
    fn push(&mut self, i: usize, open: Open<H>, n: usize, done: usize, at: isize) {
        let i = i & (LEVELS - 1);
        self.state[i] = (n, done, at);
        match open {
            Open::List(h) => self.lists[i] = Some(h),
            Open::Dict(h) => self.dicts[i] = Some(h),
        }
    }
    #[inline(always)]
    fn pop(&mut self, i: usize) -> Option<Open<H>> {
        let i = i & (LEVELS - 1);
        match self.lists[i].take() {
            Some(h) => Some(Open::List(h)),
            None => self.dicts[i].take().map(Open::Dict),
        }
    }
}

enum Sequence<'a, H: Host> {
    List(&'a H::Held<host::List>),
    Tuple(&'a H::Held<host::Tuple>),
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
    let mut s = State { host, sink, default_calls: 0, enums: 0, entries: Vec::new(), order: Vec::new(), texts: Vec::new() };
    let mut r = s.held(free, root, b' ');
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
    fn fail<T>(&mut self, e: Error<H::Error>) -> Result<T, Fail> {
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
    fn byte(&mut self, free: Free<'b>, c: u8) -> Step<'b> {
        Ok(token!(self.out, free, 1, |t| {
            *t = [c];
            1
        }))
    }

    #[inline(always)]
    fn empty(&mut self, free: Free<'b>, pre: u8, [a, b]: [u8; 2]) -> Step<'b> {
        Ok(token!(self.out, free, 3, |t| {
            *t = [pre, a, b];
            3
        }))
    }

    /// Writes `a`, a run of spaces and `b`.
    #[inline(never)]
    fn line(&mut self, mut free: Free<'b>, a: &[u8], spaces: usize, b: &[u8]) -> Step<'b> {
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
    fn pretty(&self) -> bool {
        self.flags & flag::INDENT_2 != 0
    }

    /// Before an element: `c` is the opening bracket or a comma. Returns the element's prefix.
    #[inline]
    fn item(&mut self, free: Free<'b>, c: u8) -> Result<(Free<'b>, u8), Fail> {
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
    fn close(&mut self, mut free: Free<'b>, c: u8, bracket: u8) -> Step<'b> {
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
            Value::Const(i) => token!(out, free, 9, |t| {
                t[0] = pre;
                t[1..].copy_from_slice(&CONSTS[(i & 3) as usize]);
                5 + (i >> 1) as usize
            }),
            Value::Float(v) if IN != LIST => token!(out, free, 1 + MAX_FLOAT, |t| {
                let [p, t @ ..] = t;
                *p = pre;
                1 + float(t, v)
            }),
            Value::Float(v) => token!(out, free, 1 + MAX_FLOAT, |t| {
                t[0] = pre;
                put_float(t, 1, v)
            }),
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
    fn number(&mut self, free: Free<'b>, v: Number, pre: u8) -> Step<'b> {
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
        let free = match host.text(s) {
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
    fn raw(&mut self, free: Free<'b>, text: Option<Text>, pre: u8) -> Step<'b> {
        let Some(text) = text else { return self.fail(Error::FragmentType) };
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

static CONSTS: Aligned<[[u8; 8]; 4]> = Aligned([*b"null\0\0\0\0", *b"true\0\0\0\0", *b"false\0\0\0", [0; 8]]);

impl<'b, H: Host> State<'b, '_, H> {
    /// Writes the value if it is a leaf, otherwise takes a reference to it.
    ///
    /// This is the only place where a borrowed item exists, and nothing in here can run foreign
    /// code: the host is only available as `&H`. (As a reference to the reference, because the loops
    /// would otherwise load that for every item, although only few need it.)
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

    /// Writes a nested value and gives up the reference to it. May run foreign code.
    #[inline(always)]
    fn descend<const FAST: bool>(&mut self, free: Free<'b>, v: Nested<H>, pre: u8) -> Step<'b> {
        match v {
            Nested::List(h) => {
                let r = if FAST {
                    self.fast_list(free, &h, pre)
                } else {
                    self.sequence(free, Sequence::List(&h), pre)
                };
                self.host.release(h);
                r
            }
            Nested::Dict(h) => {
                let r = if self.sink.flags & BY_ENTRIES != 0 {
                    self.dict_by_entries(free, &h, pre)
                } else {
                    self.dict::<FAST>(free, &h, pre, false)
                };
                self.host.release(h);
                r
            }
            v => self.rare(free, v, pre),
        }
    }

    /// Out of line, for where nobody waits for it.
    #[inline(never)]
    fn release<K>(&mut self, h: H::Held<K>) {
        self.host.release(h)
    }

    /// What is not worth a place in each loop.
    #[inline(never)]
    fn rare(&mut self, free: Free<'b>, v: Nested<H>, pre: u8) -> Step<'b> {
        match v {
            Nested::Tuple(h) => {
                let r = self.sequence(free, Sequence::Tuple(&h), pre);
                self.release(h);
                r
            }
            Nested::Other(h) => {
                let r = self.other(free, &h, pre);
                self.release(h);
                r
            }
            // the callers handle these
            Nested::List(_) | Nested::Dict(_) => Err(Fail),
        }
    }

    /// From code that exists once.
    #[inline(never)]
    fn descend_any(&mut self, free: Free<'b>, v: Nested<H>, pre: u8) -> Step<'b> {
        if self.sink.flags & SLOW == 0 {
            self.descend::<true>(free, v, pre)
        } else {
            self.descend::<false>(free, v, pre)
        }
    }

    /// Has the host store the UTF-8 forms that were missing. After an error, only gives up the
    /// references.
    #[cold]
    #[inline(never)]
    fn store_utf8(&mut self, ok: bool) {
        for s in core::mem::take(&mut self.sink.uncached) {
            // the same string can be in a document many times
            if ok && !matches!(self.host.text(self.host.borrow(&s)), Text::Utf8(_)) {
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
    fn held(&mut self, free: Free<'b>, h: &H::Held<Any>, pre: u8) -> Step<'b> {
        self.inline_held(free, h, pre)
    }
    #[inline(always)]
    fn inline_held(&mut self, free: Free<'b>, h: &H::Held<Any>, pre: u8) -> Step<'b> {
        let (free, nested) = Self::start::<ANY>(&self.host, &mut self.sink, free, self.host.borrow(h), pre)?;
        match nested {
            None => Ok(free),
            Some(v) => self.descend_any(free, v, pre),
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

    /// Whether to go on with [`State::deep`]. The first half is the rare case of `enter`, so this
    /// is no additional branch.
    #[inline(always)]
    fn is_deep(&self) -> bool {
        self.sink.depth & 15 == 15 && self.sink.depth >= DEEP
    }

    /// At most the initial number of elements is written, so a callback that keeps appending
    /// cannot loop forever; a list that shrinks ends early. Without the options in [`SLOW`].
    #[inline(never)]
    fn fast_list(&mut self, mut free: Free<'b>, list: &H::Held<host::List>, pre: u8) -> Step<'b> {
        if self.is_deep() {
            let list = self.host.hold(self.host.borrow(list));
            return self.deep(free, Open::List(list), pre);
        }
        let n = self.host.list_len(list);
        self.enter()?;
        if n == 0 {
            self.leave();
            return self.sink.empty(free, pre, *b"[]");
        }
        free = self.sink.byte(free, pre)?;
        let (mut c, mut i) = (b'[', 0);
        loop {
            // No foreign code runs between leaves, so until then the list needs no second look.
            let items = self.host.list_items(list);
            let items = items.get(..n).unwrap_or(items);
            let (v, pre) = loop {
                let Some(&Some(item)) = items.get(i) else {
                    self.leave();
                    if c == b',' {
                        return self.sink.byte(free, b']');
                    }
                    return self.sink.close(free, c, b']');
                };
                let (pre, nested) = (c, Self::start::<LIST>(&self.host, &mut self.sink, free, item, c)?);
                i += 1;
                c = b',';
                free = nested.0;
                if let Some(v) = nested.1 {
                    break (v, pre);
                }
            };
            free = self.descend::<true>(free, v, pre)?;
        }
    }

    /// Writes a container from level [`DEEP`] on, with the options of `FAST` code.
    ///
    /// Processors predict where a function returns to with a small stack of their own. Beyond its
    /// size, about 50 calls, each return is a misprediction, which costs more than everything
    /// else that one level needs. So one call is for [`LEVELS`] + 1 levels here. For the
    /// levels before [`DEEP`], recursion is faster.
    #[inline(never)]
    fn deep(&mut self, mut free: Free<'b>, mut open: Open<H>, mut pre: u8) -> Step<'b> {
        let mut outer = Outer::<H>::new();
        let mut height = 0;
        // Only left after an error.
        'open: loop {
            macro_rules! check {
                ($step:expr) => {
                    match $step {
                        Ok(v) => v,
                        Err(Fail) => break 'open,
                    }
                };
            }
            check!(self.enter());
            let mut n = self.open_len(&open);
            let (mut done, mut at) = (0, 0);
            let mut c = open.brackets()[0];
            if n == 0 {
                free = check!(self.sink.empty(free, pre, open.brackets()));
            } else {
                free = check!(self.sink.byte(free, pre));
            }
            loop {
                let nested = match &open {
                    Open::List(list) => {
                        // No foreign code runs between leaves, so until then the list needs no second look.
                        let items = self.host.list_items(list);
                        let items = items.get(..n).unwrap_or(items);
                        loop {
                            let Some(&Some(item)) = items.get(done) else { break None };
                            pre = c;
                            let nested;
                            (free, nested) = check!(Self::start::<LIST>(&self.host, &mut self.sink, free, item, c));
                            done += 1;
                            c = b',';
                            if nested.is_some() {
                                break nested;
                            }
                        }
                    }
                    Open::Dict(dict) => {
                        let mut pos = DictPos(at);
                        loop {
                            if done == n {
                                break None;
                            }
                            let Some((key, value)) = self.host.dict_next(dict, &mut pos) else { break None };
                            let nested;
                            free = check!(self.sink.key(&self.host, free, self.host.value(key), c));
                            (free, nested) = check!(Self::start::<DICT>(&self.host, &mut self.sink, free, value, b':'));
                            done += 1;
                            c = b',';
                            if nested.is_some() {
                                (pre, at) = (b':', pos.0);
                                break nested;
                            }
                        }
                    }
                };
                match nested {
                    Some(v) => {
                        let inner = match v {
                            Nested::List(h) => Open::List(h),
                            Nested::Dict(h) if self.sink.flags & BY_ENTRIES == 0 => Open::Dict(h),
                            v => {
                                free = check!(self.descend_any(free, v, pre));
                                check!(self.same_size(&open, n));
                                continue;
                            }
                        };
                        if height < LEVELS {
                            outer.push(height, core::mem::replace(&mut open, inner), n, done, at);
                            height += 1;
                            continue 'open;
                        }
                        free = check!(self.deep(free, inner, pre));
                        check!(self.same_size(&open, n));
                    }
                    None => {
                        self.leave();
                        if n != 0 {
                            let [_, end] = open.brackets();
                            free = check!(if c == b',' { self.sink.byte(free, end) } else { self.sink.close(free, c, end) });
                        }
                        let up = if height == 0 { None } else { outer.pop(height - 1) };
                        let Some(up) = up else {
                            self.release_open(open);
                            return Ok(free);
                        };
                        height -= 1;
                        let closed;
                        (closed, (n, done, at)) = (core::mem::replace(&mut open, up), outer.state[height & (LEVELS - 1)]);
                        self.release_open(closed);
                        check!(self.same_size(&open, n));
                        c = b',';
                    }
                }
            }
        }
        self.release_open(open);
        while height > 0 {
            height -= 1;
            if let Some(open) = outer.pop(height) {
                self.release_open(open);
            }
        }
        Err(Fail)
    }

    #[inline(always)]
    fn open_len(&self, open: &Open<H>) -> usize {
        match open {
            Open::List(h) => self.host.list_len(h),
            Open::Dict(h) => self.host.dict_len(h),
        }
    }

    /// After foreign code may have run: whether an open dict has the size it had.
    #[inline(always)]
    fn same_size(&mut self, open: &Open<H>, n: usize) -> Result<(), Fail> {
        match open {
            Open::Dict(h) if self.host.dict_len(h) != n => self.sink.fail(Error::DictResized),
            _ => Ok(()),
        }
    }

    #[inline(always)]
    fn release_open(&mut self, open: Open<H>) {
        match open {
            Open::List(h) => self.host.release(h),
            Open::Dict(h) => self.host.release(h),
        }
    }

    /// The same for everything but the fast case.
    #[inline(never)]
    fn sequence(&mut self, mut free: Free<'b>, seq: Sequence<H>, pre: u8) -> Step<'b> {
        let n = match seq {
            Sequence::List(h) => self.host.list_len(h),
            Sequence::Tuple(h) if self.host.tuple_item(h, 0).is_none() => 0,
            Sequence::Tuple(_) => usize::MAX,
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
            let item = match seq {
                Sequence::List(h) => self.host.list_item(h, i),
                Sequence::Tuple(h) => self.host.tuple_item(h, i),
            };
            let Some(item) = item else { break };
            (free, pre) = self.sink.item(free, c)?;
            (free, nested) = Self::start::<ANY>(&self.host, &mut self.sink, free, item, pre)?;
            if let Some(v) = nested {
                free = self.descend_any(free, v, pre)?;
            }
            c = b',';
        }
        self.leave();
        self.sink.close(free, c, b']')
    }

    /// `class`: the dict is the `__dict__` of a dataclass instance, whose private names are left
    /// out. Not for `FAST`.
    ///
    /// The dict is only ever asked for "the entry after this position", so foreign code may do
    /// what it likes to it. As in Python's own iteration, a change of size is an error.
    #[inline(never)]
    fn dict<const FAST: bool>(
        &mut self,
        mut free: Free<'b>,
        dict: &H::Held<host::Dict>,
        pre: u8,
        class: bool,
    ) -> Step<'b> {
        if FAST && self.is_deep() {
            let dict = self.host.hold(self.host.borrow(dict));
            return self.deep(free, Open::Dict(dict), pre);
        }
        let n = self.host.dict_len(dict);
        self.enter()?;
        if n == 0 {
            self.leave();
            return self.sink.empty(free, pre, *b"{}");
        }
        free = self.sink.byte(free, pre)?;
        let mut c = b'{';
        let mut pos = DictPos::default();
        for _ in 0..n {
            let (mut pre, mut colon, nested);
            (pre, colon) = (c, b':');
            let Some((key, value)) = self.host.dict_next(dict, &mut pos) else { break };
            let key = self.host.value(key);
            if !FAST {
                if class && is_private(self.host, &key) {
                    continue;
                }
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
                free = if FAST { self.descend::<true>(free, v, colon)? } else { self.descend_any(free, v, colon)? };
                if self.host.dict_len(dict) != n {
                    return self.sink.fail(Error::DictResized);
                }
            }
            c = b',';
        }
        self.leave();
        if FAST && c == b',' {
            return self.sink.byte(free, b'}');
        }
        self.sink.close(free, c, b'}')
    }

    /* Dicts that are not written in their own order or with their own keys. All entries are copied
     * first, with references of their own, so that the dict does not matter afterwards. */

    /// Pushes the entries of `dict`; keys other than strings are an error unless `any_key`.
    fn copy_entries(&mut self, dict: &H::Held<host::Dict>, any_key: bool) -> Result<(), Fail> {
        let host = &*self.host;
        let n = host.dict_len(dict);
        self.entries.try_reserve(n).map_err(|_| Fail)?;
        let mut pos = DictPos::default();
        for _ in 0..n {
            let Some((key, value)) = host.dict_next(dict, &mut pos) else { break };
            let key = match host.as_str(key) {
                Some(s) => Key::Str(host.hold(s)),
                None if any_key => Key::Any(host.hold(key)),
                None => return self.sink.fail(Error::KeyType),
            };
            self.entries.push(Some(Entry { key, value: host.hold(value) }));
        }
        Ok(())
    }

    #[inline(never)]
    fn dict_by_entries(&mut self, mut free: Free<'b>, dict: &H::Held<host::Dict>, pre: u8) -> Step<'b> {
        self.enter()?;
        if self.host.dict_len(dict) == 0 {
            self.leave();
            return self.sink.empty(free, pre, *b"{}");
        }
        free = self.sink.byte(free, pre)?;
        let (first, texts) = (self.entries.len(), self.texts.len());
        let any_key = self.sink.flags & flag::NON_STR_KEYS != 0;
        self.copy_entries(dict, any_key)?;
        let n = self.entries.len() - first;
        if any_key {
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
            let r = r.and_then(|(free, colon)| self.inline_held(free, &value, colon));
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

    /// `key` becomes the value of an enum member. Passthrough options do not apply to keys.
    fn convert_key(&mut self, key: &mut H::Held<Any>) -> Result<Key<H>, Fail> {
        const PASSTHROUGH: u32 =
            flag::PASSTHROUGH_SUBCLASS | flag::PASSTHROUGH_DATETIME | flag::PASSTHROUGH_DATACLASS;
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
                    let r = self.host.classify(key, self.sink.flags & !PASSTHROUGH);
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
                        Kind::Dataclass | Kind::Fragment | Kind::Unknown => return self.sink.fail(Error::KeyKind),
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
                let text = self.host.text(self.host.borrow(s));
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
                Text::Utf8(s) => s,
                _ => &[],
            },
            _ => &[],
        }
    }

    /* Everything that is not an exact basic type. */

    #[inline(never)]
    fn other(&mut self, free: Free<'b>, obj: &H::Held<Any>, pre: u8) -> Step<'b> {
        let kind = self.host.classify(obj, self.sink.flags);
        match self.sink.check(kind)? {
            Kind::Str(h) => {
                let r = self.held_text(free, &h, pre);
                self.release(h);
                r
            }
            Kind::Int(v) => self.sink.number(free, v, pre),
            Kind::List(h) => self.descend_any(free, Nested::List(h), pre),
            Kind::Dict(h) => self.descend_any(free, Nested::Dict(h), pre),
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
                    let r = self.held(free, &value, pre);
                    self.enums -= 1;
                    self.host.leave_native();
                    r
                });
                self.release(value);
                r
            }
            Kind::Dataclass => self.dataclass(free, obj, pre),
            Kind::Fragment => {
                let contents = self.host.fragment(obj);
                let contents = self.sink.check(contents)?;
                let r = self.sink.raw(free, self.host.raw(self.host.borrow(&contents)), pre);
                if self.sink.flags & flag::CACHE_UTF8 != 0
                    && r.is_ok()
                    && let Some(s) = self.host.as_str(self.host.borrow(&contents))
                {
                    self.sink.cache(self.host, s);
                }
                self.release(contents);
                r
            }
            Kind::Unknown => self.unknown(free, obj, pre),
            kind => {
                let text = self.short(obj, kind)?;
                self.sink.short(free, &text, pre)
            }
        }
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

    #[inline(never)]
    fn unknown(&mut self, free: Free<'b>, obj: &H::Held<Any>, pre: u8) -> Step<'b> {
        if self.default_calls == MAX_CHAIN {
            return self.sink.fail(Error::DefaultDepth);
        }
        let result = self.host.call_default(obj);
        let result = self.sink.check(result)?;
        let r = self.host.enter_native();
        let r = self.sink.check(r).and_then(|()| {
            self.default_calls += 1;
            let r = self.held(free, &result, pre);
            self.default_calls -= 1;
            self.host.leave_native();
            r
        });
        self.release(result);
        r
    }

    #[inline(never)]
    fn dataclass(&mut self, free: Free<'b>, obj: &H::Held<Any>, pre: u8) -> Step<'b> {
        let fields = self.host.fields(obj);
        match self.sink.check(fields)? {
            Fields::Instance(dict) => {
                let r = self.dict::<false>(free, &dict, pre, true);
                self.release(dict);
                r
            }
            Fields::Class(dict) => {
                let r = self.class_fields(free, obj, &dict, pre);
                self.release(dict);
                r
            }
        }
    }

    fn class_fields(
        &mut self,
        mut free: Free<'b>,
        obj: &H::Held<Any>,
        fields: &H::Held<host::Dict>,
        pre: u8,
    ) -> Step<'b> {
        self.enter()?;
        if self.host.dict_len(fields) == 0 {
            self.leave();
            return self.sink.empty(free, pre, *b"{}");
        }
        free = self.sink.byte(free, pre)?;
        let first = self.entries.len();
        self.copy_entries(fields, false)?;
        let mut c = b'{';
        for i in first..self.entries.len() {
            let Some(Entry { key, value: field, .. }) = self.entries.get_mut(i).and_then(Option::take) else { break };
            let r = match &key {
                Key::Str(name) => self.class_field(free, obj, name, &field, c),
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
        c: u8,
    ) -> Result<(Free<'b>, u8), Fail> {
        if first_unit(self.host.text(self.host.borrow(name))) == Some(b'_' as u32) {
            return Ok((free, c));
        }
        let value = self.host.field_value(obj, name, field);
        let Some(value) = self.sink.check(value)? else { return Ok((free, c)) };
        let r = self.sink.item(free, c);
        let r = r.and_then(|(free, pre)| self.held_text(free, name, pre));
        let r = r.and_then(|free| self.sink.colon(free));
        let r = r.and_then(|(free, colon)| self.held(free, &value, colon));
        self.release(value);
        Ok((r?, b','))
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
fn is_private<'q, H: Host>(host: &'q H, name: &Value<'q, H>) -> bool {
    match name {
        Value::Ascii(s) => s.bytes().first() == Some(&b'_'),
        Value::Str(s) => first_unit(host.text(*s)) == Some(b'_' as u32),
        _ => false, // reported when it is written
    }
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
