//! How much native stack is left. Before Python 3.14, `Py_EnterRecursiveCall` counts calls against
//! a limit that assumes a large stack and that the program can raise. Since then it compares the
//! stack pointer with the end of the thread's stack, but leaves less room than we want.
use crate::object::NoMemory;

/// Stack that has to be left for going on: an eighth of it within these limits. Between two checks
/// there are at most 16 containers, for which the lower limit is ample, or one callback. Python
/// code in callbacks does no checks before 3.14, hence more if there is more.
const RESERVE: core::ops::RangeInclusive<usize> = 64 * 1024..=1024 * 1024;

/// Whether there is little stack left. Where the system does not say, only Python's count helps.
#[inline(always)]
pub fn low() -> Result<bool, NoMemory> {
    let local = 0u8;
    let here = &raw const local as usize;
    let (end, reserve) = end()?;
    // on a stack other than the thread's own nothing is known
    Ok(here.checked_sub(end).is_some_and(|left| left < reserve))
}

/// Called when the module is imported.
pub fn init() {
    #[cfg(not(any(windows, miri)))]
    memo::init();
}

/// Lowest address of the thread's stack and how much to leave.
#[cfg(any(miri, not(windows)))]
#[inline(always)]
fn end() -> Result<(usize, usize), NoMemory> {
    #[cfg(not(miri))]
    if let Some(known) = memo::get() {
        return Ok(known);
    }
    ask()
}

#[cfg(any(miri, not(windows)))]
#[cold]
#[inline(never)]
fn ask() -> Result<(usize, usize), NoMemory> {
    let found = find()?.map(|(low, size)| (low, reserve(size)));
    #[cfg(not(miri))]
    return Ok(memo::set(found));
    #[cfg(miri)]
    Ok(found.unwrap_or((usize::MAX, 0)))
}

/// What `find` said, for each thread, as asking again takes long. It is one word, which the C library
/// keeps. A `thread_local!` would be simpler, but if there is no memory for one, the C library ends
/// the process. Here nothing is kept then, and the next call asks again.
#[cfg(not(any(windows, miri)))]
mod memo {
    use core::ffi::{c_int, c_void};
    use core::sync::atomic::{AtomicUsize, Ordering};

    #[cfg(target_vendor = "apple")]
    type Key = core::ffi::c_ulong;
    #[cfg(not(target_vendor = "apple"))]
    type Key = core::ffi::c_uint;
    unsafe extern "C" {
        fn pthread_key_create(key: *mut Key, destructor: Option<unsafe extern "C" fn(*mut c_void)>) -> c_int;
        fn pthread_key_delete(key: Key) -> c_int;
        fn pthread_getspecific(key: Key) -> *mut c_void;
        fn pthread_setspecific(key: Key, value: *const c_void) -> c_int;
    }

    /// Never deleted: CPython does not unload modules.
    static KEY: AtomicUsize = AtomicUsize::new(NONE);
    const NONE: usize = usize::MAX;
    /// The word has the end of the stack, rounded up to this, and the reserve in units of it.
    const PAGE: usize = 4096;
    const _: () = assert!(*super::RESERVE.end() / PAGE < PAGE && *super::RESERVE.start() >= PAGE);
    /// An end that is above every stack. Not 0, which means that nothing has been kept.
    const UNKNOWN: (usize, usize) = (usize::MAX & !(PAGE - 1), 0);

    fn key() -> Option<Key> {
        let key = KEY.load(Ordering::Acquire);
        (key != NONE).then_some(key as Key)
    }

    pub fn init() {
        if key().is_some() {
            return;
        }
        let mut new = 0;
        // SAFETY: `new` is valid for writes. A key that another thread made in the meantime stays, and
        // nobody has used the new one.
        unsafe {
            if pthread_key_create(&mut new, None) == 0
                && KEY.compare_exchange(NONE, new as usize, Ordering::AcqRel, Ordering::Acquire).is_err()
            {
                pthread_key_delete(new);
            }
        }
    }

    #[inline(always)]
    pub fn get() -> Option<(usize, usize)> {
        // SAFETY: the key exists.
        let word = unsafe { pthread_getspecific(key()?) } as usize;
        (word != 0).then_some((word & !(PAGE - 1), word % PAGE * PAGE))
    }

    /// Returns what `get` will.
    pub fn set(found: Option<(usize, usize)>) -> (usize, usize) {
        let (end, reserve) = match found {
            Some((end, reserve)) => (end.next_multiple_of(PAGE), reserve & !(PAGE - 1)),
            None => UNKNOWN,
        };
        if let Some(key) = key() {
            // SAFETY: the key exists, and the value is not used as a pointer. If it cannot be kept,
            // `get` returns `None` as before.
            unsafe { pthread_setspecific(key, (end | (reserve / PAGE)) as *const c_void) };
        }
        (end, reserve)
    }
}

#[inline(always)]
fn reserve(size: usize) -> usize {
    (size / 8).clamp(*RESERVE.start(), *RESERVE.end())
}

#[cfg(all(target_vendor = "apple", not(miri)))]
#[cold]
#[inline(never)]
/// Lowest address and size.
fn find() -> Result<Option<(usize, usize)>, NoMemory> {
    use core::ffi::c_void;
    unsafe extern "C" {
        safe fn pthread_self() -> *mut c_void;
        fn pthread_get_stackaddr_np(t: *mut c_void) -> *mut c_void;
        fn pthread_get_stacksize_np(t: *mut c_void) -> usize;
    }
    let me = pthread_self();
    // SAFETY: the calling thread exists.
    let (top, size) = unsafe { (pthread_get_stackaddr_np(me) as usize, pthread_get_stacksize_np(me)) };
    Ok(top.checked_sub(size).map(|low| (low, size)))
}

#[cfg(all(target_os = "linux", not(miri)))]
#[cold]
#[inline(never)]
/// Lowest address and size.
fn find() -> Result<Option<(usize, usize)>, NoMemory> {
    use core::ffi::{c_int, c_ulong, c_void};
    /// `pthread_attr_t`: 56 bytes on 64-bit glibc and musl (64 on glibc for AArch64).
    type Attr = [c_ulong; 16];
    const ENOMEM: c_int = 12;
    unsafe extern "C" {
        safe fn pthread_self() -> c_ulong;
        fn pthread_getattr_np(t: c_ulong, attr: *mut Attr) -> c_int;
        fn pthread_attr_getstack(attr: *const Attr, addr: *mut *mut c_void, size: *mut usize) -> c_int;
        fn pthread_attr_destroy(attr: *mut Attr) -> c_int;
        safe fn __errno_location() -> *mut c_int;
    }
    let mut attr: Attr = [0; 16];
    let (mut addr, mut size) = (core::ptr::null_mut(), 0);
    // SAFETY: the calling thread exists and has an `errno`, `attr` is larger than the type, and it is
    // only read and destroyed after it has been filled in.
    unsafe {
        // For the main thread, glibc reads a file, and if that fails, only `errno` may say why. What an
        // earlier call has left there says nothing.
        *__errno_location() = 0;
        let r = pthread_getattr_np(pthread_self(), &mut attr);
        if r != 0 {
            let no_memory = r == ENOMEM || *__errno_location() == ENOMEM;
            return if no_memory { Err(NoMemory) } else { Ok(None) };
        }
        let r = pthread_attr_getstack(&attr, &mut addr, &mut size);
        pthread_attr_destroy(&mut attr);
        Ok((r == 0).then(|| may_grow(addr as usize, size)))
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
fn end() -> Result<(usize, usize), NoMemory> {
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
    Ok((low, reserve(high.saturating_sub(low)) + guarantee as usize + GUARD))
}

#[cfg(any(miri, not(any(target_vendor = "apple", target_os = "linux", windows))))]
/// Lowest address and size.
fn find() -> Result<Option<(usize, usize)>, NoMemory> {
    Ok(None)
}

#[cfg(test)]
#[test]
fn small_stack() {
    #[inline(never)]
    fn down(n: usize) -> usize {
        let frame = core::hint::black_box([0u8; 1024]);
        if low().unwrap() { n } else { down(n + 1) + core::hint::black_box(frame[n % 1024]) as usize }
    }
    if cfg!(miri) {
        return;
    }
    init();
    for size in [256 * 1024, 1024 * 1024, 16 * 1024 * 1024] {
        // The stack can be larger than that: glibc uses those of threads that have ended again, up to four times the size.
        let run = || {
            let local = 0u8;
            let real = (&raw const local as usize).saturating_sub(end().unwrap().0);
            (real, down(0))
        };
        let (real, n) = std::thread::Builder::new().stack_size(size).spawn(run).unwrap().join().unwrap();
        assert!(real > size / 2, "{real} bytes of stack instead of {size}");
        assert!(0 < n && n * 1024 < real - RESERVE.start() / 2, "{n} frames in {real}, {size} asked for");
    }
}
