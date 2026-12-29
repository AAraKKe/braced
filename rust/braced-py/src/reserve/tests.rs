//! Unit tests of the reserve; they run under Miri, too.
use super::*;
use std::sync::Mutex;

/// The tests use the same blocks, so they run one at a time. So does every test that panics or reads where a panic
/// happened: the places that the hook keeps are those of the process.
pub static ONE: Mutex<()> = Mutex::new(());

#[test]
fn blocks() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let whole = Layout::from_size_align(BLOCK, 16).unwrap();
    assert!(take(Layout::from_size_align(BLOCK + 1, 1).unwrap()).is_null());
    assert!(take(Layout::from_size_align(16, 32).unwrap()).is_null());
    let taken: Vec<*mut u8> = (0..BLOCKS).map(|_| take(whole)).collect();
    assert!(take(Layout::new::<u8>()).is_null(), "more blocks than there are");
    for (i, &p) in taken.iter().enumerate() {
        assert_eq!((block(p), p.addr() % 16), (Some(i), 0));
        assert_eq!(block(p.wrapping_add(BLOCK - 1)), Some(i));
        // SAFETY: a block of BLOCK bytes that only this test uses.
        unsafe { p.write_bytes(i as u8, BLOCK) };
    }
    assert_eq!(block(start().wrapping_sub(1)), None);
    assert_eq!(block(start().wrapping_add(BLOCK * BLOCKS)), None);

    // Growing a block when `System` has memory moves it there and gives the block back.
    // SAFETY: block 3 was allocated with `whole`, and 2 * BLOCK is a valid size for it.
    let moved = unsafe { ALLOCATOR.realloc(taken[3], whole, 2 * BLOCK) };
    assert!(!moved.is_null() && block(moved).is_none());
    // SAFETY: `moved` holds 2 * BLOCK bytes, of which the first BLOCK were copied.
    assert!(unsafe { core::slice::from_raw_parts(moved, BLOCK) }.iter().all(|&b| b == 3));
    assert_eq!(take(whole), taken[3], "the block is free again");
    // A block that shrinks, or grows again up to BLOCK, stays where it is, with its bytes.
    // SAFETY: block 5 was allocated with `whole`, then with 10 bytes.
    let shrunk = unsafe { ALLOCATOR.realloc(taken[5], whole, 10) };
    assert_eq!(shrunk, taken[5]);
    let small = Layout::from_size_align(10, 16).unwrap();
    // SAFETY: as above.
    let grown = unsafe { ALLOCATOR.realloc(shrunk, small, BLOCK) };
    assert_eq!(grown, taken[5]);
    // SAFETY: the block's BLOCK bytes, which nothing has written since.
    assert!(unsafe { core::slice::from_raw_parts(grown, BLOCK) }.iter().all(|&b| b == 5));

    // SAFETY: each was allocated by `ALLOCATOR` with this layout, and is given back once.
    unsafe {
        ALLOCATOR.dealloc(moved, Layout::from_size_align(2 * BLOCK, 16).unwrap());
        // Block 3 was taken again above; block 5 is `grown`.
        for &p in &taken {
            ALLOCATOR.dealloc(p, whole);
        }
    }
    assert_eq!(USED.load(Ordering::Relaxed), 0);
}

/// `refused` serves blocks only while the thread panics, and `refused_zeroed` fills them with zeros.
#[test]
fn only_in_a_panic() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let small = Layout::from_size_align(100, 8).unwrap();
    assert!(refused(small).is_null() && refused_zeroed(small).is_null(), "not in a panic");
    // Dirty the blocks that the panic will take.
    let dirty: Vec<*mut u8> = (0..2).map(|_| take(small)).collect();
    for &p in &dirty {
        // SAFETY: a block of BLOCK bytes that only this test uses.
        unsafe { p.write_bytes(0xAB, BLOCK) };
        // SAFETY: from the reserve with `small`.
        unsafe { ALLOCATOR.dealloc(p, small) };
    }
    /// Asks for blocks while the panic unwinds through it.
    struct During(std::rc::Rc<std::cell::Cell<[*mut u8; 3]>>);
    impl Drop for During {
        fn drop(&mut self) {
            let small = Layout::from_size_align(100, 8).unwrap();
            let large = Layout::from_size_align(BLOCK + 1, 8).unwrap();
            self.0.set([refused(small), refused_zeroed(small), refused(large)]);
        }
    }
    let seen = std::rc::Rc::new(std::cell::Cell::new([core::ptr::null_mut(); 3]));
    let during = During(seen.clone());
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || {
        let _during = during;
        panic!("for the test");
    }));
    drop(crate::hook::caught()); // another test can have installed the hook
    assert!(r.is_err());
    let [plain, zeroed, large] = seen.get();
    assert!(block(plain).is_some() && block(zeroed).is_some() && large.is_null(), "{:?}", seen.get());
    // SAFETY: the 100 bytes asked for.
    assert!(unsafe { core::slice::from_raw_parts(zeroed, 100) }.iter().all(|&b| b == 0));
    // SAFETY: from the reserve with `small`, given back once.
    unsafe {
        ALLOCATOR.dealloc(plain, small);
        ALLOCATOR.dealloc(zeroed, small);
    }
    assert_eq!(USED.load(Ordering::Relaxed), 0);
}

/// The first property of the standard library that `refused` relies on: the count of panics is
/// raised before the text of a message with arguments is written, which allocates. This runs wherever
/// the unit tests run, also on Windows and with the oldest supported Rust.
#[test]
fn panicking_while_the_message_is_written() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    use core::sync::atomic::AtomicU8;
    /// Bit 0: the message was written; bit 1: while the thread did not panic.
    static SEEN: AtomicU8 = AtomicU8::new(0);
    struct Probe;
    impl core::fmt::Display for Probe {
        fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
            SEEN.fetch_or(if std::thread::panicking() { 1 } else { 3 }, Ordering::Relaxed);
            f.write_str("probe")
        }
    }
    let r = std::panic::catch_unwind(|| panic!("{}", Probe));
    drop(crate::hook::caught()); // another test can have installed the hook
    assert!(r.is_err());
    assert_eq!(SEEN.load(Ordering::Relaxed), 1);
    assert!(!std::thread::panicking(), "lowered again once the panic is caught");
}
