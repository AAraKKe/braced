//! A place for something that is looked up once, on whichever thread comes first.
//!
//! In a build with the GIL, only a thread that has it gets here, so whether there is a value says whether it can be read.
//! Looking at the state as well made `dumps` 2 % slower for `UUID`s and members of enums. The tests have no GIL and look at it.
use core::cell::UnsafeCell;
use core::sync::atomic::{AtomicU8, Ordering};

/// `std::sync::OnceLock` with less code: that would be a kilobyte or two.
pub struct Once<T> {
    state: AtomicU8,
    value: UnsafeCell<Option<T>>,
}
/// Whether threads can be in here at the same time.
const PARALLEL: bool = cfg!(any(test, gil_disabled));

const EMPTY: u8 = 0;
/// A thread is about to write the value.
const BUSY: u8 = 1;
const SET: u8 = 2;
// SAFETY: a value is written once, by the thread that has changed the state from `EMPTY`, and read only after that, see
// `get`. So this gives out shared references to a value that came from any thread, like `OnceLock`.
unsafe impl<T: Send + Sync> Sync for Once<T> {}
impl<T> Once<T> {
    pub const fn new() -> Self {
        Once { state: AtomicU8::new(EMPTY), value: UnsafeCell::new(None) }
    }
    #[inline(always)]
    pub fn get(&self) -> Option<&T> {
        if PARALLEL && self.state.load(Ordering::Acquire) != SET {
            return None;
        }
        // SAFETY: nobody writes any more once the state is `SET`. Otherwise this thread has the GIL, `set` runs no Python
        // code, and it writes only if there is no value and hence no reference to one.
        unsafe { (*self.value.get()).as_ref() }
    }
    /// Gives the value back if there is one already. After this, `get` finds one in any case.
    pub fn set(&self, v: T) -> Result<(), T> {
        if self.state.compare_exchange(EMPTY, BUSY, Ordering::Acquire, Ordering::Relaxed).is_err() {
            // Whoever is at it has only to copy the value.
            while self.state.load(Ordering::Relaxed) == BUSY {
                std::thread::yield_now();
            }
            return Err(v);
        }
        // SAFETY: only one thread gets here, and there are no references yet, see `get`. The old value is `None`, so
        // nothing is dropped.
        unsafe { self.value.get().write(Some(v)) };
        self.state.store(SET, Ordering::Release);
        Ok(())
    }
    pub fn into_inner(self) -> Option<T> {
        self.value.into_inner()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use core::sync::atomic::AtomicUsize;

    /// Whoever sets the value, all see the same one, also those that came too late.
    #[test]
    fn four_threads() {
        for _ in 0..if cfg!(miri) { 5 } else { 1000 } {
            let (place, set) = (Once::<String>::new(), AtomicUsize::new(0));
            let race = |i: usize| {
                assert!(place.get().is_none_or(|v| v.starts_with("value ")));
                match place.set(format!("value {i}")) {
                    Ok(()) => assert_eq!(set.fetch_add(1, Ordering::Relaxed), 0),
                    Err(mine) => assert_eq!(mine, format!("value {i}")),
                }
                assert!(place.get().is_some_and(|v| v.starts_with("value ")));
            };
            let race = &race;
            std::thread::scope(|s| (0..4).for_each(|i| drop(s.spawn(move || race(i)))));
            assert_eq!(set.load(Ordering::Relaxed), 1);
            assert!(place.into_inner().is_some());
        }
        assert_eq!(Once::<u8>::new().into_inner(), None);
    }
}
