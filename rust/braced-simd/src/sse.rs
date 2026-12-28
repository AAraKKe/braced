#[cfg(target_arch = "x86")]
use core::arch::x86::*;
#[cfg(target_arch = "x86_64")]
use core::arch::x86_64::*;

/// Every intrinsic below takes and returns values; none takes a pointer except the load and store
/// functions, whose pointers come from an array reference of exactly that width.
macro_rules! sse {
    ($e:expr) => {
        // SAFETY: this module is compiled only when SSE4.1 is part of the target's baseline.
        // Loads/stores: the pointer is derived from a reference to an array of the full width, and
        // the instructions have no alignment requirement.
        unsafe { $e }
    };
}

#[derive(Clone, Copy)]
pub struct U8x16(__m128i);
#[derive(Clone, Copy)]
pub struct U16x8(__m128i);
#[derive(Clone, Copy)]
pub struct U32x4(__m128i);

/// See [`crate::portable_tail`].
///
/// # Safety
/// The 16 bytes before `end` belong to one live object. Some may be uninitialised, like padding.
#[inline(always)]
pub unsafe fn tail(end: *const u8, _n: usize) -> U8x16 {
    let v: __m128i;
    // SAFETY: the bytes are readable. The compiler does not look into the instruction, so that its
    // result is whatever is in memory, where an ordinary load of uninitialised bytes is undefined
    // behaviour. `options` describes a plain load.
    unsafe {
        core::arch::asm!("movdqu {v}, xmmword ptr [{end} - 16]", v = lateout(xmm_reg) v, end = in(reg) end,
            options(pure, readonly, nostack, preserves_flags));
    }
    U8x16(v)
}

/// See [`crate::portable_tail_from`].
///
/// # Safety
/// The `n <= 16` bytes from `start`, or one if there are none, and the 7 bytes in front of them belong to one live object. Those 7 may
/// be uninitialised, like padding.
#[inline(always)]
pub unsafe fn tail_from(start: *const u8, n: usize) -> U8x16 {
    let v: __m128i;
    // Two reads of 8 bytes. The upper one ends with the last byte, and the lower one 8 bytes before that. If there are not so
    // many, each ends after the first byte.
    let (lo, hi) = (start.wrapping_add(n.max(9)).wrapping_sub(16), start.wrapping_add(n.max(1)).wrapping_sub(8));
    // SAFETY: both begin at `start - 7` or later and end at the last byte or before. The compiler does not look into the
    // instructions, as in `tail`.
    unsafe {
        core::arch::asm!("movq {v}, qword ptr [{lo}]", "movhps {v}, qword ptr [{hi}]", v = out(xmm_reg) v, lo = in(reg) lo, hi = in(reg) hi,
            options(pure, readonly, nostack, preserves_flags));
    }
    U8x16(v)
}

/// All ones in every lane where `a <= b`, unsigned.
macro_rules! le {
    ($min:ident, $eq:ident, $a:expr, $b:expr) => {{
        let a = $a;
        $eq($min(a, $b), a)
    }};
}

impl U8x16 {
    #[inline(always)]
    pub fn load(a: &[u8; 16]) -> Self {
        Self(sse!(_mm_loadu_si128(a.as_ptr().cast())))
    }
    #[inline(always)]
    pub fn store(self, d: &mut [u8; 16]) {
        sse!(_mm_storeu_si128(d.as_mut_ptr().cast(), self.0))
    }
    /// Two little-endian halves.
    #[inline(always)]
    pub fn from_halves(lo: u64, hi: u64) -> Self {
        Self(sse!(_mm_set_epi64x(hi as i64, lo as i64)))
    }
    #[inline(always)]
    pub fn low_half(self) -> u64 {
        low64(self.0)
    }
    #[inline(always)]
    pub fn high_half(self) -> u64 {
        #[cfg(target_arch = "x86_64")]
        return sse!(_mm_extract_epi64::<1>(self.0)) as u64;
        #[cfg(target_arch = "x86")]
        low64(sse!(_mm_unpackhi_epi64(self.0, self.0)))
    }
    #[inline(always)]
    pub fn splat(b: u8) -> Self {
        Self(sse!(_mm_set1_epi8(b as i8)))
    }
    #[inline(always)]
    pub fn or(self, o: Self) -> Self {
        Self(sse!(_mm_or_si128(self.0, o.0)))
    }
    /// 0xff in every lane that JSON must escape: < 0x20, '"', '\\'.
    #[inline(always)]
    pub fn escapes(self) -> Self {
        // x ^ 2 maps '"' to 0x20 and keeps controls below 0x20: one comparison covers both.
        Self(sse!(_mm_or_si128(
            le!(_mm_min_epu8, _mm_cmpeq_epi8, _mm_xor_si128(self.0, _mm_set1_epi8(2)), _mm_set1_epi8(0x20)),
            _mm_cmpeq_epi8(self.0, _mm_set1_epi8(b'\\' as i8))
        )))
    }
    /// 0xff in every lane < 0x20.
    #[inline(always)]
    pub fn controls(self) -> Self {
        Self(sse!(le!(_mm_min_epu8, _mm_cmpeq_epi8, self.0, _mm_set1_epi8(0x1f))))
    }
    /// 0xff in every lane >= 0x80.
    #[inline(always)]
    pub fn high(self) -> Self {
        Self(sse!(_mm_cmpgt_epi8(_mm_setzero_si128(), self.0)))
    }
    /// 0xff in every non-zero lane.
    #[inline(always)]
    pub fn nonzero(self) -> Self {
        // x >= 1
        Self(sse!(_mm_cmpeq_epi8(_mm_max_epu8(self.0, _mm_set1_epi8(1)), self.0)))
    }
    /// Lanes are 0x00 or 0xff; whether any is 0xff.
    #[inline(always)]
    pub fn any(self) -> bool {
        sse!(_mm_movemask_epi8(self.0)) != 0
    }
    /// Lanes are 0x00 or 0xff; one bit per lane, lane 0 lowest.
    #[inline(always)]
    pub fn bits(self) -> u16 {
        sse!(_mm_movemask_epi8(self.0)) as u16
    }
    /// Lanes are 0x00 or 0xff; four bits per lane, lane 0 lowest.
    #[inline(always)]
    pub fn nibbles(self) -> u64 {
        // the middle eight bits of each pair of lanes
        sse!({
            let v = _mm_and_si128(_mm_srli_epi16::<4>(self.0), _mm_set1_epi16(0xff));
            low64(_mm_packus_epi16(v, v))
        })
    }
    /// `out[i] = self[idx[i]]`, 0 where `idx[i] >= 16`.
    #[inline(always)]
    pub fn lookup(self, idx: Self) -> Self {
        Self(sse!(_mm_shuffle_epi8(self.0, select(idx.0))))
    }
    /// `out[i] = self[idx[i]]`, 0 where `idx[i] >= 128`. Nothing is said about 16..128.
    #[inline(always)]
    pub fn lookup_high(self, idx: Self) -> Self {
        Self(sse!(_mm_shuffle_epi8(self.0, idx.0)))
    }
    /// The number of lanes up to the last one that is not 0, at least 1.
    #[inline(always)]
    pub fn length(self) -> usize {
        let zero = sse!(_mm_movemask_epi8(_mm_cmpeq_epi8(self.0, _mm_setzero_si128())));
        (zero as u32 ^ 0xffff | 1).ilog2() as usize + 1
    }
    /// `out[i] = (self ++ b)[idx[i]]`, 0 where `idx[i] >= 32`.
    #[inline(always)]
    pub fn lookup2(self, b: Self, idx: Self) -> Self {
        // 0..16 wraps to 240..256, which `b` has nothing for
        let upper = Self(sse!(_mm_sub_epi8(idx.0, _mm_set1_epi8(16))));
        self.lookup(idx).or(b.lookup(upper))
    }
    /// `out[i] = self[idx[i]]`, `fill[i]` where `idx[i] >= 16`.
    #[inline(always)]
    pub fn lookup_or(self, idx: Self, fill: Self) -> Self {
        sse!({
            let s = select(idx.0);
            Self(_mm_blendv_epi8(_mm_shuffle_epi8(self.0, s), fill.0, s))
        })
    }
    /// The bytes as 16-bit lanes: low half, high half.
    #[inline(always)]
    pub fn widen(self) -> (U16x8, U16x8) {
        sse!((U16x8(_mm_cvtepu8_epi16(self.0)), U16x8(_mm_unpackhi_epi8(self.0, _mm_setzero_si128()))))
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
        Self(sse!(digits16(_mm_set_epi64x(lo as i64, hi as i64))))
    }
}

#[inline(always)]
fn low64(v: __m128i) -> u64 {
    #[cfg(target_arch = "x86_64")]
    return sse!(_mm_cvtsi128_si64(v)) as u64;
    // There are no 64-bit registers to move it to.
    #[cfg(target_arch = "x86")]
    sse!(_mm_cvtsi128_si32(v) as u32 as u64 | (_mm_extract_epi32::<1>(v) as u32 as u64) << 32)
}

/// Indices for `pshufb`, which looks at bit 7 and the low four bits: 16 and above get bit 7.
#[inline]
#[target_feature(enable = "sse4.1")]
fn select(idx: __m128i) -> __m128i {
    _mm_adds_epu8(idx, _mm_set1_epi8(0x70))
}

/// Splits each lane into quotient (upper half) and remainder (lower half), three times: by 10^4,
/// by 100 and by 10. The quotients are exact for the values that occur.
#[inline]
#[target_feature(enable = "sse4.1")]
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
    _mm_shuffle_epi8(x, _mm_set_epi8(8, 9, 10, 11, 12, 13, 14, 15, 0, 1, 2, 3, 4, 5, 6, 7))
}

impl U16x8 {
    #[inline(always)]
    pub fn load(a: &[u16; 8]) -> Self {
        Self(sse!(_mm_loadu_si128(a.as_ptr().cast())))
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
        !sse!(_mm_cvtsi128_si32(_mm_minpos_epu16(_mm_xor_si128(self.0, _mm_set1_epi16(-1))))) as u16
    }
    #[inline(always)]
    pub fn min(self) -> u16 {
        sse!(_mm_cvtsi128_si32(_mm_minpos_epu16(self.0))) as u16
    }
    /// Whether any lane must be escaped.
    #[inline(always)]
    pub fn any_escape(self) -> bool {
        U8x16(sse!({
            let v = self.0;
            let low = le!(_mm_min_epu16, _mm_cmpeq_epi16, _mm_xor_si128(v, _mm_set1_epi16(2)), _mm_set1_epi16(0x20));
            _mm_or_si128(low, _mm_cmpeq_epi16(v, _mm_set1_epi16(b'\\' as i16)))
        }))
        .any()
    }
    /// Whether any lane is a surrogate.
    #[inline(always)]
    pub fn any_surrogate(self) -> bool {
        U8x16(sse!(_mm_cmpeq_epi16(
            _mm_and_si128(self.0, _mm_set1_epi16(0xf800_u16 as i16)),
            _mm_set1_epi16(0xd800_u16 as i16)
        )))
        .any()
    }
    /// The lanes as 32-bit lanes: low half, high half.
    #[inline(always)]
    pub fn widen(self) -> (U32x4, U32x4) {
        sse!((U32x4(_mm_cvtepu16_epi32(self.0)), U32x4(_mm_unpackhi_epi16(self.0, _mm_setzero_si128()))))
    }
    /// UTF-8 of eight units < 0x800, two bytes per lane. Bit i of the second result is set if
    /// lane i uses both bytes; otherwise only the first counts.
    #[inline(always)]
    pub fn utf8_1_2(self) -> (U8x16, u8) {
        sse!({
            let v = self.0;
            let two = _mm_cmpgt_epi16(v, _mm_set1_epi16(0x7f)); // signed, and v < 0x800
            let tail = _mm_slli_epi16::<8>(_mm_and_si128(v, _mm_set1_epi16(0x3f)));
            let enc = _mm_or_si128(_mm_or_si128(_mm_srli_epi16::<6>(v), tail), _mm_set1_epi16(0x80c0_u16 as i16));
            (U8x16(_mm_blendv_epi8(v, enc, two)), _mm_movemask_epi8(_mm_packs_epi16(two, _mm_setzero_si128())) as u8)
        })
    }
    /// UTF-8 of eight units in 0x800..0x10000, surrogates excluded by the caller.
    #[inline(always)]
    pub fn utf8_3(self, d: &mut [u8; 24]) {
        let (a, b) = sse!({
            let v = self.0;
            let six = _mm_set1_epi16(0x3f);
            // the first two bytes of each unit, and the third
            let mid = _mm_slli_epi16::<8>(_mm_and_si128(_mm_srli_epi16::<6>(v), six));
            let head = _mm_or_si128(_mm_or_si128(_mm_srli_epi16::<12>(v), mid), _mm_set1_epi16(0x80e0_u16 as i16));
            let last = _mm_or_si128(_mm_and_si128(v, six), _mm_set1_epi16(0x80));
            // four units of three bytes each, in the low 12 lanes
            let pack = _mm_set_epi8(-1, -1, -1, -1, 14, 13, 12, 10, 9, 8, 6, 5, 4, 2, 1, 0);
            let lo = _mm_shuffle_epi8(_mm_unpacklo_epi16(head, last), pack);
            let hi = _mm_shuffle_epi8(_mm_unpackhi_epi16(head, last), pack);
            (U8x16(_mm_or_si128(lo, _mm_slli_si128::<12>(hi))), U8x16(_mm_srli_si128::<4>(hi)))
        });
        let (first, rest) = d.split_at_mut(16);
        if let (Some(first), Some(rest)) = (first.first_chunk_mut(), rest.first_chunk_mut()) {
            a.store(first);
            *rest = b.low_half().to_le_bytes();
        }
    }
}

impl U32x4 {
    #[inline(always)]
    pub fn load(a: &[u32; 4]) -> Self {
        Self(sse!(_mm_loadu_si128(a.as_ptr().cast())))
    }
    /// Whether any lane must be escaped or is a surrogate.
    #[inline(always)]
    pub fn any_special(self) -> bool {
        U8x16(sse!({
            let v = self.0;
            let low = le!(_mm_min_epu32, _mm_cmpeq_epi32, _mm_xor_si128(v, _mm_set1_epi32(2)), _mm_set1_epi32(0x20));
            let sur = _mm_cmpeq_epi32(_mm_and_si128(v, _mm_set1_epi32(0xffff_f800_u32 as i32)), _mm_set1_epi32(0xd800));
            _mm_or_si128(_mm_or_si128(low, _mm_cmpeq_epi32(v, _mm_set1_epi32(b'\\' as i32))), sur)
        }))
        .any()
    }
    /// UTF-8 of four code points, right-aligned in four bytes per lane: the last `n` bytes of a
    /// lane count. The second result has `n - 1` in two bits per lane, lane 0 lowest.
    /// Same method as the NEON version.
    #[inline(always)]
    pub fn utf8_1_4(self) -> (U8x16, u8) {
        sse!({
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
            let enc = _mm_or_si128(
                _mm_and_si128(x, _mm_set1_epi32(0x3fff_ffff)),
                _mm_set1_epi32(0x8080_80f0_u32 as i32),
            );
            // shorter forms use the last bytes, whose first one needs its lead marker
            let enc = _mm_or_si128(enc, _mm_andnot_si128(ge4, _mm_set1_epi32(0x0000_6000)));
            let enc = _mm_or_si128(enc, _mm_and_si128(_mm_andnot_si128(ge3, ge2), _mm_set1_epi32(0x0040_0000)));
            let enc = _mm_blendv_epi8(last, enc, ge2);
            let len = _mm_sub_epi32(_mm_setzero_si128(), _mm_add_epi32(_mm_add_epi32(ge2, ge3), ge4));
            // len0 + 4 * len1 in one 32-bit lane, 16 * len2 + 64 * len3 in the next
            let sums = _mm_madd_epi16(_mm_packs_epi32(len, len), _mm_set_epi16(0, 0, 0, 0, 64, 16, 4, 1));
            let sums = low64(sums);
            (U8x16(enc), (sums | sums >> 32) as u8)
        })
    }
}
