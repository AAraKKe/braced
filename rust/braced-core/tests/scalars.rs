//! Numbers and strings against the standard library.
use braced_core::Storage;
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
        let mut t = [0xaa; MAX_INT];
        let n = put_u64(&mut t, 0, v);
        assert_eq!(&t[..n], v.to_string().as_bytes());
        let n = put_u64_large(&mut t, 0, v);
        assert_eq!(&t[..n], v.to_string().as_bytes());
        let n = put_i64(&mut t, 0, v as i64);
        assert_eq!(&t[..n], (v as i64).to_string().as_bytes());
    };
    (0..N.min(100_000)).for_each(&mut check);
    for p in 0..20 {
        (0..4).for_each(|d| check(10u64.pow(p).wrapping_add(d).wrapping_sub(2)));
    }
    (0..64).for_each(|b| (0..3).for_each(|d| check((1u64 << b).wrapping_add(d).wrapping_sub(1))));
    for _ in 0..N {
        let v = r.next();
        check(v >> (r.next() & 63));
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

#[test]
fn floats() {
    let mut r = Rng(2);
    let check = |v: f64| {
        if !v.is_finite() {
            return;
        }
        let mut t = [0xaa; MAX_FLOAT];
        let n = put_f64(&mut t, 0, v);
        let s = core::str::from_utf8(&t[..n]).unwrap();
        assert_eq!(s.parse::<f64>().unwrap().to_bits(), v.to_bits(), "{s}");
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
    for v in [0.0, -0.0, 0.1, 1.0, 5e-324, f64::MAX, f64::MIN_POSITIVE, 1e15, 1e16, 1e17, 1e-5, 9007199254740993.0] {
        check(v);
        check(-v);
    }
    (0..2047).step_by(if cfg!(miri) { 400 } else { 1 }).for_each(|e| check(f64::from_bits(e << 52)));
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
        let mut st = Storage::new(None, Heap, 0);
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
