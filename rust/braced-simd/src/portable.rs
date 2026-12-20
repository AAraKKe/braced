use core::array::from_fn;

#[derive(Clone, Copy)]
pub struct U8x16([u8; 16]);
#[derive(Clone, Copy)]
pub struct U16x8([u16; 8]);
#[derive(Clone, Copy)]
pub struct U32x4([u32; 4]);

fn mask(b: bool) -> u8 {
    if b { 0xff } else { 0 }
}

impl U8x16 {
    #[inline(always)]
    pub fn load(a: &[u8; 16]) -> Self {
        Self(*a)
    }
    #[inline(always)]
    pub fn store(self, d: &mut [u8; 16]) {
        *d = self.0
    }
    #[inline(always)]
    pub fn from_halves(lo: u64, hi: u64) -> Self {
        Self((lo as u128 | (hi as u128) << 64).to_le_bytes())
    }
    #[inline(always)]
    pub fn low_half(self) -> u64 {
        u128::from_le_bytes(self.0) as u64
    }
    #[inline(always)]
    pub fn high_half(self) -> u64 {
        (u128::from_le_bytes(self.0) >> 64) as u64
    }
    #[inline(always)]
    pub fn splat(b: u8) -> Self {
        Self([b; 16])
    }
    #[inline(always)]
    pub fn or(self, o: Self) -> Self {
        Self(from_fn(|i| self.0[i] | o.0[i]))
    }
    #[inline(always)]
    pub fn escapes(self) -> Self {
        Self(self.0.map(|b| mask(b < 0x20 || b == b'"' || b == b'\\')))
    }
    #[inline(always)]
    pub fn controls(self) -> Self {
        Self(self.0.map(|b| mask(b < 0x20)))
    }
    #[inline(always)]
    pub fn high(self) -> Self {
        Self(self.0.map(|b| mask(b >= 0x80)))
    }
    #[inline(always)]
    pub fn nonzero(self) -> Self {
        Self(self.0.map(|b| mask(b != 0)))
    }
    #[inline(always)]
    pub fn any(self) -> bool {
        self.0 != [0; 16]
    }
    #[inline(always)]
    pub fn bits(self) -> u16 {
        self.0.iter().enumerate().fold(0, |m, (i, &b)| m | ((b & 1) as u16) << i)
    }
    #[inline(always)]
    pub fn nibbles(self) -> u64 {
        self.0.iter().enumerate().fold(0, |m, (i, &b)| m | ((b & 0xf) as u64) << (4 * i))
    }
    #[inline(always)]
    pub fn lookup(self, idx: Self) -> Self {
        Self(idx.0.map(|i| self.0.get(i as usize).copied().unwrap_or(0)))
    }
    #[inline(always)]
    pub fn lookup_high(self, idx: Self) -> Self {
        self.lookup(idx)
    }
    #[inline(always)]
    pub fn length(self) -> usize {
        self.0.iter().rposition(|&b| b != 0).unwrap_or(0) + 1
    }
    #[inline(always)]
    pub fn lookup2(self, b: Self, idx: Self) -> Self {
        Self(idx.0.map(|i| match i {
            0..16 => self.0[i as usize],
            16..32 => b.0[i as usize - 16],
            _ => 0,
        }))
    }
    #[inline(always)]
    pub fn lookup_or(self, idx: Self, fill: Self) -> Self {
        Self(from_fn(|i| self.0.get(idx.0[i] as usize).copied().unwrap_or(fill.0[i])))
    }
    #[inline(always)]
    pub fn widen(self) -> (U16x8, U16x8) {
        (U16x8(from_fn(|i| self.0[i] as u16)), U16x8(from_fn(|i| self.0[8 + i] as u16)))
    }
    #[inline(always)]
    pub fn digits16(mut v: u64) -> Self {
        let mut d = [0; 16];
        for b in d.iter_mut().rev() {
            *b = (v % 10) as u8;
            v /= 10;
        }
        Self(d)
    }
    /// The 16 decimal digits (0..=9) of `hi` and `lo`, both < 10^8, most significant first.
    #[inline(always)]
    pub fn digits8x2(hi: u64, lo: u64) -> Self {
        Self::digits16(hi * 100_000_000 + lo)
    }
}

fn special(c: u32) -> bool {
    c < 0x20 || c == b'"' as u32 || c == b'\\' as u32 || c & 0xffff_f800 == 0xd800
}

impl U16x8 {
    #[inline(always)]
    pub fn load(a: &[u16; 8]) -> Self {
        Self(*a)
    }
    #[inline(always)]
    pub fn from_bytes(b: U8x16) -> Self {
        Self(from_fn(|i| u16::from_le_bytes([b.0[2 * i], b.0[2 * i + 1]])))
    }
    #[inline(always)]
    pub fn to_bytes(self) -> U8x16 {
        U8x16(from_fn(|i| self.0[i / 2].to_le_bytes()[i % 2]))
    }
    #[inline(always)]
    pub fn max(self) -> u16 {
        self.0.iter().fold(0, |m, &v| m.max(v))
    }
    #[inline(always)]
    pub fn min(self) -> u16 {
        self.0.iter().fold(u16::MAX, |m, &v| m.min(v))
    }
    #[inline(always)]
    pub fn any_escape(self) -> bool {
        self.0.iter().any(|&c| c < 0x20 || c == b'"' as u16 || c == b'\\' as u16)
    }
    #[inline(always)]
    pub fn any_surrogate(self) -> bool {
        self.0.iter().any(|&c| c & 0xf800 == 0xd800)
    }
    #[inline(always)]
    pub fn widen(self) -> (U32x4, U32x4) {
        (U32x4(from_fn(|i| self.0[i] as u32)), U32x4(from_fn(|i| self.0[4 + i] as u32)))
    }
    #[inline(always)]
    pub fn utf8_1_2(self) -> (U8x16, u8) {
        let lanes = self.0.map(|v| match v {
            0..0x80 => v.to_le_bytes(),
            _ => [0xc0 | (v >> 6) as u8, 0x80 | (v & 0x3f) as u8],
        });
        let two = self.0.iter().enumerate().fold(0, |m, (i, &v)| m | ((v >= 0x80) as u8) << i);
        (U8x16(from_fn(|i| lanes[i / 2][i % 2])), two)
    }
    #[inline(always)]
    pub fn utf8_3(self, d: &mut [u8; 24]) {
        *d = from_fn(|i| {
            let v = self.0[i / 3];
            match i % 3 {
                0 => 0xe0 | (v >> 12) as u8,
                1 => 0x80 | (v >> 6 & 0x3f) as u8,
                _ => 0x80 | (v & 0x3f) as u8,
            }
        })
    }
}

impl U32x4 {
    #[inline(always)]
    pub fn load(a: &[u32; 4]) -> Self {
        Self(*a)
    }
    #[inline(always)]
    pub fn any_special(self) -> bool {
        self.0.iter().any(|&c| special(c))
    }
    /// The bytes of a lane that do not count are unspecified.
    #[inline(always)]
    pub fn utf8_1_4(self) -> (U8x16, u8) {
        let t = |v: u32, s: u32| 0x80 | (v >> s & 0x3f) as u8;
        let lanes = self.0.map(|v| match v {
            0..0x80 => [0, 0, 0, v as u8],
            0x80..0x800 => [0, 0, 0xc0 | (v >> 6) as u8, t(v, 0)],
            0x800..0x1_0000 => [0, 0xe0 | (v >> 12) as u8, t(v, 6), t(v, 0)],
            _ => [0xf0 | (v >> 18 & 7) as u8, t(v, 12), t(v, 6), t(v, 0)],
        });
        let more = |v| (v >= 0x80) as u8 + (v >= 0x800) as u8 + (v >= 0x1_0000) as u8;
        let code = self.0.iter().enumerate().fold(0, |m, (i, &v)| m | more(v) << (2 * i));
        (U8x16(from_fn(|i| lanes[i / 4][i % 4])), code)
    }
}
