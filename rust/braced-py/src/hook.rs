//! The panic hook of the module. It prints nothing, as the panic becomes `SystemError`, and keeps the
//! file and line where the panic happened, which the wrapper that catches the panic puts into the
//! message of that exception. It allocates nothing: the default hook would write to stderr, and
//! allocate to do so the first time.
//!
//! One place for the process is enough: the module's Rust code runs only on a thread that holds the
//! GIL, and from the hook to the wrapper that catches the panic it runs no Python code and does not
//! release the GIL, so no other thread can panic in between. A panic inside a callback of `dumps` is
//! caught by the wrapper of the inner call before the outer call goes on.
#![forbid(unsafe_code)]
use core::fmt::{self, Write};
use core::sync::atomic::{AtomicU8, AtomicU32, AtomicUsize, Ordering};

/// Bytes of the file name that are kept; a longer name keeps its end.
const FILE: usize = 96;
static NAME: [AtomicU8; FILE] = [const { AtomicU8::new(0) }; FILE];
/// Bytes in `NAME`, 0 if there is no place.
static LENGTH: AtomicUsize = AtomicUsize::new(0);
static LINE: AtomicU32 = AtomicU32::new(0);

#[inline(never)]
pub fn hook(info: &std::panic::PanicHookInfo<'_>) {
    if let Some(at) = info.location() {
        keep(at.file(), at.line());
    }
}

/// Keeps `file` and `line` as the place of the panic: the end of `file` that fits, from a character on,
/// with `/` between its parts on every system (rustc joins them with `\` on Windows).
fn keep(file: &str, line: u32) {
    let mut start = file.len().saturating_sub(FILE);
    while !file.is_char_boundary(start) {
        start += 1;
    }
    let file = &file.as_bytes()[start..];
    for (cell, &b) in NAME.iter().zip(file) {
        cell.store(if b == b'\\' { b'/' } else { b }, Ordering::Relaxed);
    }
    LINE.store(line, Ordering::Relaxed);
    LENGTH.store(file.len(), Ordering::Release);
}

/// Where the last panic happened, if the hook saw it. Forgets it.
#[inline(never)]
pub fn caught() -> Option<Place> {
    let length = LENGTH.swap(0, Ordering::Acquire);
    let mut place = Place { name: [0; FILE], length, line: LINE.load(Ordering::Relaxed) };
    for (b, cell) in place.name.iter_mut().zip(&NAME[..length]) {
        *b = cell.load(Ordering::Relaxed);
    }
    (length > 0).then_some(place)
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

    /// Both cases in one test, as the place is one for the process.
    #[test]
    fn kept() {
        let _one = crate::reserve::tests::ONE.lock().unwrap_or_else(|e| e.into_inner());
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
}
