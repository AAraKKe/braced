//! Writes the digits to the output and the point over them. The fastest way on Arm.
use super::*;
use crate::Aligned;
use braced_simd::U8x16;

/// `(digits ++ tail)[i..i + 16]`, where `tail` repeats its second lane for ever. `i <= 17`
#[inline(always)]
fn from(digits: U8x16, tail: U8x16, i: usize) -> U8x16 {
    static LANES: Aligned<[u8; 33]> = Aligned({
        let mut t = [17; 33];
        let mut i = 0;
        while i < 17 {
            t[i] = i as u8;
            i += 1;
        }
        t
    });
    match LANES.get(i..).and_then(|l| l.first_chunk()) {
        Some(lanes) => digits.lookup2(tail, U8x16::load(lanes)),
        None => tail,
    }
}

/// Writes a finite `value` at `t[at..]`, touching at most [`MAX_FLOAT`] bytes.
#[inline(always)]
pub fn put_f64(t: &mut [u8], at: usize, value: f64) -> usize {
    t[at] = b'-';
    let at = at + value.is_sign_negative() as usize;
    let Some(d) = convert(value) else {
        put(t, at, *b"0.0");
        return at + 3;
    };

    // The number is D[0].D[1]D[2]... * 10^e, where D is the 16 digits of sig without the leading
    // zero (if sig has only 15), followed by the last digit.
    let lead = (d.sig < THRESHOLD) as usize;
    let e = d.exp + 16 - lead as i32;
    let last = if d.has_last { d.last as u64 & 15 } else { 0 };
    let digits = U8x16::digits16(d.sig);
    let trailing = (digits.nonzero().nibbles() | 1).leading_zeros() as usize >> 2;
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
