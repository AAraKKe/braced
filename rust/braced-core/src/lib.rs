//! JSON serialisation without `unsafe`: output buffer, string escaping, number formatting and the
//! traversal of an abstract object graph.
//!
//! The object graph is reached through [`Host`], whose signatures carry the central lifetime
//! rule: an object reference borrowed from the host cannot be used after an operation that may run
//! foreign code. See [`Host`] for the rule and a program that the compiler rejects.
#![forbid(unsafe_code)]

mod array;
mod decimals;
mod float;
pub mod host;
mod int;
pub mod out;
mod string;
pub mod time;
mod write;

pub use array::widen;
pub use host::{AsciiStr, Host, Value};
pub use braced_simd::{U8x16, tail, tail_from};
pub use out::{FIRST, Memory, Output, SCALE, Scratch, Storage, boxed, scratch};
pub use write::{Error, MAX_DEPTH, dumps, flag};

use braced_tables::Aligned;

/// For tests and comparison builds.
#[doc(hidden)]
pub mod testing {
    pub use crate::decimals::decimal;
    pub use crate::float::{MAX_FLOAT, forms, put_f32, put_f64, put_float};
    pub use crate::int::{MAX_INT, put_i64, put_i64_short, put_u64, put_u64_large, put_u64_short};
    pub use crate::out::{Fail, Free, Memory, Out, Output, Step};
    pub use crate::string::utf8 as w_str;
    use crate::out::token;

    /// Segments from the Rust heap.
    pub struct Heap;
    impl Memory for Heap {
        type Block = Vec<u8>;
        fn alloc(&mut self, n: usize) -> Option<Vec<u8>> {
            Some(vec![0xaa; n])
        }
    }

    #[inline(always)]
    pub fn w_byte<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, c: u8) -> Step<'b> {
        Ok(token!(out, free, 1, |t| {
            t[0] = c;
            1
        }))
    }
    #[inline(always)]
    pub fn w_int<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, v: i64, pre: u8) -> Step<'b> {
        Ok(token!(out, free, 1 + MAX_INT, |t| {
            t[0] = pre;
            put_i64(t, 1, v)
        }))
    }
    #[inline(always)]
    pub fn w_float<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, v: f64, pre: u8) -> Step<'b> {
        Ok(token!(out, free, 1 + MAX_FLOAT, |t| put_float(t, pre, v)))
    }
    #[inline(always)]
    pub fn w_const<'b, M: Memory>(out: &mut Out<'b, M>, free: Free<'b>, i: u8, pre: u8) -> Step<'b> {
        Ok(token!(out, free, 9, |t| {
            t[0] = pre;
            t[1..].copy_from_slice(&[*b"null\0\0\0\0", *b"true\0\0\0\0", *b"false\0\0\0"][i as usize]);
            5 + (i >> 1) as usize
        }))
    }
}
