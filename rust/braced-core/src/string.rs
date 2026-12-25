//! JSON strings: escaping of ASCII / UTF-8 bytes and transcoding of UCS-1/2/4.
use crate::Aligned;
use crate::host::{AsciiStr, Text};
use crate::out::{Fail, Free, Memory, Out, Step, put, token};
use braced_simd::{U8x16, U16x8, U32x4};

/// Escape sequence, zero padded, with its length in the last byte. See [`escape`].
static ESCAPE: Aligned<[[u8; 8]; 36]> = Aligned({
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut t = [[0; 8]; 36];
    let mut c = 0;
    while c < 0x20 {
        t[c] = [b'\\', b'u', b'0', b'0', HEX[c >> 4], HEX[c & 15], 0, 6];
        c += 1;
    }
    let two: [(u8, u8); 7] =
        [(8, b'b'), (9, b't'), (10, b'n'), (12, b'f'), (13, b'r'), (b'"', b'"'), (b'"' + 1, b'\\')];
    let mut i = 0;
    while i < two.len() {
        t[two[i].0 as usize] = [b'\\', two[i].1, 0, 0, 0, 0, 0, 2];
        i += 1;
    }
    t
});

/// For a byte that needs one.
#[inline(always)]
fn escape(c: u8) -> [u8; 8] {
    ESCAPE[if c == b'\\' { b'"' + 1 } else { c } as usize]
}

/// `SHIFT[k..k + 16]` as lookup indices moves a vector down by `k` lanes and zeroes the top.
static SHIFT: Aligned<[u8; 32]> = Aligned({
    let mut t = [0xff; 32];
    let mut i = 0;
    while i < 16 {
        t[i] = i as u8;
        i += 1;
    }
    t
});

#[inline(always)]
pub fn shift(k: usize) -> U8x16 {
    match SHIFT.get(k..).and_then(|s| s.first_chunk()) {
        Some(s) => U8x16::load(s),
        None => U8x16::splat(0xff),
    }
}

#[inline(always)]
fn needs_escape(c: u8) -> bool {
    c < 0x20 || c == b'"' || c == b'\\'
}

/// Prefix, quote, up to 16 bytes held in `v`, quote.
#[inline(always)]
fn short<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, v: U8x16, n: usize, pre: u8) -> Step<'b> {
    Ok(token!(out, free, 19, |t| {
        let [p, q, d @ ..] = t;
        *p = pre;
        *q = b'"';
        if let Some(d) = d.first_chunk_mut() {
            v.store(d);
        }
        d[n] = b'"';
        3 + n
    }))
}

#[inline(always)]
pub fn ascii<'b, M: Memory, const INLINE: bool>(out: &mut Out<'b, M>, free: Free<'b>, s: impl AsciiStr, pre: u8) -> Step<'b> {
    let n = s.len();
    if n > 16 {
        return if INLINE { utf8_long(out, free, s.bytes(), pre) } else { utf8(out, free, s.bytes(), pre) };
    }
    // No branch on the length: the string arrives in the top lanes of one vector and is shifted
    // down. Lanes that are not part of the string are dropped from the escape mask.
    let v = s.tail16();
    let down = shift(16 - n);
    let text = v.lookup(down);
    if v.escapes().lookup(down).any() {
        return escaped(out, free, text, n, pre);
    }
    short(out, free, text, n, pre)
}

/// At most 16 bytes, and zeros behind them.
#[inline(always)]
fn gather(s: &[u8]) -> U8x16 {
    let n = s.len();
    // Two possibly overlapping reads; overlapping bytes are equal, so OR merges them.
    let v = if let (Some(a), Some(b)) = (s.first_chunk(), s.last_chunk()) {
        u64::from_le_bytes(*a) as u128 | (u64::from_le_bytes(*b) as u128) << (8 * (n - 8) & 127)
    } else if let (Some(a), Some(b)) = (s.first_chunk(), s.last_chunk()) {
        u32::from_le_bytes(*a) as u128 | (u32::from_le_bytes(*b) as u128) << (8 * (n - 4))
    } else {
        s.iter().rev().fold(0, |v, &b| v << 8 | b as u128)
    };
    U8x16::from_halves(v as u64, (v >> 64) as u64)
}

/// Any length; the bytes are ASCII or UTF-8.
#[inline(never)]
pub fn utf8<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, s: &[u8], pre: u8) -> Step<'b> {
    let n = s.len();
    if n > 16 {
        return utf8_long(out, free, s, pre);
    }
    let v = gather(s);
    let ours = u64::MAX.checked_shr(64 - 4 * n as u32).unwrap_or(0);
    if v.escapes().nibbles() & ours != 0 {
        return escaped(out, free, v, n, pre);
    }
    short(out, free, v, n, pre)
}

/// More than 16 bytes. Copies and checks in one pass; [`escaped_tail`] takes over at the first escape.
#[inline(always)]
fn utf8_long<'b, M: Memory>(out: &mut Out<'b, M>, mut free: Free<'b>, s: &[u8], pre: u8) -> Step<'b> {
    let n = s.len();
    let size = n.checked_add(3).ok_or(Fail)?;
    if free.len() < size {
        free = out.grow(free, size)?;
    }
    let [p, q, d @ .., end] = &mut free[..size] else { return Err(Fail) };
    *p = pre;
    *q = b'"';
    *end = b'"';
    let clean = copy_clean(d, s);
    match s.last_chunk() {
        Some(last) if clean < n && n <= 32 => match s.first_chunk() {
            Some(first) => escaped_two(out, &mut free[2..], first, last, n),
            None => Err(Fail),
        },
        Some(last) if clean < n => escaped_tail(out, &mut free[2 + clean..], &s[clean..], last),
        _ => Ok(&mut free[size..]),
    }
}

/// Copies `N` bytes (a multiple of 16); the result has 0xff where something needs escaping, in an
/// unspecified order of lanes.
#[inline(always)]
fn copy<const N: usize>(d: &mut [u8; N], s: &[u8; N]) -> U8x16 {
    let mut bad = U8x16::splat(0);
    for (d, s) in d.as_chunks_mut().0.iter_mut().zip(s.as_chunks().0) {
        let v = U8x16::load(s);
        v.store(d);
        bad = bad.or(v.escapes());
    }
    bad
}

/// Copies the first and the last `N` bytes.
#[inline(always)]
fn copy_ends<const N: usize>(d: &mut [u8], s: &[u8]) -> Option<bool> {
    let a = copy::<N>(d.first_chunk_mut()?, s.first_chunk()?);
    let b = copy::<N>(d.last_chunk_mut()?, s.last_chunk()?);
    Some(!a.or(b).any())
}

/// The first escape in the first and the last 32 bytes, which together are all of `s`.
#[inline(always)]
fn find_in_ends(s: &[u8]) -> usize {
    let (Some(a), Some(b)) = (s.first_chunk::<32>(), s.last_chunk::<32>()) else { return 0 };
    (mask(a) | mask(b) << (s.len() - 32 & 63)).trailing_zeros() as usize
}

/// One bit for each of up to 64 bytes: whether it needs an escape.
#[inline(always)]
fn mask(s: &[u8]) -> u64 {
    s.as_chunks().0.iter().rev().fold(0, |m, s| m << 16 | U8x16::load(s).escapes().bits() as u64)
}

/// Copies `s` to `d` (same length, more than 16) and returns how many bytes are known to need no escape:
/// all, or those before the first that does, or 0. What is in the rest of `d` is arbitrary.
#[inline(always)]
fn copy_clean(d: &mut [u8], s: &[u8]) -> usize {
    let n = s.len();
    if n <= 32 {
        // Not worth a search: at most one of two blocks would be saved.
        return if copy_ends::<16>(d, s) == Some(true) { n } else { 0 };
    }
    if n <= 64 {
        return if copy_ends::<32>(d, s) == Some(true) { n } else { find_in_ends(s) };
    }
    let mut done = 0;
    for (d, s) in d.as_chunks_mut::<64>().0.iter_mut().zip(s.as_chunks().0) {
        if copy(d, s).any() {
            return done + mask(s).trailing_zeros() as usize;
        }
        done += 64;
    }
    let (Some(d), Some(s)) = (d.last_chunk_mut::<64>(), s.last_chunk()) else { return done };
    if copy(d, s).any() { n - 64 + mask(s).trailing_zeros() as usize } else { n }
}

/// A string of `n <= 16` bytes, in `v`, with escapes.
#[cold] // Most strings are clean, so those get the straight path in the loops that call this.
#[inline(never)]
fn escaped<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, v: U8x16, n: usize, pre: u8) -> Step<'b> {
    Ok(token!(out, free, 2 + ESCAPED + 1, |t| {
        let [p, q, t @ ..] = t;
        *p = pre;
        *q = b'"';
        let end = t.first_chunk_mut().map_or(0, |d| escape_block(d, v, n, v.escapes().bits()));
        t[end] = b'"';
        end + 3
    }))
}

/// Copies whole blocks of 16 bytes up to the first one that needs an escape, and returns their length.
#[inline(always)]
fn copy_blocks(d: &mut [u8], s: &[u8]) -> usize {
    let mut done = 0;
    for (d, s) in d.as_chunks_mut().0.iter_mut().zip(s.as_chunks().0) {
        if copy::<64>(d, s).any() {
            break;
        }
        done += 64;
    }
    for (d, s) in d[done..].as_chunks_mut().0.iter_mut().zip(s[done..].as_chunks().0) {
        if copy::<16>(d, s).any() {
            break;
        }
        done += 16;
    }
    done
}

/// Writes `s`, the end of a string of more than 16 bytes, and the closing quote. `last` are the last bytes
/// of that string.
///
/// It goes from block to block of 16 bytes, not from escape to escape: with that, the next load would have to
/// wait for the search of the escape, which takes longer than all the rest.
#[inline(never)]
fn escaped_tail<'b, M: Memory>(out: &mut Out<'b, M>, mut free: Free<'b>, mut s: &[u8], last: &[u8; 16]) -> Step<'b> {
    while let Some((b, rest)) = s.split_first_chunk() {
        let v = U8x16::load(b);
        let bad = v.escapes().bits();
        if bad != 0 {
            free = token!(out, free, ESCAPED, |t| escape_block(t, v, 16, bad));
            s = rest;
            continue;
        }
        // Clean text needs no more space than it has itself.
        if free.len() < s.len() {
            free = out.grow(free, s.len())?;
        }
        let Some((d, after)) = free.split_first_chunk_mut() else { return Err(Fail) };
        v.store(d);
        let clean = copy_blocks(after, rest);
        (free, s) = (&mut after[clean..], &rest[clean..]);
    }
    let n = s.len();
    let v = U8x16::load(last).lookup(shift(16 - n));
    Ok(token!(out, free, ESCAPED + 1, |t| {
        let end = t.first_chunk_mut().map_or(0, |d| escape_rest(d, v, n));
        t[end] = b'"';
        end + 1
    }))
}

/// The same for a whole string of 17 to 32 bytes.
#[inline(never)]
fn escaped_two<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, first: &[u8; 16], last: &[u8; 16], n: usize) -> Step<'b> {
    Ok(token!(out, free, 2 * ESCAPED + 1, |t| {
        let v = U8x16::load(first);
        let mut end = t.first_chunk_mut().map_or(0, |d| escape_block(d, v, 16, v.escapes().bits()));
        let v = U8x16::load(last).lookup(shift(32 - n & 15));
        end += t[end..].first_chunk_mut().map_or(0, |d| escape_rest(d, v, n - 16));
        t[end] = b'"';
        end + 1
    }))
}

/// The last bytes of a string that has escapes. Usually there are none in them, so that is worth a branch.
#[inline(always)]
fn escape_rest(t: &mut [u8; ESCAPED], v: U8x16, n: usize) -> usize {
    let bad = v.escapes().bits() & ((1u32 << n) - 1) as u16;
    if bad != 0 {
        return escape_block(t, v, n, bad);
    }
    if let Some(d) = t.first_chunk_mut() {
        v.store(d);
    }
    n
}

/// 16 escapes of 6 bytes, plus the slack of the last store.
const ESCAPED: usize = 16 * 6 + 16;

/// The first `n` of the 16 bytes in `v`, with escapes. `bad` are the bits of those that need one.
///
/// Where the escapes are cannot be predicted, so there is no branch on it.
#[inline(always)]
fn escape_block(t: &mut [u8; ESCAPED], v: U8x16, n: usize, bad: u16) -> usize {
    let ours = ((1u32 << n) - 1) as u16;
    let bad = bad & ours;
    // What comes after the backslash, or the byte itself. The low lanes give the index only for control characters.
    let letters = U8x16::load(&LETTERS.0).lookup_or(v, v);
    if letters.controls().bits() & ours != 0 {
        return escape_each(t, v, n, bad);
    }
    let backslashes = u64::from_le_bytes([b'\\'; 8]);
    let [low, high] = bad.to_le_bytes();
    let at = pack::<4>(t, 0, U8x16::from_halves(letters.low_half(), backslashes), &SPREAD, low);
    pack::<4>(t, at, U8x16::from_halves(letters.high_half(), backslashes), &SPREAD, high) + n - 16
}

/// The letter of the escapes with two characters. 0 for what has none.
static LETTERS: Aligned<[u8; 16]> = Aligned(*b"\0\0\0\0\0\0\0\0btn\0fr\0\0");

/// For [`pack`]: four lanes, with lane 8 in front of those whose bit is set in the code.
static SPREAD: Aligned<PackTable> = Aligned({
    let mut t = [([0xff; 8], 0); 16];
    let mut code = 0;
    while code < 16 {
        let (mut lane, mut at) = (0, 0);
        while lane < 4 {
            if code >> lane & 1 != 0 {
                t[code].0[at] = 8;
                at += 1;
            }
            t[code].0[at] = lane;
            at += 1;
            lane += 1;
        }
        t[code].1 = at as u8;
        code += 1;
    }
    t
});

/// One escape after the other, of any kind. `bad` has the bits of the bytes that need one.
#[cold]
#[inline(never)]
fn escape_each(t: &mut [u8; ESCAPED], v: U8x16, n: usize, mut bad: u16) -> usize {
    let mut b = [0; 16];
    v.store(&mut b);
    let (mut at, mut done) = (0, 0);
    loop {
        if let Some(d) = t[at..].first_chunk_mut() {
            v.lookup(shift(done)).store(d);
        }
        if bad == 0 {
            return at + n - done;
        }
        let pos = bad.trailing_zeros() as usize;
        let e = escape(b[pos & 15]);
        at += pos - done;
        put(t, at, e);
        at += (e[7] & 7) as usize;
        done = pos + 1;
        bad &= bad - 1;
    }
}

/// One byte or its escape sequence at `t[at..]`; touches 8 bytes at most.
#[inline(always)]
fn put_ascii(t: &mut [u8], at: usize, c: u8) -> usize {
    if needs_escape(c) {
        let e = escape(c);
        put(t, at, e);
        at + (e[7] & 7) as usize
    } else {
        t[at] = c;
        at + 1
    }
}

/* ---- transcoding ----
 *
 * One vector of units at a time. Each unit is encoded in a fixed-width lane; a byte shuffle,
 * looked up by the lengths, then closes the gaps. Port of csrc/dumps/str_encode.h. */

/// Shuffles for half a vector of lanes of `LANE` bytes, by a code that gives the length of each,
/// and the total length in the last column. `BITS` is the width of a length in the code.
const fn pack_table<const LANE: usize, const BITS: u32, const RIGHT: bool>() -> PackTable {
    let mut t = [([0xff; 8], 0); 16];
    let mut code = 0;
    while code < 16 {
        let (mut lane, mut at) = (0, 0);
        while lane < 8 / LANE {
            let len = 1 + (code >> (lane as u32 * BITS) & ((1 << BITS) - 1));
            let first = lane * LANE + if RIGHT { LANE - len } else { 0 };
            let mut i = 0;
            while i < len {
                t[code].0[at] = (first + i) as u8;
                at += 1;
                i += 1;
            }
            lane += 1;
        }
        t[code].1 = at as u8;
        code += 1;
    }
    t
}
type PackTable = [([u8; 8], u8); 16];
static PACK2: Aligned<PackTable> = Aligned(pack_table::<2, 1, false>());
static PACK4: Aligned<PackTable> = Aligned(pack_table::<4, 2, true>());

/// Writes the used bytes of the lanes of `v` at `t[at..]`; touches 16 bytes. The entry for the upper half of
/// the code is meant for lanes that are `UPPER` higher.
#[inline(always)]
fn pack<const UPPER: u8>(t: &mut [u8], at: usize, v: U8x16, table: &PackTable, code: u8) -> usize {
    let ((low, n), (high, m)) = (table[code as usize & 15], table[code as usize >> 4]);
    let high = u64::from_le_bytes(high) | u64::from_le_bytes([UPPER; 8]);
    let v = v.lookup(U8x16::from_halves(u64::from_le_bytes(low), high));
    put(t, at, v.low_half().to_le_bytes());
    let at = at + n as usize;
    put(t, at, v.high_half().to_le_bytes());
    at + m as usize
}
/// Eight units < 0x800, none special.
#[inline(always)]
fn pack_u16(t: &mut [u8], at: usize, v: U16x8) -> usize {
    let (v, code) = v.utf8_1_2();
    pack::<8>(t, at, v, &PACK2, code)
}
/// Four code points, none special.
#[inline(always)]
fn pack_u32(t: &mut [u8], at: usize, v: U32x4) -> usize {
    let (v, code) = v.utf8_1_4();
    pack::<8>(t, at, v, &PACK4, code)
}

/// One character; touches 8 bytes at most. `None`: a surrogate.
#[inline(always)]
fn put_char<const ESCAPE: bool>(t: &mut [u8], at: usize, c: u32) -> Option<usize> {
    let low = |s: u32| 0x80 | (c >> s & 0x3f) as u8;
    Some(match c {
        0..0x80 if ESCAPE => put_ascii(t, at, c as u8),
        0..0x80 => {
            t[at] = c as u8;
            at + 1
        }
        0x80..0x800 => {
            put(t, at, [0xc0 | (c >> 6) as u8, low(0)]);
            at + 2
        }
        0xd800..0xe000 => return None,
        0x800..0x10000 => {
            put(t, at, [0xe0 | (c >> 12) as u8, low(6), low(0)]);
            at + 3
        }
        _ => {
            put(t, at, [0xf0 | (c >> 18) as u8, low(12), low(6), low(0)]);
            at + 4
        }
    })
}

/// Room for one vector of units: 16 escapes of 6 bytes, plus the slack of the last store.
const BLOCK: usize = 16 * 6 + 16;

/// Units of a PEP 393 string.
pub trait Unit: Copy + Into<u32> {
    /// Units per vector.
    const N: usize;
    /// Encodes `s[at..]`, at most `N` units of it, and returns the length. `None` if one of them
    /// has to be escaped or is a surrogate, or if the string is shorter than a vector.
    ///
    /// A tail shorter than a vector is taken from the last full vector of the string: its units
    /// move to the front and `'a'`s fill the rest, whose one byte each is then not counted.
    fn fast(s: &[Self], at: usize, t: &mut [u8; BLOCK]) -> Option<usize>;
}
impl Unit for u8 {
    const N: usize = 16;
    #[inline(always)]
    fn fast(s: &[u8], at: usize, t: &mut [u8; BLOCK]) -> Option<usize> {
        let (v, fill) = match s.get(at..)?.first_chunk() {
            Some(b) => (U8x16::load(b), 0),
            None => {
                let fill = 16 - (s.len() - at);
                (U8x16::load(s.last_chunk()?).lookup_or(shift(fill), U8x16::splat(b'a')), fill)
            }
        };
        if v.escapes().any() {
            return None;
        }
        if !v.high().any() {
            v.store(t.first_chunk_mut()?);
            return Some(16 - fill);
        }
        let (a, b) = v.widen();
        let n = pack_u16(t, 0, a);
        Some(pack_u16(t, n, b) - fill)
    }
}
impl Unit for u16 {
    const N: usize = 8;
    #[inline(always)]
    fn fast(s: &[u16], at: usize, t: &mut [u8; BLOCK]) -> Option<usize> {
        let (v, fill) = match s.get(at..)?.first_chunk() {
            Some(b) => (U16x8::load(b), 0),
            None => {
                let fill = 8 - (s.len() - at);
                let a = U8x16::from_halves(0x0061_0061_0061_0061, 0x0061_0061_0061_0061);
                let v = U16x8::load(s.last_chunk()?).to_bytes().lookup_or(shift(2 * fill), a);
                (U16x8::from_bytes(v), fill)
            }
        };
        let narrow = v.max() < 0x800;
        let wide = !narrow && v.min() >= 0x800;
        if !wide && v.any_escape() || !narrow && v.any_surrogate() {
            return None;
        }
        let n = if narrow {
            pack_u16(t, 0, v)
        } else if wide {
            v.utf8_3(t.first_chunk_mut()?);
            24
        } else {
            let (a, b) = v.widen();
            let n = pack_u32(t, 0, a);
            pack_u32(t, n, b)
        };
        Some(n - fill)
    }
}
impl Unit for u32 {
    const N: usize = 4;
    #[inline(always)]
    fn fast(s: &[u32], at: usize, t: &mut [u8; BLOCK]) -> Option<usize> {
        let v = U32x4::load(s.get(at..)?.first_chunk()?);
        (!v.any_special()).then(|| pack_u32(t, 0, v))
    }
}

/// `Ok(None)`: the string contains a surrogate.
#[inline(never)]
pub fn transcode<'b, M: Memory, U: Unit>(
    out: &mut Out<'b, M>,
    free: Free<'b>,
    s: &[U],
    pre: u8,
) -> Result<Option<Free<'b>>, Fail> {
    let mut free = token!(out, free, 2, |t| {
        *t = [pre, b'"'];
        2
    });
    let (mut at, mut surrogate) = (0, false);
    while at < s.len() {
        let end = s.len().min(at + U::N);
        free = token!(out, free, BLOCK, |t| match U::fast(s, at, t) {
            Some(n) => n,
            None => slow(t, &s[at..end], &mut surrogate),
        });
        at = end;
    }
    free = token!(out, free, 1, |t| {
        *t = [b'"'];
        1
    });
    Ok(if surrogate { None } else { Some(free) })
}

/// One vector of units, with escapes.
#[inline(always)]
fn slow<U: Unit>(t: &mut [u8; BLOCK], units: &[U], surrogate: &mut bool) -> usize {
    let mut chars = [0; 16];
    for (c, &u) in chars.iter_mut().zip(units) {
        *c = u.into();
    }
    slow_chars(t, &chars[..units.len().min(16)], surrogate)
}

#[inline(never)]
fn slow_chars(t: &mut [u8; BLOCK], chars: &[u32], surrogate: &mut bool) -> usize {
    let mut at = 0;
    for &c in chars {
        match put_char::<true>(t, at, c) {
            Some(n) => at = n,
            None => *surrogate = true,
        }
    }
    at
}

/// Appends the UTF-8 form. `Ok(false)`: the string contains a surrogate.
#[inline(never)]
pub fn append(d: &mut Vec<u8>, s: Text) -> Result<bool, Fail> {
    let unit = |i| match s {
        Text::Utf8(_) => None, // has no need for this
        Text::Ucs1(s) => s.get(i).map(|&c| c as u32),
        Text::Ucs2(s) => s.get(i).map(|&c| c as u32),
        Text::Ucs4(s) => s.get(i).copied(),
    };
    let mut i = 0;
    while let Some(c) = unit(i) {
        let mut t = [0; 8];
        let Some(n) = put_char::<false>(&mut t, 0, c) else { return Ok(false) };
        d.try_reserve(n).map_err(|_| Fail)?;
        d.extend_from_slice(&t[..n]);
        i += 1;
    }
    Ok(true)
}

pub fn raw_bytes<'b, M: Memory>(out: &mut Out<'b, M>, mut free: Free<'b>, s: &[u8]) -> Step<'b> {
    if free.len() < s.len() {
        free = out.grow(free, s.len())?;
    }
    let (d, rest) = free.split_at_mut_checked(s.len()).ok_or(Fail)?;
    d.copy_from_slice(s);
    Ok(rest)
}
