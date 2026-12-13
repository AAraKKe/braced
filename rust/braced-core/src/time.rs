//! Short texts: dates, times, UUIDs, and numbers where speed does not matter.
use crate::float::float;
use crate::host::Number;
use crate::int::{int, two};
use crate::out::put;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Date {
    pub year: u16,
    pub month: u8,
    pub day: u8,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Time {
    pub hour: u8,
    pub minute: u8,
    pub second: u8,
    pub micros: u32,
}

/// Short text that needs no escaping.
pub struct Short {
    buf: [u8; Short::SIZE],
    len: usize,
}

impl Short {
    pub const SIZE: usize = 64;

    pub const fn new() -> Self {
        Short { buf: [0; Short::SIZE], len: 0 }
    }
    /// The text, followed by whatever.
    pub fn padded(&self) -> &[u8; Short::SIZE] {
        &self.buf
    }
    pub fn bytes(&self) -> &[u8] {
        &self.buf[..self.len]
    }
    /// `None`: more than 64 bits.
    pub fn number(v: Number) -> Option<Self> {
        let (negative, abs) = v.parts()?;
        let mut s = Short::new();
        s.len = int(s.buf.first_chunk_mut()?, negative, abs);
        Some(s)
    }
    pub fn float(v: f64) -> Self {
        let mut s = Short::new();
        if let Some(t) = s.buf.first_chunk_mut() {
            s.len = float(t, v);
        }
        s
    }

    /// The text between quotes.
    pub fn unquoted(&self) -> &[u8] {
        self.buf.get(1..self.len.wrapping_sub(1)).unwrap_or(&[])
    }

    #[inline]
    pub fn put<const N: usize>(&mut self, v: [u8; N]) {
        put(&mut self.buf, self.len, v);
        self.len += N;
    }
    /// Two digits of `v < 100` behind `separator`.
    #[inline(never)]
    fn two(&mut self, separator: u8, v: u32) {
        let [a, b] = two(v);
        self.put([separator, a, b]);
    }

    /// Behind `separator`.
    pub fn date(&mut self, separator: u8, d: Date) {
        self.two(separator, d.year as u32 / 100);
        self.put(two(d.year as u32 % 100));
        self.two(b'-', d.month as u32);
        self.two(b'-', d.day as u32);
    }

    /// Behind `separator`.
    pub fn time(&mut self, separator: u8, t: Time, micros: bool) {
        self.two(separator, t.hour as u32);
        self.two(b':', t.minute as u32);
        self.two(b':', t.second as u32);
        if micros && t.micros != 0 {
            self.two(b'.', t.micros / 10_000);
            self.put(two(t.micros / 100 % 100));
            self.put(two(t.micros % 100));
        }
    }

    /// `seconds` east of UTC, less than a day either way, rounded to minutes.
    ///
    /// RFC 3339 has no seconds in offsets. 30 seconds round away from zero, and 59 minutes and 30
    /// seconds become a full hour.
    pub fn offset(&mut self, seconds: i32, z: bool) {
        if seconds == 0 {
            return if z { self.put([b'Z']) } else { self.put(*b"+00:00") };
        }
        let minutes = ((seconds.unsigned_abs() + 30) / 60).min(24 * 60 - 1);
        self.two(if seconds < 0 { b'-' } else { b'+' }, minutes / 60);
        self.two(b':', minutes % 60);
    }

    /// In quotes.
    pub fn uuid(v: u128) -> Self {
        let mut s = Short::new();
        s.put([b'"']);
        for (i, b) in v.to_be_bytes().into_iter().enumerate() {
            if matches!(i, 4 | 6 | 8 | 10) {
                s.put([b'-']);
            }
            let hex = |n: u8| n + if n < 10 { b'0' } else { b'a' - 10 };
            s.put([hex(b >> 4), hex(b & 15)]);
        }
        s.put([b'"']);
        s
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(f: impl FnOnce(&mut Short)) -> String {
        let mut s = Short::new();
        f(&mut s);
        String::from_utf8(s.bytes().to_vec()).unwrap()
    }

    #[test]
    fn dates_and_times() {
        assert_eq!(text(|s| s.date(b'"', Date { year: 1, month: 2, day: 3 })), "\"0001-02-03");
        assert_eq!(text(|s| s.date(b'"', Date { year: 9999, month: 12, day: 31 })), "\"9999-12-31");
        for micros in (0..1_000_000).step_by(if cfg!(miri) { 33_333 } else { 1 }) {
            let t = Time { hour: 23, minute: 5, second: 59, micros };
            let full = if micros == 0 { "T23:05:59".into() } else { format!("T23:05:59.{micros:06}") };
            assert_eq!(text(|s| s.time(b'T', t, true)), full);
        }
        assert_eq!(text(|s| s.time(b'T', Time { hour: 0, minute: 0, second: 0, micros: 1 }, false)), "T00:00:00");
    }

    #[test]
    fn offsets() {
        for (v, want) in [
            (0, "+00:00"), (29, "+00:00"), (30, "+00:01"), (-29, "-00:00"), (-30, "-00:01"),
            (37_800, "+10:30"), (-18_000, "-05:00"), (3_599, "+01:00"), (-3_570, "-01:00"),
            (86_399, "+23:59"), (-86_399, "-23:59"), (1_172, "+00:20"),
        ] {
            assert_eq!(text(|s| s.offset(v, false)), want, "{v}");
        }
        assert_eq!(text(|s| s.offset(0, true)), "Z");
        assert_eq!(text(|s| s.offset(60, true)), "+00:01");
    }

    #[test]
    fn uuids() {
        let s = Short::uuid(0x0123_4567_89ab_cdef_fedc_ba98_7654_3210);
        assert_eq!(s.unquoted(), b"01234567-89ab-cdef-fedc-ba9876543210");
        assert_eq!(Short::uuid(u128::MAX).bytes(), b"\"ffffffff-ffff-ffff-ffff-ffffffffffff\"");
    }
}
