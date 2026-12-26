//! The panic hook of the module. It prints nothing, as the panic becomes `SystemError`, and keeps the
//! file and line where the panic happened, which the wrapper that catches the panic puts into the
//! message of that exception. It allocates nothing: the default hook would write to stderr, and
//! allocate to do so the first time.
//!
//! Each thread that panics uses one of [`PLACES`] from the hook until the wrapper has caught the panic. If more
//! do at the same moment, the messages of the others do not say where it was. One place for each thread is
//! enough: a panic inside a callback of `dumps` is caught by the wrapper of the inner call before the outer call
//! goes on. A `thread_local!` would need memory. If the process forks while another thread panics, the place of that
//! thread stays taken in the child: the message of a later panic can then lack the file and line.
#![forbid(unsafe_code)]
use core::fmt::{self, Write};
use core::sync::atomic::{AtomicU8, AtomicU32, AtomicUsize, Ordering};

/// Bytes of the file name that are kept; a longer name keeps its end.
const FILE: usize = 96;
struct Slot {
    /// The thread that uses the rest, 0 if none does.
    thread: AtomicUsize,
    name: [AtomicU8; FILE],
    /// Bytes in `name`.
    length: AtomicUsize,
    line: AtomicU32,
}
static PLACES: [Slot; 4] = [const {
    Slot {
        thread: AtomicUsize::new(0),
        name: [const { AtomicU8::new(0) }; FILE],
        length: AtomicUsize::new(0),
        line: AtomicU32::new(0),
    }
}; 4];

fn slot_of(thread: usize) -> Option<&'static Slot> {
    PLACES.iter().find(|s| s.thread.load(Ordering::Relaxed) == thread)
}

#[inline(never)]
pub fn hook(info: &std::panic::PanicHookInfo<'_>) {
    // The hook is that of the process, so in the unit tests it also gets the failure of an assertion.
    #[cfg(test)]
    eprintln!("{info}");
    match info.location() {
        Some(at) => keep(this_thread(), at.file(), at.line()),
        None => drop(caught()), // the place of an earlier panic, such as one that this happened during, is not that of this one
    }
}

/// Keeps `file` and `line` as the place of the panic: the end of `file` that fits, from a character on,
/// with `/` between its parts on every system (rustc joins them with `\` on Windows).
fn keep(thread: usize, file: &str, line: u32) {
    let free = |s: &&Slot| s.thread.compare_exchange(0, thread, Ordering::Acquire, Ordering::Relaxed).is_ok();
    let Some(slot) = slot_of(thread).or_else(|| PLACES.iter().find(free)) else { return };
    let mut start = file.len().saturating_sub(FILE);
    while !file.is_char_boundary(start) {
        start += 1;
    }
    let file = &file.as_bytes()[start..];
    for (cell, &b) in slot.name.iter().zip(file) {
        cell.store(if b == b'\\' { b'/' } else { b }, Ordering::Relaxed);
    }
    slot.line.store(line, Ordering::Relaxed);
    slot.length.store(file.len(), Ordering::Relaxed);
}

/// Where the last panic of this thread happened, if the hook saw it and there was room. Forgets it.
#[inline(never)]
pub fn caught() -> Option<Place> {
    caught_on(this_thread())
}

fn caught_on(thread: usize) -> Option<Place> {
    let slot = slot_of(thread)?;
    let length = slot.length.load(Ordering::Relaxed);
    let mut place = Place { name: [0; FILE], length, line: slot.line.load(Ordering::Relaxed) };
    for (b, cell) in place.name.iter_mut().zip(&slot.name[..length]) {
        *b = cell.load(Ordering::Relaxed);
    }
    slot.thread.store(0, Ordering::Release);
    (length > 0).then_some(place)
}

/// A number that no other thread has as long as this one runs. CPython never uses 0.
fn this_thread() -> usize {
    crate::sys::PyThread_get_thread_ident() as usize
}

pub struct Place {
    name: [u8; FILE],
    length: usize,
    line: u32,
}

/// `what`, and where the panic happened if that is known: "braced.dumps: internal error at
/// rust/braced-py/src/dumps.rs:31". Written to a buffer of fixed size, so that it needs no memory.
pub struct Message {
    text: [u8; 64 + 4 + FILE + 11],
    length: usize,
}

impl Message {
    pub fn new(what: &str, place: Option<Place>) -> Message {
        let mut m = Message { text: [0; 64 + 4 + FILE + 11], length: 0 };
        let file = place.as_ref().map(|p| core::str::from_utf8(&p.name[..p.length]).unwrap_or("?"));
        let _ = match (file, &place) {
            (Some(file), Some(p)) => write!(m, "{what} at {file}:{}", p.line),
            _ => m.write_str(what),
        };
        m
    }
    pub fn as_str(&self) -> &str {
        core::str::from_utf8(&self.text[..self.length]).unwrap_or("internal error")
    }
}

impl Write for Message {
    /// Writes what fits; the text stays valid UTF-8, as only whole `str`s that fit are written.
    fn write_str(&mut self, s: &str) -> fmt::Result {
        let end = self.length + s.len();
        let Some(room) = self.text.get_mut(self.length..end) else { return Err(fmt::Error) };
        room.copy_from_slice(s.as_bytes());
        self.length = end;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn message() {
        assert_eq!(Message::new("braced.dumps: internal error", None).as_str(), "braced.dumps: internal error");
        let mut place = Place { name: [0; FILE], length: 22, line: 31 };
        place.name[..22].copy_from_slice(b"braced-py/src/dumps.rs");
        assert_eq!(Message::new("braced.dumps: internal error", Some(place)).as_str(),
                   "braced.dumps: internal error at braced-py/src/dumps.rs:31");
        let long = Place { name: [b'x'; FILE], length: FILE, line: u32::MAX };
        let m = Message::new(&"w".repeat(64), Some(long));
        assert_eq!(m.as_str().len(), 64 + 4 + FILE + 11);
    }

    /// Both cases in one test, as the places are those of the process.
    #[test]
    fn kept() {
        let _one = crate::reserve::tests::ONE.lock().unwrap_or_else(|e| e.into_inner());
        let me = this_thread();
        let keep = |file: &str, line| keep(me, file, line);
        keep("rust\\braced-py\\src\\dumps.rs", 7);
        assert_eq!(Message::new("e", caught()).as_str(), "e at rust/braced-py/src/dumps.rs:7");
        assert!(caught().is_none());
        // The end that fits, from the start of a character: "é" is two bytes, so 95 of the 96 are kept.
        let long = format!("{}{}/x.rs", "a".repeat(200), "é".repeat(50));
        keep(&long, 9);
        let place = caught().unwrap();
        assert_eq!(place.length, FILE - 1);
        assert_eq!(&place.name[..place.length], format!("{}/x.rs", "é".repeat(45)).as_bytes());
    }

    /// Threads that panic at the same time do not see the places of each other.
    #[test]
    fn two_threads() {
        let _one = crate::reserve::tests::ONE.lock().unwrap_or_else(|e| e.into_inner());
        let line = |thread| caught_on(thread).map(|p| p.line);
        keep(101, "a.rs", 1);
        keep(103, "b.rs", 2);
        keep(101, "a.rs", 3); // a panic in a destructor, say
        assert_eq!((line(101), line(101)), (Some(3), None));
        (0..PLACES.len()).for_each(|i| keep(201 + i, "c.rs", i as u32));
        assert_eq!(line(103), Some(2));
        assert_eq!(line(200 + PLACES.len()), None, "there was no room");
        (1..PLACES.len()).for_each(|i| assert_eq!(line(200 + i), Some(i as u32 - 1)));
        assert!(PLACES.iter().all(|s| s.thread.load(Ordering::Relaxed) == 0));
    }

    /// As many as there are places find their own, and the others none.
    #[test]
    fn six_threads() {
        let _one = crate::reserve::tests::ONE.lock().unwrap_or_else(|e| e.into_inner());
        let all = std::sync::Barrier::new(6);
        let panic = &|i: u32| {
            keep(this_thread(), "a.rs", i);
            all.wait();
            let place = caught();
            assert!(place.as_ref().is_none_or(|p| p.line == i && &p.name[..p.length] == b"a.rs"));
            assert!(caught().is_none());
            all.wait();
            place.is_some()
        };
        for _ in 0..if cfg!(miri) { 3 } else { 100 } {
            let found = std::thread::scope(|s| {
                let threads: Vec<_> = (0..6).map(|i| s.spawn(move || panic(i))).collect();
                threads.into_iter().map(|t| t.join().unwrap()).filter(|&found| found).count()
            });
            assert_eq!(found, PLACES.len());
        }
        assert!(PLACES.iter().all(|s| s.thread.load(Ordering::Relaxed) == 0));
    }
}
