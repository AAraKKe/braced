//! The selected backend (NEON, SSE4.1 or SSE2) agrees with the safe reference on every operation.
//! On x86-64 the SSE2 backend is checked as well, whichever backend is selected.
use braced_simd::portable::{U8x16 as B, U16x8 as B16, U32x4 as B32};

struct Rng(u64);
impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let z = (self.0 ^ self.0 >> 30).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        let z = (z ^ z >> 27).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ z >> 31
    }
    fn bytes(&mut self) -> [u8; 16] {
        let (a, b) = (self.next().to_le_bytes(), self.next().to_le_bytes());
        core::array::from_fn(|i| if i < 8 { a[i] } else { b[i - 8] })
    }
}
fn b(v: B) -> [u8; 16] {
    let mut d = [0; 16];
    v.store(&mut d);
    d
}
const N: usize = if cfg!(miri) { 20 } else { 300_000 };

fn special(c: u32) -> bool {
    c < 0x20 || c == 0x22 || c == 0x5c || (0xd800..0xe000).contains(&c)
}
/// The bytes that count.
fn pick(bytes: [u8; 16], code: u8) -> Vec<u8> {
    (0..4).flat_map(|i| bytes[4 * i + 3 - (code >> (2 * i) & 3) as usize..4 * i + 4].to_vec()).collect()
}
fn wide_b((v, code): (B, u8)) -> Vec<u8> {
    pick(b(v), code)
}


/// The tests of one backend.
macro_rules! suite {
    ($name:ident, $($backend:ident)::+) => {
        mod $name {
            use super::*;
            use $($backend)::+::{U8x16 as A, U16x8 as A16, U32x4 as A32};

            pub fn a(v: A) -> [u8; 16] {
                let mut d = [0; 16];
                v.store(&mut d);
                d
            }

            #[test]
            fn bytes() {
                let mut r = Rng(1);
                for c in 0..=255u8 {
                    let v = [c; 16];
                    assert_eq!(a(A::load(&v).escapes()), b(B::load(&v).escapes()));
                    assert_eq!(a(A::load(&v).escapes())[0] == 0xff, c < 0x20 || c == b'"' || c == b'\\');
                    assert_eq!(a(A::load(&v).high())[0] == 0xff, c >= 0x80);
                    assert_eq!(a(A::load(&v).controls())[0] == 0xff, c < 0x20);
                }
                for n in 0..N {
                    let range = [0x0f, 0x3f, 0xff][n % 3];
                    let (x, y, i) = (r.bytes(), r.bytes(), r.bytes().map(|b| b & range));
                    let (p, q) = (A::load(&x), B::load(&x));
                    assert_eq!(a(p), x);
                    assert_eq!(a(p.or(A::load(&y))), b(q.or(B::load(&y))));
                    assert_eq!(a(p.escapes()), b(q.escapes()));
                    assert_eq!(a(p.high()), b(q.high()));
                    assert_eq!(a(p.nonzero()), b(q.nonzero()));
                    assert_eq!(a(p.controls()), b(q.controls()));
                    assert_eq!(p.high().nibbles(), q.high().nibbles());
                    assert_eq!(p.high().bits(), q.high().bits());
                    assert_eq!(p.high().bits(), (0..16).fold(0, |m, i| m | ((x[i] >= 0x80) as u16) << i));
                    let one: [u8; 16] = core::array::from_fn(|k| if k == n % 17 { 0xff } else { 0 });
                    assert_eq!((A::load(&one).any(), B::load(&one).any()), (n % 17 < 16, n % 17 < 16));
                    assert_eq!(A::load(&one).nibbles(), B::load(&one).nibbles());
                    let bit = (1u32 << n % 17) as u16;
                    assert_eq!((A::load(&one).bits(), B::load(&one).bits()), (bit, bit));
                    assert_eq!(p.low_half(), q.low_half());
                    assert_eq!(p.high_half(), q.high_half());
                    assert_eq!(a(p.lookup(A::load(&i))), b(q.lookup(B::load(&i))));
                    assert_eq!(a(p.lookup2(A::load(&y), A::load(&i))), b(q.lookup2(B::load(&y), B::load(&i))));
                    // only indices that the function says something about
                    let high = core::array::from_fn(|k| if y[k] & 1 != 0 { i[k] | 0x80 } else { i[k] & 0x0f });
                    assert_eq!(a(p.lookup_high(A::load(&high))), b(q.lookup_high(B::load(&high))));
                    assert_eq!(a(p.lookup_high(A::load(&high))), high.map(|b| if b < 16 { x[b as usize] } else { 0 }));
                    let cut: [u8; 16] = core::array::from_fn(|k| if k < n % 17 { x[k] } else { 0 });
                    let length = cut.iter().rposition(|&b| b != 0).map_or(1, |k| k + 1);
                    assert_eq!((A::load(&cut).length(), B::load(&cut).length()), (length, length));
                    let (lo, hi) = (r.next(), r.next());
                    assert_eq!(a(A::from_halves(lo, hi)), b(B::from_halves(lo, hi)));
                    assert_eq!((A::from_halves(lo, hi).low_half(), A::from_halves(lo, hi).high_half()), (lo, hi));
                    assert_eq!(a(A::splat(x[0])), b(B::splat(x[0])));
                    assert_eq!(a(p.lookup_or(A::load(&i), A::load(&y))), b(q.lookup_or(B::load(&i), B::load(&y))));
                    assert_eq!(a(p.widen().0.to_bytes()), b(q.widen().0.to_bytes()));
                    assert_eq!(a(p.widen().1.to_bytes()), b(q.widen().1.to_bytes()));
                    assert_eq!(a(A16::from_bytes(p).to_bytes()), x);
                    assert_eq!(b(B16::from_bytes(q).to_bytes()), x);
                }
            }

            /// The table lookups at the ends of their tables, in every lane, against what they promise.
            #[test]
            fn lookup_edges() {
                const EDGES: [u8; 15] = [0, 15, 16, 17, 31, 32, 33, 64, 79, 127, 128, 129, 143, 144, 255];
                let t: [u8; 16] = core::array::from_fn(|k| 0x40 + k as u8);
                let u: [u8; 16] = core::array::from_fn(|k| 0x80 + k as u8);
                let fill: [u8; 16] = core::array::from_fn(|k| 0xc0 + k as u8);
                let (p, q, pu, qu) = (A::load(&t), B::load(&t), A::load(&u), B::load(&u));
                for &k in &EDGES {
                    for lane in 0..16 {
                        let i: [u8; 16] = core::array::from_fn(|j| if j == lane { k } else { EDGES[(4 * j + lane) % EDGES.len()] });
                        let lookup = i.map(|k| if k < 16 { t[k as usize] } else { 0 });
                        assert_eq!((a(p.lookup(A::load(&i))), b(q.lookup(B::load(&i)))), (lookup, lookup), "{i:?}");
                        let both = i.map(|k| match k {
                            0..16 => t[k as usize],
                            16..32 => u[k as usize - 16],
                            _ => 0,
                        });
                        let got = (a(p.lookup2(pu, A::load(&i))), b(q.lookup2(qu, B::load(&i))));
                        assert_eq!(got, (both, both), "{i:?}");
                        let or: [u8; 16] = core::array::from_fn(|j| if i[j] < 16 { t[i[j] as usize] } else { fill[j] });
                        let got = (a(p.lookup_or(A::load(&i), A::load(&fill))), b(q.lookup_or(B::load(&i), B::load(&fill))));
                        assert_eq!(got, (or, or), "{i:?}");
                        // nothing is said about 16..128
                        let i = i.map(|k| if (16..128).contains(&k) { k & 15 } else { k });
                        let high = i.map(|k| if k < 16 { t[k as usize] } else { 0 });
                        let got = (a(p.lookup_high(A::load(&i))), b(q.lookup_high(B::load(&i))));
                        assert_eq!(got, (high, high), "{i:?}");
                    }
                }
            }

            #[test]
            fn digits() {
                let mut r = Rng(2);
                for i in 0..N as u64 {
                    let v = match i % 3 {
                        0 => r.next() % 10u64.pow(16),
                        1 => 10u64.pow((i % 17) as u32).saturating_sub(i / 3 % 2).min(10u64.pow(16) - 1),
                        _ => r.next() % 10u64.pow((r.0 % 16 + 1) as u32),
                    };
                    let want: [u8; 16] = format!("{v:016}").into_bytes().try_into().unwrap();
                    assert_eq!(a(A::digits16(v)), want.map(|c| c - b'0'), "{v}");
                    assert_eq!(b(B::digits16(v)), want.map(|c| c - b'0'), "{v}");
                    let (hi, lo) = (v / 100_000_000, v % 100_000_000);
                    assert_eq!(a(A::digits8x2(hi, lo)), want.map(|c| c - b'0'), "{v}");
                    assert_eq!(b(B::digits8x2(hi, lo)), want.map(|c| c - b'0'), "{v}");
                }
            }

            #[test]
            fn units() {
                let mut r = Rng(3);
                for n in 0..N {
                    let mask = [0x7f, 0xff, 0x7ff, 0xffff][n % 4];
                    let x: [u16; 8] = core::array::from_fn(|_| r.next() as u16 & mask);
                    let (p, q) = (A16::load(&x), B16::load(&x));
                    assert_eq!((p.max(), p.min()), (q.max(), q.min()));
                    assert_eq!((p.any_escape(), p.any_surrogate()), (q.any_escape(), q.any_surrogate()), "{x:x?}");
                    assert_eq!(p.any_escape() || p.any_surrogate(), x.iter().any(|&c| special(c as u32)));
                    let (mut c, mut d) = ([0; 24], [0; 24]);
                    p.utf8_3(&mut c);
                    q.utf8_3(&mut d);
                    assert_eq!(c, d);
                    let y = x.map(|u| u & 0x7ff);
                    let ((e, m), (f, k)) = (A16::load(&y).utf8_1_2(), B16::load(&y).utf8_1_2());
                    assert_eq!((a(e), m), (b(f), k));
                    let text: Vec<u8> =
                        (0..8).flat_map(|i| a(e)[2 * i..2 * i + 1 + (m >> i & 1) as usize].to_vec()).collect();
                    assert_eq!(text, String::from_utf16(&y).unwrap().as_bytes());
                    let (lo, hi) = (p.widen().0, p.widen().1);
                    assert_eq!(wide(lo.utf8_1_4()), wide_b(q.widen().0.utf8_1_4()));
                    assert_eq!(wide(hi.utf8_1_4()), wide_b(q.widen().1.utf8_1_4()));
                }
            }

            /// The edges of the comparisons: one lane at an edge, the others ordinary.
            #[test]
            fn edges() {
                const VALID: [u32; 20] = [
                    0, 0x1f, 0x20, 0x21, 0x22, 0x5b, 0x5c, 0x5d, 0x7f, 0x80, 0x7ff, 0x800, 0xd7ff, 0xd800, 0xdfff,
                    0xe000, 0xffff, 0x1_0000, 0x10_ffff, 0x41,
                ];
                const INVALID: [u32; 6] = [0x11_0000, 0x7fff_ffff, 0x8000_0000, 0x8000_001f, 0xffff_ffdf, 0xffff_ffff];
                for &c in VALID.iter().chain(&INVALID) {
                    for lane in 0..4 {
                        let x: [u32; 4] = core::array::from_fn(|i| if i == lane { c } else { 0x41 });
                        let (p, q) = (A32::load(&x), B32::load(&x));
                        assert_eq!((p.any_special(), q.any_special()), (special(c), special(c)), "{x:x?}");
                    }
                }
                for &c in &VALID {
                    // Miri looks for undefined behaviour, not for wrong values: a few are enough
                    for &d in VALID.iter().step_by(if cfg!(miri) { 7 } else { 1 }) {
                        let x = [c, d, d, c];
                        let (p, q) = (A32::load(&x), B32::load(&x));
                        assert_eq!(wide(p.utf8_1_4()), wide_b(q.utf8_1_4()), "{x:x?}");
                        let s: String = x.iter().map(|&c| char::from_u32(c).unwrap_or('?')).collect();
                        if !x.iter().any(|c| (0xd800..0xe000).contains(c)) {
                            assert_eq!(wide(p.utf8_1_4()), s.as_bytes(), "{x:x?}");
                        }
                    }
                }
                const UNITS: [u16; 16] =
                    [0, 0x1f, 0x20, 0x22, 0x5c, 0x7f, 0x80, 0x7ff, 0x800, 0x7fff, 0x8000, 0xd7ff, 0xd800, 0xdfff, 0xe000,
                     0xffff];
                for c in UNITS {
                    for lane in 0..8 {
                        let x: [u16; 8] = core::array::from_fn(|i| if i == lane { c } else { 0x41 });
                        let (p, q) = (A16::load(&x), B16::load(&x));
                        assert_eq!((p.max(), p.min()), (q.max(), q.min()), "{x:x?}");
                        assert_eq!((p.any_escape(), p.any_surrogate()), (q.any_escape(), q.any_surrogate()), "{x:x?}");
                    }
                }
            }

            fn wide((v, code): (A, u8)) -> Vec<u8> {
                pick(a(v), code)
            }

            #[test]
            fn code_points() {
                let mut r = Rng(4);
                for n in 0..N {
                    let limit = [0x80, 0x800, 0x1_0000, 0x11_0000][n % 4];
                    let x: [u32; 4] = core::array::from_fn(|_| (r.next() % limit) as u32);
                    let (p, q) = (A32::load(&x), B32::load(&x));
                    assert_eq!((p.any_special(), q.any_special()), (x.iter().any(|&c| special(c)), q.any_special()));
                    assert_eq!(p.any_special(), q.any_special());
                    assert_eq!(wide(p.utf8_1_4()), wide_b(q.utf8_1_4()), "{x:x?}");
                    if let Some(s) = x.iter().map(|&c| char::from_u32(c)).collect::<Option<String>>() {
                        assert_eq!(wide(p.utf8_1_4()), s.as_bytes());
                    }
                }
            }
        }
    };
}

suite!(selected, braced_simd);
#[cfg(all(target_arch = "x86_64", target_feature = "sse2"))]
suite!(sse2, braced_simd::sse2);

fn tails(tail: impl Fn(*const u8, usize) -> [u8; 16]) {
    let data: [u8; 48] = core::array::from_fn(|i| i as u8 + 1);
    for end in 16..=48 {
        for n in 0..=16 {
            let end = data[..end].as_ptr_range().end;
            // SAFETY: the 16 bytes before `end` are part of `data`.
            let y = b(unsafe { braced_simd::portable_tail(end, n) });
            assert_eq!(tail(end, n)[16 - n..], y[16 - n..]);
        }
    }
}

#[test]
fn tails_selected() {
    // SAFETY: the 16 bytes before `end` are part of `data`, see `tails`.
    tails(|end, n| selected::a(unsafe { braced_simd::tail(end, n) }));
}

/// Inline assembly, which Miri does not run.
#[cfg(all(target_arch = "x86_64", target_feature = "sse2", not(miri)))]
#[test]
fn tails_sse2() {
    // SAFETY: as in `tails_selected`.
    tails(|end, n| sse2::a(unsafe { braced_simd::sse2::tail(end, n) }));
}
