use core::arch::aarch64::*;

/// Every intrinsic below takes and returns values; none takes a pointer except the four
/// load/store functions, whose pointers come from an array reference of exactly that width.
macro_rules! neon {
    ($e:expr) => {
        // SAFETY: this module is compiled only when NEON is part of the target's baseline.
        // Loads/stores: the pointer is derived from a reference to an array of the full width.
        unsafe { $e }
    };
}

#[derive(Clone, Copy)]
pub struct U8x16(uint8x16_t);
#[derive(Clone, Copy)]
pub struct U16x8(uint16x8_t);
#[derive(Clone, Copy)]
pub struct U32x4(uint32x4_t);

/// See [`crate::portable_tail`].
///
/// # Safety
/// The 16 bytes before `end` belong to one live object. Some may be uninitialised, like padding.
#[inline(always)]
pub unsafe fn tail(end: *const u8, _n: usize) -> U8x16 {
    let v: uint8x16_t;
    // SAFETY: the bytes are readable. The compiler does not look into the instruction, so that its
    // result is whatever is in memory, where an ordinary load of uninitialised bytes is undefined
    // behaviour. `options` describes a plain load.
    unsafe {
        core::arch::asm!("ldur {v:q}, [{end}, #-16]", v = lateout(vreg) v, end = in(reg) end,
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
    let v: uint8x16_t;
    // Two reads of 8 bytes. The upper one ends with the last byte, and the lower one 8 bytes before that. If there are not so
    // many, each ends after the first byte.
    let (lo, hi) = (start.wrapping_add(n.max(9)).wrapping_sub(16), start.wrapping_add(n.max(1)).wrapping_sub(8));
    // SAFETY: both begin at `start - 7` or later and end at the last byte or before. The compiler does not look into the
    // instructions, as in `tail`.
    unsafe {
        core::arch::asm!("ldr {v:d}, [{lo}]", "ld1 {{{v:v}.d}}[1], [{hi}]", v = out(vreg) v, lo = in(reg) lo, hi = in(reg) hi,
            options(pure, readonly, nostack, preserves_flags));
    }
    U8x16(v)
}

impl U8x16 {
    #[inline(always)]
    pub fn load(a: &[u8; 16]) -> Self {
        Self(neon!(vld1q_u8(a.as_ptr())))
    }
    #[inline(always)]
    pub fn store(self, d: &mut [u8; 16]) {
        neon!(vst1q_u8(d.as_mut_ptr(), self.0))
    }
    /// Two little-endian halves.
    #[inline(always)]
    pub fn from_halves(lo: u64, hi: u64) -> Self {
        Self(neon!(vcombine_u8(vcreate_u8(lo), vcreate_u8(hi))))
    }
    #[inline(always)]
    pub fn low_half(self) -> u64 {
        neon!(vgetq_lane_u64::<0>(vreinterpretq_u64_u8(self.0)))
    }
    #[inline(always)]
    pub fn high_half(self) -> u64 {
        neon!(vgetq_lane_u64::<1>(vreinterpretq_u64_u8(self.0)))
    }
    #[inline(always)]
    pub fn splat(b: u8) -> Self {
        Self(neon!(vdupq_n_u8(b)))
    }
    #[inline(always)]
    pub fn or(self, o: Self) -> Self {
        Self(neon!(vorrq_u8(self.0, o.0)))
    }
    /// 0xff in every lane that JSON must escape: < 0x20, '"', '\\'.
    #[inline(always)]
    pub fn escapes(self) -> Self {
        // x ^ 2 maps '"' to 0x20 and keeps controls below 0x20: one comparison covers both.
        Self(neon!(vorrq_u8(
            vcltq_u8(veorq_u8(self.0, vdupq_n_u8(2)), vdupq_n_u8(0x21)),
            vceqq_u8(self.0, vdupq_n_u8(b'\\'))
        )))
    }
    /// 0xff in every lane < 0x20.
    #[inline(always)]
    pub fn controls(self) -> Self {
        Self(neon!(vcltq_u8(self.0, vdupq_n_u8(0x20))))
    }
    /// 0xff in every lane >= 0x80.
    #[inline(always)]
    pub fn high(self) -> Self {
        Self(neon!(vcgeq_u8(self.0, vdupq_n_u8(0x80))))
    }
    /// 0xff in every non-zero lane.
    #[inline(always)]
    pub fn nonzero(self) -> Self {
        Self(neon!(vtstq_u8(self.0, self.0)))
    }
    /// Lanes are 0x00 or 0xff; whether any is 0xff.
    #[inline(always)]
    pub fn any(self) -> bool {
        self.nibbles() != 0
    }
    /// Lanes are 0x00 or 0xff; one bit per lane, lane 0 lowest.
    #[inline(always)]
    pub fn bits(self) -> u16 {
        neon!({
            let one = vdupq_n_u64(0x8040_2010_0804_0201);
            let v = vandq_u8(self.0, vreinterpretq_u8_u64(one));
            // three times the sums of neighbours: eight lanes end up in one
            let v = vpaddq_u8(v, v);
            let v = vpaddq_u8(v, v);
            vgetq_lane_u16::<0>(vreinterpretq_u16_u8(vpaddq_u8(v, v)))
        })
    }
    /// Lanes are 0x00 or 0xff; four bits per lane, lane 0 lowest.
    #[inline(always)]
    pub fn nibbles(self) -> u64 {
        neon!(vget_lane_u64::<0>(vreinterpret_u64_u8(vshrn_n_u16::<4>(vreinterpretq_u16_u8(self.0)))))
    }
    /// `out[i] = self[idx[i]]`, 0 where `idx[i] >= 16`.
    #[inline(always)]
    pub fn lookup(self, idx: Self) -> Self {
        Self(neon!(vqtbl1q_u8(self.0, idx.0)))
    }
    /// `out[i] = self[idx[i]]`, 0 where `idx[i] >= 128`. Nothing is said about 16..128.
    #[inline(always)]
    pub fn lookup_high(self, idx: Self) -> Self {
        self.lookup(idx)
    }
    /// The number of lanes up to the last one that is not 0, at least 1.
    #[inline(always)]
    pub fn length(self) -> usize {
        16 - ((self.nonzero().nibbles() | 1).leading_zeros() as usize >> 2)
    }
    /// `out[i] = (self ++ b)[idx[i]]`, 0 where `idx[i] >= 32`.
    #[inline(always)]
    pub fn lookup2(self, b: Self, idx: Self) -> Self {
        Self(neon!(vqtbl2q_u8(uint8x16x2_t(self.0, b.0), idx.0)))
    }
    /// `out[i] = self[idx[i]]`, `fill[i]` where `idx[i] >= 16`.
    #[inline(always)]
    pub fn lookup_or(self, idx: Self, fill: Self) -> Self {
        Self(neon!(vqtbx1q_u8(fill.0, self.0, idx.0)))
    }
    /// The bytes as 16-bit lanes: low half, high half.
    #[inline(always)]
    pub fn widen(self) -> (U16x8, U16x8) {
        neon!((U16x8(vmovl_u8(vget_low_u8(self.0))), U16x8(vmovl_high_u8(self.0))))
    }
    /// The 16 decimal digits (0..=9) of `v < 10^16`, most significant first. Derived from
    /// zmij 1.0.23 (MIT, see THIRD-PARTY-NOTICES.md).
    #[inline(always)]
    pub fn digits16(v: u64) -> Self {
        let hi = ((v as u128 * 0xabcc_7711_8461_cefd) >> 90) as u64; // v / 10^8
        let lo = v.wrapping_sub(hi.wrapping_mul(100_000_000));
        Self::digits8x2(hi, lo)
    }
    /// The 16 decimal digits (0..=9) of `hi` and `lo`, both < 10^8, most significant first.
    #[inline(always)]
    pub fn digits8x2(hi: u64, lo: u64) -> Self {
        Self(neon!(digits16(lo << 32 | hi)))
    }
}

#[inline]
#[target_feature(enable = "neon")]
fn digits16(halves: u64) -> uint8x16_t {
    let x = vreinterpret_s32_u64(vcreate_u64(halves));
    let q = vreinterpret_s32_u32(vshr_n_u32::<9>(vreinterpret_u32_s32(vqdmulh_n_s32(x, 109_951_163))));
    let x = vmla_n_s32(x, q, 0x10000 - 10000);
    let y = vreinterpretq_s32_u32(vshll_n_u16::<0>(vreinterpret_u16_s32(x)));
    let q100 = vqdmulhq_n_s32(y, 5243 << 12);
    let z = vreinterpretq_s16_s32(vmlaq_n_s32(y, q100, 0x10000 - 100));
    let q10 = vqdmulhq_n_s16(z, 0xce0);
    vrev64q_u8(vreinterpretq_u8_s16(vmlaq_n_s16(z, q10, 0x100 - 10)))
}

impl U16x8 {
    #[inline(always)]
    pub fn load(a: &[u16; 8]) -> Self {
        Self(neon!(vld1q_u16(a.as_ptr())))
    }
    /// Little-endian lanes.
    #[inline(always)]
    pub fn from_bytes(b: U8x16) -> Self {
        Self(neon!(vreinterpretq_u16_u8(b.0)))
    }
    #[inline(always)]
    pub fn to_bytes(self) -> U8x16 {
        U8x16(neon!(vreinterpretq_u8_u16(self.0)))
    }
    #[inline(always)]
    pub fn max(self) -> u16 {
        neon!(vmaxvq_u16(self.0))
    }
    #[inline(always)]
    pub fn min(self) -> u16 {
        neon!(vminvq_u16(self.0))
    }
    /// Whether any lane must be escaped.
    #[inline(always)]
    pub fn any_escape(self) -> bool {
        neon!({
            let v = self.0;
            let low = vcltq_u16(veorq_u16(v, vdupq_n_u16(2)), vdupq_n_u16(0x21));
            vmaxvq_u16(vorrq_u16(low, vceqq_u16(v, vdupq_n_u16(b'\\' as u16)))) != 0
        })
    }
    /// Whether any lane is a surrogate.
    #[inline(always)]
    pub fn any_surrogate(self) -> bool {
        neon!(vmaxvq_u16(vceqq_u16(vandq_u16(self.0, vdupq_n_u16(0xf800)), vdupq_n_u16(0xd800))) != 0)
    }
    /// The lanes as 32-bit lanes: low half, high half.
    #[inline(always)]
    pub fn widen(self) -> (U32x4, U32x4) {
        neon!((U32x4(vmovl_u16(vget_low_u16(self.0))), U32x4(vmovl_high_u16(self.0))))
    }
    /// UTF-8 of eight units < 0x800, two bytes per lane. Bit i of the second result is set if
    /// lane i uses both bytes; otherwise only the first counts.
    #[inline(always)]
    pub fn utf8_1_2(self) -> (U8x16, u8) {
        neon!({
            let v = self.0;
            let two = vcgeq_u16(v, vdupq_n_u16(0x80));
            let tail = vshlq_n_u16::<8>(vandq_u16(v, vdupq_n_u16(0x3f)));
            let enc = vorrq_u16(vorrq_u16(vshrq_n_u16::<6>(v), tail), vdupq_n_u16(0x80c0));
            // one bit per lane
            let bits = vcombine_u16(vcreate_u16(0x0008_0004_0002_0001), vcreate_u16(0x0080_0040_0020_0010));
            (U8x16(vreinterpretq_u8_u16(vbslq_u16(two, enc, v))), vaddvq_u16(vandq_u16(two, bits)) as u8)
        })
    }
    /// UTF-8 of eight units in 0x800..0x10000, surrogates excluded by the caller.
    #[inline(always)]
    pub fn utf8_3(self, d: &mut [u8; 24]) {
        neon!({
            let v = self.0;
            let b0 = vorr_u8(vmovn_u16(vshrq_n_u16::<12>(v)), vdup_n_u8(0xe0));
            let b1 = vorr_u8(vand_u8(vshrn_n_u16::<6>(v), vdup_n_u8(0x3f)), vdup_n_u8(0x80));
            let b2 = vorr_u8(vand_u8(vmovn_u16(v), vdup_n_u8(0x3f)), vdup_n_u8(0x80));
            vst3_u8(d.as_mut_ptr(), uint8x8x3_t(b0, b1, b2))
        })
    }
}

impl U32x4 {
    #[inline(always)]
    pub fn load(a: &[u32; 4]) -> Self {
        Self(neon!(vld1q_u32(a.as_ptr())))
    }
    /// Whether any lane must be escaped or is a surrogate.
    #[inline(always)]
    pub fn any_special(self) -> bool {
        neon!({
            let v = self.0;
            let low = vcltq_u32(veorq_u32(v, vdupq_n_u32(2)), vdupq_n_u32(0x21));
            let sur = vceqq_u32(vandq_u32(v, vdupq_n_u32(0xffff_f800)), vdupq_n_u32(0xd800));
            vmaxvq_u32(vorrq_u32(vorrq_u32(low, vceqq_u32(v, vdupq_n_u32(b'\\' as u32))), sur)) != 0
        })
    }
    /// UTF-8 of four code points, right-aligned in four bytes per lane: the last `n` bytes of a
    /// lane count. The second result has `n - 1` in two bits per lane, lane 0 lowest.
    /// Same method as `br_pack_u32` in csrc/dumps/str_encode.h.
    #[inline(always)]
    pub fn utf8_1_4(self) -> (U8x16, u8) {
        neon!({
            let v = self.0;
            let six = vdupq_n_u32(0x3f);
            let ge2 = vcgeq_u32(v, vdupq_n_u32(0x80));
            let ge3 = vcgeq_u32(v, vdupq_n_u32(0x800));
            let ge4 = vcgeq_u32(v, vdupq_n_u32(0x10000));
            // the 4-byte form, first byte lowest
            let x = vorrq_u32(
                vorrq_u32(vshrq_n_u32::<18>(v), vshlq_n_u32::<8>(vandq_u32(vshrq_n_u32::<12>(v), six))),
                vorrq_u32(vshlq_n_u32::<16>(vandq_u32(vshrq_n_u32::<6>(v), six)), vshlq_n_u32::<24>(v)),
            );
            let enc = vorrq_u32(vandq_u32(x, vdupq_n_u32(0x3fff_ffff)), vdupq_n_u32(0x8080_80f0));
            // shorter forms use the last bytes, whose first one needs its lead marker
            let enc = vbslq_u32(ge4, enc, vorrq_u32(enc, vdupq_n_u32(0x0000_6000)));
            let enc = vbslq_u32(vbicq_u32(ge2, ge3), vorrq_u32(enc, vdupq_n_u32(0x0040_0000)), enc);
            let enc = vbslq_u32(ge2, enc, vshlq_n_u32::<24>(v));
            let len = vsubq_u32(vdupq_n_u32(0), vaddq_u32(vaddq_u32(ge2, ge3), ge4));
            let pos = vcombine_s32(vcreate_s32(2 << 32), vcreate_s32(6 << 32 | 4));
            (U8x16(vreinterpretq_u8_u32(enc)), vaddvq_u32(vshlq_u32(len, pos)) as u8)
        })
    }
}
