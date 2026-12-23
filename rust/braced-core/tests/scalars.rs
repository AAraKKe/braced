//! Numbers and strings against the standard library.
use braced_core::{Storage, scratch};
use braced_core::testing::*;

const N: u64 = if cfg!(miri) { 9 } else { 2_000_000 };

struct Rng(u64);
impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let z = (self.0 ^ self.0 >> 30).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        let z = (z ^ z >> 27).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ z >> 31
    }
}

#[test]
fn ints() {
    let mut r = Rng(1);
    let mut check = |v: u64| {
        for put in [put_u64, put_u64_short] {
            let mut t = [0xaa; MAX_INT];
            let n = put(&mut t, 0, v);
            assert_eq!(&t[..n], v.to_string().as_bytes());
        }
        let mut t = [0xaa; MAX_INT];
        let n = put_u64_large(&mut t, 0, v);
        assert_eq!(&t[..n], v.to_string().as_bytes());
        assert_eq!(t[n.max(16)..], [0xaa; MAX_INT][n.max(16)..], "{v}: bytes behind the text");
        for v in [v as i64, (v as i64).wrapping_neg()] {
            let n = put_i64(&mut t, 0, v);
            assert_eq!(&t[..n], v.to_string().as_bytes());
            let n = put_i64_short(&mut t, b',', v);
            assert_eq!(&t[..n], format!(",{v}").as_bytes());
        }
    };
    (0..N.min(100_000)).for_each(&mut check);
    (1..1100).for_each(|v: u64| check(v.wrapping_neg()));
    // everything that can stand in front of 16 digits
    (1..=1844).for_each(|top| check(top * 10u64.pow(16) + 1234));
    for p in 0..20 {
        (0..4).for_each(|d| check(10u64.pow(p).wrapping_add(d).wrapping_sub(2)));
    }
    (0..64).for_each(|b| (0..3).for_each(|d| check((1u64 << b).wrapping_add(d).wrapping_sub(1))));
    for _ in 0..N {
        let v = r.next();
        check(v >> (r.next() & 63));
    }
}

/// The quick way for few decimals gives the text of the general one, and takes all numbers it is for.
#[test]
fn decimals() {
    let general = |v: f64| {
        let mut t = [0xaa; MAX_FLOAT];
        let n = put_f64(&mut t, 0, v);
        t[..n].to_vec()
    };
    let check = |v: f64, expected: Option<bool>| {
        for v in [v, -v] {
            let got = decimal(v);
            if let Some((text, n)) = &got {
                let sign: &[u8] = if v.is_sign_negative() { b"-" } else { b"" };
                assert_eq!([sign, &text[..*n]].concat(), general(v), "{v:e}");
            }
            assert!(expected.is_none_or(|e| e == got.is_some()), "{v:e}");
        }
    };
    let (first, end) = (10, 1_000_000_000_000_000u64);
    let number = |m: u64| m as f64 / 1e6;
    let mut r = Rng(5);
    let mut all = |m: u64| {
        let v = number(m);
        check(v, Some(m == 0 || (first..end).contains(&m)));
        // the numbers next to it, which have more digits
        check(f64::from_bits(v.to_bits() + 1), if v == 0.0 { Some(false) } else { None });
        check(f64::from_bits(v.to_bits().saturating_sub(1)), None);
    };
    (0..N.min(100_000)).for_each(&mut all);
    for p in 0..17 {
        for d in 1..=9 {
            (0..3).for_each(|i| all(d * 10u64.pow(p) + i - 1));
        }
    }
    for _ in 0..N {
        let m = (r.next() % end) >> (r.next() % 50);
        let unit = 10u64.pow((r.next() % 7) as u32); // fewer decimals
        all(m);
        all(m / unit * unit);
        check(f64::from_bits(r.next()), None);
        check(r.next() as f64 / 2f64.powi(64), None);
    }
    for v in [f64::NAN, f64::INFINITY, f64::MAX, f64::MIN_POSITIVE, 5e-324, 1e9, 1e15, 1e22, 9e-6, 1.5e-5 + 1e-12] {
        check(v, Some(false));
    }
}

/// Significant digits and the exponent of the last one.
fn digits(s: &str) -> (String, i32) {
    let (m, e) = s.split_once('e').unwrap_or((s, "0"));
    let (i, f) = m.split_once('.').unwrap_or((m, ""));
    let all = format!("{i}{f}");
    let cut = all.trim_end_matches('0');
    let e: i32 = e.parse().unwrap();
    (cut.trim_start_matches(['-', '0']).into(), e - f.len() as i32 + (all.len() - cut.len()) as i32)
}

/// How a number with these digits has to look, without its sign. `exp` is the exponent of the last digit.
fn text((d, exp): &(String, i32)) -> String {
    let e = exp + d.len() as i32 - 1;
    let after = if (0..=15).contains(&e) { e as usize + 1 } else { 1 };
    match e {
        -5..=-1 => format!("0.{}{d}", "0".repeat((-e - 1) as usize)),
        0..=15 if d.len() <= after => format!("{d:0<after$}.0"),
        0..=15 => format!("{}.{}", &d[..after], &d[after..]),
        _ if d.len() == 1 => format!("{d}e{e:+}"),
        _ => format!("{}.{}e{e:+}", &d[..1], &d[1..]),
    }
}

#[test]
fn floats() {
    let mut r = Rng(2);
    let check_one = |v: f64| {
        if !v.is_finite() {
            return;
        }
        let (mut t, mut other) = ([0xaa; MAX_FLOAT], [0xaa; MAX_FLOAT]);
        let n = forms::late(&mut t, 0, v);
        let s = core::str::from_utf8(&t[..n]).unwrap();
        let n = forms::direct(&mut other, 0, v);
        assert_eq!(core::str::from_utf8(&other[..n]).unwrap(), s);
        assert_eq!(s.parse::<f64>().unwrap().to_bits(), v.to_bits(), "{s}");
        assert_eq!(s.starts_with('-'), v.is_sign_negative(), "{s}");
        let mut t = [0xaa; 1 + MAX_FLOAT];
        let n = put_float(&mut t, b',', v);
        assert_eq!((t[0], core::str::from_utf8(&t[1..n]).unwrap()), (b',', s));
        let want = if v == 0.0 { "0.0".into() } else { text(&digits(s)) };
        assert_eq!(s.trim_start_matches('-'), want);
        if v != 0.0 {
            // std gives the shortest, closest digits, but rounds exact ties up; we round them to even
            let (ours, std) = (digits(s), digits(&format!("{v:e}")));
            if ours != std {
                let exact = digits(&format!("{v:.1100e}")).0;
                assert_eq!((exact, ours.0.len()), (format!("{}5", ours.0), std.0.len()), "{s}");
                assert!(ours.0.as_bytes().last().unwrap() % 2 == 0, "{s}");
            }
        }
    };
    let check = |v: f64| {
        check_one(v);
        check_one(-v);
    };
    for v in [f64::NAN, -f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        let mut t = [0xaa; 1 + MAX_FLOAT];
        let n = put_float(&mut t, b':', v);
        assert_eq!(&t[..n], b":null");
    }
    for v in [0.0, 0.1, 1.0, 5e-324, f64::MAX, f64::MIN_POSITIVE, 1e15, 1e16, 1e17, 1e-5, 9007199254740993.0] {
        check(v);
    }
    (0..2047).step_by(if cfg!(miri) { 400 } else { 1 }).for_each(|e| check(f64::from_bits(e << 52)));
    // Every place of the point with every number of digits
    for exp in -8..20 {
        for digits in 1..18 {
            for _ in 0..if cfg!(miri) { 1 } else { 50 } {
                let m = 10u64.pow(digits - 1) + r.next() % (9 * 10u64.pow(digits - 1));
                check(format!("{m}e{}", exp - digits as i32 + 1).parse().unwrap());
            }
        }
    }
    // Subnormals of every size
    for bits in 0..52 {
        (0..3).for_each(|d| check(f64::from_bits((1u64 << bits) + d)));
        check(f64::from_bits(r.next() & ((2 << bits) - 1)));
    }
    for _ in 0..N {
        check(f64::from_bits(r.next()));
        check((r.next() % 1_000_000) as f64 / 1000.0);
        check(r.next() as i64 as f64);
    }
}

fn check_f32(v: f32) {
    if !v.is_finite() {
        return;
    }
    let mut t = [0xaa; MAX_FLOAT];
    let n = put_f32(&mut t, 0, v);
    let s = core::str::from_utf8(&t[..n]).unwrap();
    assert_eq!(s.parse::<f32>().unwrap().to_bits(), v.to_bits(), "{s}");
    if v == 0.0 {
        return;
    }
    let ((ours, at), std) = (digits(s), digits(&format!("{v:e}")));
    if (&ours, at) != (&std.0, std.1) {
        let exact = digits(&format!("{v:.200e}")).0;
        assert_eq!((exact, ours.len()), (format!("{ours}5"), std.0.len()), "{s}");
        assert!(ours.as_bytes().last().unwrap() % 2 == 0, "{s}");
    }
    let first = at + ours.len() as i32 - 1;
    assert_eq!(s.contains('e'), !(-6..=12).contains(&first), "{s}");
}

#[test]
fn floats32() {
    for v in [0.0, 0.1, 1.0, 1e-45, f32::MAX, f32::MIN_POSITIVE, 1e12, 1e13, 1e-6, 1e-7, 16_777_216.0, 8_388_608.5] {
        check_f32(v);
        check_f32(-v);
    }
    for e in 0..255u32 {
        (0..3).for_each(|d| check_f32(f32::from_bits((e << 23 | d).wrapping_sub(1))));
    }
    let mut r = Rng(5);
    for _ in 0..N {
        check_f32(f32::from_bits(r.next() as u32));
        check_f32((r.next() % 100_000) as f32 / 100.0);
    }
}

/// Takes minutes: `cargo test --release floats32_all -- --ignored`
#[test]
#[ignore]
fn floats32_all() {
    (0..0x7f80_0000).for_each(|bits| check_f32(f32::from_bits(bits)));
}

fn naive(s: &str) -> Vec<u8> {
    let mut o = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            '\x08' => o.push_str("\\b"),
            '\x0c' => o.push_str("\\f"),
            c if c < ' ' => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o.push('"');
    o.into()
}

/// Several strings in a row, so that they cross segment boundaries.
#[test]
fn strings() {
    let mut r = Rng(3);
    let alphabet: Vec<char> = "abcdefgh ,:0123456789{}\"\\\n\u{1}\u{7f}é日😀".chars().collect();
    for round in 0..N.min(3000) {
        let dirty = [10, 20, alphabet.len() as u64][round as usize % 3];
        let strs: Vec<String> = (0..20)
            .map(|_| {
                let n = r.next() % [17, 70, 3000][(r.next() % 3) as usize].min(if cfg!(miri) { 70 } else { 3000 });
                (0..n).map(|_| alphabet[(r.next() % dirty) as usize]).collect()
            })
            .collect();
        let mut st = Storage::new(scratch().unwrap(), Heap, 0);
        let (mut out, mut free) = st.start();
        for s in &strs {
            free = w_str(&mut out, free, s.as_bytes(), b',').ok().unwrap();
        }
        out.finish(free);
        let want = strs.iter().map(|s| naive(s)).collect::<Vec<_>>().join(&b","[..]);
        match st.output() {
            Output::Small(got) => assert!(got == want),
            Output::Large(got, n) => assert!(got[..n] == want),
        }
    }
}
