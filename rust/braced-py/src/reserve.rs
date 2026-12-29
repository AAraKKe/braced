//! The allocator of the module: the system's, and a small reserve for a panic that finds no memory.
//!
//! A panic allocates the text of its message if it has arguments (every bounds check of `core`), then
//! the box of its payload, then the exception object of the unwinder, and the standard library ends
//! the process if one of these fails. While the current thread panics, a request that the system
//! refuses is served from [`RESERVE`] instead, and the panic still becomes `SystemError`.
//!
//! Whether the thread panics is `std::thread::panicking()`, which relies on two properties of the
//! standard library, the same in 1.89 (the oldest supported Rust) and 1.100.1 (the one the wheels are
//! built with); a build with another Rust is covered only by the tests that check them:
//! - `std::panicking::panic_with_hook` (`rust_panic_with_hook` in 1.89) raises the panic count first, before the text of the message is
//!   written (`payload.get()` for the hook) and before the payload and the exception object are
//!   allocated, and the count stays raised until the panic is caught. `tests/security/
//!   test_dumps_panic.py` makes each allocation of a panic fail in turn, also for a panic through a
//!   bounds check;
//! - `panic_count::count_is_zero` reads only a counter of the process while that is zero, and touches
//!   no thread-local storage, which some systems allocate on first use, ending the process if that
//!   fails. So asking outside a panic is safe. `tests/security/test_dumps_panic.py` also makes every
//!   allocation of a new thread fail from a request of Rust on, which asks.
//!
//! The counter is that of every thread, so while one thread panics, asking on another reads that
//! thread's storage. With the GIL that cannot happen: the module's Rust code runs only with it, and
//! from the start of a panic until it is caught it runs no Python code and keeps the GIL, so no
//! other thread runs the module's code meanwhile. Without the GIL it can: if one thread panics, which
//! takes a mistake in this module, and at that moment the system refuses memory to another, then the
//! other one asks, and if it has never used this storage and the system refuses that memory, too, the
//! process ends.
//!
//! The standard library's thread-local storage must not come from this allocator, or asking would
//! call it again: it is the system's own on every target that braced is built for.
//!
//! It is only asked when the system has refused a request that a block of the reserve can hold, so
//! not for the large requests of `dumps` (the output, long strings), which fail in the ordinary way.
//! The count is that of this module alone: the module links a standard library of its own and exports
//! nothing but its init function, so this allocator is that of the module alone, too.
use core::alloc::{GlobalAlloc, Layout};
use core::cell::UnsafeCell;
use core::sync::atomic::{AtomicU32, Ordering};
use std::alloc::System;

/// Bytes in each block. The messages of this crate's panics are fixed and short. The longest message
/// that a panic of the standard library can have here is that of slicing a `str` at a wrong index,
/// which in 1.89 quotes at most 256 bytes of the `str`: under 400 bytes. While the text is written its buffer
/// grows to at most twice the length it needs, so under 800 bytes.
const BLOCK: usize = 1024;
/// Blocks in the reserve. A panic holds at most three at once: the text of its message, the
/// payload's box, and the exception object; the text grows within its block.
const BLOCKS: usize = 8;

#[repr(C, align(16))]
struct Reserve(UnsafeCell<[[u8; BLOCK]; BLOCKS]>);
// SAFETY: every block is used by at most one owner, which `USED` ensures.
unsafe impl Sync for Reserve {}

static RESERVE: Reserve = Reserve(UnsafeCell::new([[0; BLOCK]; BLOCKS]));
/// Bit `i` set: block `i` is in use.
static USED: AtomicU32 = AtomicU32::new(0);

pub struct Allocator;

#[global_allocator]
static ALLOCATOR: Allocator = Allocator;

fn start() -> *mut u8 {
    RESERVE.0.get().cast()
}

/// The index of the block `p` is in, if it is in the reserve.
#[inline(always)]
fn block(p: *mut u8) -> Option<usize> {
    let at = p.addr().wrapping_sub(start().addr());
    (at < BLOCK * BLOCKS).then_some(at / BLOCK)
}

fn fits(layout: Layout) -> bool {
    layout.size() <= BLOCK && layout.align() <= 16
}

/// A free block for `layout`, or null.
fn take(layout: Layout) -> *mut u8 {
    if !fits(layout) {
        return core::ptr::null_mut();
    }
    let mut used = USED.load(Ordering::Relaxed);
    loop {
        let i = (!used).trailing_zeros() as usize;
        if i >= BLOCKS {
            return core::ptr::null_mut();
        }
        match USED.compare_exchange_weak(used, used | 1 << i, Ordering::Acquire, Ordering::Relaxed) {
            Ok(_) => return start().wrapping_add(i * BLOCK),
            Err(now) => used = now,
        }
    }
}

fn give(i: usize) {
    USED.fetch_and(!(1 << i), Ordering::Release);
}

/// For a request that the system refused: a block, if the thread panics and one is free, or null.
#[cold]
#[inline(never)]
fn refused(layout: Layout) -> *mut u8 {
    if fits(layout) && std::thread::panicking() { take(layout) } else { core::ptr::null_mut() }
}

/// [`refused`], with the block filled with zeros.
#[cold]
#[inline(never)]
fn refused_zeroed(layout: Layout) -> *mut u8 {
    let p = refused(layout);
    if !p.is_null() {
        // SAFETY: a block of at least `layout.size()` bytes that nobody else uses.
        unsafe { p.write_bytes(0, layout.size()) };
    }
    p
}

// SAFETY: blocks of the reserve are 16-aligned and BLOCK long, handed out once until given back, and
// recognised by their address; everything else goes to `System` with the layout it was asked for.
// None of the functions can unwind.
unsafe impl GlobalAlloc for Allocator {
    /// # Safety
    /// That of [`GlobalAlloc::alloc`].
    #[inline(never)]
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        // SAFETY: the caller's contract is that of `System`.
        let p = unsafe { System.alloc(layout) };
        if p.is_null() { refused(layout) } else { p }
    }

    /// # Safety
    /// That of [`GlobalAlloc::alloc_zeroed`].
    #[inline(never)]
    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        // SAFETY: as above.
        let p = unsafe { System.alloc_zeroed(layout) };
        if p.is_null() { refused_zeroed(layout) } else { p }
    }

    /// # Safety
    /// That of [`GlobalAlloc::dealloc`]: `p` came from this allocator with `layout`.
    #[inline(never)]
    unsafe fn dealloc(&self, p: *mut u8, layout: Layout) {
        match block(p) {
            Some(i) => give(i),
            // SAFETY: not from the reserve, so from `System` with this layout.
            None => unsafe { System.dealloc(p, layout) },
        }
    }

    /// # Safety
    /// That of [`GlobalAlloc::realloc`]: `p` came from this allocator with `layout`, and `size` is
    /// non-zero and fits that alignment.
    #[inline(never)]
    unsafe fn realloc(&self, p: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        // SAFETY: the caller ensures that this layout is valid.
        let new = unsafe { Layout::from_size_align_unchecked(size, layout.align()) };
        let q = if block(p).is_none() {
            // SAFETY: from `System` with this layout; the caller ensures `size` is valid for it.
            let q = unsafe { System.realloc(p, layout, size) };
            if !q.is_null() {
                return q;
            }
            // Refused: a block, as for `alloc`, if the thread panics.
            refused(new)
        } else if size <= BLOCK {
            // A block holds BLOCK bytes whatever was asked for, with the same alignment.
            return p;
        } else {
            // SAFETY: a valid layout of non-zero size, as `size` is non-zero for `realloc`.
            unsafe { System.alloc(new) }
        };
        if !q.is_null() {
            // SAFETY: both are valid for the smaller size, and they are different allocations.
            unsafe { core::ptr::copy_nonoverlapping(p, q, layout.size().min(size)) };
            // SAFETY: `p` was allocated with `layout` by this allocator.
            unsafe { self.dealloc(p, layout) };
        }
        q
    }
}

#[cfg(test)]
pub mod tests;
