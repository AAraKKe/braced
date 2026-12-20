//! Puts the point between the digits in registers, and writes when everything is known. The fastest way on x86-64.
use super::*;
use crate::Aligned;
use braced_simd::U8x16;

/// For each place of the point, where the first 17 characters come from: the digits before it, the point, the digits
/// after it. What a row takes from the digits, 0x80 takes from nowhere.
struct Row {
    from: [u8; 17],
    text: [u8; 17],
}

static ROWS: Aligned<[Row; 16]> = Aligned({
    let mut rows = [const { Row { from: [0; 17], text: [b'0'; 17] } }; 16];
    let mut point = 0;
    while point < 16 {
        let mut i = 0;
        while i < 17 {
            rows[point].from[i] = if i <= point { i } else { i - 1 } as u8;
            i += 1;
        }
        if point + 1 < 17 {
            rows[point].from[point + 1] = 0x80;
            rows[point].text[point + 1] = b'.';
        }
        point += 1;
    }
    rows
});

/// The number is D[0].D[1]D[2]... * 10^e, where D is `digits` followed by `last`. `n` of them count.
struct Digits {
    digits: U8x16,
    last: u8,
    n: usize,
    e: i32,
}

#[inline(always)]
fn digits(value: f64) -> Digits {
    let Some(d) = convert(value) else { return Digits { digits: U8x16::splat(0), last: 0, n: 1, e: 0 } };
    // If sig has only 15 digits, the last one moves up. Without a branch, as nothing tells which numbers these are.
    let last = if d.has_last { d.last as u64 & 15 } else { 0 };
    let short = (d.sig < THRESHOLD) as u64;
    let digits = U8x16::digits16(d.sig + (d.sig * 9 + last) * short);
    Digits {
        digits,
        last: (last & short.wrapping_sub(1)) as u8,
        // A branch, although nothing tells which doubles need a 17th digit: without one, the place of everything that
        // follows waits for this number, which cost AMD's processors up to 45 % in the form of `direct`.
        n: if d.has_last { 17 - short as usize } else { digits.length() },
        e: d.exp + 16 - short as i32,
    }
}

/// Writes a finite `value` at `t[at..]`, touching at most [`MAX_FLOAT`] bytes.
///
/// Everything is computed and read before the first byte is written, and `put_float` writes what comes before the
/// number after that. Where a number goes depends on the length of those before, and some processors read nothing until
/// they know where all earlier stores go: each number would wait for the conversion of the one before.
#[inline(always)]
pub fn put_f64(t: &mut [u8], at: usize, value: f64) -> usize {
    debug_assert!(t.len() >= at + MAX_FLOAT);
    let Digits { digits, last, n, e } = digits(value);
    let fixed = (-5..=15).contains(&e);
    // Place the point after D[point].
    let point = if fixed && e > 0 { e as usize & 15 } else { 0 };
    let Row { from, text } = &ROWS[point];
    let ([from0 @ .., _], [_, from1 @ ..], [text0 @ .., _], [_, text1 @ ..]) = (from, from, text, text);
    let part = |from, text| digits.lookup_high(U8x16::load(from)).or(U8x16::load(text));
    let (a, b) = (part(from0, text0), part(from1, text1));

    t[at] = b'-';
    let at = at + value.is_sign_negative() as usize;
    if fixed && e < 0 {
        return put_small(t, at, digits, last, n, (1 - e) as usize);
    }
    if let Some(out) = t[at..].first_chunk_mut::<18>() {
        if let Some(out) = out.first_chunk_mut() {
            a.store(out);
        }
        if let Some(out) = out[1..].first_chunk_mut() {
            b.store(out);
        }
        out[17] = b'0' | last;
    }
    if fixed {
        return at + 1 + n.max(point + 2); // "100.0": at least one digit after the point
    }
    put_exp(t, at + n + (n > 1) as usize, e) // a lone digit has no point: 1e+16
}

/// 0.00001234
#[cold]
#[inline(never)]
fn put_small(t: &mut [u8], at: usize, digits: U8x16, last: u8, n: usize, skip: usize) -> usize {
    put(t, at, *b"0.000000");
    let mut d = [0; 16];
    digits.or(U8x16::splat(b'0')).store(&mut d);
    put(t, at + skip, d);
    t[at + skip + 16] = b'0' | last;
    at + skip + n
}
