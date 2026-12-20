//! Doubles with at most six decimals, such as prices and coordinates.
//!
//! Nothing has to be searched for these: if an integer `m` below 10^15 divided by 10^6 gives the number, then
//! `m / 10^6` is its shortest decimal form, without zeros at the end. Decimals of up to 15 digits are all different
//! numbers as doubles, so that no other one of that length, and so no shorter one, gives this number. The division is
//! of two integers that a double holds exactly, and is rounded correctly.
//!
//! That also holds if other code in the process has changed how the processor calculates. If it always rounds up, `m`
//! is not below `value * 10^6`, and the division gives `value` only if that is exact; the same the other way round. If
//! it takes very small numbers for 0, only a comparison of the bits tells them from 0. Numbers that are lost by this
//! have the general form.
use crate::Aligned;
use braced_simd::U8x16;

/// For each place of the first digit, where the characters come from. The point is in lane 0.
static ROWS: Aligned<[[u8; 16]; 16]> = Aligned({
    let mut rows = [[0; 16]; 16];
    let mut first = 1;
    while first < 10 {
        let mut i = 0;
        while i < 16 {
            let lane = if i < 10 - first { first + i } else { first + i - 1 };
            rows[first][i] = if i == 10 - first { 0 } else if lane < 16 { lane as u8 } else { 15 };
            i += 1;
        }
        first += 1;
    }
    rows
});

/// The text of `value` without the sign, and its length, at most 16. `None` if it has more than six decimals or nine
/// digits before the point, or needs an exponent.
#[inline(always)]
pub fn decimal(value: f64) -> Option<([u8; 16], usize)> {
    const SCALE: f64 = 1_000_000.0;
    // From here to twice this, the doubles are the integers, and their lowest bits the distance from it.
    const INTEGERS: f64 = (1u64 << 52) as f64;
    let abs = value.abs();
    let sum = abs * SCALE + INTEGERS;
    let m = sum.to_bits().wrapping_sub(INTEGERS.to_bits());
    // 1 to 9 are less than 0.00001, which has an exponent. This is also where infinity and NaN end.
    if !((m < 1_000_000_000_000_000) & (m.wrapping_sub(1) >= 9) & (((sum - INTEGERS) / SCALE).to_bits() == abs.to_bits())) {
        return None;
    }
    // Lanes 1 to 9 are before the point, 10 to 15 after it. At least one digit stays on each side.
    let digits = U8x16::digits16(m);
    let some = digits.nonzero().nibbles();
    let first = (some | 1 << 36).trailing_zeros() as usize >> 2;
    let last = 15 - ((some | 1 << 40).leading_zeros() as usize >> 2);
    let mut text = [0; 16];
    let chars = digits.or(U8x16::from_halves(0x3030_3030_3030_302e, 0x3030_3030_3030_3030));
    chars.lookup(U8x16::load(&ROWS[first & 15])).store(&mut text);
    Some((text, last - first + 2))
}
