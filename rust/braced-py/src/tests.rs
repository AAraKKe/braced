//! Run with `rust/test.sh miri`.
use crate::layout::FLAG_VERSION;
use crate::sys::*;
use crate::{KNOWN, PyInit__dumps_rs, Running, create, py_dumps, release};
#[cfg(gil_disabled)]
use crate::{known, object::{Gil, Room, Step}, take_known};
use core::ptr::null_mut;
use braced_core::{FIRST, SCALE, flag};
use std::cell::Cell;
use std::rc::Rc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Mutex, MutexGuard, OnceLock};

/// Calls `dumps` as CPython would; `Err` is the message of the exception.
unsafe fn dumps(obj: Ptr, default: Option<Ptr>, option: u32) -> Result<String, String> {
    unsafe {
        let option = int(option as i128);
        let args = [obj, default.unwrap_or(&raw mut _Py_NoneStruct), option];
        let r = py_dumps(null_mut(), args.as_ptr(), 3, null_mut());
        Py_DecRef(option);
        if r.is_null() {
            return Err(take_error().expect("an error is set"));
        }
        assert_eq!(take_error(), None, "a result and an error");
        let v = String::from_utf8(bytes(r).to_vec()).unwrap();
        Py_DecRef(r);
        Ok(v)
    }
}

/// Runs `f` with 0 to `n - 1` in as many threads at the same time, and returns what each gave.
///
/// It joins them, as every test has to. Dropping the handle of a thread detaches it, and glibc then reads the thread's memory
/// once more. With stacks as large as those that `rust/test.sh` asks for, the memory can be gone if the thread has ended.
pub fn in_threads<T: Send>(n: usize, f: impl Fn(usize) -> T + Sync) -> Vec<T> {
    let f = &f;
    std::thread::scope(|s| {
        let threads: Vec<_> = (0..n).map(|i| s.spawn(move || f(i))).collect();
        threads.into_iter().map(|t| t.join().unwrap()).collect()
    })
}

unsafe fn import() {
    unsafe {
        let m = create(null_mut(), null_mut());
        assert!(!m.is_null(), "{:?}", take_error());
        Py_DecRef(m);
    }
}

/// One test at a time (there is one GIL), and no object may outlive it.
pub struct Session(isize, [isize; 4], #[allow(dead_code)] MutexGuard<'static, ()>);
fn counts() -> [isize; 4] {
    // SAFETY: only the one `Session` uses the fake interpreter.
    unsafe { [&raw mut _Py_NoneStruct, &raw mut _Py_TrueStruct, &raw mut _Py_FalseStruct, &raw mut Utc].map(|o| count(o)) }
}
impl Session {
    pub fn new() -> Self {
        static GIL: Mutex<()> = Mutex::new(());
        static READY: OnceLock<bool> = OnceLock::new();
        let gil = GIL.lock().unwrap_or_else(|e| e.into_inner());
        READY.get_or_init(|| {
            // SAFETY: the fake interpreter in `fake_sys.rs`. The calls after the import make the
            // module look up everything that it looks up lazily.
            unsafe {
                assert!(!PyInit__dumps_rs().is_null());
                SUBINTERPRETER.set(true);
                assert!(create(null_mut(), null_mut()).is_null());
                assert_eq!(take_error().unwrap(), "braced does not support subinterpreters");
                SUBINTERPRETER.set(false);
                import();
                import();
                let o = other();
                let _ = dumps(o, None, 0);
                Py_DecRef(o);
                let fields = dataclass_type(false);
                let d = instance(&raw mut DataclassType, &[getter("__dataclass_fields__", move || own(fields))]);
                assert_eq!(dumps(d, None, 0).unwrap_err(), "Type is not JSON serializable: D <- AttributeError");
                Py_DecRef(d);
                end_dataclass_type();
            }
            true
        });
        Session(alive(), counts(), gil)
    }
}
impl Drop for Session {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            assert_eq!(alive(), self.0, "leaked references");
            // Before 3.12 they count, and the tests give away references to them that they do not have.
            if cfg!(py312) {
                assert_eq!(counts(), self.1, "changed the count of an immortal object");
            }
            #[cfg(gil_disabled)]
            assert_eq!(sections(), 0, "locked containers");
        }
    }
}

unsafe fn own(o: Ptr) -> Ptr {
    unsafe { Py_IncRef(o) };
    o
}
fn none() -> Ptr {
    &raw mut _Py_NoneStruct
}
fn getter(name: &'static str, f: impl Fn() -> Ptr + 'static) -> (&'static str, Attr) {
    (name, Rc::new(move |_| f()))
}
fn method(name: &'static str, f: impl Fn(Ptr) -> Ptr + 'static) -> (&'static str, Attr) {
    (name, Rc::new(f))
}
unsafe fn enum_member(value: impl Fn() -> Ptr + 'static) -> Ptr {
    unsafe { instance(&raw mut EnumType, &[getter("value", value)]) }
}

/// Gives `DataclassType` the fields `a`, `_p`, `é` and the pseudo-field `k`; returns them.
unsafe fn dataclass_type(slots: bool) -> Ptr {
    unsafe {
        let field = |ty: Ptr| instance(&raw mut FieldType, &[getter("_field_type", move || ty)]);
        let regular: Ptr = (&raw mut NoneType).cast();
        let fields = dict(&[
            (str("a"), field(regular)),
            (str("_p"), field(regular)),
            (str("k"), field(none())),
            (str("é"), field(regular)),
        ]);
        let mut entries = vec![(str("__dataclass_fields__"), fields)];
        if slots {
            entries.push((str("__slots__"), none()));
        }
        static VERSIONS: AtomicU32 = AtomicU32::new(1);
        DataclassType.version = VERSIONS.fetch_add(1, Ordering::Relaxed);
        DataclassType.flags = FLAG_VERSION;
        DataclassType.dict = dict(&entries);
        fields
    }
}
unsafe fn end_dataclass_type() {
    unsafe {
        if cfg!(py313) {
            DataclassType.version = 0;
        } else {
            DataclassType.flags = 0;
        }
        Py_DecRef(DataclassType.dict);
        DataclassType.dict = null_mut();
    }
}

/// The dicts made from now on share their keys, or not. The lock of the `Session` protects it.
fn share_keys(on: bool) {
    SHARE_KEYS.store(on, Ordering::Relaxed);
}

#[test]
fn values() {
    for share in [false, true] {
        let _s = Session::new();
        share_keys(share);
        one_of_each();
        share_keys(false);
    }
}
fn one_of_each() {
    // SAFETY: the fake interpreter in `fake_sys.rs`, here and below.
    unsafe {
        let long = "x".repeat(100);
        let strs: Vec<String> = (0..=40).map(|n| long[..n].to_string()).collect();
        let mut items: Vec<Ptr> = strs.iter().map(|s| str(s)).collect();
        let more = ["q\"", "0123456789abcde\\", "é", "naïve café, longer than eight", "日本語のテキストです", "😀 x"];
        items.extend(more.iter().map(|s| str(s)));
        let ints = [0, 7, -7, 999, 1000, 1 << 30, -(1 << 59), 1 << 60, i64::MIN as i128, u64::MAX as i128];
        items.extend(ints.iter().map(|&v| int(v)));
        items.extend([float(0.1), float(-1e300), float(f64::NAN), tuple(&[]), tuple(&[int(1), int(2)]), list(&[])]);
        items.extend([none(), &raw mut _Py_TrueStruct, &raw mut _Py_FalseStruct]);
        items.push(dict(&[(str("a"), int(1)), (str("ключ"), list(&[int(3)]))]));
        let constants = [&raw mut _Py_FalseStruct, &raw mut _Py_TrueStruct, none(), none(), &raw mut _Py_TrueStruct];
        items.push(dict(&[(str("a"), list(&constants)), (str("b"), list(&[constants.as_slice(), &[int(3)]].concat()))]));
        items.extend(strs.iter().chain([&"日本語 😀\"".to_string()]).map(|s| str_of(s, &raw mut StrSub)));
        items.extend(ints.iter().map(|&v| int_of(v, &raw mut IntSub)));
        items.push(list_of(&[int(1)], &raw mut ListSub));
        items.push(dict_of(&[(str("k"), none())], &raw mut DictSub));
        let o = list(&items);

        let ints = "0,7,-7,999,1000,1073741824,-576460752303423488,1152921504606846976,\
                    -9223372036854775808,18446744073709551615";
        let mut want: Vec<String> = strs.iter().map(|s| format!("{s:?}")).collect();
        want.push(r#""q\"","0123456789abcde\\","é","naïve café, longer than eight","日本語のテキストです","😀 x""#.into());
        want.push(format!("{ints},0.1,-1e+300,null,[],[1,2],[],null,true,false"));
        want.push(r#"{"a":1,"ключ":[3]}"#.into());
        want.push(r#"{"a":[false,true,null,null,true],"b":[false,true,null,null,true,3]}"#.into());
        want.extend(strs.iter().map(|s| format!("{s:?}")));
        want.push(format!(r#""日本語 😀\"",{ints},[1],{{"k":null}}"#));
        let want = format!("[{}]", want.join(","));
        let f = function(|_| raise("not needed"));
        for (default, option) in [(None, 0), (Some(f), 0), (None, flag::SORT_KEYS), (None, flag::NON_STR_KEYS)] {
            assert_eq!(dumps(o, default, option).unwrap(), want);
        }
        let mut pretty = dumps(o, None, flag::INDENT_2).unwrap();
        pretty.retain(|c| c != '\n');
        assert_eq!(pretty.replace("  ", "").replace(": ", ":"), want);
        Py_DecRef(o);
        Py_DecRef(f);
    }
}

#[test]
fn moments() {
    let _s = Session::new();
    unsafe {
        let when = [7, 228, 1, 2, 3, 4, 5, 0, 0, 9]; // 2020-01-02 03:04:05.000009
        let zone = |attrs: &[_]| instance(&raw mut OtherType, attrs);
        let hour = |d, s| move |_| delta(d, s);
        let dt = move |tz| datetime(when, tz);
        let items = [
            date([0, 1, 12, 31]),
            time([1, 2, 3, 1, 0, 0], false),
            dt(null_mut()),
            dt(&raw mut Utc),
            dt(zone(&[method("dst", hour(0, 0)), method("utcoffset", hour(-1, 82_800))])),
            dt(zone(&[method("normalize", move |dt| {
                // the result of `normalize` is an object with a method of its own here
                assert!(!dt.is_null());
                instance(&raw mut OtherType, &[method("utcoffset", hour(0, 3600))])
            })])),
            instance(&raw mut UuidType, &[getter("int", || int(0x1234_5678_9abc_def0_1122_3344_5566_7788))]),
        ];
        let o = list(&items);
        let text = "2020-01-02T03:04:05.000009";
        let want = format!(
            "[\"0001-12-31\",\"01:02:03.065536\",\"{text}\",\"{text}+00:00\",\"{text}-01:00\",\"{text}+01:00\",\
             \"12345678-9abc-def0-1122-334455667788\"]"
        );
        assert_eq!(dumps(o, None, 0).unwrap(), want);
        let keys: Vec<_> = items.iter().map(|&k| (own(k), none())).collect();
        let d = dict(&keys);
        let want = want.replace('[', "{").replace(']', ":null}").replace("\",", "\":null,");
        assert_eq!(dumps(d, None, flag::NON_STR_KEYS).unwrap(), want);
        dumps(d, None, flag::NON_STR_KEYS | flag::SORT_KEYS).unwrap();
        Py_DecRef(d);
        Py_DecRef(o);

        let library = "datetime's timezone library is not supported: \
                       use datetime.timezone.utc, pendulum, pytz, or dateutil";
        for (o, msg) in [
            (time([0; 6], true), "datetime.time must not have tzinfo set".to_string()),
            (dt(zone(&[])), library.into()),
            (dt(zone(&[getter("dst", none), method("utcoffset", |_| none())])), library.into()),
            (dt(zone(&[getter("dst", none), method("utcoffset", |_| raise("E"))])), format!("{library} <- E")),
            (dt(zone(&[getter("dst", none), method("utcoffset", hour(1, 0))])), library.into()),
            (dt(zone(&[method("normalize", |_| int(1))])), format!("{library} <- AttributeError")),
            (instance(&raw mut UuidType, &[getter("int", || int(-1))]), "Type is not JSON serializable: UUID".into()),
            (instance(&raw mut UuidType, &[getter("int", || str("1"))]), "Type is not JSON serializable: UUID".into()),
        ] {
            assert_eq!(dumps(o, None, 0).unwrap_err(), msg);
            Py_DecRef(o);
        }
    }
}

#[test]
fn keys() {
    let _s = Session::new();
    unsafe {
        let o = dict(&[
            (none(), int(1)),
            (&raw mut _Py_TrueStruct, int(2)),
            (int(-5), int(3)),
            (int_of(1 << 63, &raw mut IntSub), int(4)),
            (float(1.5), int(5)),
            (float(f64::INFINITY), int(6)),
            (str("é"), int(7)),
            (str_of("日本", &raw mut StrSub), int(8)),
            (enum_member(|| enum_member(|| str("member"))), list(&[dict(&[(int(1), str("inner"))])])),
            (str("zzzzzzzz2"), int(9)),
            (str("zzzzzzzz1"), int(10)),
        ]);
        let want = r#"{"null":1,"true":2,"-5":3,"9223372036854775808":4,"1.5":5,"null":6,"é":7,"日本":8,"member":[{"1":"inner"}],"zzzzzzzz2":9,"zzzzzzzz1":10}"#;
        assert_eq!(dumps(o, None, flag::NON_STR_KEYS).unwrap(), want);
        let want = r#"{"-5":3,"1.5":5,"9223372036854775808":4,"member":[{"1":"inner"}],"null":1,"null":6,"true":2,"zzzzzzzz1":10,"zzzzzzzz2":9,"é":7,"日本":8}"#;
        assert_eq!(dumps(o, None, flag::NON_STR_KEYS | flag::SORT_KEYS).unwrap(), want);
        Py_DecRef(o);
    }
}

#[test]
fn dataclasses() {
    let _s = Session::new();
    unsafe {
        for (slots, share) in [(false, false), (false, true), (true, false), (true, true)] {
            share_keys(share);
            let fields = dataclass_type(slots);
            let o = instance(
                &raw mut DataclassType,
                &[
                    getter("__dict__", || dict(&[(str("_p"), int(0)), (str("a"), int(1)), (str("é"), list(&[]))])),
                    getter("__dataclass_fields__", move || own(fields)),
                    getter("a", || list(&[str("only here")])),
                    getter("é", || int(2)),
                ],
            );
            let want = if slots { r#"{"a":["only here"],"é":2}"# } else { r#"{"a":1,"é":[]}"# };
            assert_eq!(dumps(o, None, 0).unwrap(), want);
            let f = function(|_| str("d"));
            assert_eq!(dumps(o, Some(f), flag::PASSTHROUGH_DATACLASS).unwrap(), "\"d\"");
            Py_DecRef(f);
            Py_DecRef(o);
            end_dataclass_type();
        }
        share_keys(false);
    }
}

#[test]
fn shared_keys() {
    let _s = Session::new();
    unsafe {
        share_keys(true);
        for n in [1, 2, 5, 29, 30, 31] {
            let names: Vec<String> = (0..n).map(|i| format!("k{:02}", i * 7 % 31)).collect();
            let o = dict(&names.iter().map(|k| (str(k), list(&[str(k)]))).collect::<Vec<_>>());
            let text = |names: &[String]| {
                let items: Vec<String> = names.iter().map(|k| format!("\"{k}\":[\"{k}\"]")).collect();
                format!("{{{}}}", items.join(","))
            };
            assert_eq!(dumps(o, None, 0).unwrap(), text(&names));
            assert_eq!(dumps(o, None, flag::NON_STR_KEYS).unwrap(), text(&names));
            let mut sorted = names.clone();
            sorted.sort();
            assert_eq!(dumps(o, None, flag::SORT_KEYS).unwrap(), text(&sorted));
            Py_DecRef(o);
        }
        share_keys(false);
    }
}

#[test]
fn errors() {
    let _s = Session::new();
    unsafe {
        let unknown = "Dict key must a type serializable with OPT_NON_STR_KEYS";
        let fragment = |f: fn() -> Ptr| instance(&raw mut FragmentType, &[getter("contents", f)]);
        for (o, option, msg) in [
            (int(1 << 64), 0, "Integer exceeds 64-bit range"),
            (int(-(1 << 63) - 1), 0, "Integer exceeds 64-bit range"),
            (int(1 << 100), 0, "Integer exceeds 64-bit range"),
            (int(1 << 53), flag::STRICT_INTEGER, "Integer exceeds 53-bit range"),
            (int_of(1 << 63, &raw mut IntSub), flag::STRICT_INTEGER, "Integer exceeds 53-bit range"),
            (dict(&[(int(1), int(1))]), 0, "Dict key must be str"),
            (dict(&[(str("a"), int(1)), (int(1), int(1))]), flag::SORT_KEYS, "Dict key must be str"),
            (dict(&[(str("a"), int(1)), (tuple(&[]), int(1))]), flag::NON_STR_KEYS, unknown),
            (dict(&[(str("a"), int(1)), (other(), int(1))]), flag::NON_STR_KEYS, unknown),
            (dict(&[(int(1 << 64), int(1))]), flag::NON_STR_KEYS, "Dict integer key must be within 64-bit range"),
            (dict(&[(str("a"), other()), (str("b"), str("left over"))]), flag::SORT_KEYS, "Type is not JSON serializable: X"),
            (list(&[other()]), 0, "Type is not JSON serializable: X"),
            (fragment(|| int(1)), 0, "braced.Fragment's content is not of type bytes or str"),
            (fragment(|| raise("E")), 0, "Type is not JSON serializable: braced.Fragment <- E"),
            (enum_member(|| raise("E")), 0, "Type is not JSON serializable: E <- E"),
            ((0..255).fold(int(1), |o, _| list(&[o])), 0, "Recursion limit reached"),
            (int(1), 1 << 12, "Invalid opts"),
        ] {
            assert_eq!(dumps(o, None, option).unwrap_err(), msg);
            Py_DecRef(o);
        }
        let o = fragment(|| str("[1, \"é\"]"));
        assert_eq!(dumps(o, None, flag::APPEND_NEWLINE).unwrap(), "[1, \"é\"]\n");
        Py_DecRef(o);
        let f = function(|_| raise("E"));
        let o = list(&[other()]);
        assert_eq!(dumps(o, Some(f), 0).unwrap_err(), "Type is not JSON serializable: X <- E");
        Py_DecRef(o);
        Py_DecRef(f);
        // `default` returns its argument for ever
        let f = function(|o| own(o));
        let o = other();
        assert_eq!(dumps(o, Some(f), 0).unwrap_err(), "default serializer exceeds recursion limit");
        Py_DecRef(o);
        Py_DecRef(f);
    }
}

/// Output past the first segment, with a token on every side of the boundary.
#[test]
fn growth() {
    let _s = Session::new();
    unsafe {
        for pad in [FIRST - 14, FIRST - 1] {
            let o = list(&[str(&"a".repeat(pad)), int(1), float(0.5), str(&"\n".repeat(20)), str("end")]);
            let want = format!("[\"{}\",1,0.5,\"{}\",\"end\"]", "a".repeat(pad), "\\n".repeat(20));
            assert!(dumps(o, None, 0).unwrap() == want);
            Py_DecRef(o);
        }
        // the first token is already too long
        for n in [20_000 / SCALE, 200_000 / SCALE] {
            let o = str(&"a".repeat(n));
            assert!(dumps(o, None, 0).unwrap() == format!("\"{}\"", "a".repeat(n)));
            Py_DecRef(o);
        }
        // four segments
        let sizes = [10, 16_000 / SCALE, 100_000 / SCALE, 30_000 / SCALE, 900_000 / SCALE, 200_000 / SCALE, 5];
        let o = list(&sizes.map(|n| str(&"b".repeat(n))));
        let want = sizes.map(|n| format!("\"{}\"", "b".repeat(n))).join(",");
        assert!(dumps(o, None, 0).unwrap() == format!("[{want}]"));
        assert!(dumps(o, None, flag::STRICT_INTEGER).unwrap() == format!("[{want}]"));
        Py_DecRef(o);
    }
}

/// Objects that run `act` when they are serialised.
unsafe fn triggers(act: Rc<dyn Fn()>) -> Vec<Ptr> {
    let a = || act.clone();
    let zone = |attrs: &[_]| unsafe { datetime([7, 228, 1, 2, 3, 4, 5, 0, 0, 0], instance(&raw mut OtherType, attrs)) };
    unsafe {
        let (f1, f2, f3, f4, f5, f6, f7, f8) = (a(), a(), a(), a(), a(), a(), a(), a());
        vec![
            enum_member(move || {
                f1();
                list(&[str("v"), dict(&[(str("k"), int(1))])])
            }),
            enum_member(move || {
                f2();
                raise("E")
            }),
            zone(&[getter("dst", none), method("utcoffset", move |_| {
                f3();
                delta(0, 60)
            })]),
            zone(&[method("normalize", move |_| {
                f4();
                raise("E")
            })]),
            instance(&raw mut UuidType, &[getter("int", move || {
                f5();
                int(5)
            })]),
            instance(&raw mut FragmentType, &[getter("contents", move || {
                f6();
                PyBytes_FromStringAndSize(c"[2]".as_ptr(), 3)
            })]),
            instance(&raw mut DataclassType, &[getter("__dict__", move || {
                f7();
                dict(&[(str("a"), list(&[int(1)]))])
            })]),
            // runs when the only reference is given up, i.e. in `release`
            enum_member(move || {
                let f = f8.clone();
                let dying = instance(&raw mut OtherType, &[getter("__del__", move || {
                    f();
                    none()
                })]);
                list(&[int(1), list_of(&[str("x"), dict(&[(str("y"), dying)])], &raw mut ListSub)])
            }),
        ]
    }
}

/// Every kind of callback frees what is being serialised, in every kind of container.
#[test]
fn hostile() {
    // Whether the dicts share their keys, and whether those do that the callbacks make.
    for share in [(false, false), (true, true), (true, false)] {
        hostile_callbacks(share);
    }
}
fn hostile_callbacks((share, share_new): (bool, bool)) {
    let _s = Session::new();
    unsafe {
        dataclass_type(false);
        let default = function(|_| none());
        for option in [0, flag::SORT_KEYS, flag::NON_STR_KEYS | flag::INDENT_2] {
            let count = {
                let t = triggers(Rc::new(|| {}));
                t.iter().for_each(|&o| Py_DecRef(o));
                t.len()
            };
            for i in 0..count {
                // 0 and 1 begin with another item, 2 and 3 with a container.
                for shape in 0..6 {
                    let target = Rc::new(std::cell::Cell::new(null_mut::<crate::layout::Object>()));
                    let t = target.clone();
                    let act: Rc<dyn Fn()> = Rc::new(move || {
                        let o = t.get();
                        share_keys(share_new);
                        match shape {
                            0 | 2 => list_clear(o),
                            1 | 3 => list_truncate(o, 2),
                            4 => dict_set(o, &[]),
                            _ => dict_set(o, &[(str("new"), str("1")), (str("new2"), str("2")), (str("new3"), int(3))]),
                        }
                    });
                    share_keys(share);
                    let mut all = triggers(act);
                    let t = all.swap_remove(i);
                    all.iter().for_each(|&o| {
                        // their finalisers must not touch the target
                        Py_DecRef(o)
                    });
                    let part = if shape < 2 {
                        list(&[int(1), t, str("gone")])
                    } else if shape < 4 {
                        list(&[list(&[t]), dict(&[(str("a"), int(1))]), str("gone"), list(&[str("gone")])])
                    } else {
                        dict(&[(str("a"), int(1)), (str("b"), t), (str("c"), str("gone"))])
                    };
                    target.set(part);
                    let root = list(&[part, str("after")]);
                    match dumps(root, Some(default), option) {
                        Ok(s) => assert!(s.contains("after"), "{s}"),
                        Err(e) => assert!(
                            e == "dictionary changed size during iteration" || e.ends_with("<- E"),
                            "{e}"
                        ),
                    }
                    target.set(null_mut());
                    // `act` may be held by what is left in the containers
                    let dummy = if shape < 4 { list(&[]) } else { dict(&[]) };
                    target.set(dummy);
                    Py_DecRef(root);
                    Py_DecRef(dummy);
                }
            }
        }
        share_keys(false);
        Py_DecRef(default);
        end_dataclass_type();
    }
}

/// Whether this is one JSON value, up to the end.
#[cfg(gil_disabled)]
fn is_json(s: &str) -> bool {
    fn value(s: &[u8]) -> Option<&[u8]> {
        let s = s.trim_ascii_start();
        let (&first, rest) = s.split_first()?;
        let end = match first {
            b'[' => b']',
            b'{' => b'}',
            b'"' => return rest.split_at_checked(rest.iter().position(|&c| c == b'"')? + 1).map(|r| r.1),
            _ => {
                let n = s.iter().take_while(|c| c.is_ascii_alphanumeric() || b"+-.".contains(c)).count();
                return (n > 0).then(|| &s[n..]);
            }
        };
        let mut s = rest.trim_ascii_start();
        if s.first() == Some(&end) {
            return Some(&s[1..]);
        }
        loop {
            if end == b'}' {
                s = value(s.trim_ascii_start().strip_prefix(b"\"").map(|_| s)?)?.trim_ascii_start().strip_prefix(b":")?;
            }
            s = value(s)?.trim_ascii_start();
            let (&c, rest) = s.split_first()?;
            s = rest;
            if c != b',' {
                return (c == end).then_some(s);
            }
        }
    }
    value(s.as_bytes()).is_some_and(|rest| rest.trim_ascii().is_empty())
}

/// Without the GIL, other threads can change every container while `dumps` waits for the lock of one: the one that it
/// wants, those around it, and those that it has not seen yet.
#[cfg(gil_disabled)]
#[test]
fn changes_by_other_threads() {
    use crate::layout::ListObject;
    /// The container at `path`, by positions in lists, or null if there is none any more. A dict ends the path.
    unsafe fn at(mut o: Ptr, path: &[usize]) -> Ptr {
        unsafe {
            for &i in path {
                if (*o).ty != &raw mut PyList_Type || i >= (*o.cast::<ListObject>()).ob.size as usize {
                    return null_mut();
                }
                o = *(*o.cast::<ListObject>()).items.add(i);
            }
            o
        }
    }
    let _s = Session::new();
    unsafe {
        let ints = |v: &[i128]| list(&v.iter().map(|&i| int(i)).collect::<Vec<_>>());
        let one = |k: &str, v: Ptr| dict(&[(str(k), v)]);
        // With the dict that a dataclass is written from, its own or that of its class. Nothing in the document leads there.
        const FROM: &[usize] = &[usize::MAX];
        dataclass_type(false);
        let plain = |f: &dyn Fn() -> Ptr| (f(), null_mut());
        let documents: [&dyn Fn() -> (Ptr, Ptr); 8] = [
            &|| plain(&|| list(&[ints(&[1, 2]), ints(&[3]), ints(&[]), ints(&[4, 5, 6])])),
            &|| plain(&|| list(&[list(&[int(1), str("a"), int(2)]), ints(&[3]), list(&[float(0.5), list(&[]), none()])])),
            &|| plain(&|| list(&[list(&[one("a", ints(&[1]))]), one("b", one("c", ints(&[2, 3])))])),
            &|| plain(&|| list(&[list(&[list(&[ints(&[1])])]), list(&[none(), none(), none(), none()])])),
            &|| plain(&|| list(&[str("x"), tuple(&[ints(&[1]), one("a", none())]), dict(&[(str("a"), ints(&[1])), (str("é"), ints(&[]))])])),
            &|| plain(&|| list(&[list(&[one("a", list(&[one("b", int(1))]))])])),
            &|| {
                let from = dict(&[(str("a"), list(&[int(1)])), (str("b"), list(&[int(2), int(3)])), (str("c"), int(4))]);
                let d = instance(&raw mut DataclassType, &[getter("__dict__", move || own(from))]);
                (list(&[d, ints(&[1])]), from)
            },
            &|| {
                end_dataclass_type();
                let from = dataclass_type(true);
                let attrs = [
                    getter("__dataclass_fields__", move || own(from)),
                    getter("a", || list(&[int(1), list(&[])])),
                    getter("é", || dict(&[(str("b"), int(2))])),
                ];
                (list(&[instance(&raw mut DataclassType, &attrs), ints(&[1])]), own(from))
            },
        ];
        let paths: [&[usize]; 10] = [FROM, &[], &[0], &[1], &[2], &[0, 0], &[0, 1], &[1, 0], &[0, 0, 0], &[3]];
        const CHANGES: usize = 5;
        let waits = Rc::new(Cell::new(0usize));
        let (mut found, mut refused) = ([0; 2], 0);
        for (share, document) in documents.iter().enumerate().flat_map(|(i, d)| [(i, false, d), (i, true, d)]).map(|(_, s, d)| (s, d)) {
            for option in [0, flag::SORT_KEYS, flag::NON_STR_KEYS | flag::INDENT_2] {
                share_keys(share);
                let count = |f: Option<Rc<dyn Fn()>>, root| {
                    waits.set(0);
                    let w = waits.clone();
                    ON_WAIT.set(Some(Rc::new(move || {
                        w.set(w.get() + 1);
                        f.iter().for_each(|f| f());
                    })));
                    let r = dumps(root, None, option);
                    ON_WAIT.set(None);
                    r
                };
                let (root, from) = document();
                let usual = count(None, root).unwrap();
                assert!(is_json(&usual), "{usual}");
                Py_DecRef(root);
                if !from.is_null() {
                    Py_DecRef(from);
                }
                let all = waits.get();
                assert!(all >= 6 && all % 2 == 0, "{all}");
                // Under Miri only some of them.
                for i in (0..all * paths.len() * CHANGES).step_by(if cfg!(miri) { 199 } else { 1 }) {
                    let (when, path, change) = (i % all, paths[i / all % paths.len()], i / all / paths.len());
                    let (root, from) = document();
                    let w = waits.clone();
                    let act = move || {
                        let o = if path == FROM { from } else { at(root, path) };
                        if w.get() != when + 1 || o.is_null() {
                            return;
                        }
                        if (*o).ty == &raw mut PyList_Type {
                            match change {
                                0 => list_clear(o),
                                1 => list_truncate(o, 1),
                                2 => (0..3).for_each(|_| list_push(o, ints(&[7, 8]))),
                                3 => {
                                    list_clear(o);
                                    (0..4).for_each(|_| list_push(o, str("new")));
                                }
                                _ => {
                                    list_clear(o);
                                    (0..4).for_each(|i| list_push(o, if i % 2 == 0 { one("new", ints(&[9])) } else { float(1.5) }));
                                }
                            }
                        } else if (*o).ty == &raw mut PyDict_Type {
                            match change {
                                0 => dict_set(o, &[]),
                                1 => dict_set(o, &[(str("new"), ints(&[1, 2]))]),
                                2 => dict_set(o, &[(str("new"), str("1")), (str("new2"), one("a", int(3)))]),
                                _ => (0..change).for_each(|i| dict_set(o, &[(str("new"), int(i as i128))])),
                            }
                        }
                    };
                    match count(Some(Rc::new(act)), root) {
                        Ok(s) => {
                            assert!(is_json(&s), "{s}");
                            found[(s != usual) as usize] += 1;
                        }
                        // The class got a field that its instance does not have.
                        Err(e) if path == FROM && e.starts_with("Type is not JSON serializable: D") => refused += 1,
                        Err(e) => assert_eq!(e, "dictionary changed size during iteration"),
                    }
                    Py_DecRef(root);
                    if !from.is_null() {
                        Py_DecRef(from);
                    }
                }
            }
        }
        // Many of the changes come early enough to be seen, and many do not.
        assert!(found.iter().all(|&n| n > if cfg!(miri) { 5 } else { 1000 }), "{found:?}");
        assert!(cfg!(miri) || refused > 20, "{refused}");
        share_keys(false);
        end_dataclass_type();
    }
}

/// A panic anywhere in a call leaves nothing locked.
#[cfg(gil_disabled)]
#[test]
fn unlocked_after_a_panic() {
    let _one = crate::reserve::tests::ONE.lock().unwrap_or_else(|e| e.into_inner());
    let mut session = Session::new();
    unsafe {
        let doc = list(&[list(&[list(&[int(1)]), dict(&[(str("a"), list(&[int(2)]))])]), list(&[int(3)])]);
        let mut deepest = 0;
        for at in 1.. {
            let waits = Cell::new(0);
            let seen = Rc::new(Cell::new(0));
            let s = seen.clone();
            ON_WAIT.set(Some(Rc::new(move || {
                waits.set(waits.get() + 1);
                if waits.get() == at {
                    s.set(sections());
                    panic!("a test");
                }
            })));
            let r = dumps(doc, None, 0);
            ON_WAIT.set(None);
            assert_eq!(sections(), 0);
            deepest = deepest.max(seen.get());
            match r {
                Ok(s) => {
                    assert_eq!(s, r#"[[[1],{"a":[2]}],[3]]"#);
                    break;
                }
                Err(e) => assert!(e.starts_with("braced.dumps: internal error"), "{e}"),
            }
        }
        assert_eq!(deepest, 3); // while it waits for the innermost of four
        // A panic leaks what the call had references to. What a static refers to is not a leak for Miri.
        static LEAKED: std::sync::atomic::AtomicPtr<crate::layout::Object> = std::sync::atomic::AtomicPtr::new(null_mut());
        LEAKED.store(doc, Ordering::Relaxed);
        session.0 = alive();
    }
}

/// A dict whose entries are copied is not locked while they are written. If it belongs to a class, all threads that write
/// instances would wait for each other.
#[cfg(gil_disabled)]
#[test]
fn copied_dicts_are_unlocked() {
    let _s = Session::new();
    unsafe {
        let waits = Rc::new(Cell::new(0));
        let seen = Rc::new(Cell::new(0));
        let look = |v: fn() -> Ptr| {
            let (waits, seen) = (waits.clone(), seen.clone());
            move || {
                seen.set(waits.get());
                v()
            }
        };
        let check = |o, default, option, want: &str, locks| {
            let w = waits.clone();
            waits.set(0);
            ON_WAIT.set(Some(Rc::new(move || w.set(w.get() + 1))));
            assert_eq!(dumps(o, default, option).unwrap(), want);
            ON_WAIT.set(None);
            assert_eq!(seen.get(), locks);
            Py_DecRef(o);
        };
        let fields = dataclass_type(true);
        let attrs = [getter("__dataclass_fields__", move || own(fields)), getter("a", look(|| int(1))), getter("é", || int(2))];
        check(instance(&raw mut DataclassType, &attrs), None, 0, r#"{"a":1,"é":2}"#, 2);
        end_dataclass_type();
        let default = look(|| int(3));
        let f = function(move |_| default());
        for (option, locks) in [(0, 1), (flag::SORT_KEYS, 2), (flag::NON_STR_KEYS, 2)] {
            check(dict(&[(str("a"), other())]), Some(f), option, r#"{"a":3}"#, locks);
        }
        Py_DecRef(f);
    }
}

/// Dicts are only read directly if `_braced` says so, and if that finds what the exported function does.
#[test]
fn dict_layout() {
    use crate::layout::{DICT_ENTRIES, DictObject, SHARED_ENTRIES};
    use crate::object::{DictLayout, Gil, Owned, Room};
    let _s = Session::new();
    let room = Room::new();
    unsafe {
        let mut gil = Gil::assume(&room);
        let mut check = |fast: Ptr, d: Ptr| {
            let (fast, d) = (Owned::new(fast).unwrap(), Owned::new(d).unwrap());
            let r = DictLayout::check(&mut gil, &fast, &d, None);
            assert!(r.as_ref().is_none_or(|l| !l.reads_shared()));
            let r = r.is_some();
            gil.discard(fast);
            gil.discard(d);
            r
        };
        let names = || tuple(&[str("list"), str("dict")]);
        let usual = || dict(&[(str("a"), int(1)), (str("b"), str("c")), (str("d"), none())]);
        assert_eq!(check(names(), usual()), DICT_ENTRIES);
        assert!(!check(tuple(&[]), usual()));
        assert!(!check(tuple(&[str("list"), str("gc"), int(1)]), usual()));
        assert!(!check(str("dict"), usual()));
        assert!(!check(names(), list(&[])));
        assert!(!check(names(), dict(&[])));
        assert!(!check(names(), dict(&[(str("a"), int(1)), (int(1), int(1))])));
        assert!(!check(names(), attributes()));
        // something in the table differs from what the exported function says
        for what in 0..3 {
            let d = usual();
            let (other, head) = (usual(), d.cast::<DictObject>());
            let theirs = other.cast::<DictObject>();
            match what {
                0 => core::mem::swap(&mut (*head).keys, &mut (*theirs).keys),
                1 => (*head).used = 2,
                _ => (*(*head).keys.cast_mut()).entries = 3,
            }
            assert!(!check(names(), own(d)));
            match what {
                0 => core::mem::swap(&mut (*head).keys, &mut (*theirs).keys),
                1 => (*head).used = 3,
                _ => (*(*head).keys.cast_mut()).entries = 4,
            }
            Py_DecRef(d);
            Py_DecRef(other);
        }
        // the same for shared keys
        let mut check = |d: Ptr| {
            let (fast, usual, d) = (Owned::new(names()).unwrap(), Owned::new(usual()).unwrap(), Owned::new(d).unwrap());
            let r = DictLayout::check(&mut gil, &fast, &usual, Some(&d));
            assert_eq!(r.is_some(), DICT_ENTRIES);
            [fast, usual, d].into_iter().for_each(|o| gil.discard(o));
            r.is_some_and(|l| l.reads_shared())
        };
        assert_eq!(check(attributes()), SHARED_ENTRIES);
        for d in [usual(), dict(&[]), none()] {
            assert!(!check(d));
        }
        for what in 0..3 {
            let d = attributes();
            let head = d.cast::<DictObject>();
            let values = (*head).values.cast_mut();
            let order = (&raw mut (*values).values).cast::<Ptr>().add((*values).capacity as usize).cast::<u8>();
            let change = |back: bool| match what {
                0 => core::mem::swap(&mut *order, &mut *order.add(1)),
                1 => (*values).size = if back { 5 } else { 4 },
                _ => (*head).used = if back { 5 } else { 4 },
            };
            change(false);
            assert!(!check(own(d)));
            change(true);
            Py_DecRef(d);
        }
    }
}

/// `default` callbacks with a known outcome.
#[test]
fn default_frees() {
    let _s = Session::new();
    unsafe {
        let root = list(&[other(), str("gone"), int(5)]);
        let f = function(move |_| {
            list_clear(root);
            none()
        });
        assert_eq!(dumps(root, Some(f), 0).unwrap(), "[null]");
        Py_DecRef(root);
        Py_DecRef(f);

        // the parents of the object being serialised disappear
        let inner = list(&[other(), int(1)]);
        let outer = list(&[inner, int(2)]);
        let root = list(&[outer, int(3)]);
        let f = function(move |_| {
            list_clear(outer);
            list_clear(root);
            str("z")
        });
        assert_eq!(dumps(root, Some(f), 0).unwrap(), "[[[\"z\",1]]]");
        Py_DecRef(root);
        Py_DecRef(f);

        // entries copied for sorting outlive the dict's own
        let root = dict(&[(str("b"), str("still here")), (str("a"), other())]);
        let f = function(move |_| {
            dict_set(root, &[]);
            none()
        });
        assert_eq!(dumps(root, Some(f), flag::SORT_KEYS).unwrap(), r#"{"a":null,"b":"still here"}"#);
        Py_DecRef(root);
        Py_DecRef(f);

        // `default` calls dumps
        let nested = list(&[int(1)]);
        let root = list(&[other(), other()]);
        let f = function(move |_| str(&dumps(nested, None, 0).unwrap()));
        assert_eq!(dumps(root, Some(f), 0).unwrap(), "[\"[1]\",\"[1]\"]");
        Py_DecRef(root);
        Py_DecRef(f);
        Py_DecRef(nested);
    }
}

/// What was found out about the type must not outlive the type's change in the middle of the call.
#[test]
fn class_changes_after_an_instance() {
    let _s = Session::new();
    unsafe {
        for slots in [false, true] {
            let fields = dataclass_type(slots);
            let o = instance(
                &raw mut DataclassType,
                &[
                    getter("__dict__", || dict(&[(str("a"), str("from the dict"))])),
                    getter("__dataclass_fields__", move || own(fields)),
                    getter("a", || str("the field")),
                    getter("é", || int(2)),
                ],
            );
            let root = list(&[o, own(o), own(o), other(), own(o), own(o)]);
            let calls = Cell::new(0);
            let f = function(move |_| {
                calls.set(calls.get() + 1);
                if calls.get() == 1 {
                    end_dataclass_type();
                }
                int(calls.get())
            });
            let one = if slots { r#"{"a":"the field","é":2}"# } else { r#"{"a":"from the dict"}"# };
            assert_eq!(dumps(root, Some(f), 0).unwrap(), format!("[{one},{one},{one},1,2,3]"));
            Py_DecRef(f);
            Py_DecRef(root);
        }
    }
}

/// A key in a class namespace compares equal to nothing and clears the list on the way.
#[test]
fn namespace_lookup_frees() {
    let _s = Session::new();
    unsafe {
        let o = instance(&raw mut DataclassType, &[]);
        let root = list(&[o, str("gone")]);
        let key = instance(&raw mut OtherType, &[method("__eq__", move |_| {
            list_clear(root);
            end_dataclass_type(); // the class loses its namespace, too
            none()
        })]);
        DataclassType.dict = dict(&[(key, none()), (str("z"), none())]);
        assert_eq!(dumps(root, None, 0).unwrap_err(), "Type is not JSON serializable: D");
        Py_DecRef(root);
    }
}

/// Open containers are only kept alive by references that are taken when foreign code is about to
/// run. Here every one of them loses its last other reference at that moment, at every depth, with
/// the same object open several times, and with more of them than `OWED`.
#[test]
fn owed_references() {
    let _s = Session::new();
    unsafe {
        for depth in [1, 2, 15, 16, 17, 100, 250] {
            for tuples in [false, true] {
                let mut open = Vec::new();
                let mut o = list(&[int(1), other(), str("gone")]);
                open.push(o);
                for i in 1..depth {
                    let after = str(&format!("after {i}"));
                    o = match i % 3 {
                        0 => dict(&[(str("k"), o), (str("l"), after)]),
                        1 if tuples => tuple(&[o, after]),
                        _ => list(&[o, after]),
                    };
                    open.push(o);
                }
                let kinds: Vec<_> = (0..depth).map(|i| if i == 0 { 2 } else { i % 3 }).collect();
                let f = function(move |_| {
                    // from the outside in: each loses the reference that its parent had
                    for (&o, &kind) in open.iter().zip(&kinds).rev() {
                        match kind {
                            0 => dict_set(o, &[]),
                            1 if tuples => {}
                            _ => list_clear(o),
                        }
                    }
                    none()
                });
                match dumps(o, Some(f), 0) {
                    Ok(s) => assert!(s.contains("1,null]"), "{s}"),
                    Err(e) => assert_eq!(e, "dictionary changed size during iteration"),
                }
                Py_DecRef(o);
                Py_DecRef(f);
            }
        }
        // lists with a dict as their only item, which are written along with it: with the lists alone emptied, the
        // open dicts lose the reference that kept them alive
        let steps: &[usize] = if cfg!(miri) { &[2, 9] } else { &[1, 2, 7, 8, 9, 50, 125] };
        for (steps, dicts, shared) in steps
            .iter()
            .flat_map(|&n| [(n, false, false), (n, false, true), (n, true, false), (n, true, true)])
        {
            let mut open = Vec::new();
            let mut o = list(&[int(1), other(), str("gone")]);
            open.push(o);
            share_keys(shared);
            for _ in 0..steps {
                let d = dict(&[(str("k"), o), (str("l"), str("after"))]);
                o = list(&[d]);
                open.extend([d, o]);
            }
            share_keys(false);
            let f = function(move |_| {
                for &o in open.iter().rev() {
                    if (*o).ty != &raw mut PyDict_Type {
                        list_clear(o);
                    } else if dicts {
                        dict_set(o, &[]);
                    }
                }
                none()
            });
            match dumps(o, Some(f), 0) {
                Ok(s) => {
                    assert!(!dicts);
                    let want = "[{\"k\":".repeat(steps) + "[1,null]" + &",\"l\":\"after\"}]".repeat(steps);
                    assert_eq!(s, want);
                }
                Err(e) => assert!(dicts && e == "dictionary changed size during iteration", "{e}"),
            }
            Py_DecRef(o);
            Py_DecRef(f);
        }
        // the same list is open 100 times when `default` empties it
        let root = list(&[]);
        let calls = Rc::new(std::cell::Cell::new(0));
        let n = calls.clone();
        let f = function(move |_| {
            n.set(n.get() + 1);
            if n.get() < 100 {
                return own(root);
            }
            list_clear(root);
            none()
        });
        list_push(root, other());
        list_push(root, str("gone"));
        assert_eq!(dumps(root, Some(f), 0).unwrap(), format!("{}null{}", "[".repeat(100), "]".repeat(100)));
        Py_DecRef(root);
        Py_DecRef(f);
        // handles that are given up in another order than they were made, and no foreign code
        // before the end: copied entries, with an output that does not fit the first segment
        let long = "x".repeat(LONG);
        const LONG: usize = if cfg!(miri) { 20 } else { 500 };
        let entries: Vec<_> = (0..60).map(|i| (str(&format!("key {i:02}")), list(&[str(&long), int(i)]))).collect();
        for shared in [false, true] {
            if shared {
                entries.iter().for_each(|&(k, v)| [k, v].iter().for_each(|&o| Py_IncRef(o)));
            }
            let o = dict(&entries.iter().map(|&(k, v)| (own(k), own(v))).collect::<Vec<_>>());
            // As in real programs. Without them giving back the root would settle everything.
            let others = [own(o), own(o), own(o)];
            for option in [flag::SORT_KEYS, flag::NON_STR_KEYS, 0] {
                assert_eq!(dumps(o, None, option).unwrap().len(), 60 * (LONG + 15) + 110 + 1);
                for (k, v) in &entries {
                    assert_eq!([count(*k), count(*v)], [2 + shared as isize; 2]);
                }
            }
            others.iter().for_each(|&o| Py_DecRef(o));
            Py_DecRef(o);
            if shared {
                entries.iter().for_each(|&(k, v)| [k, v].iter().for_each(|&o| Py_DecRef(o)));
            }
        }
        entries.iter().for_each(|&(k, v)| [k, v].iter().for_each(|&o| Py_DecRef(o)));
        // a list that contains itself, which needs no callback
        let root = list(&[int(1)]);
        list_push(root, own(root));
        assert_eq!(dumps(root, None, 0).unwrap_err(), "Recursion limit reached");
        list_clear(root);
        Py_DecRef(root);
        // open containers of nested results of `default`: 250 levels by way of 125 calls
        let left = Rc::new(std::cell::Cell::new(125));
        let f = function(move |_| {
            left.set(left.get() - 1);
            let inner = if left.get() == 0 { none() } else { other() };
            list(&[list(&[inner, str("x")])])
        });
        let o = other();
        let want = format!("{}null{}", "[[".repeat(125), ",\"x\"]]".repeat(125));
        assert_eq!(dumps(o, Some(f), 0).unwrap(), want);
        Py_DecRef(o);
        Py_DecRef(f);
    }
}

/// Before 3.12 a failing `Py_EnterRecursiveCall` can run Python code, so every container that is open then holds a
/// reference of `dumps`, whether the call fails at the limit or only near it, and at each 16-level boundary. Before
/// each call the references are taken exactly when it is within the margin of 64 levels of the limit.
///
/// A list of numbers is written along with the one around it and is not counted. With any other item, a list counts like
/// the others, also if it begins and ends with numbers.
#[test]
fn recursion_limit_with_owed_references() {
    if cfg!(py312) {
        return;
    }
    let _s = Session::new();
    unsafe {
        let limit = 200;
        set_recursion_limit(limit);
        let ran = Rc::new(Cell::new(0));
        let (taken, owed) = (Rc::new(Cell::new(0)), Rc::new(Cell::new(0)));
        let sizes: &[usize] = if cfg!(miri) { &[16, 17, 18, 33] } else { &[15, 16, 17, 18, 31, 32, 33, 47, 48, 49] };
        // `alone`: each list has only the dict in it, and one function writes both. The call that can fail first is for
        // the dict of such a pair if `n` is odd, and for the list if it is even; with 16 for the innermost list.
        let cases = sizes.iter().flat_map(|&n| {
            let last = ["[1,\"gone\"]", "[1,2]", "[1,\"gone\",2]"];
            [(n, last[0], false), (n, last[1], false), (n, last[2], false), (n, last[0], true), (n, last[2], true)]
        });
        for (containers, last, alone) in cases.filter(|&(n, _, alone)| !cfg!(miri) || !alone || (16..=18).contains(&n)) {
            let numbers = last == "[1,2]";
            // levels left before the call fails: around the limit, and around the margin of 64
            for left in [0, 1, 2, 3, 63, 64, 65, 66] {
                let start = limit - left;
                let mut open = Vec::new();
                let mut o = match last {
                    "[1,2]" => list(&[int(1), int(2)]),
                    "[1,\"gone\"]" => list(&[int(1), str("gone")]),
                    _ => list(&[int(1), str("gone"), int(2)]),
                };
                open.push(o);
                for i in 1..containers {
                    let after = || str(&format!("after {i}"));
                    o = match (i % 2, alone) {
                        (0, false) => dict(&[(str("k"), o), (str("l"), after())]),
                        (_, false) => list(&[o, after()]),
                        (1, true) => dict(&[(str("k"), o), (str("l"), after())]),
                        (_, true) => list(&[o]),
                    };
                    open.push(o);
                }
                open.reverse(); // from the root
                // the call that fails, if any, enters container 16 * calls - 1
                let calls = (containers - numbers as usize) / 16;
                let fails = calls > left as usize;
                let seen = ran.clone();
                let chain = open.clone();
                ON_RECURSION_ERROR.with_borrow_mut(|f| {
                    *f = Some(Rc::new(move || {
                        seen.set(seen.get() + 1);
                        let failing = 16 * (left as usize + 1) - 1;
                        for &c in &chain[1..failing] {
                            assert_eq!(count(c), 2, "an open container without a reference of its own");
                        }
                        // from the outside in: each open one loses the reference that its parent had, and those
                        // below them go away
                        for &c in &chain[..failing] {
                            if (*c).ty == &raw mut PyDict_Type { dict_set(c, &[]) } else { list_clear(c) }
                        }
                    }))
                });
                let (t, w, chain) = (taken.clone(), owed.clone(), open.clone());
                ON_RECURSION_CALL.with_borrow_mut(|f| {
                    *f = Some(Rc::new(move |depth| {
                        // the call that enters container 16 * n - 1, inside container 16 * n - 2
                        let n = (depth - start + 1) as usize;
                        let near = limit - depth <= 64;
                        assert_eq!(count(chain[16 * n - 2]), 1 + near as isize, "{containers} {last} {left} {n}");
                        let c = if near { &t } else { &w };
                        c.set(c.get() + 1);
                    }))
                });
                set_recursion_depth(start);
                let before = ran.get();
                match dumps(o, None, 0) {
                    Ok(s) => assert!(!fails && s.contains(last), "{containers} {last} {left} {s}"),
                    Err(e) => assert!(fails && e.contains("maximum recursion depth exceeded"), "{containers} {last} {left} {e}"),
                }
                assert_eq!(ran.get() - before, fails as i32, "{containers} {last} {left}");
                assert_eq!(recursion_depth(), start);
                ON_RECURSION_ERROR.with_borrow_mut(|f| *f = None);
                ON_RECURSION_CALL.with_borrow_mut(|f| *f = None);
                Py_DecRef(open[0]);
            }
        }
        assert!(taken.get() > 0 && owed.get() > 0);
        set_recursion_depth(0);
        set_recursion_limit(1000);
    }
}

/// On every version: each 16th container is entered with a call, a list of numbers in a list is not counted, and all
/// calls are undone.
#[test]
fn recursive_calls_are_paired() {
    let _s = Session::new();
    unsafe {
        for containers in [2, 15, 16, 17, 18, 31, 32, 33, 34] {
            for (last, text) in [(list(&[int(1), int(2)]), "[1,2]"), (list(&[int(1), str("a"), int(2)]), "[1,\"a\",2]")] {
                let o = (1..containers).fold(last, |o, _| list(&[o, int(7)]));
                let calls = Rc::new(Cell::new(0));
                let seen = calls.clone();
                ON_RECURSION_CALL.with_borrow_mut(|f| *f = Some(Rc::new(move |_| seen.set(seen.get() + 1))));
                let start = recursion_depth();
                let got = dumps(o, None, 0).unwrap();
                ON_RECURSION_CALL.with_borrow_mut(|f| *f = None);
                let around = containers - 1;
                assert_eq!(got, format!("{}{text}{}", "[".repeat(around), ",7]".repeat(around)));
                assert_eq!(calls.get(), (containers - (text == "[1,2]") as usize) / 16, "{containers} {text}");
                assert_eq!(recursion_depth(), start, "{containers} {text}");
                Py_DecRef(o);
            }
        }
        // A list and the only dict in it are written by one function, and count as two.
        let steps: &[usize] = if cfg!(miri) { &[7, 8] } else { &[1, 7, 8, 9, 15, 16, 17] };
        for (steps, in_list, shared) in
            steps.iter().flat_map(|&n| [(n, false, false), (n, false, true), (n, true, false), (n, true, true)])
        {
            share_keys(shared);
            let last = if in_list { list(&[str("a"), int(1)]) } else { dict(&[(str("a"), int(1))]) };
            let text = if in_list { "[\"a\",1]" } else { "{\"a\":1}" };
            let o = (0..steps).fold(last, |o, _| list(&[dict(&[(str("k"), o)])]));
            share_keys(false);
            for around in [0, 1] {
                let o = if around == 1 { list(&[own(o), int(7)]) } else { own(o) };
                let calls = Rc::new(Cell::new(0));
                let seen = calls.clone();
                ON_RECURSION_CALL.with_borrow_mut(|f| *f = Some(Rc::new(move |_| seen.set(seen.get() + 1))));
                let start = recursion_depth();
                let got = dumps(o, None, 0).unwrap();
                ON_RECURSION_CALL.with_borrow_mut(|f| *f = None);
                let inner = format!("{}{text}{}", "[{\"k\":".repeat(steps), "}]".repeat(steps));
                assert_eq!(got, if around == 1 { format!("[{inner},7]") } else { inner });
                assert_eq!(calls.get(), (around + 2 * steps + 1) / 16, "{steps} {in_list} {shared} {around}");
                assert_eq!(recursion_depth(), start, "{steps} {in_list} {shared} {around}");
                Py_DecRef(o);
            }
            Py_DecRef(o);
        }
    }
}

#[test]
fn cache_utf8() {
    let _s = Session::new();
    unsafe {
        let cache = flag::CACHE_UTF8;
        let texts = [str("é"), str("日本"), str("😀x"), str_of("ü-sub", &raw mut StrSub), str("ascii")];
        let keys = [str("ключ"), str_of("clé", &raw mut StrSub), str("b")];
        let inner = str("în");
        let fragment = str("\"ƒ\"");
        let doc = || {
            let d = dict(&[(own(keys[0]), own(texts[0])), (own(keys[2]), list(&[own(texts[1]), own(texts[2])]))]);
            let any = dict(&[(own(keys[1]), own(texts[3]))]);
            let e = enum_member(move || own(inner));
            let f = instance(&raw mut FragmentType, &[getter("contents", move || own(fragment))]);
            list(&[d, any, own(texts[4]), e, f])
        };
        let want = r#"[{"ключ":"é","b":["日本","😀x"]},{"clé":"ü-sub"},"ascii","în","ƒ"]"#;
        let sorted = r#"[{"b":["日本","😀x"],"ключ":"é"},{"clé":"ü-sub"},"ascii","în","ƒ"]"#;
        let all = || [&texts[..4], &keys[..2], &[inner, fragment]].concat();
        let o = doc();
        let any = flag::NON_STR_KEYS;
        assert_eq!(dumps(o, None, any).unwrap(), want);
        assert_eq!(dumps(o, None, any | flag::SORT_KEYS).unwrap(), sorted);
        assert!(!all().iter().any(|&s| has_utf8(s)), "stored without being asked to");
        assert_eq!(dumps(o, None, any | cache).unwrap(), want);
        assert!(all().iter().all(|&s| has_utf8(s)), "not stored");
        assert_eq!(dumps(o, None, any | cache).unwrap(), want);
        assert_eq!(dumps(o, None, any | cache | flag::SORT_KEYS).unwrap(), sorted);
        assert_eq!(dumps(o, None, any).unwrap(), want);
        Py_DecRef(o);
        all().iter().for_each(|&s| Py_DecRef(s));
        Py_DecRef(texts[4]);
        Py_DecRef(keys[2]);

        // the plain dict path, the sorted one and the fields of a dataclass
        for option in [0, flag::SORT_KEYS] {
            let (k, v) = (str("ż"), str("ź"));
            let o = dict(&[(own(k), own(v))]);
            assert_eq!(dumps(o, None, option | cache).unwrap(), r#"{"ż":"ź"}"#);
            assert!(has_utf8(k) && has_utf8(v));
            [o, k, v].iter().for_each(|&o| Py_DecRef(o));
        }
        for bit in [12, 23, 25, 30, 31] {
            assert_eq!(dumps(none(), None, 1 << bit).unwrap_err(), "Invalid opts");
        }
    }
}

/// Python code can do this, also during a call. Then the objects stay, and the next interpreter gets its own.
#[test]
fn exit_capsule_taken_out() {
    let _s = Session::new();
    unsafe {
        let o = list(&[str("a"), other(), str("b")]);
        for at_the_end in [false, true] {
            let default = function(move |_| {
                take_out_exit_capsule(at_the_end);
                int(1)
            });
            assert_eq!(dumps(o, Some(default), 0).unwrap(), r#"["a",1,"b"]"#);
            Py_DecRef(default);
            let old = KNOWN.load(Ordering::Relaxed);
            end_interpreter();
            assert!(!old.is_null() && KNOWN.load(Ordering::Relaxed).is_null());
            release(old); // for the count of objects
            import();
        }
        Py_DecRef(o);
    }
}

/// C code can call `dumps` when CPython clears the dict, and a thread that CPython stops never leaves it.
#[test]
fn ended_during_a_call() {
    let _s = Session::new();
    unsafe {
        let o = list(&[str("a"), other(), str("b")]);
        let default = function(|_| {
            clear_interpreter_dict();
            int(1)
        });
        assert_eq!(dumps(o, Some(default), 0).unwrap(), r#"["a",1,"b"]"#);
        let old = KNOWN.load(Ordering::Relaxed);
        core::mem::forget(Running::new());
        end_interpreter();
        release(old);
        import();
        end_interpreter(); // frees the new ones, or `Session` would count them
        import();
        Py_DecRef(default);
        Py_DecRef(o);
    }
}

/// Without the GIL, CPython 3.14 lets C code attach a new thread while the interpreter ends. Such a call finds the objects or
/// nothing, but never freed ones.
#[test]
#[cfg(gil_disabled)]
fn begun_at_the_end() {
    let _s = Session::new();
    for _ in 0..if cfg!(miri) { 10 } else { 2000 } {
        let old = KNOWN.load(Ordering::Relaxed);
        let start = std::sync::Barrier::new(2);
        unsafe {
            let taken = std::thread::scope(|s| {
                let other = s.spawn(|| {
                    start.wait();
                    for _ in 0..3 {
                        let _running = Running::new();
                        if let Some(known) = known() {
                            core::hint::black_box(known.uses_layouts());
                        }
                    }
                });
                start.wait();
                let known = take_known();
                release(known);
                other.join().unwrap();
                !known.is_null()
            });
            if !taken {
                release(old); // for the count of objects
            }
            KNOWN.store(null_mut(), Ordering::Relaxed);
            end_interpreter();
            import();
        }
    }
}

/// One thread at a time, until it works.
#[test]
#[cfg(gil_disabled)]
fn several_first_imports() {
    let _s = Session::new(); // or another test could say that this is the end
    for _ in 0..if cfg!(miri) { 5 } else { 1000 } {
        let (step, mut calls) = (Step::new(), 0);
        let place = std::sync::atomic::AtomicPtr::new(&raw mut calls);
        let start = std::sync::Barrier::new(4);
        let import = |_| {
            let room = Room::new();
            // SAFETY: nothing here touches Python. Only one thread at a time uses `calls`.
            unsafe {
                let mut gil = Gil::assume(&room);
                let f = || {
                    let calls = place.load(Ordering::Relaxed);
                    let n = *calls + 1;
                    std::thread::yield_now(); // so that others come here, too, if they can
                    *calls = n;
                    n > 2
                };
                start.wait();
                while !gil.once(&step, f) {}
                assert_eq!(*place.load(Ordering::Relaxed), 3);
            }
        };
        in_threads(4, import);
    }
}

/// As often as the host likes.
#[test]
fn end_and_start_again() {
    let _s = Session::new();
    unsafe {
        let o = list(&[str("é"), enum_member(|| int(5))]);
        for _ in 0..3 {
            assert_eq!(dumps(o, None, 0).unwrap(), r#"["é",5]"#);
            clear_interpreter_dict();
            assert!(dumps(o, None, 0).is_err());
            end_interpreter();
            let e = dumps(o, None, 0).unwrap_err();
            assert_eq!(e, "braced.dumps called after the end of the interpreter");
            import();
        }
        Py_DecRef(o);
    }
}

/// Even if storing ran Python code that frees the string and everything around it: the document has
/// been written by then, and each string has a reference of its own.
#[test]
fn cache_utf8_frees() {
    let _s = Session::new();
    unsafe {
        for (fails, option) in [(false, 0), (true, 0), (false, flag::SORT_KEYS), (true, flag::SORT_KEYS)] {
            for shape in 0..3 {
                let part = match shape {
                    0 => list(&[str("é"), str("ü"), list(&[str("ö")])]),
                    1 => dict(&[(str("é"), str("ü")), (str("ö"), list(&[str("ä")]))]),
                    _ => dict(&[(str("a"), str("ü")), (str("b"), str("ö"))]),
                };
                let root = list(&[part, str("after")]);
                let want = dumps(root, None, option);
                ON_CACHE.set(Some(Rc::new(move || {
                    match shape {
                        0 => list_clear(part),
                        _ => dict_set(part, &[]),
                    }
                    !fails
                })));
                let r = dumps(root, None, option | flag::CACHE_UTF8);
                ON_CACHE.set(None);
                assert!(r.is_ok() && r == want, "{r:?}");
                Py_DecRef(root);
            }
        }
    }
}

/// `dumps` of a list whose first item is `[part, "after"]`, while memory for output is limited to `left` more objects, and
/// no memory for the next, or for all. When the garbage collector starts, it calls `dumps` and empties `part`. Returns
/// also how often it did.
unsafe fn dumps_without_memory(part: Ptr, collector: bool, left: usize, once: bool) -> (Result<String, String>, usize) {
    unsafe {
        let root = list(&[list(&[part, str("after")])]);
        let ran = Rc::new(Cell::new(0));
        let seen = ran.clone();
        ON_NO_MEMORY.set(Some(Rc::new(move || {
            seen.set(seen.get() + 1);
            let other = list(&[list(&[list(&[int(1)])])]);
            assert_eq!(dumps(other, None, 0).unwrap(), "[[[1]]]");
            Py_DecRef(other);
            list_clear(part);
        })));
        COLLECTOR.set(collector);
        BYTES_LEFT.set(Some((left, once)));
        let r = dumps(root, None, 0);
        BYTES_LEFT.set(None);
        ON_NO_MEMORY.set(None);
        assert_eq!(COLLECTOR.replace(true), collector, "left as it was");
        Py_DecRef(root);
        (r, ran.get())
    }
}

/// Before 3.12 making the exception of a failed allocation can start the garbage collector, and with it finalizers that
/// free objects or call `dumps`. While objects are borrowed it has to be off.
#[test]
fn no_memory_while_objects_are_borrowed() {
    let _s = Session::new();
    unsafe {
        let make = || {
            let rows: Vec<_> = (0..40).map(|i| list(&[str(&format!("{i:0$}", FIRST / 32)), int(i)])).collect();
            list(&rows)
        };
        let part = make();
        let want = format!("[[{},\"after\"]]", dumps(part, None, 0).unwrap());
        Py_DecRef(part);
        for collector in [true, false] {
            // The first attempt to get a larger block fails, and the one for a smaller block does not.
            assert_eq!(dumps_without_memory(make(), collector, 0, true), (Ok(want.clone()), 0));
            assert_eq!(dumps_without_memory(make(), collector, 0, false), (Err("MemoryError".into()), 0));
            // No memory to cut the result to its size, when nothing is borrowed any more.
            let ran = (collector && cfg!(not(py312))) as usize;
            assert_eq!(dumps_without_memory(make(), collector, 1, true), (Err("MemoryError".into()), ran));
        }
    }
}

/// The same for the characters of a string from the old `wchar_t` API, which are made when it is written.
#[cfg(not(py312))]
#[test]
fn no_memory_for_a_legacy_string() {
    let _s = Session::new();
    unsafe {
        for collector in [true, false] {
            let old = str_of("old", &raw mut StrSub);
            (*old.cast::<crate::layout::Ascii>()).state &= !crate::layout::STATE_READY;
            let part = list(&[list(&[int(1), old, int(2)]), str("last")]);
            assert_eq!(dumps_without_memory(part, collector, 0, false), (Err("MemoryError".into()), 0));
        }
    }
}

/// Without the GIL, the number of entries in a table that dicts share says nothing about the keys that one of them uses:
/// another thread may just have added one that it already uses.
#[cfg(gil_disabled)]
#[test]
fn shared_keys_without_their_number() {
    use crate::layout::DictObject;
    let _s = Session::new();
    share_keys(true);
    unsafe {
        let o = dict(&[(str("a"), int(1)), (str("b"), list(&[int(2)])), (str("c"), int(3))]);
        let keys = (*o.cast::<DictObject>()).keys.cast_mut();
        let entries = (*keys).entries;
        for n in [entries, 0, 1, entries + 1, 1 << 40] {
            (*keys).entries = n;
            assert_eq!(dumps(o, None, 0).unwrap(), r#"{"a":1,"b":[2],"c":3}"#);
        }
        (*keys).entries = entries;
        Py_DecRef(o);
    }
    share_keys(false);
}

/// With the headers that this was compiled with, `dumps` reads dicts directly. Otherwise build.rs only warns, and
/// neither the build nor another test would fail. On 32-bit systems it always leaves them to CPython.
#[cfg(target_pointer_width = "64")]
#[test]
fn dicts_are_known() {
    const { assert!(crate::layout::DICT_ENTRIES, "dicts") };
    const { assert!(crate::layout::SHARED_ENTRIES || cfg!(not(py313)), "dicts that share their keys") };
}

/// The last characters of a string of any length. Without the GIL nothing comes from the header of a short one.
#[test]
fn ends_of_strings() {
    use crate::object::{Gil, Owned, Room};
    use braced_core::host::{AsciiStr, Value};
    let _s = Session::new();
    let room = Room::new();
    unsafe {
        let mut gil = Gil::assume(&room);
        for n in 0..40 {
            let text: String = (0..n).map(|i| char::from(b'0' + i as u8)).collect();
            let o = str(&text);
            #[cfg(gil_disabled)]
            {
                let a = o.cast::<crate::layout::Ascii>();
                // What is loaded can have padding of the header, and that has whatever was in this memory before.
                let state = (*a).state;
                a.add(1).cast::<u8>().sub(8).write_bytes(0, 8);
                (*a).state = state;
                (*a).interned = 0xff; // and the hash is -1
                const { assert!(core::mem::offset_of!(crate::layout::Ascii, interned) + 8 == size_of::<crate::layout::Ascii>()) };
            }
            let s = Owned::new(o).unwrap();
            let Value::Ascii(ascii) = s.borrow(&gil).value() else { panic!("{text}") };
            let mut end = [0; 16];
            ascii.tail16().store(&mut end);
            let k = n.min(16);
            assert_eq!(&end[16 - k..], &text.as_bytes()[n - k..]);
            if cfg!(gil_disabled) {
                assert!(!end.contains(&0xff), "{n}: {end:x?}");
            }
            gil.discard(s);
        }
    }
}

/// A list that is still being filled has null in the places after the last item. Each loop ends there.
#[test]
fn rows_with_empty_places() {
    let _s = Session::new();
    unsafe {
        let (one, half, text) = (|| int(1), || float(1.5), || str("a"));
        for make in [&one as &dyn Fn() -> Ptr, &half, &text] {
            for n in 0..4 {
                for after in 0..3 {
                    let row = || {
                        let mut items: Vec<Ptr> = (0..n).map(|_| make()).collect();
                        items.push(null_mut());
                        items.extend((0..after).map(|_| make()));
                        list(&items)
                    };
                    let alone = row();
                    let want = dumps(alone, None, 0).unwrap();
                    Py_DecRef(alone);
                    let rows = list(&[list(&[one(), one()]), row(), list(&[one()]), row()]);
                    assert_eq!(dumps(rows, None, 0).unwrap(), format!("[[1,1],{want},[1],{want}]"));
                    Py_DecRef(rows);
                    let rows = list(&[row(), row()]);
                    assert_eq!(dumps(rows, None, 0).unwrap(), format!("[{want},{want}]"));
                    Py_DecRef(rows);
                }
            }
        }
    }
}

const NUMPY: u32 = flag::SERIALIZE_NUMPY;

unsafe fn numbers(shape: &[isize], strides: &[isize], values: &[i64]) -> Ptr {
    let bytes: Vec<u8> = values.iter().flat_map(|v| v.to_ne_bytes()).collect();
    unsafe { array(shape, strides, descr("<i8", 9), &bytes) }
}

#[test]
fn numpy_scalars() {
    let _s = Session::new();
    unsafe {
        let o = list(&[
            scalar(2u8, &raw mut NpBool),
            scalar(0u8, &raw mut NpBool),
            scalar(-128i8, &raw mut NpInt8),
            scalar(i64::MIN, &raw mut NpInt64),
            scalar(u64::MAX, &raw mut NpUint64),
            scalar(0x3c01u16, &raw mut NpFloat16),
            scalar(0.1f32, &raw mut NpFloat32),
            scalar(f64::NAN, &raw mut NpFloat64),
            moment(-1, 10, 1),
            moment(3, 4, 7),
        ]);
        let want = "[true,false,-128,-9223372036854775808,18446744073709551615,1.0009766,0.1,null,\
                    \"1969-12-31T23:59:59.999999\",\"1970-01-22T00:00:00\"]";
        for _ in 0..2 {
            assert_eq!(dumps(o, None, NUMPY).unwrap(), want);
        }
        assert_eq!(dumps(o, None, 0).unwrap_err(), "Type is not JSON serializable: numpy.bool");
        Py_DecRef(o);

        for (o, msg) in [
            (moment(i64::MIN, 7, 1), "unrepresentable numpy.datetime64: -9223372036854775808 seconds"),
            (moment(1 << 40, 4, 7), "unrepresentable numpy.datetime64: 1099511627776 times 7 days"),
            (moment(0, 14, 1), "unsupported numpy.datetime64 unit: NaT"),
            // types that are not what their names say
            (scalar(1u8, &raw mut NpUint8), "Type is not JSON serializable: numpy.uint8"),
            (scalar(1i32, &raw mut NpInt32), "Type is not JSON serializable: numpy.int32"),
            (scalar(1i16, &raw mut NpInt16), "Type is not JSON serializable: numpy.int16 <- TypeError"),
            (scalar((), &raw mut NpUint16), "Type is not JSON serializable: numpy.uint16"),
            (scalar(1i64, &raw mut HeapInt64), "Type is not JSON serializable: numpy.int64"),
            (dict(&[(scalar(1i64, &raw mut NpInt64), none())]), "Dict key must be str"),
        ] {
            for _ in 0..2 {
                assert_eq!(dumps(o, None, NUMPY).unwrap_err(), msg);
            }
            Py_DecRef(o);
        }
        let o = dict(&[(scalar(1i64, &raw mut NpInt64), none())]);
        let msg = "Dict key must a type serializable with OPT_NON_STR_KEYS";
        assert_eq!(dumps(o, None, NUMPY | flag::NON_STR_KEYS).unwrap_err(), msg);
        Py_DecRef(o);
    }
}

#[test]
fn numpy_arrays() {
    let _s = Session::new();
    unsafe {
        let many: Vec<i64> = (0..150).map(|i| i * i * i - 1000).collect();
        let row = |v: &[i64]| format!("{v:?}").replace(' ', "");
        for (o, want) in [
            (numbers(&[3], &[8], &[1, 2, 3]), "[1,2,3]".to_string()),
            (numbers(&[2, 1, 2], &[16, 0, 8], &[1, 2, 3, 4]), "[[[1,2]],[[3,4]]]".into()),
            (numbers(&[150], &[8], &many), row(&many)),
            (numbers(&[2, 75], &[600, 8], &many), format!("[{},{}]", row(&many[..75]), row(&many[75..]))),
            (numbers(&[0], &[8], &[]), "[]".into()),
            (numbers(&[2, 0, isize::MAX / 2], &[0, 0, 0], &[]), "[[],[]]".into()),
            (array(&[6], &[1], descr("|b1", 0), &[0, 1, 2, 0, 255, 0]), "[false,true,true,false,true,false]".into()),
            (array(&[3], &[1], descr("|u1", 2), &[0, 1, 255]), "[0,1,255]".into()),
            (array(&[2], &[2], descr("<f2", 23), &[0, 0x3c, 0, 0x7e].map(|b: u8| b)), "[1.0,null]".into()),
            (array(&[1], &[8], descr("<f8", 12), &0.1f64.to_ne_bytes()), "[0.1]".into()),
            (array(&[1], &[8], descr("<M8[10ms]", 21), &101i64.to_ne_bytes()), "[\"1970-01-01T00:00:01.010000\"]".into()),
        ] {
            assert_eq!(dumps(o, None, NUMPY).unwrap(), want);
            let mut pretty = dumps(o, None, NUMPY | flag::INDENT_2).unwrap();
            pretty.retain(|c| !c.is_whitespace());
            assert_eq!(pretty, want);
            Py_DecRef(o);
        }
        let layout = "numpy array is not C contiguous; use ndarray.tolist() in default";
        let f = function(|_| str("d"));
        let gap = |o: Ptr| {
            (*o.cast::<crate::layout::ArrayObject>()).flags &= !1;
            o
        };
        for (o, msg, to_default) in [
            (numbers(&[], &[], &[1]), "numpy array has no dimensions; use ndarray.item() in default", true),
            (numbers(&[2], &[16], &[1, 2, 3]), layout, true),
            (numbers(&[2], &[-8], &[1, 2]), layout, true),
            (numbers(&[2, 2], &[8, 16], &[1, 2, 3, 4]), layout, true),
            (numbers(&[-1], &[8], &[1]), "unsupported datatype in numpy array", true),
            (numbers(&[1], &[8], &[]), "unsupported datatype in numpy array", true),
            (array(&[1], &[16], descr("<c16", 15), &[0; 16]), "unsupported datatype in numpy array", true),
            (array(&[1], &[8], descr("<M8[x]", 21), &[0; 8]), "unsupported datatype in numpy array", true),
            (gap(array(&[2], &[16], descr("<M8[x]", 21), &[0; 24])), layout, true),
            (gap(array(&[2], &[16], descr(">M8[x]", 21), &[0; 24])), layout, true),
            (array(&[1], &[8], descr(">M8[x]", 21), &[0; 8]), "numpy array is not native-endianness", false),
            (array(&[1], &[8], descr(">i8", 9), &[0; 8]), "numpy array is not native-endianness", false),
            (array(&[1], &[8], descr("<M8[ps]", 21), &[0; 8]), "unsupported numpy.datetime64 unit: picoseconds", false),
        ] {
            assert_eq!(dumps(o, None, NUMPY).unwrap_err(), msg);
            let r = dumps(o, Some(f), NUMPY);
            assert_eq!(r, if to_default { Ok("\"d\"".into()) } else { Err(msg.into()) });
            Py_DecRef(o);
        }
        Py_DecRef(f);
    }
}

/// Arrays that change while Python code runs between two reads of them.
#[test]
fn numpy_arrays_change() {
    let _s = Session::new();
    unsafe {
        let a = numbers(&[200], &[8], &[7; 200]);
        let set = move |o: Ptr| {
            assert_eq!((*o).ty, &raw mut OtherType);
            array_set(a, &[1], &[8], descr("<i8", 9), &5i64.to_ne_bytes());
            own(a)
        };
        let f = function(set);
        let o = list(&[own(a), other(), own(a)]);
        let want = format!("[[{}],[5],[5]]", vec!["7"; 200].join(","));
        assert_eq!(dumps(o, Some(f), NUMPY).unwrap(), want);
        Py_DecRef(o);
        Py_DecRef(f);
        Py_DecRef(a);

        // the array is freed by the callback it is the argument of
        let o = list(&[numbers(&[2], &[16], &[1, 2, 3]), int(1)]);
        let f = function(move |_| {
            list_clear(o);
            int(2)
        });
        assert_eq!(dumps(o, Some(f), NUMPY).unwrap(), "[2]");
        Py_DecRef(o);
        Py_DecRef(f);

        // Another data type while the units are read, possibly at the address of the old one.
        let f = function(|_| str("d"));
        for (text, number, len, default) in [("<M8[ns]", 21, 8, false), ("<i8", 9, 8, false), ("<c16", 15, 0, false),
                                             ("<M8[ns]", 21, 8, true), ("<i8", 9, 8, true), ("<c16", 15, 0, true)] {
            let a = array(&[1], &[8], descr("<M8[25s]", 21), &2i64.to_ne_bytes());
            let o = list(&[own(a)]);
            let change = move || array_set(a, &[1], &[8], descr(text, number), &vec![1; len]);
            ON_DTYPE.set(Some(Rc::new(change)));
            let r = dumps(o, default.then_some(f), NUMPY);
            ON_DTYPE.set(None);
            // without the GIL, every array that changes is refused
            if number == 9 && cfg!(not(gil_disabled)) {
                assert_eq!(r.unwrap(), format!("[[{}]]", 0x0101_0101_0101_0101u64));
            } else if default {
                assert_eq!(r.unwrap(), "[\"d\"]");
            } else {
                assert_eq!(r.unwrap_err(), "unsupported datatype in numpy array");
            }
            Py_DecRef(o);
            Py_DecRef(a);
        }
        Py_DecRef(f);
    }
}

/// The entry that is fetched ahead is 12 places further. Under Miri for x86-64 this runs the instruction.
#[test]
fn dicts_with_entries_to_fetch_ahead() {
    let _s = Session::new();
    unsafe {
        for n in [11, 12, 13, 14, 40] {
            let entries: Vec<_> = (0..n).map(|i| (str(&format!("k{i}")), if i % 2 == 0 { int(i) } else { list(&[none()]) })).collect();
            let text = |i: i128| format!("\"k{i}\":{}", if i % 2 == 0 { i.to_string() } else { "[null]".into() });
            let o = dict(&entries);
            assert_eq!(dumps(o, None, 0).unwrap(), format!("{{{}}}", (0..n).map(text).collect::<Vec<_>>().join(",")));
            Py_DecRef(o);
        }
    }
}
