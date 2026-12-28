//! A place for something that is looked up once, on whichever thread comes first.
//!
//! In a build with the GIL, only a thread that has it gets here, so whether there is a value says whether it can be read.
//! Looking at the state as well made `dumps` 2 % slower for `UUID`s and members of enums. Builds without the GIL have to look.
use crate::object::Gil;
use core::cell::UnsafeCell;
use core::sync::atomic::{AtomicU8, Ordering};

/// Whether several threads can have a [`Gil`] at the same time. In the tests they do, too.
pub const PARALLEL: bool = cfg!(any(test, gil_disabled));

/// `std::sync::OnceLock` with less code: that would be a kilobyte or two. `P`: whether `get` looks at the state.
pub struct Once<T, const P: bool = PARALLEL> {
    state: AtomicU8,
    value: UnsafeCell<Option<T>>,
}

const EMPTY: u8 = 0;
/// A thread is about to write the value.
const BUSY: u8 = 1;
const SET: u8 = 2;
// SAFETY: a value is written once, by the thread that has changed the state from `EMPTY`, and read only after that, see
// `get`. So this gives out shared references to a value that came from any thread, like `OnceLock`.
unsafe impl<T: Send + Sync, const P: bool> Sync for Once<T, P> {}
impl<T, const P: bool> Once<T, P> {
    pub const fn new() -> Self {
        const { assert!(P || cfg!(not(gil_disabled)), "threads run in parallel") };
        Once { state: AtomicU8::new(EMPTY), value: UnsafeCell::new(None) }
    }
    #[inline(always)]
    pub fn get(&self, _gil: &Gil) -> Option<&T> {
        if P && self.state.load(Ordering::Acquire) != SET {
            return None;
        }
        // SAFETY: with `P`, the state is `SET`, and nobody writes any more. Without it there is a GIL, see `new`, and this
        // thread has it, as it has a `Gil`. So nobody writes at the same time, and `set` writes only if there is no value and
        // hence no reference to one.
        unsafe { (*self.value.get()).as_ref() }
    }
    /// Gives the value back if there is one already. After this, `get` finds one in any case.
    pub fn set(&self, _gil: &mut Gil, v: T) -> Result<(), T> {
        if self.state.compare_exchange(EMPTY, BUSY, Ordering::Acquire, Ordering::Relaxed).is_err() {
            // Whoever is at it has only to copy the value, and does so with the GIL or attached. `os.fork` waits until all
            // other threads are detached (`PyOS_BeforeFork`), so a child process never finds this half done.
            while self.state.load(Ordering::Relaxed) == BUSY {
                std::thread::yield_now();
            }
            return Err(v);
        }
        // SAFETY: only one thread gets here, and there are no references yet, see `get`. The old value is `None`, so
        // nothing is dropped, and no Python code runs.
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
    use crate::object::Room;
    use core::sync::atomic::AtomicUsize;

    /// Whoever sets the value, all see the same one, also those that came too late.
    #[test]
    fn four_threads() {
        for _ in 0..if cfg!(miri) { 5 } else { 1000 } {
            let (place, set) = (Once::<String>::new(), AtomicUsize::new(0));
            let race = |i: usize| {
                let room = Room::new();
                // SAFETY: nothing here touches Python.
                let gil = &mut unsafe { Gil::assume(&room) };
                assert!(place.get(gil).is_none_or(|v| v.starts_with("value ")));
                match place.set(gil, format!("value {i}")) {
                    Ok(()) => assert_eq!(set.fetch_add(1, Ordering::Relaxed), 0),
                    Err(mine) => assert_eq!(mine, format!("value {i}")),
                }
                assert!(place.get(gil).is_some_and(|v| v.starts_with("value ")));
            };
            let race = &race;
            std::thread::scope(|s| (0..4).for_each(|i| drop(s.spawn(move || race(i)))));
            assert_eq!(set.load(Ordering::Relaxed), 1);
            assert!(place.into_inner().is_some());
        }
    }

    /// As in the module of a build with the GIL.
    #[test]
    #[cfg(not(gil_disabled))]
    fn one_thread() {
        let room = Room::new();
        // SAFETY: nothing here touches Python.
        let gil = &mut unsafe { Gil::assume(&room) };
        let place = Once::<String, false>::new();
        assert_eq!(place.get(gil), None);
        assert_eq!(place.set(gil, "first".into()), Ok(()));
        let first = place.get(gil).unwrap().as_str().as_ptr();
        assert_eq!(place.set(gil, "second".into()), Err("second".into()));
        let v = place.get(gil).unwrap();
        assert_eq!((v.as_str(), v.as_ptr()), ("first", first));
        assert_eq!(place.into_inner().as_deref(), Some("first"));
        assert_eq!(Once::<u8, false>::new().into_inner(), None);
    }
}
