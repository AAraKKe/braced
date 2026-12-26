//! Argument handling, buffer reuse and error reporting. No `unsafe`.
#![forbid(unsafe_code)]
use crate::host::{HostError, Known, PyHost, format};
use crate::stack;
#[cfg(not(gil_disabled))]
use crate::object::Room;
use crate::object::{Args, Exc, Gil, NoMemory, Owned, Value};
use braced_core::host::{Any, Refusal};
use braced_core::{Error, Output, Scratch, Storage, flag, scratch};
use std::borrow::Cow;
#[cfg(not(gil_disabled))]
use std::cell::Cell;

/// What is kept between calls. One for all threads, as only the one with the GIL uses it, and not a
/// `thread_local!`: for one of those, the C library or Rust ends the process if memory runs out.
#[cfg(not(gil_disabled))]
pub struct Local {
    /// Output buffer. A call that starts during another one, from a callback or another thread,
    /// finds it empty and allocates its own.
    scratch: Cell<Option<Scratch>>,
    /// Size of the last output that did not fit there, rounded up: a program often writes
    /// documents of about the same size, and a good guess saves copies.
    expect: Cell<usize>,
    pub room: Room,
}
#[cfg(not(gil_disabled))]
impl Local {
    pub const fn new() -> Self {
        Local { scratch: Cell::new(None), expect: Cell::new(0), room: Room::new() }
    }
    #[inline(always)]
    fn take(&self) -> Option<Scratch> {
        self.scratch.take()
    }
    #[inline(always)]
    fn give(&self, scratch: Scratch) {
        self.scratch.set(Some(scratch));
    }
}
/// The same without the GIL, where threads use it at the same time.
#[cfg(gil_disabled)]
pub struct Local {
    scratch: crate::pool::Pool<Scratch>,
    expect: Expect,
}
#[cfg(gil_disabled)]
impl Local {
    pub const fn new() -> Self {
        Local { scratch: crate::pool::Pool::new(), expect: Expect(crate::pool::Numbers::new()) }
    }
    #[inline(always)]
    fn take(&self) -> Option<Scratch> {
        self.scratch.take()
    }
    #[inline(always)]
    fn give(&self, scratch: Scratch) {
        self.scratch.give(scratch);
    }
}
/// The interface of a `Cell`. Only a guess, so it does not matter whose size a thread gets.
#[cfg(gil_disabled)]
struct Expect(crate::pool::Numbers);
#[cfg(gil_disabled)]
impl Expect {
    fn get(&self) -> usize {
        self.0.mine().load(std::sync::atomic::Ordering::Relaxed)
    }
    fn set(&self, n: usize) {
        self.0.mine().store(n, std::sync::atomic::Ordering::Relaxed)
    }
}
/// Panics as a bug in `dumps` would, with the output buffer taken, so that the next call finds none
/// and allocates its own: with a fixed message, or through a bounds check, whose message has arguments
/// and is written before the panic hook runs. For `_panic_for_tests`.
pub fn panic_for_tests(known: &'static Known, bounds: bool) -> ! {
    let _taken = known.local.take();
    if bounds {
        let one = [0u8];
        let i = std::hint::black_box(one.len());
        std::hint::black_box(one[i]);
    }
    panic!("_panic_for_tests")
}
pub const TOO_DEEP: &str = "maximum recursion depth exceeded in braced.dumps";
const MAX_EXPECT: usize = 16 << 20;

/// `None`: a Python exception is set.
#[inline(always)]
pub fn dumps(host: &mut PyHost, args: &Args, known: &'static Known) -> Option<Owned<Any>> {
    let local = &known.local;
    let gil = host.gil();
    let (default, flags) = match parse(gil, args) {
        Ok(v) => v,
        Err(msg) => {
            gil.raise(Exc::Encode(&known.encode_error), msg, None);
            return None;
        }
    };
    if cfg!(not(py314)) {
        match stack::low() {
            Ok(false) => {}
            Ok(true) => {
                gil.raise(Exc::Recursion, TOO_DEEP, None);
                return None;
            }
            Err(NoMemory) => {
                gil.raise_no_memory();
                return None;
            }
        }
    }
    let Some(first) = local.take().or_else(scratch) else {
        gil.raise_no_memory();
        return None;
    };
    let default = default.and_then(|i| args.get(gil, i)).map(|f| f.to_owned());
    let root = gil.hold(args.get(gil, 0)?);
    let mut storage = Storage::new(first, gil.memory(), local.expect.get());
    let r = host.run(default, |host| braced_core::dumps(host, &root, flags, &mut storage));
    let gil = host.gil();
    gil.release(root);
    let bytes = match r {
        Ok(()) => match storage.output() {
            Output::Small(s) => gil.bytes(s),
            Output::Large(block, n) => {
                local.expect.set(n.saturating_add(n / 8).min(MAX_EXPECT));
                block.finish(gil, n)
            }
        },
        Err(e) => {
            report(gil, known, e);
            None
        }
    };
    local.give(storage.into_scratch());
    bytes
}

/// Position of the `default` argument, if there is one other than None, and the options.
#[inline(always)]
fn parse(gil: &Gil, args: &Args) -> Result<(Option<usize>, u32), &'static str> {
    if args.positional() == 1 && args.name(gil, 1).is_none() {
        return Ok((None, 0));
    }
    parse_more(gil, args)
}

fn parse_more(gil: &Gil, args: &Args) -> Result<(Option<usize>, u32), &'static str> {
    let n = args.positional();
    if n == 0 {
        return Err("dumps() missing 1 required positional argument: 'obj'");
    }
    if n > 3 {
        return Err("dumps() takes at most 3 positional arguments");
    }
    let (mut default, mut option) = ((n > 1).then_some(1), (n > 2).then_some(2));
    for i in n.. {
        match args.name(gil, i) {
            None => break,
            Some(b"default") => {
                if default.replace(i).is_some() {
                    return Err("dumps() got multiple values for argument: 'default'");
                }
            }
            Some(b"option") => {
                if option.replace(i).is_some() {
                    return Err("dumps() got multiple values for argument: 'option'");
                }
            }
            Some(_) => return Err("dumps() got an unexpected keyword argument"),
        }
    }
    let value = |i: usize| args.get(gil, i).map(|v| v.value());
    let flags = match option.and_then(value) {
        None | Some(Value::Const(0)) => 0,
        Some(Value::Int(v)) if v & !(flag::ALL as i64) == 0 => v as u32,
        Some(_) => return Err("Invalid opts"),
    };
    Ok((default.filter(|&i| !matches!(value(i), None | Some(Value::Const(0)))), flags))
}

#[cold]
#[inline(never)]
fn report(gil: &mut Gil, known: &Known, e: Error<HostError>) {
    let encode = Exc::Encode(&known.encode_error);
    match e {
        Error::Host(HostError::Raised(Some(e))) => gil.raise_again(e),
        Error::Host(HostError::Encode(msg, cause)) => gil.raise(encode, &msg, cause),
        Error::DictResized => gil.raise(Exc::Runtime, "dictionary changed size during iteration", None),
        e => match message(e) {
            Ok(msg) => gil.raise(encode, &msg, None),
            Err(NoMemory) => gil.raise_no_memory(),
        },
    }
}

/// Of the errors that `report` does not treat itself.
fn message(e: Error<HostError>) -> Result<Cow<'static, str>, NoMemory> {
    Ok(Cow::Borrowed(match e {
        Error::Memory | Error::Host(_) | Error::DictResized => return Err(NoMemory),
        Error::Depth => "Recursion limit reached",
        Error::DefaultDepth => "default serializer exceeds recursion limit",
        Error::IntRange => "Integer exceeds 64-bit range",
        Error::IntRange53 => "Integer exceeds 53-bit range",
        Error::Surrogate => "str is not valid UTF-8: surrogates not allowed",
        Error::KeyType => "Dict key must be str",
        Error::KeyKind => "Dict key must a type serializable with OPT_NON_STR_KEYS",
        Error::KeyIntRange => "Dict integer key must be within 64-bit range",
        Error::TimeWithZone => "datetime.time must not have tzinfo set",
        Error::FragmentType => "braced.Fragment's content is not of type bytes or str",
        Error::Array(Refusal::Dtype) => "unsupported datatype in numpy array",
        Error::Array(Refusal::Dimensions) => "numpy array has no dimensions; use ndarray.item() in default",
        Error::Array(Refusal::Contiguity) => "numpy array is not C contiguous; use ndarray.tolist() in default",
        Error::Array(Refusal::ByteOrder) => "numpy array is not native-endianness",
        Error::Array(Refusal::Unprotected) => "numpy arrays are not supported on free-threaded Python; use ndarray.tolist() in default",
        Error::EmptyArray => "numpy array without elements is too large to serialize",
        Error::Unit(unit) => return made(format_args!("unsupported numpy.datetime64 unit: {}", unit.name())),
        Error::Moment(v, unit, 1) => return made(format_args!("unrepresentable numpy.datetime64: {v} {}", unit.name())),
        Error::Moment(v, unit, multiple) => {
            return made(format_args!("unrepresentable numpy.datetime64: {v} times {multiple} {}", unit.name()));
        }
    }))
}

fn made(text: std::fmt::Arguments) -> Result<Cow<'static, str>, NoMemory> {
    format(text).map(Cow::Owned)
}
