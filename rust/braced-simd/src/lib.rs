//! Fixed-width vector values with a safe interface.
//!
//! Memory is only touched through `&[T; N]` / `&mut [T; N]`, so the compiler checks every access
//! at the caller. The NEON and SSE4.1 backends contain `unsafe` for one reason only: calling a
//! `#[target_feature]` intrinsic. The precondition (the CPU has NEON or SSE4.1) is established by
//! the `cfg(target_feature)` that selects the module. The exceptions are [`tail`] and [`tail_from`], which are `unsafe fn`.
//! On x86, braced is compiled for x86-64-v2, or for the same vector instructions on 32-bit systems,
//! and its C module checks for that at import.
//!
//! `portable` is plain safe Rust with identical results; it is used under Miri, on other
//! targets, and as the reference in tests.
#![no_std]
#![deny(unsafe_op_in_unsafe_fn)]

#[cfg(all(
    target_arch = "aarch64",
    target_endian = "little",
    target_feature = "neon",
    not(miri),
    not(feature = "portable")
))]
mod neon;
#[cfg(all(
    target_arch = "aarch64",
    target_endian = "little",
    target_feature = "neon",
    not(miri),
    not(feature = "portable")
))]
pub use neon::{U8x16, U16x8, U32x4, tail, tail_from};

#[cfg(all(any(target_arch = "x86_64", target_arch = "x86"), target_feature = "sse4.1", not(miri), not(feature = "portable")))]
mod sse;
#[cfg(all(any(target_arch = "x86_64", target_arch = "x86"), target_feature = "sse4.1", not(miri), not(feature = "portable")))]
pub use sse::{U8x16, U16x8, U32x4, tail, tail_from};

#[forbid(unsafe_code)]
pub mod portable;
#[cfg(any(
    not(any(
        all(target_arch = "aarch64", target_endian = "little", target_feature = "neon"),
        all(any(target_arch = "x86_64", target_arch = "x86"), target_feature = "sse4.1")
    )),
    miri,
    feature = "portable"
))]
pub use {portable::{U8x16, U16x8, U32x4}, portable_tail as tail, portable_tail_from as tail_from};

/// The `n <= 16` bytes before `end` in the top `n` lanes. The other lanes are arbitrary.
///
/// # Safety
/// The `n` bytes are initialised, and the 16 bytes before `end` belong to one live object.
#[inline(always)]
pub unsafe fn portable_tail(end: *const u8, n: usize) -> portable::U8x16 {
    let mut a = [0; 16];
    let start = 16 - n.min(16);
    // SAFETY: given. This reads nothing but the `n` bytes.
    unsafe { core::ptr::copy_nonoverlapping(end.sub(16 - start), a.as_mut_ptr().add(start), 16 - start) };
    portable::U8x16::load(&a)
}

/// The same for the `n <= 16` bytes from `start`, without reading more than 7 bytes in front of them.
///
/// # Safety
/// `n <= 16`. The `n` bytes, or one if there are none, are initialised, and they and the 7 bytes in front of them belong to one
/// live object.
#[inline(always)]
pub unsafe fn portable_tail_from(start: *const u8, n: usize) -> portable::U8x16 {
    // SAFETY: given. This reads nothing but the `n` bytes.
    unsafe { portable_tail(start.add(n), n) }
}
