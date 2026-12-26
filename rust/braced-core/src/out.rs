//! The output buffer.
//!
//! Writing state is a single `&'b mut [u8]`: the part of the current segment that is still free.
//! A token takes a fixed-size array from its front, so a write outside the token's declared
//! maximum is a compile error or a bounds failure, never a stray store. The check that the array
//! exists is the only capacity check there is, and it cannot be skipped: without it there is
//! nothing to write to.
//!
//! When the free part is too short, [`Out::grow`] consumes it and returns the free part of a new,
//! larger segment. Segments never move, so there is no stale pointer to get wrong. Instead, every
//! segment has room in front for all the output before it, so in the end the last one can be
//! completed with a copy of the (much smaller) others and becomes the result.

use core::ops::DerefMut;

/// Free part of the current segment. Two registers; passed by value.
pub type Free<'b> = &'b mut [u8];

/// "An error was recorded, stop". Zero-sized, so `Result<Free, Fail>` is as cheap as a nullable
/// pointer.
#[derive(Debug, Clone, Copy)]
pub struct Fail;

pub type Step<'b> = Result<Free<'b>, Fail>;

/// Where segments after the first come from.
pub trait Memory {
    /// Bytes with arbitrary contents.
    type Block: DerefMut<Target = [u8]>;
    /// At least `n` bytes. Called while objects of the host are borrowed, so this must not run foreign
    /// code or give up a lock of the host, also not when it fails.
    fn alloc(&mut self, n: usize) -> Option<Self::Block>;
}

/// A segment whose output is `block[start..end]`, where `start` is also its position in the whole.
struct Segment<B> {
    block: Option<B>,
    start: usize,
    end: usize,
}
impl<B> Segment<B> {
    const EMPTY: Self = Segment { block: None, start: 0, end: 0 };
}

/// Sizes at least double, so this many segments exceed the address space.
const MORE: usize = 48;
type Segments<B> = Option<Box<[Segment<B>; MORE]>>;

/// Miri is slow, so there it gets smaller segments, and the tests less data to fill them.
pub const SCALE: usize = if cfg!(miri) { 32 } else { 1 };
/// Size of the first segment, which is kept between calls.
pub const FIRST: usize = 16 * 1024 / SCALE;
/// Least size of the next, unless there is a guess for it.
const SECOND: usize = 128 * 1024 / SCALE;
/// Least size of those after a segment of at least `SECOND`.
const THIRD: usize = 1024 * 1024 / SCALE;

/// The first segment. One word, so it is cheap to pass around.
pub type Scratch = Box<[u8; FIRST]>;

/// New boxed values, made in place. `None`: out of memory, for which `Box::new` would end the process.
pub fn boxed<T, const N: usize>(values: impl Iterator<Item = T>) -> Option<Box<[T; N]>> {
    let mut v = Vec::new();
    v.try_reserve_exact(N).ok()?;
    v.extend(values.take(N));
    v.try_into().ok()
}

/// `None`: out of memory.
#[cold]
#[inline(never)]
pub fn scratch() -> Option<Scratch> {
    boxed(core::iter::repeat_n(0, FIRST))
}

pub struct Storage<M: Memory> {
    first: Scratch,
    used: usize,
    memory: M,
    expect: usize,
    more: Segments<M::Block>,
}

/// The finished output.
pub enum Output<'a, B> {
    Small(&'a [u8]),
    /// The output is this many bytes at the start of the block.
    Large(B, usize),
}

impl<M: Memory> Storage<M> {
    /// The contents of `first` are irrelevant. `expect` is a guess of the size of an output that does
    /// not fit there, or 0.
    #[inline]
    pub fn new(first: Scratch, memory: M, expect: usize) -> Self {
        Storage { first, used: 0, memory, expect, more: None }
    }

    #[inline]
    pub fn start(&mut self) -> (Out<'_, M>, Free<'_>) {
        let Storage { first, used, memory, expect, more } = self;
        let out = Out {
            end: FIRST,
            position: used,
            memory,
            expect: *expect,
            more: Some(more),
            spare: [].iter_mut(),
        };
        (out, &mut first[..])
    }

    /// The first byte written is the prefix of the root value, which has none, and is left out.
    #[inline]
    pub fn output(&mut self) -> Output<'_, M::Block> {
        match self.more.take() {
            None => Output::Small(self.first[..self.used].get(1..).unwrap_or(&[])),
            Some(more) => Self::join(&self.first[..self.used], more),
        }
    }

    #[cold]
    #[inline(never)]
    fn join(first: &[u8], mut more: Box<[Segment<M::Block>; MORE]>) -> Output<'static, M::Block> {
        let n = more.iter().take_while(|s| s.block.is_some()).count();
        let (last, rest) = match more[..n].split_last_mut() {
            Some((Segment { block, end, .. }, rest)) => match block.take() {
                Some(block) => ((block, *end), rest),
                None => return Output::Small(&[]),
            },
            None => return Output::Small(&[]),
        };
        let (mut block, total) = last;
        // `start` of a segment is the total before it, less the first byte if that came earlier
        for s in rest {
            if let Some(b) = &s.block {
                block[s.start..s.end].copy_from_slice(&b[s.start..s.end]);
            }
        }
        match first {
            [_, first @ ..] => {
                block[..first.len()].copy_from_slice(first);
                Output::Large(block, total)
            }
            // the root is one long string, and its prefix is in front of it
            [] => {
                block.copy_within(1..total, 0);
                Output::Large(block, total - 1)
            }
        }
    }

    /// For the next call.
    #[inline]
    pub fn into_scratch(self) -> Scratch {
        self.first
    }
}

pub struct Out<'b, M: Memory> {
    /// Where the current segment ends, counted like `Segment::end`.
    end: usize,
    position: &'b mut usize,
    memory: &'b mut M,
    expect: usize,
    more: Option<&'b mut Segments<M::Block>>,
    spare: core::slice::IterMut<'b, Segment<M::Block>>,
}

impl<'b, M: Memory> Out<'b, M> {
    /// Retires the current segment and returns one with at least `need` free bytes.
    #[cold]
    #[inline(never)]
    pub fn grow(&mut self, free: Free<'b>, need: usize) -> Step<'b> {
        let mut total = self.end - free.len();
        *self.position = total;
        let mut least = if self.end < SECOND { SECOND } else { THIRD };
        if let Some(slot) = self.more.take() {
            let empty = boxed(core::iter::repeat_with(|| Segment::EMPTY)).ok_or(Fail)?;
            self.spare = slot.insert(empty).iter_mut();
            // Not SECOND if less is expected: some allocators get blocks of that size from the system
            // each time (macOS does on some machines), and touching new pages costs more than the output.
            if self.expect != 0 {
                least = self.expect;
            }
            total = total.saturating_sub(1); // the first byte is not part of the output
        }
        let segment = self.spare.next().ok_or(Fail)?;
        let need = total.checked_add(need).ok_or(Fail)?;
        // Half the address space is the limit for one block, which 32-bit systems do reach. If there is
        // not enough memory, less may do, but as much as there is: each segment is a new block.
        let want = need.max(self.end.saturating_mul(2).max(least).min(isize::MAX as usize));
        let mut more = want - need;
        let block = loop {
            match self.memory.alloc(need + more) {
                Some(b) => break b,
                None if more == 0 => return Err(Fail),
                None => more = if more < FIRST { 0 } else { more / 2 },
            }
        };
        segment.start = total;
        let block = &mut **segment.block.insert(block);
        self.end = block.len();
        self.position = &mut segment.end;
        block.get_mut(total..).ok_or(Fail)
    }

    #[inline]
    pub fn finish(self, free: Free<'b>) {
        *self.position = self.end - free.len();
    }
}

/// `token!(out, free, N, |t| body)` writes one token of at most `N` bytes and evaluates to the new
/// free part. `body` sees `t: &mut [u8; N]`, returns how many bytes it used, and may scribble on
/// the rest. On failure it returns `Err(Fail)` from the enclosing function.
///
/// A macro rather than a function taking a closure, because closures cannot be forced inline.
macro_rules! token {
    ($out:expr, $free:expr, $n:expr, |$t:ident| $body:expr) => {{
        let mut free: $crate::out::Free<'_> = $free;
        if free.len() < const { $n } {
            free = $out.grow(free, $n)?;
        }
        let Some($t) = free.first_chunk_mut::<{ $n }>() else { return Err($crate::out::Fail) };
        let used: usize = $body;
        debug_assert!(used <= $n);
        &mut free[used..]
    }};
}
pub(crate) use token;

/// `t[at..at + N] = v`
#[inline(always)]
pub fn put<const N: usize>(t: &mut [u8], at: usize, v: [u8; N]) {
    t[at..at + N].copy_from_slice(&v);
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Has only so many bytes to give away.
    struct Little(usize);
    impl Memory for Little {
        type Block = Vec<u8>;
        fn alloc(&mut self, n: usize) -> Option<Vec<u8>> {
            self.0 = self.0.checked_sub(n)?;
            Some(vec![0xaa; n])
        }
    }

    /// Writes tokens until there is no more memory. Returns how many bytes that were.
    fn fill(memory: usize) -> usize {
        let mut storage = Storage::new(scratch().expect("memory for the first segment"), Little(memory), 0);
        let mut n = 0;
        let (mut out, mut free) = storage.start();
        loop {
            if free.len() < 16 {
                match out.grow(free, 16) {
                    Ok(f) => free = f,
                    Err(Fail) => return n,
                }
            }
            free = &mut free[16..];
            n += 16;
        }
    }

    /// The second segment is `THIRD` long and the third twice as much. Twice as much again does not fit into
    /// what is left, but more than the next token does.
    #[test]
    fn a_segment_takes_what_there_is() {
        let n = fill(7 * THIRD);
        assert!(n > 2 * THIRD + THIRD / 2, "{n}");
        assert!(fill(SECOND) > SECOND / 2);
        assert!(fill(0) <= FIRST);
    }
}
