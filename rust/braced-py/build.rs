//! Ties the crate to one Python version, using its headers.
//!
//! 1. Sets `cfg(py312)`, `cfg(py313)`, ... for every version after the oldest supported one, up to the target's,
//!    and `cfg(gil_disabled)` for a build without the GIL.
//! 2. Has the C compiler evaluate every constant that `src/layout.rs` assumes and writes them to
//!    `layout_c.rs`, which `layout.rs` compares with its own structs at compile time.
//! 3. Has the C compiler check the declarations in `src/sys.rs`.
//!
//! No C code ends up in the extension.
use std::{
    env, fs,
    path::Path,
    process::{Command, Output},
};

/// Name in `layout.rs`, C expression.
const CONSTANTS: &[(&str, &str)] = &[
    ("POINTER", "sizeof(void *)"),
    ("OBJECT", "sizeof(PyObject)"),
    ("OBJECT_TYPE", "offsetof(PyObject, ob_type)"),
    ("OBJECT_OWNER", "OBJECT_OWNER_VALUE"),
    ("OBJECT_FLAGS", "OBJECT_FLAGS_VALUE"),
    ("OBJECT_LOCAL", "OBJECT_LOCAL_VALUE"),
    ("OBJECT_SHARED", "OBJECT_SHARED_VALUE"),
    ("OBJECT_FIELD_SIZES", "OBJECT_FIELD_SIZES_VALUE"),
    ("IMMORTAL_LOCAL", "IMMORTAL_LOCAL_VALUE"),
    ("STATICALLY_ALLOCATED", "STATICALLY_ALLOCATED_VALUE"),
    ("SHARED_SHIFT", "SHARED_SHIFT_VALUE"),
    ("VAR_SIZE", "offsetof(PyVarObject, ob_size)"),
    ("TYPE_NAME", "offsetof(PyTypeObject, tp_name)"),
    ("TYPE_BASICSIZE", "offsetof(PyTypeObject, tp_basicsize)"),
    ("TYPE_FLAGS", "offsetof(PyTypeObject, tp_flags)"),
    ("TYPE_FLAGS_SIZE", "sizeof(((PyTypeObject *)0)->tp_flags)"),
    ("TYPE_DICT", "offsetof(PyTypeObject, tp_dict)"),
    ("TYPE_VERSION", "offsetof(PyTypeObject, tp_version_tag)"),
    ("TYPE_VERSION_SIZE", "sizeof(((PyTypeObject *)0)->tp_version_tag)"),
    ("FLAG_VERSION", "Py_TPFLAGS_VALID_VERSION_TAG"),
    ("FLAG_HEAPTYPE", "Py_TPFLAGS_HEAPTYPE"),
    ("FLAG_LONG", "Py_TPFLAGS_LONG_SUBCLASS"),
    ("FLAG_LIST", "Py_TPFLAGS_LIST_SUBCLASS"),
    ("FLAG_STR", "Py_TPFLAGS_UNICODE_SUBCLASS"),
    ("FLAG_DICT", "Py_TPFLAGS_DICT_SUBCLASS"),
    ("FLOAT_VALUE", "offsetof(PyFloatObject, ob_fval)"),
    ("LONG_DIGIT", "offsetof(PyLongObject, LONG_DIGIT_FIELD)"),
    ("LONG_TAG", "offsetof(PyLongObject, LONG_TAG_FIELD)"),
    ("LONG_TAG_BITS", "LONG_TAG_BITS_VALUE"),
    ("DIGIT_SIZE", "sizeof(digit)"),
    ("DIGIT_BITS", "PyLong_SHIFT"),
    ("ASCII_LENGTH", "offsetof(PyASCIIObject, length)"),
    ("ASCII_HASH", "offsetof(PyASCIIObject, hash)"),
    ("ASCII_HASH_SIZE", "sizeof(((PyASCIIObject *)0)->hash)"),
    ("ASCII", "sizeof(PyASCIIObject)"),
    ("STATE_KIND", "BITS(kind)"),
    ("STATE_COMPACT", "BITS(compact)"),
    ("STATE_ASCII", "BITS(ascii)"),
    ("STATE_READY", "STATE_READY_VALUE"),
    ("STATE_INTERNED", "STATE_INTERNED_VALUE"),
    ("UNICODE_UTF8_LENGTH", "offsetof(PyCompactUnicodeObject, utf8_length)"),
    ("UNICODE_UTF8", "offsetof(PyCompactUnicodeObject, utf8)"),
    ("UNICODE", "sizeof(PyCompactUnicodeObject)"),
    ("LEGACY_DATA", "offsetof(PyUnicodeObject, data)"),
    ("LIST_ITEMS", "offsetof(PyListObject, ob_item)"),
    ("TUPLE_ITEMS", "offsetof(PyTupleObject, ob_item)"),
    ("DICT_USED", "offsetof(PyDictObject, ma_used)"),
    ("MEMBER_DESCR_TYPE", "offsetof(PyMemberDescrObject, d_common.d_type)"),
    ("MEMBER_DESCR_MEMBER", "offsetof(PyMemberDescrObject, d_member)"),
    ("MEMBER_KIND", "offsetof(struct PyMemberDef, type)"),
    ("MEMBER_KIND_SIZE", "sizeof(((struct PyMemberDef *)0)->type)"),
    ("MEMBER_OFFSET", "offsetof(struct PyMemberDef, offset)"),
    ("MEMBER_FLAGS", "offsetof(struct PyMemberDef, flags)"),
    ("MEMBER_FLAGS_SIZE", "sizeof(((struct PyMemberDef *)0)->flags)"),
    ("MEMBER_OBJECT", "T_OBJECT_EX"),
    ("BYTES_DATA", "offsetof(PyBytesObject, ob_sval)"),
    ("DATE_DATA", "offsetof(PyDateTime_Date, data)"),
    ("TIME_HAS_TZ", "offsetof(PyDateTime_Time, hastzinfo)"),
    ("TIME_DATA", "offsetof(PyDateTime_Time, data)"),
    ("DATETIME_HAS_TZ", "offsetof(PyDateTime_DateTime, hastzinfo)"),
    ("DATETIME_DATA", "offsetof(PyDateTime_DateTime, data)"),
    ("DATETIME_TZ", "offsetof(PyDateTime_DateTime, tzinfo)"),
    ("DELTA_DAYS", "offsetof(PyDateTime_Delta, days)"),
    ("DELTA_SECONDS", "offsetof(PyDateTime_Delta, seconds)"),
    ("API_DATE", "offsetof(PyDateTime_CAPI, DateType)"),
    ("API_DATETIME", "offsetof(PyDateTime_CAPI, DateTimeType)"),
    ("API_TIME", "offsetof(PyDateTime_CAPI, TimeType)"),
    ("API_DELTA", "offsetof(PyDateTime_CAPI, DeltaType)"),
    ("API_UTC", "offsetof(PyDateTime_CAPI, TimeZone_UTC)"),
    ("LONG_DOUBLE_IS_DOUBLE", "sizeof(long double) == sizeof(double) && LDBL_MANT_DIG == DBL_MANT_DIG"),
    ("BUFFER", "sizeof(Py_buffer)"),
    ("BUFFER_DATA", "offsetof(Py_buffer, buf)"),
    ("BUFFER_OWNER", "offsetof(Py_buffer, obj)"),
    ("BUFFER_LEN", "offsetof(Py_buffer, len)"),
    ("BUFFER_ITEMSIZE", "offsetof(Py_buffer, itemsize)"),
    ("BUFFER_ND", "offsetof(Py_buffer, ndim)"),
    ("BUFFER_FORMAT", "offsetof(Py_buffer, format)"),
    ("BUFFER_SHAPE", "offsetof(Py_buffer, shape)"),
    ("BUFFER_STRIDES", "offsetof(Py_buffer, strides)"),
    ("BUFFER_RECORDS_RO", "PyBUF_RECORDS_RO"),
    ("METHOD", "sizeof(PyMethodDef)"),
    ("METHOD_FUNC", "offsetof(PyMethodDef, ml_meth)"),
    ("METHOD_FLAGS", "offsetof(PyMethodDef, ml_flags)"),
    ("METH_FASTCALL_KEYWORDS", "METH_FASTCALL | METH_KEYWORDS"),
    ("MODULE", "sizeof(PyModuleDef)"),
    ("MODULE_NAME", "offsetof(PyModuleDef, m_name)"),
    ("MODULE_METHODS", "offsetof(PyModuleDef, m_methods)"),
    ("MODULE_SLOTS", "offsetof(PyModuleDef, m_slots)"),
    ("SLOT", "sizeof(PyModuleDef_Slot)"),
    ("SLOT_VALUE", "offsetof(PyModuleDef_Slot, value)"),
    ("MOD_CREATE", "Py_mod_create"),
    ("MOD_INTERPRETERS", "MOD_INTERPRETERS_VALUE"),
    ("MOD_GIL", "MOD_GIL_VALUE"),
    ("SECTION", "SECTION_VALUE"),
    ("THREAD_RECURSION", "THREAD_RECURSION_VALUE"),
    ("THREAD_RECURSION_SIZE", "THREAD_RECURSION_SIZE_VALUE"),
];

/// The same for what is in CPython's private headers; written to `layout_dict.rs`. These can change in any release,
/// so here is what `layout.rs` expects. Where the headers differ, dicts are read through the API.
const DICT_CONSTANTS: &[(&str, &str, usize)] = &[
    ("DICT_KEYS", "offsetof(PyDictObject, ma_keys) - sizeof(PyObject)", 16),
    ("DICT_VALUES", "offsetof(PyDictObject, ma_values) - sizeof(PyObject)", 24),
    ("KEYS", "sizeof(PyDictKeysObject)", 32),
    ("KEYS_INDICES", "offsetof(PyDictKeysObject, dk_indices)", 32),
    ("KEYS_LOG2_INDEX_BYTES", "offsetof(PyDictKeysObject, dk_log2_index_bytes)", 9),
    ("KEYS_KIND", "offsetof(PyDictKeysObject, dk_kind)", 10),
    ("KEYS_ENTRIES", "offsetof(PyDictKeysObject, dk_nentries)", 24),
    ("KIND_UNICODE", "DICT_KEYS_UNICODE", 1),
    ("KEYS_ENTRY", "sizeof(PyDictUnicodeEntry)", 16),
    ("KEYS_ENTRY_KEY", "offsetof(PyDictUnicodeEntry, me_key)", 0),
    ("KEYS_ENTRY_VALUE", "offsetof(PyDictUnicodeEntry, me_value)", 8),
    (
        "KEYS_FIELD_SIZES",
        "sizeof(((PyDictObject *)0)->ma_keys) << 24 | sizeof(((PyDictKeysObject *)0)->dk_log2_index_bytes) << 16 | \
         sizeof(((PyDictKeysObject *)0)->dk_kind) << 8 | sizeof(((PyDictKeysObject *)0)->dk_nentries)",
        0x0801_0108,
    ),
];

/// And the values of a dict that shares its keys.
const VALUES_CONSTANTS: &[(&str, &str, usize)] = &[
    ("VALUES_CAPACITY", "offsetof(PyDictValues, capacity)", 0),
    ("VALUES_SIZE", "offsetof(PyDictValues, size)", 1),
    ("VALUES", "offsetof(PyDictValues, values)", 8),
    ("KIND_SPLIT", "DICT_KEYS_SPLIT", 2),
    ("VALUES_FIELD_SIZES", "sizeof(((PyDictValues *)0)->capacity) << 8 | sizeof(((PyDictValues *)0)->size)", 0x0101),
    ("VALUES_VALUE", "sizeof(five.values[0])", 8),
    // The order of insertion follows the values, one byte for each.
    ("VALUES_ORDER_ITEM", "sizeof(*get_insertion_order_array(&five))", 1),
    ("VALUES_ORDER", "(char *)get_insertion_order_array(&five) - (char *)&five", 48),
];

/// `Python.h` is first, because it asks the C library for types that the private headers need.
const PRIVATE_PRELUDE: &str = r#"
#define Py_BUILD_CORE_MODULE 1
#include <Python.h>
#include <stddef.h>
#include <stdio.h>
#if defined(_MSC_VER) && PY_VERSION_HEX < 0x030D0000 /* inline functions that nothing here calls, see fastobj.c */
#pragma GCC diagnostic ignored "-Wincompatible-pointer-types"
#endif
#include "internal/pycore_dict.h"
"#;
/// Only for `VALUES_CONSTANTS`: without it, the tables with the keys can still be read.
const VALUES_PRELUDE: &str = "static PyDictValues five = {.capacity = 5};\n";

const PRELUDE: &str = r#"
#include <float.h>
#include <stddef.h>
#include <stdio.h>
#include <Python.h>
#include <datetime.h>
#include <structmember.h>
#ifdef Py_GIL_DISABLED
#define OBJECT_OWNER_VALUE offsetof(PyObject, ob_tid)
#define OBJECT_FLAGS_VALUE offsetof(PyObject, ob_flags)
#define OBJECT_LOCAL_VALUE offsetof(PyObject, ob_ref_local)
#define OBJECT_SHARED_VALUE offsetof(PyObject, ob_ref_shared)
#define SIZE(field) sizeof(((PyObject *)0)->field)
#define OBJECT_FIELD_SIZES_VALUE (SIZE(ob_tid) << 24 | SIZE(ob_flags) << 16 | SIZE(ob_ref_local) << 8 | SIZE(ob_ref_shared))
#define IMMORTAL_LOCAL_VALUE _Py_IMMORTAL_REFCNT_LOCAL
#define STATICALLY_ALLOCATED_VALUE _Py_STATICALLY_ALLOCATED_FLAG
#define SHARED_SHIFT_VALUE _Py_REF_SHARED_SHIFT
#define MOD_GIL_VALUE (Py_mod_gil | (size_t)Py_MOD_GIL_NOT_USED << 16)
#define SECTION_VALUE (sizeof(PyCriticalSection) | _Alignof(PyCriticalSection) << 16)
#else
#define OBJECT_OWNER_VALUE 0
#define OBJECT_FLAGS_VALUE 0
#define OBJECT_LOCAL_VALUE 0
#define OBJECT_SHARED_VALUE 0
#define OBJECT_FIELD_SIZES_VALUE 0
#define IMMORTAL_LOCAL_VALUE 0
#define STATICALLY_ALLOCATED_VALUE 0
#define SHARED_SHIFT_VALUE 0
#define MOD_GIL_VALUE 0
#define SECTION_VALUE 0
#endif
/* Where a bit-field of a string's state is, which depends on the compiler as well: found by setting it in an object of zeros.
   The number of its first bit in the object, and above that the number of its bits. */
static size_t bits_of(const PyASCIIObject *o)
{
    size_t first = 0, n = 0;
    for (size_t i = 8 * sizeof(*o); i-- > 0;)
        if (((const unsigned char *)o)[i / 8] >> i % 8 & 1) first = i, n++;
    return first | n << 16;
}
#define DEFINE_BITS(field) \
    static size_t bits_of_##field(void) \
    { \
        PyASCIIObject o; \
        memset(&o, 0, sizeof(o)); \
        o.state.field = ~0; \
        return bits_of(&o); \
    }
#define BITS(field) bits_of_##field()
DEFINE_BITS(kind)
DEFINE_BITS(compact)
DEFINE_BITS(ascii)
#if PY_VERSION_HEX < 0x030C0000
DEFINE_BITS(ready)
#define STATE_READY_VALUE BITS(ready)
#else
#define STATE_READY_VALUE 0
#endif
#ifdef Py_GIL_DISABLED
DEFINE_BITS(interned)
#define STATE_INTERNED_VALUE BITS(interned)
#else
#define STATE_INTERNED_VALUE 0
#endif
#if defined(USE_STACKCHECK) && PY_VERSION_HEX < 0x030C0000 /* 32-bit Windows, see RecursionCounter in object.rs */
#error "a Python whose recursion check can fail far from the limit is not supported"
#endif
#if PY_VERSION_HEX >= 0x030C0000
#define LONG_DIGIT_FIELD long_value.ob_digit
#define LONG_TAG_FIELD long_value.lv_tag
#define MOD_INTERPRETERS_VALUE (Py_mod_multiple_interpreters + (size_t)Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED)
#define LONG_TAG_BITS_VALUE (_PyLong_NON_SIZE_BITS | _PyLong_SIGN_MASK << 8)
#else
#define LONG_DIGIT_FIELD ob_digit
#define LONG_TAG_FIELD ob_base.ob_size
#define MOD_INTERPRETERS_VALUE 0
#define LONG_TAG_BITS_VALUE 0
#endif
#if PY_VERSION_HEX < 0x030C0000
#define THREAD_RECURSION_VALUE offsetof(PyThreadState, recursion_remaining)
#define THREAD_RECURSION_SIZE_VALUE sizeof(((PyThreadState *)0)->recursion_remaining)
#else
#define THREAD_RECURSION_VALUE 0
#define THREAD_RECURSION_SIZE_VALUE 0
#endif
"#;

const OLDEST: u32 = 11;
const NEWEST: u32 = 15;

fn main() {
    println!("cargo::rustc-check-cfg=cfg(dict_entries, gil_disabled, shared_entries, stop_threads)");
    println!("cargo::rerun-if-env-changed=BRACED_PYTHON_INCLUDE");
    println!("cargo::rerun-if-env-changed=BRACED_PYTHON_LIBS");
    println!("cargo::rerun-if-env-changed=BRACED_PYTHON_GIL_DISABLED");
    println!("cargo::rerun-if-env-changed=BRACED_MIRI_MINOR");
    println!("cargo::rerun-if-env-changed=CC");
    println!("cargo::rerun-if-env-changed=BRACED_LINK_ARGS");
    println!("cargo::rerun-if-changed=src/sys.rs");
    println!("cargo::rerun-if-changed=build.rs");
    for v in OLDEST + 1..=NEWEST {
        println!("cargo::rustc-check-cfg=cfg(py3{v})");
    }
    // Arguments that differ between Python versions, one per line. In RUSTFLAGS they would make cargo
    // rebuild the standard library for each version.
    for arg in env::var("BRACED_LINK_ARGS").unwrap_or_default().lines() {
        println!("cargo::rustc-cdylib-link-arg={arg}");
    }
    if env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        println!("cargo::rustc-cdylib-link-arg=-undefined");
        println!("cargo::rustc-cdylib-link-arg=dynamic_lookup");
    }
    // The headers do not say it on Windows.
    let gil_disabled = env::var("BRACED_PYTHON_GIL_DISABLED").as_deref() == Ok("1");
    let is_64_bit = env::var("CARGO_CFG_TARGET_POINTER_WIDTH").as_deref() == Ok("64");
    if gil_disabled {
        assert!(is_64_bit, "a Python without the GIL is supported on 64-bit systems only");
        println!("cargo::rustc-cfg=gil_disabled");
    }
    if env::var_os("CARGO_CFG_MIRI").is_some() {
        // The tests run against fake_sys.rs, which uses layout.rs itself.
        let minor = env::var("BRACED_MIRI_MINOR").ok().filter(|v| !v.is_empty());
        let minor = minor.map_or(14, |v| v.parse().expect("BRACED_MIRI_MINOR"));
        // The tables of dicts in layout.rs are those of 64-bit systems.
        if is_64_bit {
            println!("cargo::rustc-cfg=dict_entries");
        }
        return set_version(minor, gil_disabled);
    }

    let include = env::var("BRACED_PYTHON_INCLUDE").expect("set BRACED_PYTHON_INCLUDE, see rust/build.py");
    let header = fs::read_to_string(format!("{include}/patchlevel.h")).expect("patchlevel.h");
    let minor = header.lines().find_map(|l| l.strip_prefix("#define PY_MINOR_VERSION"));
    let minor = minor.and_then(|v| v.trim().parse().ok()).expect("PY_MINOR_VERSION");
    set_version(minor, gil_disabled);
    let is = |what: &str, value: &str| env::var(format!("CARGO_CFG_TARGET_{what}")).as_deref() == Ok(value);
    if is("OS", "linux") && is("ENV", "gnu") && minor < 14 {
        println!("cargo::rustc-cfg=stop_threads"); // see src/sys.rs
    }
    let windows = env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc");
    let libs = env::var("BRACED_PYTHON_LIBS");
    if windows {
        let t = if gil_disabled { "t" } else { "" };
        println!("cargo::rustc-link-lib=pythonXY:python3{minor}{t}"); // see src/sys.rs
        println!("cargo::rustc-link-search=native={}", libs.as_ref().expect("set BRACED_PYTHON_LIBS, see rust/build.py"));
    }

    let out = env::var("OUT_DIR").unwrap();
    let out = Path::new(&out);
    let cc = env::var("CC").unwrap_or(if windows { "clang-cl" } else { "cc" }.into());
    let target = format!("--target={}", env::var("TARGET").unwrap());
    // the compiler of a 64-bit system can serve a 32-bit Python
    let word: &[&str] = if env::var("CARGO_CFG_TARGET_ARCH").as_deref() == Ok("x86") { &["-m32"] } else { &[] };
    // As in `pyconfig.h` elsewhere, where a second definition has to be the same.
    let define = gil_disabled.then_some("-DPy_GIL_DISABLED=1");
    // optimised, so that unused inline functions of the headers disappear
    let compile = |source: &Path, program: &Path| {
        let mut cmd = Command::new(&cc);
        cmd.args(define);
        if windows {
            cmd.args(["/nologo", &target, "/std:c11", "/O1", "/w", "/I", &include, "-fuse-ld=lld"]).arg(source);
            cmd.arg(format!("/Fo{}", source.with_extension("obj").display())).arg(format!("/Fe{}", program.display()));
            // the header asks for the library, although the program uses nothing of it
            cmd.args(["/link", &format!("/LIBPATH:{}", libs.as_ref().unwrap())]);
        } else {
            cmd.args(word).args(["-std=c11", "-O1", "-w", "-I", &include, "-o"]).arg(program).arg(source);
        }
        cmd.output().expect("run the C compiler")
    };

    let found = evaluate(&compile, PRELUDE, CONSTANTS.iter().copied(), out, "layout_c");
    assert!(found.is_some(), "src/layout.rs does not know this Python");
    // The tables of dicts on 32-bit systems are left to `PyDict_Next`, as `_braced` does not know their layout either.
    if is_64_bit {
        let as_expected = |prelude: &str, constants: &[(&str, &str, usize)], name| {
            let found = evaluate(&compile, prelude, constants.iter().map(|c| (c.0, c.1)), out, name);
            found.is_some_and(|v| v.iter().copied().eq(constants.iter().map(|c| c.2)))
        };
        let own = as_expected(PRIVATE_PRELUDE, DICT_CONSTANTS, "layout_dict");
        // Until 3.12 the order was in front of the values, and not described in a header.
        let shared =
            own && minor >= 13 && as_expected(&format!("{PRIVATE_PRELUDE}{VALUES_PRELUDE}"), VALUES_CONSTANTS, "layout_values");
        if own {
            println!("cargo::rustc-cfg=dict_entries");
        }
        if shared {
            println!("cargo::rustc-cfg=shared_entries");
        }
        if !own || !shared && minor >= 13 {
            println!("cargo::warning=this Python stores dicts in another way: dumps reads them with PyDict_Next");
        }
    }

    fs::write(out.join("sys.c"), format!("{PRELUDE}\n{}", declarations())).unwrap();
    let mut cmd = Command::new(&cc);
    cmd.args(define);
    if windows {
        cmd.args(["/nologo", &target, "/std:c11", "/Zs", "/w"]);
    } else {
        cmd.args(word).args(["-std=c11", "-fsyntax-only", "-w"]);
    }
    cmd.args(["-Werror=incompatible-pointer-types", "-Werror=int-conversion"]);
    cmd.args(["-Werror=implicit-function-declaration", "-I", &include]);
    assert!(cmd.arg(out.join("sys.c")).status().is_ok_and(|s| s.success()), "src/sys.rs does not match Python.h");
}

/// Writes `name.rs` with the values of `constants`, and returns them. `None` if the headers do not have all of them.
fn evaluate<'a>(
    compile: &dyn Fn(&Path, &Path) -> Output,
    prelude: &str,
    constants: impl Iterator<Item = (&'a str, &'a str)>,
    out: &Path,
    name: &str,
) -> Option<Vec<usize>> {
    let mut c = format!("{prelude}\nint main(void) {{\n");
    let mut names = Vec::new();
    for (name, expr) in constants {
        c += &format!("printf(\"%zu\\n\", (size_t)({expr}));\n");
        names.push(name);
    }
    c += "return 0; }\n";
    let (source, program) = (out.join(name).with_extension("c"), out.join(name).with_extension("exe"));
    fs::write(&source, c).unwrap();
    let compiled = compile(&source, &program);
    if !compiled.status.success() {
        // cargo shows warnings, but not what a build script prints, unless it fails
        let messages = [compiled.stdout, compiled.stderr].concat(); // lld-link reports in the former
        let messages = String::from_utf8_lossy(&messages);
        messages.lines().filter(|l| l.contains("error")).take(5).for_each(|l| println!("cargo::warning={l}"));
        return None;
    }
    let run = Command::new(&program).output().expect("run the layout program");
    assert!(run.status.success(), "the layout program failed: {}", run.status);
    let values: Vec<usize> = String::from_utf8(run.stdout).unwrap().lines().map(|v| v.parse().unwrap()).collect();
    assert_eq!(values.len(), names.len());
    let line = |(name, v): (&&str, &usize)| format!("pub const {name}: usize = {v};\n");
    fs::write(program.with_extension("rs"), names.iter().zip(&values).map(line).collect::<String>()).unwrap();
    Some(values)
}

fn set_version(minor: u32, gil_disabled: bool) {
    assert!((OLDEST..=NEWEST).contains(&minor), "braced supports CPython 3.{OLDEST} to 3.{NEWEST}, not 3.{minor}");
    assert!(!gil_disabled || minor >= 14, "braced does not support the free-threaded build of Python 3.{minor}");
    for v in OLDEST + 1..=minor {
        println!("cargo::rustc-cfg=py3{v}");
    }
}

/// C statements that only compile if the `extern` block of `sys.rs` matches the headers. An item
/// under `#[cfg(py3xx)]`, `#[cfg(not(py3xx))]` or `#[cfg(gil_disabled)]` is checked for those versions only.
fn declarations() -> String {
    let rust = fs::read_to_string("src/sys.rs").unwrap();
    let block = rust.split_once("unsafe extern \"C\" {").expect("extern block").1.split_once("\n    }").unwrap().0;
    // In a function, because on Windows the address of an imported object is not a constant.
    let mut c = String::from("void check(void) {\n");
    let mut guard = None;
    for line in block.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with("//")) {
        if line == "#[cfg(gil_disabled)]" {
            guard = Some("#ifdef Py_GIL_DISABLED\n".into());
            continue;
        }
        if let Some(cfg) = line.strip_prefix("#[cfg(").and_then(|l| l.strip_suffix(")]")) {
            let (op, v) = match cfg.strip_prefix("not(") {
                Some(v) => ("<", v.trim_end_matches(')')),
                None => (">=", cfg),
            };
            let v = v.strip_prefix("py3").expect("a version");
            guard = Some(format!("#if PY_MINOR_VERSION {op} {v}\n"));
            continue;
        }
        let item = if let Some(l) = line.strip_prefix("pub static mut ") {
            let (name, ty) = l.trim_end_matches(';').split_once(": ").unwrap();
            match ty {
                "Type" => format!("PyTypeObject *d{name} = &{name};\n"),
                "Object" => format!("PyObject *d{name} = (PyObject *)&{name};\n"),
                "Ptr" => format!("PyObject **d{name} = &{name};\n"),
                _ => panic!("sys.rs: {line}"),
            }
        } else if let Some(l) = line.strip_prefix("pub fn ").or_else(|| line.strip_prefix("pub safe fn ")) {
            let (name, rest) = l.trim_end_matches(';').split_once('(').unwrap();
            let (args, ret) = rest.rsplit_once(')').unwrap();
            let ret = ret.trim().strip_prefix("-> ").map_or("void", c_type);
            let args: Vec<_> = args
                .split(", ")
                .filter(|a| !a.is_empty())
                .map(|a| if a == "..." { a } else { c_type(a.split_once(": ").expect("name: type").1) })
                .collect();
            let args = if args.is_empty() { "void".into() } else { args.join(", ") };
            format!("{ret} (*f{name})({args}) = {name};\n")
        } else {
            panic!("sys.rs: {line}");
        };
        match guard.take() {
            Some(g) => c += &(g + &item + "#endif\n"),
            None => c += &item,
        }
    }
    c + "}\n"
}

fn c_type(rust: &str) -> &'static str {
    match rust {
        "Ptr" => "PyObject *",
        "*mut Ptr" => "PyObject **",
        "*mut Type" => "PyTypeObject *",
        "isize" => "Py_ssize_t",
        "*mut isize" => "Py_ssize_t *",
        "c_int" => "int",
        "c_ulong" => "unsigned long",
        "i64" => "long long",
        "*const c_char" => "const char *",
        "*mut c_char" => "char *",
        "*mut c_void" => "void *",
        "PyCapsule_Destructor" => "PyCapsule_Destructor",
        "ExitFunction" => "void (*)(void)",
        "*mut Interpreter" => "PyInterpreterState *",
        "*mut ThreadState" => "PyThreadState *",
        "*mut ModuleDef" => "PyModuleDef *",
        "*mut Section" => "PyCriticalSection *",
        "*mut Buffer" => "Py_buffer *",
        _ => panic!("sys.rs: no C type for {rust}"),
    }
}
