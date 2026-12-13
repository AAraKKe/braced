//! The two large lookup tables. In a crate of their own because of where they are put, which takes
//! an attribute that counts as unsafe.
//!
//! On macOS each segment of a library is padded to 16 KiB. `__DATA_CONST`, whose contents are made
//! read-only once the library has been loaded, always exists but holds a kilobyte; constants
//! normally go into the segment of the code. Moving these tables over fills the padding, which
//! makes the file a page smaller.
#![no_std]
#![deny(unsafe_code)]

mod pow10;
pub use pow10::POW10;

/// For lookup tables. Without this the linker may place an entry across the end of a memory page,
/// and reading one that is costs more than writing the rest of a number.
#[repr(align(64))]
pub struct Aligned<T>(pub T);
impl<T> core::ops::Deref for Aligned<T> {
    type Target = T;
    #[inline(always)]
    fn deref(&self) -> &T {
        &self.0
    }
}

/// Digits of 0..1000, with their count in the last byte.
// SAFETY: plain data in a section that is for constants.
#[allow(unsafe_code)]
#[cfg_attr(target_vendor = "apple", unsafe(link_section = "__DATA_CONST,__const"))]
pub static SMALL: Aligned<[[u8; 4]; 1000]> = Aligned({
    let mut t = [[0; 4]; 1000];
    let mut v = 0;
    while v < 1000 {
        let (a, b, c) = (b'0' + (v / 100) as u8, b'0' + (v / 10 % 10) as u8, b'0' + (v % 10) as u8);
        t[v] = if v >= 100 {
            [a, b, c, 3]
        } else if v >= 10 {
            [b, c, 0, 2]
        } else {
            [c, 0, 0, 1]
        };
        v += 1;
    }
    t
});
