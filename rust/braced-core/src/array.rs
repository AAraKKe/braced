//! NumPy arrays. Their elements are copied to the stack in blocks and written from there, see
//! [`Elements`].
use core::cell::Cell;

use crate::Aligned;
use crate::decimals::decimal;
use crate::float::{MAX_FLOAT, put_element, put_float32};
use crate::host::{ArrayView, Dtype, Elements, Host, MAX_DIMENSIONS};
use crate::int::{put_i64_short, put_sign, put_u64_large, put_u64_short};
use crate::out::{Fail, Free, Step, put, token};
use crate::time::{Ticks, Unit};
use crate::write::{Error, MAX_DEPTH, Sink, flag};

/// Elements per block.
const BLOCK: usize = 64;
/// Arrays of up to this many integers have a loop of their own, because clearing whole blocks is a noticeable part of
/// the time for them.
const FEW: usize = 8;

/// An array of shape `(2**40, 0)` has no elements and takes no memory, but its text is 2^40 times `[]`.
/// The text of such arrays must not be longer than this.
const MAX_EMPTY: usize = 1 << 26;

/// What elements are widened to. One loop for each of these.
trait Number64: Copy + Default {
    /// The shortest indented rows for which numbers of 7 and 8 digits are special.
    const LONG_LINE: usize = 0;
    /// Whether [`Position::advance`] takes its short way after a row, which changes the code that the compiler makes for the
    /// numbers. Chosen by measurements for floats and integers.
    #[inline(always)]
    fn quickly<const LINES: bool>() -> bool {
        true
    }
    /// Writes `pre` and the number, at most `1 + MAX_FLOAT` bytes; returns the position after it.
    fn put(self, t: &mut [u8], pre: u8) -> usize;
    /// Whether a JavaScript number holds it, if it is an integer.
    #[inline(always)]
    fn strict(self) -> bool {
        true
    }
    /// Whether [`Number64::put_special`], a call for each row, is likely to be quicker for `values`, which are of rows of
    /// the length `row`.
    #[inline(always)]
    fn special<const LINES: bool>(_values: &[Self], _row: usize) -> bool {
        false
    }
    /// Loads a block with `load`, and returns `special` for it.
    #[inline(always)]
    fn load<const LINES: bool>(load: &impl Fn(usize, &mut [Self]), first: usize, to: &mut [Self], row: usize) -> bool {
        load(first, to);
        Self::special::<LINES>(to, row)
    }
    /// Writes `values` like the loop of `rows`, which is for all other numbers.
    fn put_special<'b, H: Host, const LINES: bool>(s: &mut Sink<'b, H>, free: Free<'b>, values: &[Self], c: u8) -> Step<'b> {
        s.numbers::<_, LINES>(free, values, c, Self::put)
    }
}
/// Whether `put_u64_large` is likely to be quicker, judged by four numbers. Some columns of a table may have
/// large numbers and others short ones, for which `put` is quicker, so all four have to be large.
#[inline(always)]
fn large<T: Number64, const LINES: bool>(values: &[T], row: usize, abs: impl Fn(T) -> u64) -> bool {
    let Some(first) = values.first().map(|&v| abs(v)) else { return false };
    if first < LARGE || first >= HUGE {
        return first >= HUGE;
    }
    // in a short row the call pays off only if `put` is slow
    let least = match row {
        0..3 => return false,
        3..8 if SERVER => return false,
        3..8 => 100_000_000_000,
        // the indentation takes most of the time, and up to 8 digits are one conversion in `put`, too
        8.. if LINES && row < T::LONG_LINE => LARGE.max(100_000_000),
        _ => LARGE,
    };
    let last = values.len() - 1;
    let others = [last / 3 + 1, 2 * last / 3 + 1, last];
    first >= least && others.into_iter().filter_map(|i| values.get(i)).all(|&v| abs(v) >= least)
}
/// [`Number64::load`] outside of the loop of `rows`: with indentation that loop is slower with this in it.
#[inline(never)]
fn load_apart<T: Number64, const LINES: bool>(
    load: &impl Fn(usize, &mut [T]),
    first: usize,
    to: &mut [T],
    row: usize,
) -> bool {
    load(first, to);
    T::special::<LINES>(to, row)
}
/// The processors for AArch64 other than Apple's. The vector operations of `put_u64_large` take them longer.
const SERVER: bool = cfg!(target_arch = "aarch64") && !cfg!(target_vendor = "apple");
/// `put_u64_large` is not quicker for smaller numbers, measured on each kind of processor.
const LARGE: u64 = if SERVER {
    100_000_000_000
} else if cfg!(target_arch = "aarch64") {
    1_000_000
} else {
    100_000_000
};
/// `put` is so slow for these that the first number of a block is enough.
const HUGE: u64 = 1 << 53;

impl Number64 for i64 {
    const LONG_LINE: usize = 16;
    /// With indentation and the short way, these took up to 15 % longer.
    #[inline(always)]
    fn quickly<const LINES: bool>() -> bool {
        !LINES
    }
    #[inline(always)]
    fn put(self, t: &mut [u8], pre: u8) -> usize {
        put_i64_short(t, pre, self)
    }
    #[inline(always)]
    fn strict(self) -> bool {
        self.unsigned_abs() < 1 << 53
    }
    #[inline(always)]
    fn special<const LINES: bool>(values: &[Self], row: usize) -> bool {
        large::<_, LINES>(values, row, i64::unsigned_abs)
    }
    #[inline(always)]
    fn load<const LINES: bool>(load: &impl Fn(usize, &mut [Self]), first: usize, to: &mut [Self], row: usize) -> bool {
        if LINES {
            return load_apart::<_, LINES>(load, first, to, row);
        }
        load(first, to);
        Self::special::<LINES>(to, row)
    }
    #[inline(never)]
    fn put_special<'b, H: Host, const LINES: bool>(s: &mut Sink<'b, H>, free: Free<'b>, values: &[Self], c: u8) -> Step<'b> {
        s.numbers::<_, LINES>(free, values, c, |v, t, pre| {
            let (at, abs) = put_sign(t, pre, v);
            put_u64_large(t, at, abs)
        })
    }
}
impl Number64 for u64 {
    const LONG_LINE: usize = 28;
    /// With indentation and the short way, these took up to 15 % longer.
    #[inline(always)]
    fn quickly<const LINES: bool>() -> bool {
        !LINES
    }
    #[inline(always)]
    fn put(self, t: &mut [u8], pre: u8) -> usize {
        t[0] = pre;
        put_u64_short(t, 1, self)
    }
    #[inline(always)]
    fn strict(self) -> bool {
        self < 1 << 53
    }
    #[inline(always)]
    fn special<const LINES: bool>(values: &[Self], row: usize) -> bool {
        large::<_, LINES>(values, row, |v| v)
    }
    #[inline(always)]
    fn load<const LINES: bool>(load: &impl Fn(usize, &mut [Self]), first: usize, to: &mut [Self], row: usize) -> bool {
        if LINES {
            return load_apart::<_, LINES>(load, first, to, row);
        }
        load(first, to);
        Self::special::<LINES>(to, row)
    }
    #[inline(never)]
    fn put_special<'b, H: Host, const LINES: bool>(s: &mut Sink<'b, H>, free: Free<'b>, values: &[Self], c: u8) -> Step<'b> {
        s.numbers::<_, LINES>(free, values, c, |v, t, pre| {
            t[0] = pre;
            put_u64_large(t, 1, v)
        })
    }
}
impl Number64 for f64 {
    /// With the short way, rows of ten numbers and more took 1 to 3 % longer on a Neoverse-N2.
    #[inline(always)]
    fn quickly<const LINES: bool>() -> bool {
        false
    }
    #[inline(always)]
    fn put(self, t: &mut [u8], pre: u8) -> usize {
        put_element(t, pre, self)
    }
    #[inline(always)]
    fn special<const LINES: bool>(values: &[Self], row: usize) -> bool {
        // the other loop is quicker for 0
        row >= 8 && values.first().is_some_and(|&v| v != 0.0 && decimal(v).is_some())
    }
    /// Converts some numbers before it writes the first of them. Where a number goes depends on the length of those
    /// before, and some processors read nothing until they know where all earlier stores go.
    #[inline(never)]
    fn put_special<'b, H: Host, const LINES: bool>(
        s: &mut Sink<'b, H>,
        mut free: Free<'b>,
        values: &[Self],
        mut c: u8,
    ) -> Step<'b> {
        let mut texts = [([0; 16], 0); 16];
        let mut rest = values;
        while !rest.is_empty() {
            let mut n = 0;
            for (text, &v) in texts.iter_mut().zip(rest) {
                let Some(d) = decimal(v) else { break };
                *text = d;
                n += 1;
            }
            for (&(text, len), v) in texts[..n].iter().zip(rest) {
                if LINES {
                    (free, c) = s.item(free, c)?;
                }
                free = token!(s.out, free, 2 + 16, |t| {
                    t[0] = c;
                    t[1] = b'-';
                    let at = 1 + v.is_sign_negative() as usize;
                    put(t, at, text);
                    at + len
                });
                c = b',';
            }
            let done = n == texts.len().min(rest.len());
            rest = &rest[n..];
            if !done {
                break;
            }
        }
        s.numbers::<_, LINES>(free, rest, c, Self::put)
    }
}
impl Number64 for f32 {
    #[inline(always)]
    fn put(self, t: &mut [u8], pre: u8) -> usize {
        t[0] = pre;
        put_float32(t, 1, self)
    }
}

/// Copies the elements from the one with the number `first` on, at most `N`, and converts them.
#[inline(always)]
fn load<T, const SIZE: usize, const N: usize>(from: impl Elements, first: usize, to: &mut [T], convert: impl Fn([u8; SIZE]) -> T) {
    let mut raw = [[0; SIZE]; N];
    let raw = &mut raw[..to.len()];
    from.read(first * SIZE, raw.as_flattened_mut());
    for (to, raw) in to.iter_mut().zip(raw) {
        *to = convert(*raw);
    }
}

/// For signed integers, and unsigned ones of less than 64 bits.
#[inline(always)]
fn load_i64<const N: usize>(dtype: Dtype, from: impl Elements, first: usize, to: &mut [i64]) {
    match dtype {
        Dtype::I8 => load::<_, _, N>(from, first, to, |b| i8::from_ne_bytes(b) as i64),
        Dtype::U8 => load::<_, _, N>(from, first, to, |b| u8::from_ne_bytes(b) as i64),
        Dtype::I16 => load::<_, _, N>(from, first, to, |b| i16::from_ne_bytes(b) as i64),
        Dtype::U16 => load::<_, _, N>(from, first, to, |b| u16::from_ne_bytes(b) as i64),
        Dtype::I32 => load::<_, _, N>(from, first, to, |b| i32::from_ne_bytes(b) as i64),
        Dtype::U32 => load::<_, _, N>(from, first, to, |b| u32::from_ne_bytes(b) as i64),
        _ => load::<_, _, N>(from, first, to, i64::from_ne_bytes),
    }
}

fn load_f32(dtype: Dtype, from: impl Elements, first: usize, to: &mut [f32]) {
    match dtype {
        Dtype::F16 => load::<_, _, BLOCK>(from, first, to, |b| widen(u16::from_ne_bytes(b))),
        _ => load::<_, _, BLOCK>(from, first, to, f32::from_ne_bytes),
    }
}

/// The value of a `float16`.
#[inline(always)]
pub fn widen(bits: u16) -> f32 {
    let sign = (bits as u32 & 0x8000) << 16;
    let rest = bits as u32 & 0x7fff;
    let abs = if rest < 0x400 {
        // Subnormal here, but not as an f32. No step may have a subnormal result or operand: other
        // code in the process may have told the processor to take those for 0.
        (rest as f32 * f32::from_bits((127 - 24) << 23)).to_bits()
    } else {
        // Exponent and fraction move up to where they are in an f32. The exponent grows by the
        // difference between the biases. Infinity and NaN need the largest one, twice as far away.
        (rest << 13) + if rest < 0x7c00 { (127 - 15) << 23 } else { (2 * (127 - 15)) << 23 }
    };
    f32::from_bits(abs | sign)
}

/// Four elements of type bool, each after a comma, and the length of the text. The number of an
/// entry has a bit for each element, the lowest for the first.
static BOOLS: Aligned<[([u8; 24], usize); 16]> = Aligned({
    let mut t = [([0; 24], 0); 16];
    let mut i = 0;
    while i < 16 {
        let (text, len) = &mut t[i];
        let mut bit = 0;
        while bit < 4 {
            let word: &[u8] = if i >> bit & 1 != 0 { b",true" } else { b",false" };
            let mut k = 0;
            while k < word.len() {
                text[*len] = word[k];
                *len += 1;
                k += 1;
            }
            bit += 1;
        }
        i += 1;
    }
    t
});

/// How `datetime64` elements are written.
pub struct Moments {
    ticks: Ticks,
    multiple: i32,
    micros: bool,
    /// The end: an offset, if there is one, and the quote.
    end: [u8; 8],
    end_len: usize,
}

/// Where the traversal is, in the dimensions before the last one.
struct Position<'q> {
    outer: &'q [usize],
    /// For the innermost of them, from the inside out. If `quickly` is not set and there are not more than seven, for all of
    /// them in the order of the shape. One for each possible dimension would take a noticeable part of the time of a small
    /// array to clear.
    index: [usize; 7],
    /// How often all of those have ended.
    ended: usize,
}
impl<'q> Position<'q> {
    #[inline(always)]
    fn new(outer: &'q [usize]) -> Self {
        Self { outer, index: [0; 7], ended: 0 }
    }
    /// After a row: how many of the outer dimensions end with it. `quickly` selects a short way for rows that end none.
    /// It changes the speed only, and has to be the same for all rows of an array.
    #[inline(always)]
    fn advance(&mut self, quickly: bool) -> usize {
        if quickly {
            self.index[0] += 1;
            return match self.outer.last() {
                Some(&n) if self.index[0] >= n => {
                    self.index[0] = 0;
                    self.advance_from::<1>()
                }
                _ => 0,
            };
        }
        let Some(index) = self.index.get_mut(..self.outer.len()) else { return self.advance_from::<0>() };
        for (ended, (i, &n)) in index.iter_mut().zip(self.outer).rev().enumerate() {
            *i += 1;
            if *i < n {
                return ended;
            }
            *i = 0;
        }
        self.outer.len()
    }
    /// The same for the dimensions from `FIRST` on, counted from the inside, after the end of those before it.
    #[inline(never)]
    fn advance_from<const FIRST: usize>(&mut self) -> usize {
        let mut others = self.outer.iter().rev().enumerate().skip(FIRST);
        for (i, (ended, &n)) in self.index[FIRST..].iter_mut().zip(others.by_ref()) {
            *i += 1;
            if *i < n {
                return ended;
            }
            *i = 0;
        }
        self.ended += 1;
        let mut count = self.ended;
        for (ended, &n) in others {
            // no dimension is 0 here
            if count.checked_rem(n) != Some(0) {
                return ended;
            }
            count /= n;
        }
        self.outer.len()
    }
}

impl<'b, H: Host> Sink<'b, H> {
    /// `units`: for [`Dtype::Moment`].
    pub fn array(
        &mut self,
        free: Free<'b>,
        view: &ArrayView<H>,
        units: Option<(Unit, i32)>,
        pre: u8,
    ) -> Step<'b> {
        let shape = view.shape;
        // an empty dimension ends the nesting
        let empty = shape.iter().position(|&n| n == 0);
        let levels = empty.map_or(shape.len(), |i| i + 1);
        if levels > MAX_DIMENSIONS.min((MAX_DEPTH - self.depth) as usize) {
            return self.fail(Error::Depth);
        }
        if let Some(i) = empty {
            let shape = &shape[..i];
            return if self.pretty() { self.empty_array::<true>(free, shape, pre) } else { self.empty_array::<false>(free, shape, pre) };
        }
        let moments = match (view.dtype, units) {
            (Dtype::Moment, Some((unit, multiple))) => {
                let Some(ticks) = Ticks::new(unit, multiple) else { return self.fail(Error::Unit(unit)) };
                Some(self.moments(ticks, multiple))
            }
            (Dtype::Moment, None) => return Err(Fail), // the host makes sure that this does not happen
            _ => None,
        };
        if self.pretty() {
            self.elements::<true>(free, view, &moments, pre)
        } else {
            self.elements::<false>(free, view, &moments, pre)
        }
    }

    /// `LINES`: with indentation. The loops are compiled for both, because even a test that always
    /// gives the same result takes a tenth of the time of short rows.
    #[inline(always)]
    fn elements<const LINES: bool>(&mut self, free: Free<'b>, view: &ArrayView<H>, moments: &Option<Moments>, pre: u8) -> Step<'b> {
        let (dtype, shape, from) = (view.dtype, view.shape, view.elements);
        let few = shape.iter().product::<usize>() <= FEW; // fits, see `ArrayView`
        match dtype {
            Dtype::Bool => self.bools::<LINES>(free, view, pre),
            Dtype::U64 if few => self.few::<_, LINES>(free, shape, pre, |i, to| load::<_, _, FEW>(from, i, to, u64::from_ne_bytes)),
            Dtype::U64 => self.rows::<_, LINES>(free, shape, pre, |i, to| load::<_, _, BLOCK>(from, i, to, u64::from_ne_bytes)),
            Dtype::F64 => self.rows::<_, LINES>(free, shape, pre, |i, to| load::<_, _, BLOCK>(from, i, to, f64::from_ne_bytes)),
            Dtype::F32 | Dtype::F16 => self.rows::<_, LINES>(free, shape, pre, |i, to| load_f32(dtype, from, i, to)),
            Dtype::Moment => match moments {
                Some(m) => self.moment_rows::<LINES>(free, view, m, pre),
                None => Err(Fail),
            },
            _ if few => self.few::<_, LINES>(free, shape, pre, |i, to| load_i64::<FEW>(dtype, from, i, to)),
            _ => self.rows::<_, LINES>(free, shape, pre, |i, to| load_i64::<BLOCK>(dtype, from, i, to)),
        }
    }

    /// An array that consists of empty lists, as many as an array of the given shape has elements.
    #[inline(never)]
    fn empty_array<const LINES: bool>(&mut self, free: Free<'b>, shape: &[usize], pre: u8) -> Step<'b> {
        // the length of the text, from the inside out, with a comma after each item
        let size = shape.iter().enumerate().rev().try_fold(2usize, |item, (i, &n)| {
            let depth = self.depth as usize + i;
            // the line break and the indentation before an item and before the closing bracket
            let (line, end) = if LINES { (2 * depth + 3, 2 * depth + 1) } else { (0, 0) };
            item.checked_add(line + 1)?.checked_mul(n)?.checked_add(end + 2)
        });
        if size.is_none_or(|size| size > MAX_EMPTY) {
            return self.fail(Error::EmptyArray);
        }
        let (outer, n) = match shape.split_last() {
            Some((&n, outer)) => (outer, n),
            None => return self.empty(free, pre, *b"[]"),
        };
        let mut position = Position::new(outer);
        let mut free = self.open::<LINES>(free, outer.len(), pre)?;
        for _ in 0..outer.iter().product() {
            let mut c = b'[';
            for _ in 0..n {
                let pre;
                (free, pre) = self.item(free, c)?;
                free = self.empty(free, pre, *b"[]")?;
                c = b',';
            }
            free = self.next_row::<LINES>(free, &mut position, true)?;
        }
        Ok(free)
    }

    /* An element writes the comma or bracket in front of it, or, with indentation, the end of that line
     * and the beginning of its own. */

    /// `pre` and the brackets of the outer dimensions.
    #[inline(always)]
    fn open<const LINES: bool>(&mut self, free: Free<'b>, outer: usize, pre: u8) -> Step<'b> {
        if LINES {
            return self.open_lines(free, outer, pre);
        }
        Ok(token!(self.out, free, 1 + MAX_DIMENSIONS, |t| {
            *t = [b'['; 1 + MAX_DIMENSIONS];
            t[0] = pre;
            1 + outer
        }))
    }
    #[inline(never)]
    fn open_lines(&mut self, mut free: Free<'b>, outer: usize, mut pre: u8) -> Step<'b> {
        for _ in 0..outer {
            free = self.byte(free, pre)?;
            self.depth += 1;
            (free, pre) = self.item(free, b'[')?;
        }
        self.depth += 1;
        self.byte(free, pre)
    }

    /// Ends a row and begins the next one, up to its own bracket. After the last one, ends the array.
    #[inline(always)]
    fn next_row<const LINES: bool>(&mut self, free: Free<'b>, position: &mut Position, quickly: bool) -> Step<'b> {
        let ended = position.advance(quickly);
        if LINES {
            return self.next_lines(free, ended, ended != position.outer.len());
        }
        if ended == 0 && !position.outer.is_empty() {
            return Ok(token!(self.out, free, 2, |t| {
                *t = *b"],";
                2
            }));
        }
        self.next_rows(free, ended, ended != position.outer.len())
    }
    #[inline(never)]
    fn next_rows(&mut self, free: Free<'b>, ended: usize, more: bool) -> Step<'b> {
        Ok(token!(self.out, free, 2 * MAX_DIMENSIONS + 2, |t| {
            *t = [b'['; 2 * MAX_DIMENSIONS + 2];
            t[..ended + 1].fill(b']');
            if more {
                t[ended + 1] = b',';
                2 * ended + 2
            } else {
                ended + 1
            }
        }))
    }
    #[inline(never)]
    fn next_lines(&mut self, mut free: Free<'b>, ended: usize, more: bool) -> Step<'b> {
        for _ in 0..=ended {
            self.depth -= 1;
            free = self.close(free, b',', b']')?;
        }
        if more {
            let pre;
            (free, pre) = self.item(free, b',')?;
            free = self.open_lines(free, ended, pre)?;
        }
        Ok(free)
    }

    #[inline(never)]
    fn rows<T: Number64, const LINES: bool>(
        &mut self,
        free: Free<'b>,
        shape: &[usize],
        pre: u8,
        load: impl Fn(usize, &mut [T]),
    ) -> Step<'b> {
        let strict = self.flags & flag::STRICT_INTEGER != 0;
        // Two loops, one of them quicker for some numbers. Both write all numbers correctly, so that it is
        // enough to look at some of a block.
        let special = Cell::new(false);
        let row = shape.last().copied().unwrap_or(0);
        let load = |first, to: &mut [T]| special.set(T::load::<LINES>(&load, first, to, row));
        self.blocks::<_, LINES, BLOCK>(free, shape, pre, load, T::quickly::<LINES>(), |s, mut free, values, mut c| {
            if strict && !values.iter().all(|v| v.strict()) {
                return s.fail(Error::IntRange53);
            }
            if special.get() {
                return T::put_special::<_, LINES>(s, free, values, c);
            }
            // not a call of `numbers`, which makes this loop slower
            for &v in values {
                if LINES {
                    (free, c) = s.item(free, c)?;
                }
                free = token!(s.out, free, 1 + MAX_FLOAT, |t| v.put(t, c));
                c = b',';
            }
            Ok(free)
        })
    }

    /// `rows` for at most [`FEW`] integers.
    #[inline(never)]
    fn few<T: Number64, const LINES: bool>(
        &mut self,
        free: Free<'b>,
        shape: &[usize],
        pre: u8,
        load: impl Fn(usize, &mut [T]),
    ) -> Step<'b> {
        let strict = self.flags & flag::STRICT_INTEGER != 0;
        self.blocks::<_, LINES, FEW>(free, shape, pre, load, true, |s, free, values, c| {
            if strict && !values.iter().all(|v| v.strict()) {
                return s.fail(Error::IntRange53);
            }
            if T::special::<LINES>(values, values.len()) {
                return T::put_special::<_, LINES>(s, free, values, c);
            }
            s.numbers::<_, LINES>(free, values, c, T::put)
        })
    }

    /// Writes `values` with `put`, which gets the byte in front of the number; that of the first is `c`.
    #[inline(always)]
    fn numbers<T: Number64, const LINES: bool>(
        &mut self,
        mut free: Free<'b>,
        values: &[T],
        mut c: u8,
        put: impl Fn(T, &mut [u8], u8) -> usize,
    ) -> Step<'b> {
        for &v in values {
            if LINES {
                (free, c) = self.item(free, c)?;
            }
            free = token!(self.out, free, 1 + MAX_FLOAT, |t| put(v, t, c));
            c = b',';
        }
        Ok(free)
    }

    /// `write` writes some elements of one row, with the given byte in front of the first.
    #[inline(always)]
    fn blocks<T: Copy + Default, const LINES: bool, const BLOCK: usize>(
        &mut self,
        mut free: Free<'b>,
        shape: &[usize],
        pre: u8,
        load: impl Fn(usize, &mut [T]),
        quickly: bool,
        write: impl Fn(&mut Self, Free<'b>, &[T], u8) -> Step<'b>,
    ) -> Step<'b> {
        let Some((&columns, outer)) = shape.split_last() else { return Err(Fail) };
        let mut position = Position::new(outer);
        let total: usize = shape.iter().product(); // fits, see `ArrayView`
        free = self.open::<LINES>(free, outer.len(), pre)?;
        let mut block = [T::default(); BLOCK];
        let (mut first, mut left, mut c) = (0, columns, b'[');
        while first < total {
            let block = &mut block[..BLOCK.min(total - first)];
            load(first, block);
            first += block.len();
            let mut block = &*block;
            while !block.is_empty() {
                let (now, rest) = block.split_at(left.min(block.len()));
                free = write(self, free, now, c)?;
                c = b',';
                left -= now.len();
                block = rest;
                if left == 0 {
                    free = self.next_row::<LINES>(free, &mut position, quickly)?;
                    (left, c) = (columns, b'[');
                }
            }
        }
        Ok(free)
    }

    #[inline(never)]
    fn bools<const LINES: bool>(&mut self, free: Free<'b>, view: &ArrayView<H>, pre: u8) -> Step<'b> {
        let from = view.elements;
        // with indentation and the short way after a row, rows of 100 took up to 12 % longer on a Neoverse-N2
        self.blocks::<_, LINES, BLOCK>(free, view.shape, pre, |i, to| from.read(i, to), !LINES, |s, mut free, values, mut c| {
            // with indentation one by one
            let (fours, rest) = if LINES { (&[][..], values) } else { values.as_chunks::<4>() };
            for &four in fours {
                // one bit of each byte that is not 0
                let x = u32::from_le_bytes(four);
                let x = ((x & 0x7f7f_7f7f) + 0x7f7f_7f7f | x) >> 7 & 0x0101_0101;
                let &(text, len) = &BOOLS[(x.wrapping_mul(0x0102_0408) >> 24) as usize & 15];
                free = token!(s.out, free, 24, |t| {
                    *t = text;
                    t[0] = c;
                    len
                });
                c = b',';
            }
            for &v in rest {
                (free, c) = s.item(free, c)?;
                free = token!(s.out, free, 6, |t| {
                    *t = if v != 0 { *b",true " } else { *b",false" };
                    t[0] = c;
                    5 + (v == 0) as usize
                });
                c = b',';
            }
            Ok(free)
        })
    }

    #[inline(never)]
    fn moment_rows<const LINES: bool>(&mut self, free: Free<'b>, view: &ArrayView<H>, m: &Moments, pre: u8) -> Step<'b> {
        let from = view.elements;
        let load = |i, to: &mut [i64]| load::<_, _, BLOCK>(from, i, to, i64::from_ne_bytes);
        self.blocks::<_, LINES, BLOCK>(free, view.shape, pre, load, true, |s, mut free, values, mut c| {
            for &v in values {
                (free, c) = s.item(free, c)?;
                free = s.moment(free, m, v, c)?;
                c = b',';
            }
            Ok(free)
        })
    }

    pub fn moments(&self, ticks: Ticks, multiple: i32) -> Moments {
        let (end, end_len) = match self.flags & (flag::NAIVE_UTC | flag::UTC_Z) {
            flag::NAIVE_UTC => (*b"+00:00\" ", 7),
            0 | flag::UTC_Z => (*b"\"       ", 1),
            _ => (*b"Z\"      ", 2),
        };
        Moments { ticks, multiple, micros: self.flags & flag::OMIT_MICROSECONDS == 0, end, end_len }
    }

    #[inline(always)]
    pub fn moment(&mut self, free: Free<'b>, m: &Moments, v: i64, pre: u8) -> Step<'b> {
        let Some((date, time)) = m.ticks.moment(v) else {
            return self.fail(Error::Moment(v, m.ticks.unit, m.multiple));
        };
        Ok(token!(self.out, free, 1 + 20 + 7 + 8, |t| {
            t[0] = pre;
            put(t, 1, date.quoted());
            put(t, 12, time.text());
            let at = 12 + if m.micros && time.micros != 0 { 16 } else { 9 };
            put(t, at, m.end);
            at + m.end_len
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// All of them, against the definition.
    #[test]
    fn float16() {
        for bits in 0..=u16::MAX {
            let (sign, exp, frac) = (bits >> 15, (bits >> 10 & 31) as i32, (bits & 1023) as f64);
            let abs = match exp {
                0 => frac * 2f64.powi(-24),
                31 if frac == 0.0 => f64::INFINITY,
                31 => f64::NAN,
                e => (1024.0 + frac) * 2f64.powi(e - 25),
            };
            let want = if sign == 1 { -abs } else { abs } as f32;
            let got = widen(bits);
            assert!(got.is_nan() && want.is_nan() || got.to_bits() == want.to_bits(), "{bits:#x}");
        }
    }

    #[test]
    fn bools() {
        for i in 0..16usize {
            let four: [u8; 4] = core::array::from_fn(|k| (i >> k & 1) as u8 * [1, 2, 128, 255][k]);
            let x = u32::from_le_bytes(four);
            let x = ((x & 0x7f7f_7f7f) + 0x7f7f_7f7f | x) >> 7 & 0x0101_0101;
            assert_eq!((x.wrapping_mul(0x0102_0408) >> 24) as usize & 15, i);
            let want: String = four.map(|v| format!(",{}", v != 0)).concat();
            assert_eq!(&BOOLS[i].0[..BOOLS[i].1], want.as_bytes());
        }
    }
}
