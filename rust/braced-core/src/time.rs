//! Short texts: dates, times, UUIDs, and numbers where speed does not matter.
use crate::float::float;
use crate::host::Number;
use crate::int::{int, two};
use crate::out::put;
use braced_simd::U8x16;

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

impl Date {
    /// `"YYYY-MM-DD`, with the quote.
    #[inline(always)]
    pub fn quoted(self) -> [u8; 11] {
        let ([a, b], [c, d]) = (two(self.year as u32 / 100), two(self.year as u32 % 100));
        let ([e, f], [g, h]) = (two(self.month as u32), two(self.day as u32));
        [b'"', a, b, c, d, b'-', e, f, b'-', g, h]
    }
}

impl Time {
    /// `THH:MM:SS.mmmmmm`, for less than 10^6 microseconds
    #[inline(always)]
    pub fn text(self) -> [u8; 16] {
        const FROM: [u8; 16] = [!0, 2, 3, !0, 4, 5, !0, 6, 7, !0, 10, 11, 12, 13, 14, 15];
        let seconds = self.hour as u32 * 10_000 + self.minute as u32 * 100 + self.second as u32;
        let digits = U8x16::digits8x2(seconds as u64, self.micros as u64).lookup(U8x16::load(&FROM));
        let mut text = [0; 16];
        digits.or(U8x16::load(b"T00:00:00.000000")).store(&mut text);
        text
    }
}

/// Unit of a NumPy `datetime64`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Unit {
    Year,
    Month,
    Week,
    Day,
    Hour,
    Minute,
    Second,
    Milli,
    Micro,
    Nano,
    /// Nanoseconds in multiples above 1, which are converted in another way. Only [`Ticks`] has it.
    Nanos,
    Pico,
    Femto,
    Atto,
    /// None: the only value without one is "not a time".
    Generic,
}

impl Unit {
    /// As in orjson's messages.
    pub fn name(self) -> &'static str {
        match self {
            Unit::Year => "years",
            Unit::Month => "months",
            Unit::Week => "weeks",
            Unit::Day => "days",
            Unit::Hour => "hours",
            Unit::Minute => "minutes",
            Unit::Second => "seconds",
            Unit::Milli => "milliseconds",
            Unit::Micro => "microseconds",
            Unit::Nano | Unit::Nanos => "nanoseconds",
            Unit::Pico => "picoseconds",
            Unit::Femto => "femtoseconds",
            Unit::Atto => "attoseconds",
            Unit::Generic => "NaT",
        }
    }
}

/// How the integers of a `datetime64` count: in multiples of a unit, from 1970 on.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Ticks {
    pub unit: Unit,
    multiple: i64,
    /// What has a year from 0 to 9999. Never includes [`NAT`].
    min: i64,
    max: i64,
}

/// "Not a time"
pub const NAT: i64 = i64::MIN;

const DAY: i64 = 86_400;

/// From 0000-01-01T00:00:00 to 1970, in seconds.
const YEAR_0: i64 = 62_167_219_200;

/// 9999-12-31T23:59:59, in seconds from 1970.
const LAST: i64 = 253_402_300_799;

/// Whole seconds and microseconds of `v`, of which `PARTS` are a second.
#[inline(always)]
fn split<const PARTS: u64>(v: u64) -> (u64, u32) {
    (v / PARTS, (v % PARTS * (1_000_000 / PARTS)) as u32)
}

impl Ticks {
    /// `None` for units that are not supported, and for multiples below 1.
    pub fn new(unit: Unit, multiple: i32) -> Option<Self> {
        let (min, max) = match unit {
            Unit::Year => (-1970, 9999 - 1970),
            Unit::Month => (-1970 * 12, (9999 - 1970) * 12 + 11),
            Unit::Nano if multiple > 1 => return Some(Self::nanoseconds(multiple as i64)),
            _ => match unit.seconds() {
                Some(s) => (-YEAR_0 / s, LAST / s),
                None => {
                    let parts = unit.parts()?;
                    ((-YEAR_0).saturating_mul(parts), LAST.saturating_mul(parts).saturating_add(parts - 1))
                }
            },
        };
        let ticks = Ticks { unit, multiple: 1, min: min.max(-i64::MAX), max };
        if multiple == 1 {
            return Some(ticks);         // without the divisions, which can be noticed with single values
        }
        let multiple = multiple as i64;
        // division rounds towards 0, which is towards the inside
        (multiple > 0).then(|| Ticks { multiple, min: ticks.min / multiple, max: max / multiple, ..ticks })
    }

    /// For multiples above 1, which reach further than 64 bits of single nanoseconds.
    #[inline(always)]
    fn nanoseconds(multiple: i64) -> Self {
        // `(1000 * micros + more) / multiple`, rounded down, or the largest `i64` if that is less. The remainder is below
        // 2^31, so its product fits. (In `i128` this would be a call, which makes single values of the other units slower.)
        let fit = |micros: i64, more: i64| {
            (micros / multiple).saturating_mul(1000).saturating_add((micros % multiple * 1000 + more) / multiple)
        };
        let (min, max) = (-fit(YEAR_0 * 1_000_000, 0), fit(LAST * 1_000_000 + 999_999, 999));
        Ticks { unit: Unit::Nanos, multiple, min, max }
    }

    #[inline(always)]
    pub fn contains(&self, v: i64) -> bool {
        self.min <= v && v <= self.max
    }

    /// `None` if out of range. Parts of a microsecond are dropped.
    #[inline(always)]
    pub fn moment(&self, v: i64) -> Option<(Date, Time)> {
        if !self.contains(v) {
            return None;
        }
        // The product is within the limits of a multiple of 1, except in the arm of `Nanos`, which starts from `ticks`.
        let ticks = v;
        let v = v.wrapping_mul(self.multiple);
        let (seconds, micros) = match self.unit {
            Unit::Year => return Some((Date { year: (v + 1970) as u16, month: 1, day: 1 }, MIDNIGHT)),
            Unit::Month => {
                let v = (v + 1970 * 12) as u32;
                return Some((Date { year: (v / 12) as u16, month: (v % 12) as u8 + 1, day: 1 }, MIDNIGHT));
            }
            // one arm each, so that the divisions are by constants, and of unsigned numbers, which is quicker
            Unit::Milli => split::<1000>((v + 1000 * YEAR_0) as u64),
            Unit::Micro => split::<1_000_000>((v + 1_000_000 * YEAR_0) as u64),
            Unit::Nanos => {
                // `ticks * multiple / 1000`, rounded down, without a product that needs more than 64 bits
                let (thousands, rest) = (ticks.div_euclid(1000), ticks.rem_euclid(1000));
                let micros = thousands * self.multiple + rest * self.multiple / 1000;
                split::<1_000_000>((micros + 1_000_000 * YEAR_0) as u64)
            }
            // 8 * 125 is 1000; the shift makes room for the years before 1677
            Unit::Nano => split::<1_000_000>(((v >> 3) + 125 * 1_000_000 * YEAR_0) as u64 / 125),
            unit => ((v * unit.seconds()? + YEAR_0) as u64, 0),
        };
        let (days, second) = (seconds / DAY as u64, (seconds % DAY as u64) as u32);
        let time = Time {
            hour: (second / 3600) as u8,
            minute: (second / 60 % 60) as u8,
            second: (second % 60) as u8,
            micros,
        };
        Some((civil(days as u32), time))
    }
}

const MIDNIGHT: Time = Time { hour: 0, minute: 0, second: 0, micros: 0 };

impl Unit {
    #[inline(always)]
    fn seconds(self) -> Option<i64> {
        Some(match self {
            Unit::Week => 7 * DAY,
            Unit::Day => DAY,
            Unit::Hour => 3600,
            Unit::Minute => 60,
            Unit::Second => 1,
            _ => return None,
        })
    }
    /// How many are a second.
    fn parts(self) -> Option<i64> {
        Some(match self {
            Unit::Milli => 1000,
            Unit::Micro => 1_000_000,
            Unit::Nano => 1_000_000_000,
            _ => return None,
        })
    }
}

/// The date `days` after 0000-01-01, in the Gregorian calendar, for years from 0 to 9999. (Howard
/// Hinnant, "chrono-Compatible Low-Level Date Algorithms")
#[inline]
fn civil(days: u32) -> Date {
    const ERA: u32 = 146_097; // days in 400 years
    // since March 1 of 400 years before year 0, so that nothing is negative
    let z = days + ERA - 60;
    let day = z % ERA;
    let year = (day - day / 1460 + day / 36_524 - day / 146_096) / 365;
    let day = day - (365 * year + year / 4 - year / 100);
    let m = (5 * day + 2) / 153; // from March
    let month = if m < 10 { m + 3 } else { m - 9 };
    let year = z / ERA * 400 + year + (month <= 2) as u32 - 400;
    Date { year: year as u16, month: month as u8, day: (day - (153 * m + 2) / 5 + 1) as u8 }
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
            s.len = float(t, b'"', v) - 1;
        }
        s.buf.copy_within(1.., 0); // without the quote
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
    fn ticks() {
        let at = |v, unit, multiple| {
            let (d, t) = Ticks::new(unit, multiple)?.moment(v)?;
            Some(text(|s| {
                s.date(b' ', d);
                s.time(b'T', t, true);
            }))
        };
        for (v, unit, multiple, want) in [
            (0, Unit::Year, 1, "1970-01-01T00:00:00"),
            (-1970, Unit::Year, 1, "0000-01-01T00:00:00"),
            (4014, Unit::Year, 2, "9998-01-01T00:00:00"),
            (-1, Unit::Month, 1, "1969-12-01T00:00:00"),
            (-23_640, Unit::Month, 1, "0000-01-01T00:00:00"),
            (96_359, Unit::Month, 1, "9999-12-01T00:00:00"),
            (-1, Unit::Week, 1, "1969-12-25T00:00:00"),
            (3, Unit::Day, 7, "1970-01-22T00:00:00"),
            (-719_528, Unit::Day, 1, "0000-01-01T00:00:00"),
            (-719_469, Unit::Day, 1, "0000-02-29T00:00:00"),
            (-719_468, Unit::Day, 1, "0000-03-01T00:00:00"),
            (11_016, Unit::Day, 1, "2000-02-29T00:00:00"),
            (2_932_896, Unit::Day, 1, "9999-12-31T00:00:00"),
            (-1, Unit::Hour, 1, "1969-12-31T23:00:00"),
            (-1, Unit::Minute, 15, "1969-12-31T23:45:00"),
            (253_402_300_799, Unit::Second, 1, "9999-12-31T23:59:59"),
            (-62_167_219_200_000, Unit::Milli, 1, "0000-01-01T00:00:00"),
            (253_402_300_799_999_999, Unit::Micro, 1, "9999-12-31T23:59:59.999999"),
            (-1, Unit::Micro, 1, "1969-12-31T23:59:59.999999"),
            (-1, Unit::Nano, 1, "1969-12-31T23:59:59.999999"),
            (i64::MAX, Unit::Nano, 1, "2262-04-11T23:47:16.854775"),
            (-i64::MAX, Unit::Nano, 1, "1677-09-21T00:12:43.145224"),
            (i64::MAX, Unit::Nano, 2, "2554-07-21T23:34:33.709551"),
            (-i64::MAX, Unit::Nano, 2, "1385-06-12T00:25:26.290448"),
            (i64::MAX, Unit::Nano, 27, "9861-06-24T18:16:35.078946"),
            (-i64::MAX, Unit::Nano, 6, "0216-05-04T01:16:18.871345"),
            (i64::MIN / 2 - 1, Unit::Nano, 2, "1677-09-21T00:12:43.145224"),
            (16_725_225_600_000_000, Unit::Nano, 1000, "2500-01-01T00:00:00"),
        ] {
            assert_eq!(at(v, unit, multiple).as_deref(), Some(&*format!(" {want}")), "{v} {unit:?}");
        }
        for (v, unit, multiple) in [
            (-1971, Unit::Year, 1),
            (8030, Unit::Year, 1),
            (4015, Unit::Year, 2),
            (-23_641, Unit::Month, 1),
            (96_360, Unit::Month, 1),
            (-719_529, Unit::Day, 1),
            (2_932_897, Unit::Day, 1),
            (253_402_300_800, Unit::Second, 1),
            (253_402_300_800_000_000, Unit::Micro, 1),
            (i64::MAX, Unit::Nano, 28),
            (-i64::MAX, Unit::Nano, 7),
            (0, Unit::Pico, 1),
            (0, Unit::Generic, 1),
            (0, Unit::Day, 0),
            (0, Unit::Day, -1),
        ] {
            assert_eq!(at(v, unit, multiple), None, "{v} {unit:?}");
        }
        let units = [
            Unit::Year, Unit::Month, Unit::Week, Unit::Day, Unit::Hour, Unit::Minute, Unit::Second, Unit::Milli,
            Unit::Micro, Unit::Nano,
        ];
        for unit in units {
            for multiple in [1, 2, 7, 1000, i32::MAX] {
                let t = Ticks::new(unit, multiple).unwrap();
                for v in [NAT, i64::MAX, -i64::MAX, t.min, t.max, t.min.saturating_sub(1), t.max.saturating_add(1)] {
                    assert_eq!(t.moment(v).is_some(), v != NAT && (t.min..=t.max).contains(&v), "{v} {unit:?} {multiple}");
                }
            }
        }
        // the parts of a second, against the definition
        let day = Ticks::new(Unit::Day, 1).unwrap();
        for (unit, parts, multiple) in [
            (Unit::Second, 1, 1), (Unit::Milli, 1000, 1), (Unit::Micro, 1_000_000, 1), (Unit::Nano, 1_000_000_000, 1),
            (Unit::Milli, 1000, 7), (Unit::Micro, 1_000_000, 25), (Unit::Nano, 1_000_000_000, 2),
            (Unit::Nano, 1_000_000_000, 100),
            (Unit::Nano, 1_000_000_000, 27), (Unit::Nano, 1_000_000_000, 28), (Unit::Nano, 1_000_000_000, 1000),
            (Unit::Nano, 1_000_000_000, i32::MAX),
        ] {
            let t = Ticks::new(unit, multiple).unwrap();
            let check = |v: i64| {
                if !t.contains(v) {
                    return;
                }
                let ticks = v as i128 * multiple as i128;
                let (seconds, rest) = (ticks.div_euclid(parts as i128) as i64, ticks.rem_euclid(parts as i128));
                let second = seconds.rem_euclid(DAY) as u32;
                let time = Time {
                    hour: (second / 3600) as u8,
                    minute: (second / 60 % 60) as u8,
                    second: (second % 60) as u8,
                    micros: (rest * 1_000_000 / parts as i128) as u32,
                };
                assert_eq!(t.moment(v), Some((day.moment(seconds.div_euclid(DAY)).unwrap().0, time)), "{v} {unit:?} {multiple}");
                let text = format!("T{:02}:{:02}:{:02}.{:06}", time.hour, time.minute, time.second, time.micros);
                assert_eq!(time.text(), text.as_bytes(), "{v} {unit:?}");
            };
            // around every whole second, minute, hour and day nearby, and at both ends
            for length in [1, 60, 3600, DAY, 365 * DAY, 146_097 * DAY] {
                for k in if cfg!(miri) { -1..1 } else { -30..30 } {
                    (-9..9).for_each(|d| check((k * length).saturating_mul(parts).saturating_add(d)));
                }
            }
            (0..if cfg!(miri) { 9 } else { 2000 }).for_each(|d| {
                check(t.min + d);
                check(t.max - d);
            });
            let mut v = 1i64;
            for _ in 0..if cfg!(miri) { 30 } else { 1_000_000 } {
                v = v.wrapping_mul(0x5851_f42d_4c95_7f2d).wrapping_add(0x1405_7b7e_f767_814f);
                let part = (v >> 1).unsigned_abs() as i128 * (t.max as i128 - t.min as i128) >> 62;
                check((t.min as i128 + part) as i64);
            }
        }
        // each day follows the one before it
        let t = Ticks::new(Unit::Day, 1).unwrap();
        let mut last = t.moment(t.min).unwrap().0;
        for v in (t.min + 1)..=(if cfg!(miri) { t.min + 800 } else { t.max }) {
            let d = t.moment(v).unwrap().0;
            let leap = last.year % 4 == 0 && (last.year % 100 != 0 || last.year % 400 == 0);
            let days = [31, 28 + leap as u8, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][last.month as usize - 1];
            last = match (last.day == days, last.month) {
                (false, _) => Date { day: last.day + 1, ..last },
                (true, 12) => Date { year: last.year + 1, month: 1, day: 1 },
                (true, month) => Date { month: month + 1, day: 1, ..last },
            };
            assert_eq!(d, last);
        }
    }

    #[test]
    fn uuids() {
        let s = Short::uuid(0x0123_4567_89ab_cdef_fedc_ba98_7654_3210);
        assert_eq!(s.unquoted(), b"01234567-89ab-cdef-fedc-ba9876543210");
        assert_eq!(Short::uuid(u128::MAX).bytes(), b"\"ffffffff-ffff-ffff-ffff-ffffffffffff\"");
    }
}
