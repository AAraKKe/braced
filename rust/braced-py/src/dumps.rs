//! Argument handling, buffer reuse and error reporting. No `unsafe`.
#![forbid(unsafe_code)]
use crate::host::{HostError, Known, PyHost};
use crate::stack;
use crate::object::{Args, Exc, Gil, Owed, Owned, Value};
use braced_core::host::{Any, Refusal};
use braced_core::{Error, Output, Scratch, Storage, flag};
use std::cell::Cell;

/// What each thread keeps between calls.
pub struct Local {
    /// Output buffer. A nested call from a callback finds it empty and allocates its own.
    scratch: Cell<Option<Scratch>>,
    /// Size of the last output that did not fit there, rounded up: a program often writes
    /// documents of about the same size, and a good guess saves copies.
    expect: Cell<usize>,
    pub owed: Owed,
}
impl Local {
    const fn new() -> Self {
        Local { scratch: Cell::new(None), expect: Cell::new(0), owed: Owed::new() }
    }

    #[cold]
    #[inline(never)]
    fn without<R>(f: &impl Fn(&Local) -> R) -> R {
        f(&Local::new())
    }
    #[inline(always)]
    pub fn with<R>(f: impl Fn(&Local) -> R) -> R {
        thread_local!(static LOCAL: Local = const { Local::new() });
        // it may be gone already while the thread ends
        LOCAL.try_with(&f).unwrap_or_else(|_| Self::without(&f))
    }
}
pub const TOO_DEEP: &str = "maximum recursion depth exceeded in braced.dumps";
const MAX_EXPECT: usize = 16 << 20;

/// `None`: a Python exception is set.
#[inline(always)]
pub fn dumps(host: &mut PyHost, local: &Local, args: &Args, known: &'static Known) -> Option<Owned<Any>> {
    let gil = host.gil();
    let (default, flags) = match parse(gil, args) {
        Ok(v) => v,
        Err(msg) => {
            gil.raise(Exc::Encode(&known.encode_error), msg, None);
            return None;
        }
    };
    if cfg!(not(py314)) && stack::low() {
        gil.raise(Exc::Recursion, TOO_DEEP, None);
        return None;
    }
    let default = default.and_then(|i| args.get(gil, i)).map(|f| f.to_owned());
    let root = gil.hold(args.get(gil, 0)?);
    let mut storage = Storage::new(local.scratch.take(), gil.memory(), local.expect.get());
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
    local.scratch.set(Some(storage.into_scratch()));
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
    let msg = match e {
        Error::Host(HostError::Raised(Some(e))) => return gil.raise_again(e),
        Error::Host(HostError::Raised(None)) => return gil.raise(Exc::System, "error without an exception", None),
        Error::Host(HostError::Encode(msg, cause)) => return gil.raise(encode, &msg, cause),
        Error::Memory => return gil.raise_no_memory(),
        Error::DictResized => return gil.raise(Exc::Runtime, "dictionary changed size during iteration", None),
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
        Error::EmptyArray => "numpy array without elements is too large to serialize",
        Error::Unit(unit) => &["unsupported numpy.datetime64 unit: ", unit.name()].concat(),
        Error::Moment(v, unit, 1) => &format!("unrepresentable numpy.datetime64: {v} {}", unit.name()),
        Error::Moment(v, unit, multiple) => {
            &format!("unrepresentable numpy.datetime64: {v} times {multiple} {}", unit.name())
        }
    };
    gil.raise(encode, msg, None)
}
