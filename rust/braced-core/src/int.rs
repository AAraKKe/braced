//! Integer formatting. All functions write at `t[at..]`, or at the beginning of `t` if they have no `at`, and return the
//! position after the last digit; up to 24 bytes may be touched, and the one in front of a number.
use crate::Aligned;
use crate::out::put;
use crate::string::shift;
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

/// How many digits `v` has.
#[inline(always)]
fn digits64(v: u64) -> usize {
    let n = (64 - (v | 1).leading_zeros() as usize) * 1233 >> 12; // or one more
    n + (v >= POWERS[n & 31]) as usize
}
static POWERS: Aligned<[u64; 32]> = Aligned({
    let mut t = [0; 32];
    let mut n = 1;
    while n < 20 {
        t[n] = 10u64.pow(n as u32);
        n += 1;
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

/// `v < 2000`: 1 to 4 digits, no leading zeros, no branches.
#[inline(always)]
fn put1_4(t: &mut [u8], at: usize, v: u32) -> usize {
    let thousand = v / 1000 & 1;
    let d = SMALL[v as usize % 1000];
    let digits = (d[3] & 3) as u32;
    // only behind the "1" of a thousand "7" moves up behind "00"
    let zeros = (3 - digits) * thousand;
    put(t, at, *b"1");
    let text = (u32::from_le_bytes(d) as u64) << (8 * zeros) | 0x30_3030 >> (24 - 8 * zeros);
    put(t, at + thousand as usize, text.to_le_bytes());
    at + (thousand + zeros + digits) as usize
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
    // All digits at once. On AArch64 it makes no difference. On Intel Macs large numbers gained 8 %, but short ones lost as much:
    // same instructions, but more of the jumps ended at places where these processors decode them again each time.
    if cfg!(all(target_arch = "x86_64", not(target_vendor = "apple"))) && abs >= 100_000_000 {
        return put_u64_apart(t, at, abs);
    }
    put_u64(t, at, abs)
}

/// `put_u64` for a loop in which most numbers have up to 8 digits. On x86-64 there are too few registers for the
/// constants of the longer ones as well: with them in the loop, it reads its own variables from the stack for each
/// number, however short. On AArch64 the call would cost more than it saves.
#[inline(always)]
pub fn put_u64_short(t: &mut [u8], at: usize, v: u64) -> usize {
    if !cfg!(target_arch = "x86_64") {
        return put_u64(t, at, v);
    }
    if v >= 100_000_000 {
        return put_u64_apart(t, at, v);
    }
    let v = v as u32;
    if let Some(at) = put1_3(t, at, v) {
        return at;
    }
    if let Some(at) = put1_3(t, at, v / 1000) {
        return put3(t, at, v % 1000);
    }
    // two table lookups more and not `put1_8`, which has five constants of 64 bits
    let at = put1_3(t, at, v / 1_000_000).unwrap_or(at);
    let at = put3(t, at, v / 1000);
    put3(t, at, v % 1000)
}
/// `pre` and `v` at the beginning of `t`, for the same kind of loop. What it shares with `put_i64` is not a function that gets
/// the rest as a closure: with that, numbers of 5 digits took 14 % longer on an Apple M5.
#[inline(always)]
pub fn put_i64_short(t: &mut [u8], pre: u8, v: i64) -> usize {
    let (at, abs) = put_sign(t, pre, v);
    if abs < 1000 {
        return put1_3(t, at, abs as u32).unwrap_or(at);
    }
    // not `put_u64_short`: here its lookups are no quicker, and numbers of 5 digits take up to 5 % longer with them
    if cfg!(target_arch = "x86_64") && abs >= 100_000_000 {
        return put_u64_apart(t, at, abs);
    }
    put_u64(t, at, abs)
}
/// `pre` and, if `v` is negative, a minus sign. Returns the position after them and the absolute value.
#[inline(always)]
pub fn put_sign(t: &mut [u8], pre: u8, v: i64) -> (usize, u64) {
    if cfg!(target_arch = "x86_64") {
        // Four bytes, although the last two are always overwritten: if `pre` is known, a store of two is an instruction with a
        // constant of 16 bits, and some Intel processors decode those slowly. Short numbers took up to a quarter less time
        // without it on an Intel Mac.
        put(t, 0, [pre, b'-', 0, 0]);
    } else {
        t[0] = pre;
        t[1] = b'-';
    }
    (1 + (v < 0) as usize, v.unsigned_abs())
}
#[cold]
#[inline(never)]
fn put_u64_apart(t: &mut [u8], at: usize, v: u64) -> usize {
    put_u64_large(t, at, v)
}

/// `put_u64` for a loop in which most numbers are longer than that.
#[inline(always)]
pub fn put_u64_large(t: &mut [u8], at: usize, v: u64) -> usize {
    const E8: u64 = 100_000_000;
    let zeros = U8x16::splat(b'0');
    let mut text = [0; 16];
    if v < E8 * E8 {
        if v < 1_000_000 {
            return put_head(t, at, v as u32);
        }
        // all 16 digits at once, and then without the zeros in front
        let hi = v / E8;
        let n = digits64(v);
        U8x16::digits8x2(hi, v - hi * E8).or(zeros).lookup(shift(16 - n)).store(&mut text);
        put16(t, at, text);
        return at + n;
    }
    // twice by 10^8 and not by 10^16, which would be one more constant in a loop that has many
    let hi = v / E8;
    let top = hi / E8;
    let at = put1_4(t, at, top as u32);
    U8x16::digits8x2(hi - top * E8, v - hi * E8).or(zeros).store(&mut text);
    put16(t, at, text);
    at + 16
}
/// `put` for these. If the compiler knows that `at` is small, it makes `at | 16` of the end of the slice in `put`, no longer
/// sees that the length is 16, and calls memcpy for each number, as it did on x86-64.
#[inline(always)]
fn put16(t: &mut [u8], at: usize, v: [u8; 16]) {
    match <&mut [u8; 16]>::try_from(&mut t[at..at + 16]) {
        Ok(to) => *to = v,
        Err(_) => unreachable!(),
    }
}

/// The one copy of the above for where a call does not matter.
#[inline(never)]
pub fn int(t: &mut [u8; MAX_INT], negative: bool, abs: u64) -> usize {
    t[0] = b'-';
    put_u64(t, negative as usize, abs)
}
