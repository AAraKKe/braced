//! Integer formatting. All functions write at `t[at..]` and return the position after the last
//! digit; up to 24 bytes may be touched.
use crate::Aligned;
use crate::out::put;
use braced_simd::U8x16;
use braced_tables::SMALL;

pub const MAX_INT: usize = 1 + 24; // sign, 20 digits rounded up to whole 8-byte stores

/// `v < 10^8` as eight decimal digits 0..=9, most significant in the lowest byte. Derived from
/// zmij 1.0.23 (MIT, see THIRD-PARTY-NOTICES.md).
#[inline(always)]
fn bcd8(v: u32) -> u64 {
    let x = v as u64;
    let q = x.wrapping_mul(109_951_163) >> 40; // x / 10^4
    let x = q | x.wrapping_sub(q.wrapping_mul(10_000)) << 32;
    let q = x.wrapping_mul(5243) >> 19 & 0x0000_007f_0000_007f; // / 100 in each half
    let x = q | x.wrapping_sub(q.wrapping_mul(100)) << 16;
    let q = x.wrapping_mul(103) >> 10 & 0x000f_000f_000f_000f; // / 10 in each quarter
    q | x.wrapping_sub(q.wrapping_mul(10)) << 8
}

const ZEROS: u64 = 0x3030_3030_3030_3030;

#[inline(always)]
fn put8(t: &mut [u8], at: usize, v: u32) -> usize {
    put(t, at, (bcd8(v) + ZEROS).to_le_bytes());
    at + 8
}

/// `DIGITS[b] + v >> 32` is the number of digits of `v`, where `b` is its highest set bit.
/// (Lemire, "Computing the number of digits of an integer even faster")
static DIGITS: Aligned<[u64; 32]> = Aligned({
    let mut t = [0; 32];
    let mut b = 0;
    while b < 32 {
        let digits = (1u64 << b).ilog10() as u64 + 1;
        let next = 10u64.pow(digits as u32); // first value with one digit more
        t[b as usize] = if next < 1 << (b + 1) { ((digits + 1) << 32) - next } else { digits << 32 };
        b += 1;
    }
    t
});

/// `v < 10^8`: 1 to 8 digits, no leading zeros, no branches.
#[inline(always)]
fn put1_8(t: &mut [u8], at: usize, v: u32) -> usize {
    let n = ((DIGITS[((v | 1).ilog2() & 31) as usize] + v as u64) >> 32) as usize & 15;
    let x = (bcd8(v) + ZEROS) >> (64 - 8 * n & 63);
    put(t, at, x.to_le_bytes());
    at + n
}

#[inline(always)]
pub fn put1_3(t: &mut [u8], at: usize, v: u32) -> Option<usize> {
    let &d = SMALL.get(v as usize)?;
    put(t, at, d);
    Some(at + (d[3] & 3) as usize)
}

/// Both digits of `v < 100`.
#[inline(always)]
pub fn two(v: u32) -> [u8; 2] {
    let [_, a, b, _] = SMALL[100 + v as usize % 100];
    [a, b]
}

/// `v < 1000` with leading zeros.
#[inline(always)]
fn put3(t: &mut [u8], at: usize, v: u32) -> usize {
    let d = SMALL[v as usize % 1000];
    let digits = 8 * (d[3] & 3) as u32;
    // "7" moves up behind "00"
    put(t, at, ((u32::from_le_bytes(d) as u64) << (24 - digits) | 0x3030_3030 >> digits).to_le_bytes());
    at + 3
}

/// `v < 10^8`
#[inline(always)]
fn put_head(t: &mut [u8], at: usize, v: u32) -> usize {
    if let Some(at) = put1_3(t, at, v) {
        return at;
    }
    // quicker than the general way, and most integers in documents are this short
    if let Some(at) = put1_3(t, at, v / 1000) {
        return put3(t, at, v % 1000);
    }
    put1_8(t, at, v)
}

#[inline(always)]
pub fn put_u64(t: &mut [u8], at: usize, v: u64) -> usize {
    if v < 100_000_000 {
        return put_head(t, at, v as u32);
    }
    let hi = v / 100_000_000;
    let lo = (v - hi * 100_000_000) as u32;
    let at = if hi < 100_000_000 {
        put_head(t, at, hi as u32)
    } else {
        let top = hi / 100_000_000;
        let at = put1_8(t, at, top as u32);
        put8(t, at, (hi - top * 100_000_000) as u32)
    };
    put8(t, at, lo)
}

#[inline(always)]
pub fn put_i64(t: &mut [u8], at: usize, v: i64) -> usize {
    t[at] = b'-';
    let (at, abs) = (at + (v < 0) as usize, v.unsigned_abs());
    if abs < 1000 {
        return put1_3(t, at, abs as u32).unwrap_or(at);
    }
    put_u64(t, at, abs)
}

/// `put_u64` for a loop in which most numbers have 17 digits or more.
#[inline(always)]
pub fn put_u64_large(t: &mut [u8], at: usize, v: u64) -> usize {
    const E16: u64 = 10_000_000_000_000_000;
    if v < E16 {
        return put_u64(t, at, v);
    }
    let at = put1_8(t, at, (v / E16) as u32);
    let mut digits = [0; 16];
    U8x16::digits16(v % E16).or(U8x16::splat(b'0')).store(&mut digits);
    put(t, at, digits);
    at + 16
}

/// The one copy of the above for where a call does not matter.
#[inline(never)]
pub fn int(t: &mut [u8; MAX_INT], negative: bool, abs: u64) -> usize {
    t[0] = b'-';
    put_u64(t, negative as usize, abs)
}
