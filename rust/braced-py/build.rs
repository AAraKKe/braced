//! Ties the crate to one Python version, using its headers.
//!
//! 1. Sets `cfg(py311)`, `cfg(py312)`, ... for every version up to the target's, and `cfg(digit15)`
//!    if its ints have digits of 15 bits.
//! 2. Has the C compiler evaluate every constant that `src/layout.rs` assumes and writes them to
//!    `layout_c.rs`, which `layout.rs` compares with its own structs at compile time.
//! 3. Has the C compiler check the declarations in `src/sys.rs`.
//!
//! No C code ends up in the extension.
use std::{env, fs, path::Path, process::Command};

/// Name in `layout.rs`, C expression.
const CONSTANTS: &[(&str, &str)] = &[
    ("POINTER", "sizeof(void *)"),
    ("OBJECT", "sizeof(PyObject)"),
    ("OBJECT_TYPE", "offsetof(PyObject, ob_type)"),
    ("VAR_SIZE", "offsetof(PyVarObject, ob_size)"),
    ("TYPE_NAME", "offsetof(PyTypeObject, tp_name)"),
    ("TYPE_BASICSIZE", "offsetof(PyTypeObject, tp_basicsize)"),
    ("TYPE_FLAGS", "offsetof(PyTypeObject, tp_flags)"),
    ("TYPE_FLAGS_SIZE", "sizeof(((PyTypeObject *)0)->tp_flags)"),
    ("TYPE_DICT", "offsetof(PyTypeObject, tp_dict)"),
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
    ("ASCII_STATE", "offsetof(PyASCIIObject, state)"),
    ("ASCII", "sizeof(PyASCIIObject)"),
    ("UNICODE_UTF8_LENGTH", "offsetof(PyCompactUnicodeObject, utf8_length)"),
    ("UNICODE_UTF8", "offsetof(PyCompactUnicodeObject, utf8)"),
    ("UNICODE", "sizeof(PyCompactUnicodeObject)"),
    ("LEGACY_DATA", "offsetof(PyUnicodeObject, data)"),
    ("LIST_ITEMS", "offsetof(PyListObject, ob_item)"),
    ("TUPLE_ITEMS", "offsetof(PyTupleObject, ob_item)"),
    ("DICT_USED", "offsetof(PyDictObject, ma_used)"),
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
];

const PRELUDE: &str = r#"
#include <float.h>
#include <stddef.h>
#include <stdio.h>
#include <Python.h>
#include <datetime.h>
#ifdef Py_GIL_DISABLED
#error "builds without the GIL are not supported"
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
"#;

const OLDEST: u32 = 10;
const NEWEST: u32 = 15;

fn main() {
    println!("cargo::rerun-if-env-changed=BRACED_PYTHON_INCLUDE");
    println!("cargo::rerun-if-env-changed=BRACED_PYTHON_LIBS");
    println!("cargo::rerun-if-env-changed=BRACED_MIRI_MINOR");
    println!("cargo::rerun-if-env-changed=CC");
    println!("cargo::rerun-if-env-changed=BRACED_LINK_ARGS");
    println!("cargo::rerun-if-changed=src/sys.rs");
    println!("cargo::rerun-if-changed=build.rs");
    for v in OLDEST..=NEWEST {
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
    if env::var_os("CARGO_CFG_MIRI").is_some() {
        // The tests run against fake_sys.rs, which uses layout.rs itself.
        let minor = env::var("BRACED_MIRI_MINOR").map_or(14, |v| v.parse().expect("BRACED_MIRI_MINOR"));
        set_digits(if minor == 10 && env::var("CARGO_CFG_TARGET_POINTER_WIDTH").as_deref() == Ok("32") { 15 } else { 30 });
        return set_version(minor);
    }

    let include = env::var("BRACED_PYTHON_INCLUDE").expect("set BRACED_PYTHON_INCLUDE, see rust/build.py");
    let header = fs::read_to_string(format!("{include}/patchlevel.h")).expect("patchlevel.h");
    let minor = header.lines().find_map(|l| l.strip_prefix("#define PY_MINOR_VERSION"));
    let minor = minor.and_then(|v| v.trim().parse().ok()).expect("PY_MINOR_VERSION");
    set_version(minor);
    let windows = env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc");
    let libs = env::var("BRACED_PYTHON_LIBS");
    if windows {
        println!("cargo::rustc-link-lib=pythonXY:python3{minor}"); // see src/sys.rs
        println!("cargo::rustc-link-search=native={}", libs.as_ref().expect("set BRACED_PYTHON_LIBS, see rust/build.py"));
    }

    let out = env::var("OUT_DIR").unwrap();
    let out = Path::new(&out);
    let cc = env::var("CC").unwrap_or(if windows { "clang-cl" } else { "cc" }.into());
    let target = format!("--target={}", env::var("TARGET").unwrap());
    // the compiler of a 64-bit system can serve a 32-bit Python
    let word: &[&str] = if env::var("CARGO_CFG_TARGET_ARCH").as_deref() == Ok("x86") { &["-m32"] } else { &[] };

    let mut c = format!("{PRELUDE}\nint main(void) {{\n");
    for (name, expr) in CONSTANTS {
        c += &format!("printf(\"pub const {name}: usize = %zu;\\n\", (size_t)({expr}));\n");
    }
    c += "return 0; }\n";
    fs::write(out.join("layout.c"), c).unwrap();
    let program = out.join(if windows { "layout.exe" } else { "layout" });
    let mut cmd = Command::new(&cc);
    // optimised, so that unused inline functions of the headers disappear
    if windows {
        cmd.args(["/nologo", &target, "/std:c11", "/O1", "/w", "/I", &include, "-fuse-ld=lld"]).arg(out.join("layout.c"));
        cmd.arg(format!("/Fo{}", out.join("layout.obj").display())).arg(format!("/Fe{}", program.display()));
        // the header asks for the library, although the program uses nothing of it
        cmd.args(["/link", &format!("/LIBPATH:{}", libs.unwrap())]);
    } else {
        cmd.args(word).args(["-std=c11", "-O1", "-w", "-I", &include, "-o"]).arg(&program).arg(out.join("layout.c"));
    }
    assert!(cmd.status().is_ok_and(|s| s.success()), "src/layout.rs does not know this Python");
    let run = Command::new(&program).output().expect("run the layout program");
    assert!(run.status.success(), "the layout program failed: {}", run.status);
    let layout = String::from_utf8(run.stdout).expect("the output of the layout program");
    let digits = layout.lines().find_map(|l| l.strip_prefix("pub const DIGIT_BITS: usize = ")?.strip_suffix(';'));
    set_digits(digits.and_then(|v| v.parse().ok()).expect("DIGIT_BITS"));
    fs::write(out.join("layout_c.rs"), layout).unwrap();

    fs::write(out.join("sys.c"), format!("{PRELUDE}\n{}", declarations())).unwrap();
    let mut cmd = Command::new(&cc);
    if windows {
        cmd.args(["/nologo", &target, "/std:c11", "/Zs", "/w"]);
    } else {
        cmd.args(word).args(["-std=c11", "-fsyntax-only", "-w"]);
    }
    cmd.args(["-Werror=incompatible-pointer-types", "-Werror=int-conversion"]);
    cmd.args(["-Werror=implicit-function-declaration", "-I", &include]);
    assert!(cmd.arg(out.join("sys.c")).status().is_ok_and(|s| s.success()), "src/sys.rs does not match Python.h");
}

/// CPython can be built with digits of 15 or 30 bits for its ints.
fn set_digits(bits: u32) {
    println!("cargo::rustc-check-cfg=cfg(digit15)");
    if bits == 15 {
        println!("cargo::rustc-cfg=digit15");
    }
}

fn set_version(minor: u32) {
    assert!((OLDEST..=NEWEST).contains(&minor), "unsupported Python 3.{minor}");
    for v in OLDEST..=minor {
        println!("cargo::rustc-cfg=py3{v}");
    }
}

/// C statements that only compile if the `extern` block of `sys.rs` matches the headers. An item
/// under `#[cfg(py3xx)]` or `#[cfg(not(py3xx))]` is checked for those versions only.
fn declarations() -> String {
    let rust = fs::read_to_string("src/sys.rs").unwrap();
    let block = rust.split_once("unsafe extern \"C\" {").expect("extern block").1.split_once("\n}").unwrap().0;
    // In a function, because on Windows the address of an imported object is not a constant.
    let mut c = String::from("void check(void) {\n");
    let mut guard = None;
    for line in block.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with("//")) {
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
        } else if let Some(l) = line.strip_prefix("pub fn ") {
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
        "i64" => "long long",
        "*const c_char" => "const char *",
        "*mut c_char" => "char *",
        "*mut c_void" => "void *",
        "PyCapsule_Destructor" => "PyCapsule_Destructor",
        "*mut Interpreter" => "PyInterpreterState *",
        "*mut ModuleDef" => "PyModuleDef *",
        _ => panic!("sys.rs: no C type for {rust}"),
    }
}
