//! The entries of dicts on Python 3.10, read from the key table itself.
//!
//! Later versions install a header with the layout of these tables, and build.rs compares it with `layout.rs`. 3.10
//! has it only in its source, in `Objects/dict-common.h`. That file and `dictobject.c` are the same in all releases
//! from 3.10.0 to 3.10.22, and there will be no more changes. So [`DictKeys`] is braced's own declaration, and
//! [`check`] compares it with tables that CPython has made, each time this module is imported. If anything differs,
//! all dicts are read with `PyDict_Next`.
//!
//! Besides, [`entries`] looks at each table before it uses it. What it compares cannot differ in a table that CPython
//! has made; it is there for builds that nobody has seen.
use super::*;
use core::ffi::c_void;

/// The functions that look up a key: `dk_lookup` for keys that are exactly `str`, the same after a deletion, and for
/// any keys. Tables that dicts share have a fourth one. The entries have the same form in all of them, but there is
/// no telling what a changed CPython would do with one more.
pub struct Lookups([*const c_void; 3]);
// SAFETY: addresses of functions, which are only compared.
unsafe impl Send for Lookups {}
// SAFETY: as above.
unsafe impl Sync for Lookups {}

/// Where the entries begin in a table for `size` keys, and for how many there is room. `None` for sizes that CPython
/// does not use, and for those above 2^30, which take over 20 GB: from 2^32 on the indices have 8 bytes, which cannot
/// be tested.
#[inline(always)]
fn places(size: isize) -> Option<(usize, usize)> {
    if !(8..=1 << 30).contains(&size) || size & (size - 1) != 0 {
        return None;
    }
    let size = size as usize;
    let width = if size <= 0xff {
        1
    } else if size <= 0xffff {
        2
    } else {
        4
    };
    Some((size_of::<DictKeys>() + width * size, size * 2 / 3))
}

/// The position and the number of the entries, if the header of a table makes sense.
#[inline(always)]
fn used_entries(keys: &DictKeys, used: isize) -> Option<(usize, usize)> {
    let (first, room) = places(keys.size)?;
    // negative numbers become very large
    let (n, usable) = (keys.entries as usize, keys.usable as usize);
    let sound = keys.refcnt == 1 && n <= room && usable <= room - n && used as usize <= n;
    sound.then_some((first, n))
}

/// See `Ref::entries`. The keys may be of any type.
#[inline(always)]
pub fn entries<'q>(dict: Ref<'q, host::Dict>, known: &Lookups) -> Option<host::Entries<'q, PyHost>> {
    let d = dict.cast::<DictObject>();
    // SAFETY: R1, R3, and `known` shows that `check` has found the layout of the table. A dict always has one. Without
    // separate values it is the dict's own, which only Python code can change. The first `n` of the entries, for which
    // there is room, are initialised: CPython sets all to zero when it makes the table. Key and value are null or
    // references of the dict, and `Ref` is transparent around a `NonNull`, for which `None` is null.
    unsafe {
        let keys = (*d).keys;
        if !(*d).values.is_null() || keys.is_null() {
            return None;
        }
        let head = keys.read();
        let (first, n) = used_entries(&head, (*d).used)?;
        if !known.0.contains(&head.lookup) {
            return None;
        }
        Some(slice::from_raw_parts(keys.cast::<u8>().add(first).cast(), n))
    }
}

/// An object that the test has made.
struct Made(Ptr);
impl Made {
    /// From a function that runs no Python code of its own accord. Null: no memory, and the exception is set.
    fn new(p: Ptr) -> Result<Self, Stop> {
        if p.is_null() { Err(Stop::Error) } else { Ok(Made(p)) }
    }
    /// From a call that can run Python code. Null: as for any difference.
    fn foreign(p: Ptr) -> Result<Self, Stop> {
        Self::new(p).map_err(|_| Stop::Differs)
    }
}

/// Why the test ends before it has found the layout.
enum Stop {
    /// Something differs, or a call failed that can run Python code. Dicts are read with `PyDict_Next`.
    Differs,
    /// A function that runs no Python code of its own accord failed, which only happens without memory. The exception is
    /// set.
    Error,
}
use Stop::{Differs, Error};
impl Drop for Made {
    fn drop(&mut self) {
        // This can run Python code, which must not happen during a panic (see `hook.rs`). Then the object stays, as do those
        // in an `Owned`.
        if !std::thread::panicking() {
            // SAFETY: a reference that this owns. Values of this type only exist during `check`, which has the `Gil`.
            unsafe { Py_DecRef(self.0) }
        }
    }
}

/// Compares the layout with what the exported functions say about dicts that CPython has made for this. Takes
/// about 0.1 ms. `Some(None)` if there is a difference. `None` if there was no memory: then the exception is set.
///
/// The order matters: a layout that differs must be found, and not cause a crash. So nothing is read that the
/// comparisons before do not vouch for, and what is read as a reference is not followed, but compared with what
/// CPython returns.
///
/// Python code can run while the dicts are made, though not in an interpreter that nobody has tampered with:
/// `popitem` is looked up by its name, and callbacks of the garbage collector could find the class. So nothing is
/// borrowed then, and [`Test::compare`] takes a dict as it is and runs no Python code. An exception from such a call
/// counts as a difference, even `MemoryError`, because Python code can raise it.
pub fn check(gil: &mut Gil) -> Option<Option<Lookups>> {
    gil.settle();
    // SAFETY: attached, and no reference is owed.
    match unsafe { compare_all() } {
        Ok(known) => Some(Some(known)),
        Err(Differs) => {
            gil.clear_error();
            Some(None)
        }
        Err(Error) => None,
    }
}

/// # Safety
/// The thread is attached.
unsafe fn compare_all() -> Result<Lookups, Stop> {
    // SAFETY: attached, and all arguments are objects that `Made` keeps alive.
    unsafe {
        if PyDict_Type.basicsize != size_of::<DictObject>() as isize {
            return Err(Differs);
        }
        let test = Test { empty: [Made::new(PyDict_New())?, Made::new(PyDict_New())?] };
        let name = |i: usize| {
            let name = [b'k', b'0' + (i / 100) as u8, b'0' + (i / 10 % 10) as u8, b'0' + (i % 10) as u8];
            Made::new(PyUnicode_FromStringAndSize(name.as_ptr().cast(), name.len() as isize))
        };
        // The value is another object than the key, so that they cannot be confused.
        let set = |d: &Made, k: &Made| (PyDict_SetItem(d.0, k.0, &raw mut _Py_NoneStruct) == 0).then_some(()).ok_or(Error);

        // Keys that are strings, which have hashes of 64 bits. Full tables and the next larger ones.
        let d = Made::new(PyDict_New())?;
        let mut unicode = null();
        for i in 1..=86 {
            set(&d, &name(i)?)?;
            let size = match i {
                1 | 5 => 8,
                6 => 16,
                85 => 128,
                86 => 256,
                _ => continue,
            };
            unicode = test.compare(&d, size, i, 0).ok_or(Differs)?;
        }
        // Without some of them, then with others, until there is no room and a new table is made.
        for i in [1, 2, 40, 86] {
            if PyDict_DelItem(d.0, name(i)?.0) != 0 {
                return Err(Error);
            }
        }
        let deleted = test.compare(&d, 256, 86, 0).ok_or(Differs)?;
        for i in 101..=200 {
            set(&d, &name(i)?)?;
        }
        test.compare(&d, 512, 182, 0).ok_or(Differs)?;
        // This takes an entry away without making room for another one.
        let popitem = Made::new(PyUnicode_InternFromString(c"popitem".as_ptr()))?;
        Made::foreign(call_method(d.0, popitem.0, null_mut()))?;
        test.compare(&d, 512, 181, 1).ok_or(Differs)?;

        // Keys of another type, in tables of every size up to the first one that has indices of 4 bytes.
        let mut general = null();
        for size in (3..=16).map(|log2| 1 << log2) {
            // For as many keys as there is room for, CPython takes the next larger table for some sizes.
            let d = Made::new(_PyDict_NewPresized(places(size).ok_or(Differs)?.1 as isize - 1))?;
            for i in [1, 2, 3, 1 << 40, -1] {
                set(&d, &Made::new(PyLong_FromLongLong(i))?)?;
            }
            if PyDict_DelItem(d.0, Made::new(PyLong_FromLongLong(2))?.0) != 0 {
                return Err(Error);
            }
            general = test.compare(&d, size, 5, 0).ok_or(Differs)?;
        }

        // These must be left to `PyDict_Next`.
        let known = Lookups([unicode, deleted, general]);
        let instance = test.attributes()?;
        let [empty, _] = &test.empty;
        let distinct = unicode != deleted && unicode != general && deleted != general;
        let refuses = |d: &Made| entries(Ref(NonNull::new_unchecked(d.0), PhantomData), &known).is_none();
        (distinct && refuses(empty) && refuses(&instance)).then_some(known).ok_or(Differs)
    }
}

struct Test {
    empty: [Made; 2],
}
impl Test {
    /// The fields of the dict itself, which the public headers describe.
    ///
    /// # Safety
    /// `d` is a dict, and the thread is attached.
    unsafe fn head(d: &Made) -> (isize, *const DictKeys, *const DictValues) {
        // SAFETY: `compare_all` begins with the size of this struct.
        unsafe {
            let d = d.0.cast::<DictObject>();
            ((*d).used, (*d).keys, (*d).values)
        }
    }

    /// `d` has a table of its own, for `size` keys, with `n` entries, after `popitem` took `popped` others: that has
    /// to be what is there. Returns the function in it. Runs no Python code.
    ///
    /// # Safety
    /// As for [`Self::head`].
    unsafe fn compare(&self, d: &Made, size: isize, n: usize, popped: usize) -> Option<*const c_void> {
        // SAFETY: `d` is a dict, and the thread is attached. No function that is called here runs Python code, so the
        // table stays. The comments say what allows reading it.
        unsafe {
            let (used_1, keys_1, values_1) = Self::head(&self.empty[0]);
            let (used_2, keys_2, values_2) = Self::head(&self.empty[1]);
            let (used, keys, values) = Self::head(d);
            // All empty dicts have the same table and the same values. This tells these fields from each other and
            // from the rest, which relies on the dict itself being as in the public headers.
            let heads = used_1 == 0 && used_2 == 0 && keys_1 == keys_2 && values_1 == values_2
                && !keys_1.is_null() && !values_1.is_null() && keys_1.addr() != values_1.addr()
                && used == PyDict_Size(d.0) && values.is_null()
                && !keys.is_null() && keys != keys_1 && keys.is_aligned();
            if !heads {
                return None;
            }
            // CPython calculates this from the table: its header, `size` indices and room for entries. So there is
            // a header of that size, and later there is room for all entries.
            let bytes = usize::try_from(_PyDict_SizeOf(d.0.cast())).ok()?.checked_sub(size_of::<DictObject>())?;
            let (first, room) = places(size)?;
            if bytes != first + size_of::<DictEntry<Ptr>>() * room {
                return None;
            }
            let head = keys.read();
            let expected = head.size == size && used_entries(&head, used) == Some((first, n));
            if !expected || head.usable as usize + n + popped != room || head.lookup.is_null() {
                return None;
            }
            let table = slice::from_raw_parts(keys.cast::<u8>().add(first).cast::<DictEntry<Ptr>>(), n);

            // `_PyDict_Next` skips what was deleted, and returns the position behind the entry.
            let mut pos = 0;
            let mut next = || {
                let (mut k, mut v, mut hash) = (null_mut(), null_mut(), 0);
                (_PyDict_Next(d.0, &mut pos, &mut k, &mut v, &mut hash) != 0).then_some((pos, k, v, hash))
            };
            let (mut expected, mut found) = (next(), 0);
            for (i, &DictEntry { hash, item: [k, v] }) in table.iter().enumerate() {
                match expected {
                    Some((after, k2, v2, hash2)) if after == i as isize + 1 => {
                        if (k, v, hash) != (k2, v2, hash2) || k.is_null() {
                            return None;
                        }
                        // Only then `k` is known to be an object. The hash of these types runs no Python code.
                        let known_type = (*k).ty == &raw mut PyUnicode_Type || (*k).ty == &raw mut PyLong_Type;
                        if !known_type || PyObject_Hash(k) != hash {
                            return None;
                        }
                        (expected, found) = (next(), found + 1);
                    }
                    _ if k.is_null() && v.is_null() => {}
                    _ => return None,
                }
            }
            // What is used later finds the same.
            let known = Lookups([head.lookup; 3]);
            let entries = entries(Ref(NonNull::new_unchecked(d.0), PhantomData), &known)?;
            let same = entries.as_ptr().addr() == table.as_ptr().addr() && entries.len() == n;
            (same && expected.is_none() && found == used).then_some(head.lookup)
        }
    }

    /// The attributes of an instance, if that is a dict whose keys are in a table for the whole class.
    ///
    /// # Safety
    /// The thread is attached.
    unsafe fn attributes(&self) -> Result<Made, Stop> {
        // SAFETY: attached, and all arguments are objects that `Made` keeps alive.
        unsafe {
            let class = Made::foreign(new_class(c"probe"))?;
            let instance = Made::foreign(call(class.0, null_mut()))?;
            for name in [c"a", c"b", c"c"] {
                if PyObject_SetAttrString(instance.0, name.as_ptr(), &raw mut _Py_TrueStruct) != 0 {
                    return Err(Differs);
                }
            }
            let name = Made::new(PyUnicode_InternFromString(c"__dict__".as_ptr()))?;
            let d = Made::foreign(PyObject_GetAttr(instance.0, name.0))?;
            if (*d.0).ty != &raw mut PyDict_Type {
                return Err(Differs);
            }
            let (used, keys, values) = Self::head(&d);
            let (_, _, empty) = Self::head(&self.empty[0]);
            let split = !values.is_null() && values != empty && !keys.is_null();
            (split && used > 0 && used == PyDict_Size(d.0)).then_some(d).ok_or(Differs)
        }
    }
}
