//! Reference counts of builds without the GIL, as `Include/refcount.h` has them.
//!
//! An object belongs to the thread that made it. That thread counts its references in `local`, which nobody else writes, so it
//! needs no atomic addition. All other threads count theirs in `shared`. Once the owner has none left, CPython adds the two
//! up, and from then on the object belongs to nobody and all use `shared`. An object with [`IMMORTAL`] in `local` is not
//! counted.
//!
//! Only the simple cases are here. All that can free an object or change its owner is left to CPython.
use crate::layout::{IMMORTAL_LOCAL, Object, SHARED_SHIFT};
use crate::sys::Ptr;
use core::sync::atomic::{AtomicIsize, AtomicU32, AtomicUsize, Ordering};

/// The number that CPython knows this thread by, `_Py_ThreadId`: the address of the thread's own storage, which the system
/// keeps in a register. If it were another one, `self_check` would find that new objects do not belong to this thread.
#[cfg(not(miri))]
#[inline(always)]
pub fn thread_id() -> usize {
    #[cfg(not(any(
        all(target_arch = "aarch64", any(target_vendor = "apple", target_os = "linux", windows)),
        all(target_arch = "x86_64", any(target_vendor = "apple", target_os = "linux", windows)),
    )))]
    compile_error!("braced does not know how free-threaded builds of Python find the id of a thread on this system");
    let id: usize;
    // SAFETY: reads a register, or the field of the thread's storage that has its own address, and nothing else.
    unsafe {
        #[cfg(all(target_arch = "aarch64", target_vendor = "apple"))]
        core::arch::asm!("mrs {}, tpidrro_el0", out(reg) id, options(pure, nomem, nostack, preserves_flags));
        #[cfg(all(target_arch = "aarch64", target_os = "linux"))]
        core::arch::asm!("mrs {}, tpidr_el0", out(reg) id, options(pure, nomem, nostack, preserves_flags));
        #[cfg(all(target_arch = "aarch64", windows))]
        core::arch::asm!("mov {}, x18", out(reg) id, options(pure, nomem, nostack, preserves_flags));
        #[cfg(all(target_arch = "x86_64", target_vendor = "apple"))]
        core::arch::asm!("mov {}, qword ptr gs:[0]", out(reg) id, options(pure, readonly, nostack, preserves_flags));
        #[cfg(all(target_arch = "x86_64", target_os = "linux"))]
        core::arch::asm!("mov {}, qword ptr fs:[0]", out(reg) id, options(pure, readonly, nostack, preserves_flags));
        #[cfg(all(target_arch = "x86_64", windows))]
        core::arch::asm!("mov {}, qword ptr gs:[0x30]", out(reg) id, options(pure, readonly, nostack, preserves_flags));
    }
    id
}
/// Miri runs no assembly.
#[cfg(miri)]
pub fn thread_id() -> usize {
    crate::sys::PyThread_get_thread_ident() as usize
}

/// The count of its owner, and whether that is this thread.
///
/// # Safety
/// `o` is alive throughout `'a`, and the thread is attached as long as it relies on the answer.
#[inline(always)]
unsafe fn local<'a>(o: Ptr) -> (&'a AtomicU32, bool) {
    // SAFETY: given, and other threads access both fields as atomics only, too. The answer stays true: only this thread
    // changes the owner if it is the owner, or CPython while it has stopped all threads, which it cannot do to one that
    // is attached before that waits for something. Nobody makes this thread the owner.
    unsafe {
        let owner = AtomicUsize::from_ptr(&raw mut (*o).owner).load(Ordering::Relaxed);
        (AtomicU32::from_ptr(&raw mut (*o).local), owner == thread_id())
    }
}

/// `Py_INCREF`
///
/// # Safety
/// `o` is alive and the thread is attached.
#[inline(always)]
pub unsafe fn incref(o: Ptr) {
    // SAFETY: given.
    unsafe {
        let (local, mine) = local(o);
        let count = local.load(Ordering::Relaxed);
        if count == IMMORTAL_LOCAL {
        } else if mine {
            local.store(count + 1, Ordering::Relaxed);
        } else {
            // the order that CPython uses
            AtomicIsize::from_ptr(&raw mut (*o).shared).fetch_add(1 << SHARED_SHIFT, Ordering::SeqCst);
        }
    }
}

/// `Py_DECREF` if that is sure to leave the object alive and simple to do. Returns whether it was.
///
/// # Safety
/// The thread is attached. The caller gives away a reference to `o` if this returns true.
#[inline(always)]
pub unsafe fn decref_shared(o: Ptr) -> bool {
    // SAFETY: given: the object is alive as long as the reference is not given away.
    unsafe {
        let (local, mine) = local(o);
        let count = local.load(Ordering::Relaxed);
        if count == IMMORTAL_LOCAL {
            return true;
        }
        if mine && count > 1 {
            local.store(count - 1, Ordering::Relaxed);
            return true;
        }
    }
    false
}

/// The references that the owner has counted, for `self_check`. `None` if that is another thread. For an immortal object, which
/// has no owner, what is there instead of a count.
///
/// # Safety
/// `o` is alive and the thread is attached.
pub unsafe fn count(o: *const Object) -> Option<u32> {
    // SAFETY: given.
    let (local, mine) = unsafe { local(o.cast_mut()) };
    let n = local.load(Ordering::Relaxed);
    (mine || n == IMMORTAL_LOCAL).then_some(n)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sys;
    use std::sync::Barrier;
    use std::sync::atomic::AtomicPtr;
    use std::thread;

    #[test]
    fn thread_ids() {
        let (here, barrier) = (thread_id(), Barrier::new(3));
        let other = || {
            let id = thread_id();
            barrier.wait(); // all are alive now, so no number can have been used again
            assert_eq!(id, thread_id());
            id
        };
        let (a, b) = thread::scope(|s| {
            let (a, b) = (s.spawn(other), s.spawn(other));
            barrier.wait();
            (a.join().unwrap(), b.join().unwrap())
        });
        assert!(here != 0 && a != 0 && b != 0 && here != a && here != b && a != b);
        assert_eq!(here, thread_id());
    }

    #[test]
    fn counts_of_two_threads() {
        // SAFETY: the object is alive until the last line, and the threads end before that.
        unsafe {
            let o = sys::list(&[]);
            incref(o);
            assert_eq!((count(o), sys::count(o)), (Some(2), 2));
            assert!(decref_shared(o));
            assert!(!decref_shared(o), "the last reference of the owner is left to CPython");
            assert_eq!(count(o), Some(1));
            const N: isize = if cfg!(miri) { 20 } else { 10_000 };
            let place = AtomicPtr::new(o);
            let object = || place.load(Ordering::Relaxed);
            thread::scope(|s| {
                let other = || {
                    let o = object();
                    assert_eq!(count(o), None);
                    (0..N).for_each(|_| incref(o));
                    assert!(!decref_shared(o), "of a thread that is not the owner");
                };
                let others = [s.spawn(other), s.spawn(other), s.spawn(other)];
                (0..N).for_each(|_| incref(o));
                others.into_iter().for_each(|t| t.join().unwrap());
            });
            assert_eq!((count(o), sys::count(o)), (Some((1 + N) as u32), 1 + 4 * N));
            assert_eq!((*o).shared, 3 * N << SHARED_SHIFT, "the bits below the count are CPython's");
            (0..N).for_each(|_| assert!(decref_shared(o)));
            crate::tests::in_threads(1, |_| (0..3 * N).for_each(|_| sys::Py_DecRef(object())));
            sys::Py_DecRef(o);
        }
    }

    /// What CPython keeps in the two bits below the shared count stays, and the count can be negative: when other threads
    /// gave up more references than they took.
    #[test]
    fn shared_counts() {
        const ONE: isize = 1 << SHARED_SHIFT;
        // SAFETY: an object that only this thread uses, and that is not freed while its counts are changed.
        unsafe {
            let o = sys::list(&[]);
            let (owner, local) = ((*o).owner, (*o).local);
            // another thread, or nobody, once the counts were added up
            for (who, own) in [(owner ^ 64, 1), (0, 0)] {
                for bits in 0..ONE {
                    for n in [-3, -1, 0, 1, 1000] {
                        ((*o).owner, (*o).local, (*o).shared) = (who, own, n * ONE | bits);
                        assert_eq!(count(o), None);
                        incref(o);
                        assert_eq!(((*o).owner, (*o).local, (*o).shared), (who, own, (n + 1) * ONE | bits));
                        assert!(!decref_shared(o), "left to CPython");
                        assert_eq!(((*o).owner, (*o).local, (*o).shared), (who, own, (n + 1) * ONE | bits));
                    }
                }
            }
            // the owner does not look at `shared`
            ((*o).owner, (*o).local, (*o).shared) = (owner, local, -2 * ONE | 2);
            incref(o);
            assert!(decref_shared(o) && !decref_shared(o));
            assert_eq!(((*o).local, (*o).shared), (local, -2 * ONE | 2));
            (*o).shared = 0;
            sys::Py_DecRef(o);
        }
    }

    /// As in CPython, an object that has been counted up to that number is not counted any more.
    #[test]
    fn up_to_immortal() {
        // SAFETY: as above.
        unsafe {
            let o = sys::list(&[]);
            (*o).local = IMMORTAL_LOCAL - 1;
            assert!(decref_shared(o));
            incref(o);
            incref(o);
            assert_eq!((*o).local, IMMORTAL_LOCAL);
            incref(o);
            assert!(decref_shared(o));
            assert_eq!(((*o).local, (*o).shared), (IMMORTAL_LOCAL, 0));
            (*o).local = 1;
            sys::Py_DecRef(o);
        }
    }

    #[test]
    fn immortal() {
        // SAFETY: a static object, which nobody writes to.
        unsafe {
            let none = &raw mut sys::_Py_NoneStruct;
            incref(none);
            assert!(decref_shared(none) && decref_shared(none));
            assert_eq!(((*none).local, (*none).shared), (IMMORTAL_LOCAL, 0));
        }
    }
}
