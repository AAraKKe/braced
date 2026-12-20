//! Shortest round-trip formatting of doubles.
//!
//! The binary-to-decimal step is derived from zmij 1.0.23 (MIT, David Tolnay, after Victor
//! Zverovich; see THIRD-PARTY-NOTICES.md), based on Schubfach. Unlike that crate it has no unchecked table lookups and no raw
//! pointer writes. Output: fixed notation for decimal exponents -5..=15 ("0.00001", "100.0"),
//! otherwise "1.5e+16" / "1e-7".
use crate::int::put1_3;
use crate::out::put;
use crate::Aligned;
use braced_simd::U8x16;
use braced_tables::POW10;

/// Sign, then the digit stores: 16 bytes from up to 15 + 2 on (the longest output is 24).
pub const MAX_FLOAT: usize = 1 + 33;

const POW10_MIN: i32 = -293;
const EXTRA: u32 = 6;
const EXP_OFFSET: i32 = 1075;
const EXP_OFFSET_F32: i32 = 150;
const THRESHOLD: u64 = 1_000_000_000_000_000; // 10^15

struct Decimal {
    sig: u64, // 15 or 16 digits
    exp: i32, // decimal exponent of the digit after `sig`
    last: u32,
    has_last: bool,
}

#[inline(always)]
fn mul(a: u64, b: u64) -> (u64, u64) {
    let r = a as u128 * b as u128;
    ((r >> 64) as u64, r as u64)
}

#[inline(always)]
fn mul10_hi(x: u64, c: u64) -> u32 {
    ((x as u128 * 10 + c as u128) >> 64) as u32
}

impl Decimal {
    /// The cold paths return their result in two registers; a struct return through memory would
    /// force the hot path to keep its result in memory as well.
    fn pack(self) -> (u64, u64) {
        (self.sig, self.exp as u32 as u64 | (self.last as u64) << 32 | (self.has_last as u64) << 40)
    }
    #[inline(always)]
    fn unpack((sig, x): (u64, u64)) -> Self {
        Decimal { sig, exp: x as i32, last: (x >> 32) as u32 & 15, has_last: x >> 40 != 0 }
    }
}

/// Upper 128 of the 192-bit product.
#[inline(always)]
fn scale(pow: &[u64; 2], x: u64) -> (u64, u64) {
    let (hi, lo) = mul(pow[0], x);
    let (carry, _) = mul(pow[1], x);
    let (lo, c) = lo.overflowing_add(carry);
    (hi + c as u64, lo)
}

#[inline(always)]
fn pow10(dec_exp: i32) -> &'static [u64; 2] {
    &POW10[(-dec_exp - 1 - POW10_MIN) as usize]
}

/// Moves the point of a significand scaled by 10^-dec_exp to bit 64 + EXTRA.
#[inline(always)]
fn shift(bin_exp: i32, dec_exp: i32) -> u32 {
    (bin_exp + ((-(dec_exp + 1) * 217_707) >> 16) + 1 + EXTRA as i32) as u32 & 63
}

/// Powers of two: the lower half of the rounding interval is half as wide.
#[cold]
#[inline(never)]
fn decimal_irregular(sig: u64, raw_exp: i32) -> (u64, u64) {
    let bin_exp = raw_exp - EXP_OFFSET;
    let dec_exp = (bin_exp * 315_653 - 131_072) >> 20;
    let shift = shift(bin_exp, dec_exp);
    let pow = pow10(dec_exp);
    let (hi, lo) = scale(pow, sig << shift);
    let frac = hi << (64 - EXTRA) | lo >> EXTRA;
    let half_ulp = pow[0] >> (EXTRA + 1 - shift);
    let up = half_ulp > u64::MAX - frac;
    let down = half_ulp >> 1 > frac;
    let digit = mul10_hi(frac, (1 << 63) - 1);
    let low = mul10_hi(frac.wrapping_sub(half_ulp >> 1), u64::MAX);
    Decimal { sig: (hi >> EXTRA) + up as u64, exp: dec_exp, last: digit.max(low), has_last: !(up | down) }.pack()
}

#[inline(always)]
fn decimal(sig: u64, raw_exp: i32) -> Decimal {
    let bin_exp = raw_exp - EXP_OFFSET;
    let dec_exp = (bin_exp * 78_913) >> 18;
    let shift = shift(bin_exp, dec_exp);
    let pow = pow10(dec_exp);
    let (hi, lo) = scale(pow, sig << shift);
    let frac = hi << (64 - EXTRA) | lo >> EXTRA;
    let half_ulp = (pow[0] >> (EXTRA + 1 - shift)) + (1 - (sig & 1));
    let up = frac.checked_add(half_ulp).is_none();
    let down = half_ulp > frac;
    let mut digit = mul10_hi(frac, (1 << 63) + 6);
    if frac == 1 << 62 {
        digit = 2; // round 2.5 to 2
    }
    Decimal { sig: (hi >> EXTRA) + up as u64, exp: dec_exp, last: digit, has_last: !(up | down) }
}

#[cold]
#[inline(never)]
fn decimal_subnormal(sig: u64) -> (u64, u64) {
    let mut d = decimal(sig, 1);
    let mut s = d.sig * 10 + if d.has_last { d.last as u64 } else { 0 };
    while s < THRESHOLD {
        s *= 10;
        d.exp -= 1;
    }
    let last = (s % 10) as u32;
    Decimal { sig: s / 10, exp: d.exp, last, has_last: last != 0 }.pack()
}

/// `i`, at most 17, at position `i`
static LANES: Aligned<[u8; 33]> = Aligned({
    let mut t = [17; 33];
    let mut i = 0;
    while i < 17 {
        t[i] = i as u8;
        i += 1;
    }
    t
});

/// `(digits ++ tail)[i..i + 16]`, where `tail` repeats its second lane for ever. `i <= 17`
#[inline(always)]
fn from(digits: U8x16, tail: U8x16, i: usize) -> U8x16 {
    match LANES.get(i..).and_then(|l| l.first_chunk()) {
        Some(lanes) => digits.lookup2(tail, U8x16::load(lanes)),
        None => tail,
    }
}

/// Writes a finite `value` at `t[at..]`, touching at most [`MAX_FLOAT`] bytes.
#[inline(always)]
pub fn put_f64(t: &mut [u8], at: usize, value: f64) -> usize {
    let bits = value.to_bits();
    let sig = bits & 0x000f_ffff_ffff_ffff;
    let raw_exp = (bits >> 52 & 0x7ff) as i32;
    t[at] = b'-';
    let at = at + (bits >> 63) as usize;

    let d = if raw_exp != 0 && sig != 0 {
        decimal(sig | 1 << 52, raw_exp)
    } else if raw_exp != 0 {
        Decimal::unpack(decimal_irregular(1 << 52, raw_exp))
    } else if sig == 0 {
        put(t, at, *b"0.0");
        return at + 3;
    } else {
        Decimal::unpack(decimal_subnormal(sig))
    };

    // The number is D[0].D[1]D[2]... * 10^e, where D is the 16 digits of sig without the leading
    // zero (if sig has only 15), followed by the last digit.
    let lead = (d.sig < THRESHOLD) as usize;
    let e = d.exp + 16 - lead as i32;
    let last = if d.has_last { d.last as u64 & 15 } else { 0 };
    let digits = U8x16::digits16(d.sig);
    let trailing = (digits.nonzero().nibbles() | 1).leading_zeros() as usize >> 2;
    // A branch, although nothing tells which doubles need a 17th digit: without one, AMD's processors take up to
    // 45 % longer, because the place of everything that follows then waits for this number.
    let n = if d.has_last { 17 } else { 16 - trailing } - lead;
    let digits = digits.or(U8x16::splat(b'0'));

    let fixed = (-5..=15).contains(&e);
    if fixed && e < 0 {
        return put_small(t, at, digits, b'0' + last as u8, n, lead, (1 - e) as usize);
    }
    // Place the point after D[point].
    let point = if fixed { e as usize & 15 } else { 0 };
    // D[16], then zeros
    let tail = U8x16::from_halves(0x3030_3030_3030_3030 | last, 0x3030_3030_3030_3030);
    if let Some(d) = t[at..].first_chunk_mut() {
        from(digits, tail, lead).store(d);
    }
    if let Some([p, d @ ..]) = t[at + 1 + point..].first_chunk_mut::<17>() {
        *p = b'.';
        from(digits, tail, lead + 1 + point).store(d);
    }
    if fixed {
        return at + 1 + n.max(point + 2); // "100.0": at least one digit after the point
    }
    put_exp(t, at + n + (n > 1) as usize, e) // a lone digit has no point: 1e+16
}

/// "e+16", "e-7"
#[inline(never)]
fn put_exp(t: &mut [u8], at: usize, e: i32) -> usize {
    put(t, at, [b'e', if e < 0 { b'-' } else { b'+' }]);
    put1_3(t, at + 2, e.unsigned_abs()).unwrap_or(at)
}

/// 0.00001234
#[cold]
#[inline(never)]
fn put_small(t: &mut [u8], at: usize, digits: U8x16, last: u8, n: usize, lead: usize, skip: usize) -> usize {
    put(t, at, *b"0.000000");
    let start = at + skip - lead;
    let mut d = [0; 16];
    digits.store(&mut d);
    put(t, start, d);
    t[start + 16] = last;
    t[at + 1] = b'.'; // D's leading zero may have covered it
    at + skip + n
}

/// As [`decimal`]: `sig` has 6 to 8 digits. One power of ten of 64 bits, rounded up, is enough: the tests
/// compare every `f32`.
#[inline(always)]
fn decimal_f32(sig: u32, raw_exp: i32) -> Decimal {
    let bin_exp = raw_exp - EXP_OFFSET_F32;
    let dec_exp = (bin_exp * 78_913) >> 18;
    let shift = shift(bin_exp, dec_exp);
    let pow = pow10_up(dec_exp);
    let (hi, lo) = mul(pow, (sig as u64) << shift);
    let frac = hi << (64 - EXTRA) | lo >> EXTRA;
    // `pow` is too large by less than 1, and so are the fraction and the ends of the interval by less than
    // ERROR. An end that is closer than this to an integer is the integer, which belongs to the interval if
    // `sig` is even.
    const ERROR: u64 = 1 << 25;
    let half_ulp = (pow >> (EXTRA + 1 - shift)) + if sig & 1 == 0 { ERROR } else { 0 };
    let up = frac.checked_add(half_ulp - ERROR).is_none();
    let down = half_ulp > frac;
    // Ties go to the even digit. There `pow` is exact.
    let digit = if frac == 1 << 62 { 2 } else { mul10_hi(frac, 1 << 63) };
    Decimal { sig: (hi >> EXTRA) + up as u64, exp: dec_exp, last: digit, has_last: !(up | down) }
}

/// The upper 64 bits, rounded up.
#[inline(always)]
fn pow10_up(dec_exp: i32) -> u64 {
    let [hi, lo] = *pow10(dec_exp);
    hi + (lo != 0) as u64
}

/// Powers of two, whose lower neighbour is half as far away as the upper one, and subnormal numbers:
/// `c * 2^q`. Schubfach (Raffaello Giulietti, "The Schubfach way to render doubles").
#[cold]
#[inline(never)]
fn decimal_f32_rare(c: u32, q: i32, closer: bool) -> (u64, u64) {
    let k = (q * 1_262_611 - if closer { 524_031 } else { 0 }) >> 22; // floor(log10) of the width
    let h = q + ((-k * 1_741_647) >> 19) + 1;
    let pow = pow10_up(k - 1);
    // pow * x / 2^64, whose lowest bit also tells whether there is a fraction
    let round_to_odd = |x: u32| {
        let (hi, lo) = mul(pow, (x as u64) << (h & 31));
        hi as u32 | (lo >> 32 > 1) as u32
    };
    let odd = c & 1; // the ends of the interval belong to it if `c` is even
    let low = round_to_odd(4 * c - 2 + closer as u32) + odd;
    let mid = round_to_odd(4 * c);
    let high = round_to_odd(4 * c + 2) - odd;

    let s = mid / 4;
    let (down, up) = (low <= 4 * s, 4 * s + 4 <= high);
    let nearest = (mid > 4 * s + 2) | (mid == 4 * s + 2) & (s & 1 != 0);
    let long = s + ((down != up) & up | (down == up) & nearest) as u32;
    // one digit less, if exactly one of the neighbours is in the interval
    let s10 = s / 10;
    let (down, up) = (low <= 40 * s10, 40 * s10 + 40 <= high);
    let short = (s >= 10) & (down != up);
    let (mut digits, mut exp) = if short { (s10 + up as u32, k + 1) } else { (long, k) };
    while digits < 100_000_000 {
        digits *= 10;
        exp -= 1;
    }
    let last = digits % 10;
    Decimal { sig: (digits / 10) as u64, exp, last, has_last: last != 0 }.pack()
}

/// Where the characters of a `f32` come from, for each `lead` and each place of the point: lanes 0..9 are the digits,
/// 14 a zero and 15 the point. The longest number without an exponent has 15 characters, 1000000000000.0.
static ROWS_F32: Aligned<[[u8; 16]; 64]> = Aligned({
    let mut rows = [[0; 16]; 64];
    let mut r = 0;
    while r < 64 {
        let (lead, point) = (r >> 4, r & 15);
        let mut i = 0;
        while i < 16 {
            let digit = if i <= point { lead + i } else { lead + i - 1 };
            rows[r][i] = if i == point + 1 { 15 } else if digit < 9 { digit as u8 } else { 14 };
            i += 1;
        }
        r += 1;
    }
    rows
});

/// Writes a finite `value` at `t[at..]`, touching at most [`MAX_FLOAT`] bytes. Like orjson, with fixed
/// notation for decimal exponents -6..=12.
#[inline(always)]
pub fn put_f32(t: &mut [u8], at: usize, value: f32) -> usize {
    let bits = value.to_bits();
    let sig = bits & 0x7f_ffff;
    let raw_exp = (bits >> 23 & 0xff) as i32;
    t[at] = b'-';
    let at = at + (bits >> 31) as usize;
    let d = if raw_exp != 0 && sig != 0 {
        decimal_f32(sig | 1 << 23, raw_exp)
    } else if raw_exp != 0 {
        Decimal::unpack(decimal_f32_rare(1 << 23, raw_exp - EXP_OFFSET_F32, raw_exp > 1))
    } else if sig == 0 {
        // not `bits << 1 == 0`: compilers make a comparison of floats of that, for which subnormal numbers are 0 if
        // other code in the process has set the processor so
        put(t, at, *b"0.0");
        return at + 3;
    } else {
        Decimal::unpack(decimal_f32_rare(sig, 1 - EXP_OFFSET_F32, false))
    };

    // As above. D is the 8 digits of sig without its up to two leading zeros, then the last digit.
    let lead = (d.sig < 10_000_000) as usize + (d.sig < 1_000_000) as usize;
    let e = d.exp + 8 - lead as i32;
    let last = if d.has_last { d.last as u64 & 15 } else { 0 };
    let digits = U8x16::digits8x2(d.sig, last * 10_000_000);
    let trailing = (digits.nonzero().nibbles() | 1).leading_zeros() as usize >> 2;
    let n = 16 - trailing - lead;
    let zeros = U8x16::splat(b'0');

    let fixed = (-6..=12).contains(&e);
    if fixed && e < 0 {
        return put_small(t, at, digits.or(zeros), b'0', n, lead, (1 - e) as usize);
    }
    let point = if fixed { e as usize & 15 } else { 0 };
    // Nothing is stored at a place that depends on the point, or the next number may have to wait for it. The last
    // seven digits are zeros, so there is a lane for the point itself.
    let chars = digits.or(U8x16::from_halves(0x3030_3030_3030_3030, 0x2e30_3030_3030_3030));
    if let Some(out) = t[at..].first_chunk_mut() {
        chars.lookup(U8x16::load(&ROWS_F32[(lead << 4 | point) & 63])).store(out);
    }
    if fixed {
        return at + 1 + n.max(point + 2);
    }
    put_exp(t, at + n + (n > 1) as usize, e)
}

#[inline(always)]
pub fn put_float(t: &mut [u8], at: usize, v: f64) -> usize {
    if v.is_finite() {
        put_f64(t, at, v)
    } else {
        t[at..at + 4].copy_from_slice(b"null");
        at + 4
    }
}

#[inline(always)]
pub fn put_float32(t: &mut [u8], at: usize, v: f32) -> usize {
    if v.is_finite() {
        put_f32(t, at, v)
    } else {
        t[at..at + 4].copy_from_slice(b"null");
        at + 4
    }
}

/// The one copy of `put_float` for where a call does not matter.
#[inline(never)]
pub fn float(t: &mut [u8; MAX_FLOAT], v: f64) -> usize {
    put_float(t, 0, v)
}
