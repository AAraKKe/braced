//! How much native stack is left. Before Python 3.14, `Py_EnterRecursiveCall` counts calls against
//! a limit that assumes a large stack and that the program can raise. Since then it compares the
//! stack pointer with the end of the thread's stack, but leaves less room than we want.
/// Stack that has to be left for going on: an eighth of it within these limits. Between two checks
/// there are at most 16 containers, for which the lower limit is ample, or one callback. Python
/// code in callbacks does no checks before 3.14, hence more if there is more.
const RESERVE: core::ops::RangeInclusive<usize> = 64 * 1024..=1024 * 1024;

/// Whether there is little stack left. Where the system does not say, only Python's count helps.
#[inline(always)]
pub fn low() -> bool {
    let local = 0u8;
    let here = &raw const local as usize;
    let (end, reserve) = end();
    // on a stack other than the thread's own nothing is known
    here.checked_sub(end).is_some_and(|left| left < reserve)
}

/// Lowest address of the thread's stack and how much to leave.
#[cfg(not(all(windows, not(miri))))]
#[inline(always)]
fn end() -> (usize, usize) {
    use core::cell::Cell;
    thread_local! {
        /// 0: not asked yet
        static END: Cell<(usize, usize)> = const { Cell::new((0, 0)) };
    }
    END.with(|end| {
        if end.get().0 == 0 {
            end.set(find().map_or((1, 0), |(low, size)| (low, reserve(size))));
        }
        end.get()
    })
}

#[inline(always)]
fn reserve(size: usize) -> usize {
    (size / 8).clamp(*RESERVE.start(), *RESERVE.end())
}

#[cfg(all(target_vendor = "apple", not(miri)))]
#[cold]
#[inline(never)]
/// Lowest address and size.
fn find() -> Option<(usize, usize)> {
    use core::ffi::c_void;
    unsafe extern "C" {
        safe fn pthread_self() -> *mut c_void;
        fn pthread_get_stackaddr_np(t: *mut c_void) -> *mut c_void;
        fn pthread_get_stacksize_np(t: *mut c_void) -> usize;
    }
    let me = pthread_self();
    // SAFETY: the calling thread exists.
    let (top, size) = unsafe { (pthread_get_stackaddr_np(me) as usize, pthread_get_stacksize_np(me)) };
    Some((top.checked_sub(size)?, size))
}

#[cfg(all(target_os = "linux", not(miri)))]
#[cold]
#[inline(never)]
/// Lowest address and size.
fn find() -> Option<(usize, usize)> {
    use core::ffi::{c_int, c_ulong, c_void};
    /// `pthread_attr_t`: 56 bytes on 64-bit glibc and musl (64 on glibc for AArch64).
    type Attr = [c_ulong; 16];
    unsafe extern "C" {
        safe fn pthread_self() -> c_ulong;
        fn pthread_getattr_np(t: c_ulong, attr: *mut Attr) -> c_int;
        fn pthread_attr_getstack(attr: *const Attr, addr: *mut *mut c_void, size: *mut usize) -> c_int;
        fn pthread_attr_destroy(attr: *mut Attr) -> c_int;
    }
    let mut attr: Attr = [0; 16];
    let (mut addr, mut size) = (core::ptr::null_mut(), 0);
    // SAFETY: the calling thread exists, `attr` is larger than the type, and it is only read and
    // destroyed after it has been filled in.
    unsafe {
        if pthread_getattr_np(pthread_self(), &mut attr) != 0 {
            return None;
        }
        let r = pthread_attr_getstack(&attr, &mut addr, &mut size);
        pthread_attr_destroy(&mut attr);
        (r == 0).then(|| may_grow(addr as usize, size))
    }
}

#[cfg(all(target_os = "linux", not(miri), not(target_env = "musl")))]
fn may_grow(low: usize, size: usize) -> (usize, usize) {
    (low, size)
}

/// musl gives the part of the main thread's stack that was used so far. It may grow to the resource
/// limit, and the kernel keeps at least 128 MiB of address space free for that.
#[cfg(all(target_os = "linux", not(miri), target_env = "musl"))]
fn may_grow(low: usize, size: usize) -> (usize, usize) {
    use core::ffi::c_int;
    const RLIMIT_STACK: c_int = 3;
    unsafe extern "C" {
        safe fn getpid() -> c_int;
        safe fn gettid() -> c_int;
        fn getrlimit(resource: c_int, limits: *mut [u64; 2]) -> c_int;
    }
    let mut limits = [0u64; 2]; // soft, hard
    // SAFETY: `struct rlimit` is two `rlim_t`, which musl defines as 64-bit everywhere.
    if getpid() != gettid() || unsafe { getrlimit(RLIMIT_STACK, &mut limits) } != 0 {
        return (low, size);
    }
    let more = (limits[0].min(128 << 20) as usize).saturating_sub(size);
    let more = more.min(low);
    (low - more, size + more)
}

/// The same for Windows, where a thread can have several stacks, its fibers, and the system knows
/// which one is in use. Hence nothing is remembered; asking only reads the thread's own data.
#[cfg(all(windows, not(miri)))]
#[inline]
fn end() -> (usize, usize) {
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetCurrentThreadStackLimits(low: *mut usize, high: *mut usize);
        fn SetThreadStackGuarantee(size: *mut u32) -> i32;
    }
    /// The last pages, which catch the overflow.
    const GUARD: usize = 3 * 4096;
    let (mut low, mut high, mut guarantee) = (0, 0, 0);
    // SAFETY: all are valid for writes. A guarantee of 0 changes nothing and returns the current one:
    // what is kept for handlers of a stack overflow, at the low end.
    unsafe {
        GetCurrentThreadStackLimits(&mut low, &mut high);
        SetThreadStackGuarantee(&mut guarantee);
    }
    (low, reserve(high.saturating_sub(low)) + guarantee as usize + GUARD)
}

#[cfg(any(miri, not(any(target_vendor = "apple", target_os = "linux", windows))))]
/// Lowest address and size.
fn find() -> Option<(usize, usize)> {
    None
}

#[cfg(test)]
#[test]
fn small_stack() {
    #[inline(never)]
    fn down(n: usize) -> usize {
        let frame = core::hint::black_box([0u8; 1024]);
        if low() { n } else { down(n + 1) + core::hint::black_box(frame[n % 1024]) as usize }
    }
    if cfg!(miri) {
        return;
    }
    for size in [256 * 1024, 1024 * 1024, 16 * 1024 * 1024] {
        let n = std::thread::Builder::new().stack_size(size).spawn(|| down(0)).unwrap().join().unwrap();
        assert!(0 < n && n * 1024 < size - RESERVE.start() / 2, "{n} frames in {size}");
    }
}
