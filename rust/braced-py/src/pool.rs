//! What calls keep for later ones in a build without the GIL, where several run at the same time.
//!
//! There is a fixed number of places, and each has a state that is changed with atomic operations. Nobody waits: who finds a
//! place in use goes on to the next. So nothing here can hang, also not in a child that was forked while another thread was
//! at it. A thread begins with a place that depends on its identifier, and usually finds there what it has left.
use core::cell::UnsafeCell;
use core::sync::atomic::{AtomicU8, AtomicUsize, Ordering};

/// A power of two.
const PLACES: usize = 64;

/// The place with which this thread begins. The identifiers are addresses, so all of their bits have to take part.
#[inline(always)]
fn first() -> usize {
    ((crate::object::biased::thread_id() as u64).wrapping_mul(0x9e37_79b9_7f4a_7c15) >> 32) as usize
}

/// In a pair of cache lines of its own, because some processors fetch them in pairs.
#[repr(align(128))]
struct Place<T> {
    state: AtomicU8,
    value: UnsafeCell<Option<T>>,
}
const EMPTY: u8 = 0;
/// A thread is moving the value in or out.
const BUSY: u8 = 1;
const FULL: u8 = 2;

impl<T> Place<T> {
    /// Whether the state was `from` and is `BUSY` now. Looks first, because the exchange takes the cache line away from others
    /// in any case.
    #[inline(always)]
    fn begin(&self, from: u8) -> bool {
        self.state.load(Ordering::Relaxed) == from
            && self.state.compare_exchange(from, BUSY, Ordering::Acquire, Ordering::Relaxed).is_ok()
    }
}

/// Values that nobody uses at the moment.
pub struct Pool<T>([Place<T>; PLACES]);
// SAFETY: a value is only touched by the thread that has changed the state to `BUSY`, and it moves between threads.
unsafe impl<T: Send> Sync for Pool<T> {}

impl<T> Pool<T> {
    pub const fn new() -> Self {
        Pool([const { Place { state: AtomicU8::new(EMPTY), value: UnsafeCell::new(None) } }; PLACES])
    }
    #[inline(always)]
    pub fn take(&self) -> Option<T> {
        let first = first();
        for i in 0..PLACES {
            let place = &self.0[(first + i) % PLACES];
            if place.begin(FULL) {
                // SAFETY: only this thread, see `begin`.
                let v = unsafe { (*place.value.get()).take() };
                place.state.store(EMPTY, Ordering::Release);
                return v;
            }
        }
        None
    }
    /// Drops it if all places are taken.
    #[inline(always)]
    pub fn give(&self, v: T) {
        let first = first();
        for i in 0..PLACES {
            let place = &self.0[(first + i) % PLACES];
            if place.begin(EMPTY) {
                // SAFETY: only this thread, see `begin`.
                unsafe { *place.value.get() = Some(v) };
                return place.state.store(FULL, Ordering::Release);
            }
        }
    }
}

#[repr(align(128))]
struct Number(AtomicUsize);

/// A number for each of the places. Threads with the same place share it.
pub struct Numbers([Number; PLACES]);

impl Numbers {
    pub const fn new() -> Self {
        Numbers([const { Number(AtomicUsize::new(0)) }; PLACES])
    }
    /// That of this thread.
    #[inline(always)]
    pub fn mine(&self) -> &AtomicUsize {
        &self.0[first() % PLACES].0
    }
    pub fn all(&self) -> impl Iterator<Item = &AtomicUsize> {
        self.0.iter().map(|n| &n.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// No two threads have the same value at a time, and none gets lost while there is room.
    #[test]
    fn several_threads() {
        let (pool, numbers) = (Pool::<Box<[usize; 2]>>::new(), Numbers::new());
        let made = AtomicUsize::new(0);
        let (rounds, threads) = if cfg!(miri) { (30, 4) } else { (20_000, 8) };
        std::thread::scope(|s| {
            for _ in 0..threads {
                s.spawn(|| {
                    for i in 0..rounds {
                        let mine = numbers.mine();
                        mine.fetch_add(1, Ordering::Relaxed);
                        let mut v = pool.take().unwrap_or_else(|| {
                            made.fetch_add(1, Ordering::Relaxed);
                            Box::new([0; 2])
                        });
                        assert_eq!(v[0], v[1]);
                        v[0] += i;
                        if i % 8 == 0 {
                            std::thread::yield_now();
                        }
                        v[1] += i;
                        pool.give(v);
                        assert!(mine.fetch_sub(1, Ordering::Relaxed) > 0);
                    }
                });
            }
        });
        assert!(numbers.all().all(|n| n.load(Ordering::Relaxed) == 0));
        let left: Vec<_> = core::iter::from_fn(|| pool.take()).collect();
        // Another thread can be moving a value at the moment when it is looked for, so there may be some more than threads.
        assert_eq!(left.len(), made.load(Ordering::Relaxed));
        assert_eq!(left.iter().map(|v| v[0]).sum::<usize>(), threads * (rounds * (rounds - 1) / 2));
    }

    #[test]
    fn full() {
        let pool = Pool::new();
        (0..PLACES + 5).for_each(|i| pool.give(Box::new(i)));
        assert_eq!(core::iter::from_fn(|| pool.take()).count(), PLACES);
        assert!(pool.take().is_none());
    }
}
