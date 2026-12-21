//! The backend for the x86-64 baseline, which has SSE2 and nothing newer. Where the SSE4.1 backend
//! uses an instruction of SSSE3 or SSE4.1, this one uses a sequence of SSE2 instructions, or plain
//! code for the table lookups (`pshufb`), which SSE2 cannot express.
//!
//! The `unsafe` is for the same reasons as in the SSE4.1 backend: calling `#[target_feature]`
//! intrinsics, whose precondition here is SSE2, which the `cfg` of the module requires, and the
//! loads and stores, whose pointers come from array references of the full width.
use core::arch::x86_64::*;

macro_rules! sse2 {
    ($e:expr) => {
        // SAFETY: the module is compiled only for targets with SSE2, and the intrinsics used here
        // need nothing else.
        unsafe { $e }
    };
}

#[derive(Clone, Copy)]
pub struct U8x16(__m128i);
#[derive(Clone, Copy)]
pub struct U16x8(__m128i);
#[derive(Clone, Copy)]
pub struct U32x4(__m128i);

#[inline(always)]
fn load(a: &[u8; 16]) -> __m128i {
    // SAFETY: the pointer comes from a reference to 16 bytes, and the instruction has no alignment
    // requirement.
    unsafe { _mm_loadu_si128(a.as_ptr().cast()) }
}

/// The lanes of `v` and then `rest`.
#[inline(always)]
fn padded(v: __m128i, rest: [u8; 16]) -> [u8; 32] {
    let mut d = [0; 32];
    (d[..16].copy_from_slice(&store(v)), d[16..].copy_from_slice(&rest));
    d
}

#[inline(always)]
fn store(v: __m128i) -> [u8; 16] {
    let mut d = [0; 16];
    // SAFETY: as in `load`, for a mutable reference.
    unsafe { _mm_storeu_si128(d.as_mut_ptr().cast(), v) };
    d
}

/// See [`crate::portable_tail`].
///
/// # Safety
/// The 16 bytes before `end` belong to one live object. Some may be uninitialised, like padding.
#[cfg(not(miri))]
#[inline(always)]
pub unsafe fn tail(end: *const u8, _n: usize) -> U8x16 {
    let v: __m128i;
    // SAFETY: the bytes are readable. The compiler does not look into the instruction, so that its
    // result is whatever is in memory, where an ordinary load of uninitialised bytes is undefined
    // behaviour. `options` describes a plain load. `movdqu` is SSE2.
    unsafe {
        core::arch::asm!("movdqu {v}, xmmword ptr [{end} - 16]", v = lateout(xmm_reg) v, end = in(reg) end,
            options(pure, readonly, nostack, preserves_flags));
    }
    U8x16(v)
}

/// Lanes where `a <= b`, unsigned, as all ones: the saturating difference is zero.
#[inline]
#[target_feature(enable = "sse2")]
fn le8(a: __m128i, b: __m128i) -> __m128i {
    _mm_cmpeq_epi8(_mm_subs_epu8(a, b), _mm_setzero_si128())
}

#[inline]
#[target_feature(enable = "sse2")]
fn le16(a: __m128i, b: __m128i) -> __m128i {
    _mm_cmpeq_epi16(_mm_subs_epu16(a, b), _mm_setzero_si128())
}

/// `a <= b` for unsigned 32-bit lanes: a signed comparison after flipping the top bits.
#[inline]
#[target_feature(enable = "sse2")]
fn le32(a: __m128i, b: __m128i) -> __m128i {
    let top = _mm_set1_epi32(i32::MIN);
    let gt = _mm_cmpgt_epi32(_mm_xor_si128(a, top), _mm_xor_si128(b, top));
    _mm_xor_si128(gt, _mm_set1_epi32(-1))
}

/// `if mask { a } else { b }` per bit.
#[inline]
#[target_feature(enable = "sse2")]
fn select(mask: __m128i, a: __m128i, b: __m128i) -> __m128i {
    _mm_or_si128(_mm_and_si128(mask, a), _mm_andnot_si128(mask, b))
}

impl U8x16 {
    #[inline(always)]
    pub fn load(a: &[u8; 16]) -> Self {
        Self(load(a))
    }
    #[inline(always)]
    pub fn store(self, d: &mut [u8; 16]) {
        // SAFETY: as in `store`.
        unsafe { _mm_storeu_si128(d.as_mut_ptr().cast(), self.0) }
    }
    /// Two little-endian halves.
    #[inline(always)]
    pub fn from_halves(lo: u64, hi: u64) -> Self {
        sse2!(Self(_mm_set_epi64x(hi as i64, lo as i64)))
    }
    #[inline(always)]
    pub fn low_half(self) -> u64 {
        sse2!(_mm_cvtsi128_si64(self.0) as u64)
    }
    #[inline(always)]
    pub fn high_half(self) -> u64 {
        sse2!(_mm_cvtsi128_si64(_mm_unpackhi_epi64(self.0, self.0)) as u64)
    }
    #[inline(always)]
    pub fn splat(b: u8) -> Self {
        sse2!(Self(_mm_set1_epi8(b as i8)))
    }
    #[inline(always)]
    pub fn or(self, o: Self) -> Self {
        sse2!(Self(_mm_or_si128(self.0, o.0)))
    }
    /// 0xff in every lane that JSON must escape: < 0x20, '"', '\\'.
    #[inline(always)]
    pub fn escapes(self) -> Self {
        sse2!({
            // x ^ 2 maps '"' to 0x20 and keeps controls below 0x20: one comparison covers both.
            Self(_mm_or_si128(
                le8(_mm_xor_si128(self.0, _mm_set1_epi8(2)), _mm_set1_epi8(0x20)),
                _mm_cmpeq_epi8(self.0, _mm_set1_epi8(b'\\' as i8)),
            ))
        })
    }
    /// 0xff in every lane < 0x20.
    #[inline(always)]
    pub fn controls(self) -> Self {
        sse2!(Self(le8(self.0, _mm_set1_epi8(0x1f))))
    }
    /// 0xff in every lane >= 0x80.
    #[inline(always)]
    pub fn high(self) -> Self {
        sse2!(Self(_mm_cmpgt_epi8(_mm_setzero_si128(), self.0)))
    }
    /// 0xff in every non-zero lane.
    #[inline(always)]
    pub fn nonzero(self) -> Self {
        sse2!(Self(_mm_xor_si128(_mm_cmpeq_epi8(self.0, _mm_setzero_si128()), _mm_set1_epi8(-1))))
    }
    /// Lanes are 0x00 or 0xff; whether any is 0xff.
    #[inline(always)]
    pub fn any(self) -> bool {
        sse2!(_mm_movemask_epi8(self.0) != 0)
    }
    /// Lanes are 0x00 or 0xff; one bit per lane, lane 0 lowest.
    #[inline(always)]
    pub fn bits(self) -> u16 {
        sse2!(_mm_movemask_epi8(self.0) as u16)
    }
    /// Lanes are 0x00 or 0xff; four bits per lane, lane 0 lowest.
    #[inline(always)]
    pub fn nibbles(self) -> u64 {
        sse2!({
            // the middle eight bits of each pair of lanes
            let v = _mm_and_si128(_mm_srli_epi16::<4>(self.0), _mm_set1_epi16(0xff));
            _mm_cvtsi128_si64(_mm_packus_epi16(v, v)) as u64
        })
    }
    /// `out[i] = self[idx[i]]`, 0 where `idx[i] >= 16`.
    #[inline(always)]
    pub fn lookup(self, idx: Self) -> Self {
        // without a branch for each lane: the indices past the table read zeros
        let t = padded(self.0, [0; 16]);
        Self::gather(idx, |_, k| t[k.min(16) as usize])
    }
    /// `out[i] = byte(i, idx[i])`, for the table lookups that SSE2 has no instruction for. Without a
    /// branch for each lane, and with the indices and the result in registers: the result written to
    /// memory byte by byte and read as a vector would wait for all the writes.
    #[inline(always)]
    fn gather(idx: Self, byte: impl Fn(usize, u8) -> u8) -> Self {
        let half = |i: u64, first: usize| {
            (0..8).fold(0u64, |r, n| r | (byte(first + n, (i >> (8 * n)) as u8) as u64) << (8 * n))
        };
        Self::from_halves(half(idx.low_half(), 0), half(idx.high_half(), 8))
    }
    /// `out[i] = self[idx[i]]`, 0 where `idx[i] >= 128`. Nothing is said about 16..128.
    #[inline(always)]
    pub fn lookup_high(self, idx: Self) -> Self {
        // as `pshufb`: bit 7 gives 0, otherwise the low four bits select
        let t = padded(self.0, [0; 16]);
        Self::gather(idx, |_, k| t[(k & 15 | k >> 7 << 4) as usize])
    }
    /// The number of lanes up to the last one that is not 0, at least 1.
    #[inline(always)]
    pub fn length(self) -> usize {
        sse2!({
            let zero = _mm_movemask_epi8(_mm_cmpeq_epi8(self.0, _mm_setzero_si128()));
            (zero as u32 ^ 0xffff | 1).ilog2() as usize + 1
        })
    }
    /// `out[i] = (self ++ b)[idx[i]]`, 0 where `idx[i] >= 32`.
    #[inline(always)]
    pub fn lookup2(self, b: Self, idx: Self) -> Self {
        let mut t = [0; 48];
        (t[..16].copy_from_slice(&store(self.0)), t[16..32].copy_from_slice(&store(b.0)));
        Self::gather(idx, |_, k| t[k.min(32) as usize])
    }
    /// `out[i] = self[idx[i]]`, `fill[i]` where `idx[i] >= 16`.
    #[inline(always)]
    pub fn lookup_or(self, idx: Self, fill: Self) -> Self {
        let (t, f) = (store(self.0), store(fill.0));
        Self::gather(idx, |n, k| {
            let keep = 0u8.wrapping_sub((k < 16) as u8);
            t[k as usize & 15] & keep | f[n] & !keep
        })
    }
    /// The bytes as 16-bit lanes: low half, high half.
    #[inline(always)]
    pub fn widen(self) -> (U16x8, U16x8) {
        sse2!({
            let zero = _mm_setzero_si128();
            (U16x8(_mm_unpacklo_epi8(self.0, zero)), U16x8(_mm_unpackhi_epi8(self.0, zero)))
        })
    }
    /// The 16 decimal digits (0..=9) of `v < 10^16`, most significant first.
    #[inline(always)]
    pub fn digits16(v: u64) -> Self {
        let hi = ((v as u128 * 0xabcc_7711_8461_cefd) >> 90) as u64; // v / 10^8
        let lo = v.wrapping_sub(hi.wrapping_mul(100_000_000));
        Self::digits8x2(hi, lo)
    }
    /// The 16 decimal digits (0..=9) of `hi` and `lo`, both < 10^8, most significant first.
    #[inline(always)]
    pub fn digits8x2(hi: u64, lo: u64) -> Self {
        sse2!(Self(digits16(_mm_set_epi64x(lo as i64, hi as i64))))
    }
}

/// Splits each lane into quotient (upper half) and remainder (lower half), three times: by 10^4,
/// by 100 and by 10. The quotients are exact for the values that occur. The SSE4.1 backend does
/// the same and reverses the bytes of each half with one `pshufb`.
#[inline]
#[target_feature(enable = "sse2")]
fn digits16(halves: __m128i) -> __m128i {
    // two lanes < 10^8
    let q = _mm_srli_epi64::<40>(_mm_mul_epu32(halves, _mm_set1_epi64x(109_951_163)));
    let x = _mm_add_epi64(halves, _mm_mul_epu32(q, _mm_set1_epi64x((1 << 32) - 10_000)));
    // four lanes < 10^4
    let q = _mm_srli_epi32::<3>(_mm_mulhi_epu16(x, _mm_set1_epi32(5243)));
    let x = _mm_or_si128(_mm_sub_epi32(x, _mm_mullo_epi16(q, _mm_set1_epi32(100))), _mm_slli_epi32::<16>(q));
    // eight lanes < 100
    let q = _mm_mulhi_epu16(x, _mm_set1_epi16(6554));
    // x - 10 * q + (q << 8)
    let x = _mm_add_epi16(x, _mm_mullo_epi16(q, _mm_set1_epi16(256 - 10)));
    // the bytes of each half in reverse: the 16-bit lanes, then the bytes in each lane
    let x = _mm_shufflehi_epi16::<0b00_01_10_11>(_mm_shufflelo_epi16::<0b00_01_10_11>(x));
    _mm_or_si128(_mm_slli_epi16::<8>(x), _mm_srli_epi16::<8>(x))
}

/// The smallest of eight signed 16-bit lanes, in lanes 0 to 3. The other lanes are arbitrary.
#[inline]
#[target_feature(enable = "sse2")]
fn min16(v: __m128i) -> __m128i {
    let v = _mm_min_epi16(v, _mm_shuffle_epi32::<0b01_00_11_10>(v));
    let v = _mm_min_epi16(v, _mm_shuffle_epi32::<0b10_11_00_01>(v));
    _mm_min_epi16(v, _mm_shufflelo_epi16::<0b10_11_00_01>(v))
}

impl U16x8 {
    #[inline(always)]
    pub fn load(a: &[u16; 8]) -> Self {
        // SAFETY: the pointer comes from a reference to 16 bytes, and the instruction has no
        // alignment requirement.
        Self(unsafe { _mm_loadu_si128(a.as_ptr().cast()) })
    }
    /// Little-endian lanes.
    #[inline(always)]
    pub fn from_bytes(b: U8x16) -> Self {
        Self(b.0)
    }
    #[inline(always)]
    pub fn to_bytes(self) -> U8x16 {
        U8x16(self.0)
    }
    #[inline(always)]
    pub fn max(self) -> u16 {
        // the largest unsigned lane is the smallest after inverting, and signed after flipping bit 15
        sse2!(!(_mm_cvtsi128_si32(min16(_mm_xor_si128(self.0, _mm_set1_epi16(i16::MAX)))) as u16 ^ 0x8000))
    }
    #[inline(always)]
    pub fn min(self) -> u16 {
        sse2!(_mm_cvtsi128_si32(min16(_mm_xor_si128(self.0, _mm_set1_epi16(i16::MIN)))) as u16 ^ 0x8000)
    }
    /// Whether any lane must be escaped.
    #[inline(always)]
    pub fn any_escape(self) -> bool {
        sse2!({
            let v = self.0;
            let low = le16(_mm_xor_si128(v, _mm_set1_epi16(2)), _mm_set1_epi16(0x20));
            U8x16(_mm_or_si128(low, _mm_cmpeq_epi16(v, _mm_set1_epi16(b'\\' as i16)))).any()
        })
    }
    /// Whether any lane is a surrogate.
    #[inline(always)]
    pub fn any_surrogate(self) -> bool {
        sse2!({
            let high = _mm_and_si128(self.0, _mm_set1_epi16(0xf800_u16 as i16));
            U8x16(_mm_cmpeq_epi16(high, _mm_set1_epi16(0xd800_u16 as i16))).any()
        })
    }
    /// The lanes as 32-bit lanes: low half, high half.
    #[inline(always)]
    pub fn widen(self) -> (U32x4, U32x4) {
        sse2!({
            let zero = _mm_setzero_si128();
            (U32x4(_mm_unpacklo_epi16(self.0, zero)), U32x4(_mm_unpackhi_epi16(self.0, zero)))
        })
    }
    /// UTF-8 of eight units < 0x800, two bytes per lane. Bit i of the second result is set if
    /// lane i uses both bytes; otherwise only the first counts.
    #[inline(always)]
    pub fn utf8_1_2(self) -> (U8x16, u8) {
        sse2!({
            let v = self.0;
            let two = _mm_cmpgt_epi16(v, _mm_set1_epi16(0x7f)); // signed, and v < 0x800
            let tail = _mm_slli_epi16::<8>(_mm_and_si128(v, _mm_set1_epi16(0x3f)));
            let enc = _mm_or_si128(_mm_or_si128(_mm_srli_epi16::<6>(v), tail), _mm_set1_epi16(0x80c0_u16 as i16));
            (U8x16(select(two, enc, v)), _mm_movemask_epi8(_mm_packs_epi16(two, _mm_setzero_si128())) as u8)
        })
    }
    /// UTF-8 of eight units in 0x800..0x10000, surrogates excluded by the caller.
    #[inline(always)]
    pub fn utf8_3(self, d: &mut [u8; 24]) {
        sse2!({
            let v = self.0;
            let six = _mm_set1_epi16(0x3f);
            // the first two bytes of each unit, and the third in the low byte of its lane
            let mid = _mm_slli_epi16::<8>(_mm_and_si128(_mm_srli_epi16::<6>(v), six));
            let head = _mm_or_si128(_mm_or_si128(_mm_srli_epi16::<12>(v), mid), _mm_set1_epi16(0x80e0_u16 as i16));
            let head = store(head);
            let last = store(_mm_or_si128(_mm_and_si128(v, six), _mm_set1_epi16(0x80)));
            *d = core::array::from_fn(|i| match i % 3 {
                2 => last[i / 3 * 2],
                k => head[i / 3 * 2 + k],
            });
        })
    }
}

impl U32x4 {
    #[inline(always)]
    pub fn load(a: &[u32; 4]) -> Self {
        // SAFETY: the pointer comes from a reference to 16 bytes, and the instruction has no
        // alignment requirement.
        Self(unsafe { _mm_loadu_si128(a.as_ptr().cast()) })
    }
    /// Whether any lane must be escaped or is a surrogate.
    #[inline(always)]
    pub fn any_special(self) -> bool {
        sse2!({
            let v = self.0;
            let low = le32(_mm_xor_si128(v, _mm_set1_epi32(2)), _mm_set1_epi32(0x20));
            let sur = _mm_cmpeq_epi32(_mm_and_si128(v, _mm_set1_epi32(0xffff_f800_u32 as i32)), _mm_set1_epi32(0xd800));
            U8x16(_mm_or_si128(_mm_or_si128(low, _mm_cmpeq_epi32(v, _mm_set1_epi32(b'\\' as i32))), sur)).any()
        })
    }
    /// UTF-8 of four code points, right-aligned in four bytes per lane: the last `n` bytes of a
    /// lane count. The second result has `n - 1` in two bits per lane, lane 0 lowest.
    /// Same method as the SSE4.1 version.
    #[inline(always)]
    pub fn utf8_1_4(self) -> (U8x16, u8) {
        sse2!({
            let v = self.0; // < 0x110000, so signed comparisons do
            let six = _mm_set1_epi32(0x3f);
            let ge2 = _mm_cmpgt_epi32(v, _mm_set1_epi32(0x7f));
            let ge3 = _mm_cmpgt_epi32(v, _mm_set1_epi32(0x7ff));
            let ge4 = _mm_cmpgt_epi32(v, _mm_set1_epi32(0xffff));
            let last = _mm_slli_epi32::<24>(v);
            // the 4-byte form, first byte lowest
            let x = _mm_or_si128(
                _mm_or_si128(_mm_srli_epi32::<18>(v), _mm_slli_epi32::<8>(_mm_and_si128(_mm_srli_epi32::<12>(v), six))),
                _mm_or_si128(_mm_slli_epi32::<16>(_mm_and_si128(_mm_srli_epi32::<6>(v), six)), last),
            );
            let enc =
                _mm_or_si128(_mm_and_si128(x, _mm_set1_epi32(0x3fff_ffff)), _mm_set1_epi32(0x8080_80f0_u32 as i32));
            // shorter forms use the last bytes, whose first one needs its lead marker
            let enc = _mm_or_si128(enc, _mm_andnot_si128(ge4, _mm_set1_epi32(0x0000_6000)));
            let enc = _mm_or_si128(enc, _mm_and_si128(_mm_andnot_si128(ge3, ge2), _mm_set1_epi32(0x0040_0000)));
            let enc = select(ge2, enc, last);
            let len = _mm_sub_epi32(_mm_setzero_si128(), _mm_add_epi32(_mm_add_epi32(ge2, ge3), ge4));
            // len0 + 4 * len1 in one 32-bit lane, 16 * len2 + 64 * len3 in the next
            let sums = _mm_madd_epi16(_mm_packs_epi32(len, len), _mm_set_epi16(0, 0, 0, 0, 64, 16, 4, 1));
            let sums = _mm_cvtsi128_si64(sums) as u64;
            (U8x16(enc), (sums | sums >> 32) as u8)
        })
    }
}
