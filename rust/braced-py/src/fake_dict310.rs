//! The part of `fake_sys.rs` for dicts on Python 3.10: key tables as large as those of CPython, and what
//! `object/dict310.rs` calls to compare them with its own idea of them.
use super::*;
use std::alloc::alloc_zeroed;

/// How the tables of this interpreter, or what it says about them, differ from those of CPython 3.10. The size of a
/// table is always as CPython would calculate it for the changed one, so that nothing but the change gives it away.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Change {
    Nothing,
    /// A field more at the start of the header.
    FieldMore,
    /// A header without `dk_usable`.
    FieldLess,
    SizeAndCountSwapped,
    /// The logarithm of the size, as in later versions.
    Log2Size,
    /// Indices of 4 bytes already where 2 would do.
    WideIndices,
    /// The same only for the last size with 2 bytes, whose positions do not fit into an `int16_t` with a sign.
    WideIndicesFrom32768,
    /// Key, value, hash.
    HashLast,
    ValueFirst,
    /// No hash in tables with only `str`, as in later versions.
    NoHash,
    NoHashFrom(usize),
    /// Room for three quarters.
    MoreRoom,
    /// Another hash in the table than that of the key.
    OtherHash,
    /// The same, and CPython's function returns it, too.
    OtherHashEverywhere,
    /// Always 0 where `dk_usable` should be.
    NoUsable,
    /// A field more at the end of the dict itself.
    LargerDict,
    /// Deleted entries keep their key.
    DeletedKeepKey,
    /// Entries are stored in the opposite order.
    Backwards,
    OneLookup,
    NoLookup,
    Shared,
    /// Each empty dict has a table of its own, as in no version.
    OwnEmpty,
    EmptyWithoutValues,
    InstancesAreNotSplit,
    /// `__dict__` is something else.
    NoInstanceDict,
}
use Change::*;

thread_local! {
    pub static CHANGE: Cell<Change> = const { Cell::new(Nothing) };
    /// How many of the functions here succeed before one fails for lack of memory.
    pub static MEMORY: Cell<usize> = const { Cell::new(usize::MAX) };
    /// That one panics instead, which none does in CPython: for a panic in the code that calls it.
    pub static PANIC: Cell<bool> = const { Cell::new(false) };
}

struct Sync_<T>(T);
// SAFETY: only compared, and never written.
unsafe impl<T> Sync for Sync_<T> {}
static EMPTY_KEYS: Sync_<DictKeys> = Sync_(DictKeys { refcnt: 1, size: 1, lookup: null(), usable: 0, entries: 0 });
static EMPTY_VALUES: Sync_<Ptr> = Sync_(null_mut());
static LOOKUPS: [u64; 4] = [0; 4];

pub fn empty_values() -> *const DictValues {
    if CHANGE.get() == EmptyWithoutValues { null() } else { (&raw const EMPTY_VALUES).cast() }
}

/// Everything about a table of `size` slots.
struct Form {
    header: usize,
    first: usize,
    room: usize,
    /// Size of an entry and the positions of hash, key and value in it.
    entry: usize,
    places: (Option<usize>, usize, usize),
}
fn form(size: usize) -> Form {
    let change = CHANGE.get();
    let wide = change == WideIndices || change == WideIndicesFrom32768 && size >= 32768;
    let width = match size {
        _ if wide => 4,
        ..=0xff => 1,
        ..=0xffff => 2,
        _ => 4,
    };
    let header = match change {
        FieldMore => 48,
        FieldLess => 32,
        _ => 40,
    };
    let (entry, places) = match change {
        HashLast => (24, (Some(16), 0, 8)),
        ValueFirst => (24, (Some(0), 16, 8)),
        NoHash => (16, (None, 0, 8)),
        NoHashFrom(n) if size >= n => (16, (None, 0, 8)),
        _ => (24, (Some(0), 8, 16)),
    };
    let room = if change == MoreRoom { size * 3 / 4 } else { size * 2 / 3 };
    Form { header, first: header + width * size, room, entry, places }
}
impl Form {
    fn layout(&self) -> Layout {
        Layout::from_size_align(self.first + self.entry * self.room, 8).unwrap()
    }
}
/// The smallest table with room for `n` entries.
fn size_for(n: usize) -> usize {
    (3..).map(|log2| 1 << log2).find(|&size| form(size).room >= n).unwrap()
}

/// CPython's hashes of small integers; those of strings are random numbers with 64 bits, cut to the word of a
/// 32-bit system.
pub unsafe fn PyObject_Hash(o: Ptr) -> isize {
    unsafe {
        if (*o).ty == &raw mut PyUnicode_Type {
            let start = 0x5bd1_e995_9e37_79b9_u64;
            let hash = text(o).bytes().fold(start, |h, b| (h ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3));
            return hash as isize;
        }
        if (*o).ty != &raw mut PyLong_Type {
            return o.addr() as isize;
        }
        match PyLong_AsSsize_t(o) {
            -1 => -2,
            v => v,
        }
    }
}

unsafe fn size_of_table(keys: *const DictKeys) -> usize {
    SIZES.with_borrow(|s| *s.iter().find(|s| s.0 == keys.addr()).map(|s| &s.1).expect("a table"))
}
thread_local! {
    /// The size of each table by its address. The header may be changed, and so cannot say it.
    static SIZES: RefCell<Vec<(usize, usize)>> = const { RefCell::new(Vec::new()) };
    /// Tables from which `popitem` took an entry, once for each.
    static POPPED: RefCell<Vec<usize>> = const { RefCell::new(Vec::new()) };
}

/// A table of `size` slots with these entries, nulls for those that were deleted.
unsafe fn table(size: usize, entries: &[(Ptr, Ptr)], split: bool) -> *const DictKeys {
    unsafe {
        let f = form(size);
        assert!(entries.len() <= f.room);
        let p = alloc_zeroed(f.layout());
        SIZES.with_borrow_mut(|s| s.push((p.addr(), size)));
        p.add(f.header).write_bytes(0xff, f.first - f.header);
        write_table(p, size, entries, 0, f.room - entries.len(), split);
        p.cast()
    }
}
/// Writes the header and the entries from `from` on.
unsafe fn write_table(p: *mut u8, size: usize, entries: &[(Ptr, Ptr)], from: usize, usable: usize, split: bool) {
    let (f, change) = (form(size), CHANGE.get());
    unsafe {
        // By the first key only, to save time: nothing depends on it for a dict with keys of several types.
        let exact = entries.iter().find(|e| !e.0.is_null()).is_none_or(|e| (*e.0).ty == &raw mut PyUnicode_Type);
        let deleted = entries.iter().any(|e| e.0.is_null());
        let lookup = match (split, exact, deleted) {
            _ if change == OneLookup => 0,
            (true, ..) => 3,
            (_, true, false) => 0,
            (_, true, true) => 1,
            _ => 2,
        };
        let lookup = if change == NoLookup { 0 } else { (&raw const LOOKUPS[lookup]).addr() };
        let (refcnt, n) = (if change == Shared { 2 } else { 1 }, entries.len());
        let header = match change {
            FieldMore => vec![refcnt, 0, size, lookup, usable, n],
            FieldLess => vec![refcnt, size, lookup, n],
            SizeAndCountSwapped => vec![refcnt, n, lookup, usable, size],
            Log2Size => vec![refcnt, size.trailing_zeros() as usize, lookup, usable, n],
            NoUsable => vec![refcnt, size, lookup, 0, n],
            _ => vec![refcnt, size, lookup, usable, n],
        };
        p.cast::<usize>().copy_from(header.as_ptr(), header.len());
        let from = if change == Backwards { 0 } else { from };
        for (i, &(k, v)) in entries.iter().enumerate().skip(from) {
            let i = if change == Backwards { n - 1 - i } else { i };
            let e = p.add(f.first + f.entry * i);
            let (hash, key, value) = f.places;
            if k.is_null() {
                // the hash stays
                let k = if change == DeletedKeepKey { &raw mut _Py_NoneStruct } else { k };
                e.add(key).cast::<Ptr>().write(k);
                e.add(value).cast::<Ptr>().write(null_mut());
                continue;
            }
            if let Some(hash) = hash {
                let more = matches!(change, OtherHash | OtherHashEverywhere) as isize;
                e.add(hash).cast::<isize>().write(PyObject_Hash(k) + more);
            }
            e.add(key).cast::<Ptr>().write(k);
            // values of a table that dicts share are somewhere else
            e.add(value).cast::<Ptr>().write(if split { null_mut() } else { v });
        }
    }
}

/// See `dict_table` for later versions.
pub unsafe fn dict_table(entries: &[(Ptr, Ptr)]) -> (*const DictKeys, Vec<(Ptr, Ptr)>) {
    unsafe {
        let mut all = entries.to_vec();
        let split = is_split(entries);
        if all.is_empty() && CHANGE.get() != OwnEmpty {
            return (&raw const EMPTY_KEYS.0, all);
        }
        if !split && all.len() > 1 {
            all.insert(all.len() % 3, (null_mut(), null_mut()));
        }
        (table(size_for(all.len()), &all, split), all)
    }
}
pub unsafe fn free_table(keys: *const DictKeys) {
    unsafe {
        if keys != &raw const EMPTY_KEYS.0 {
            let layout = form(size_of_table(keys)).layout();
            SIZES.with_borrow_mut(|s| s.retain(|s| s.0 != keys.addr()));
            POPPED.with_borrow_mut(|p| p.retain(|&p| p != keys.addr()));
            dealloc(keys.cast_mut().cast(), layout);
        }
    }
}

/// Whether there is memory for one more object; otherwise an exception is set.
fn memory() -> bool {
    let left = MEMORY.get();
    MEMORY.set(left.saturating_sub((left != usize::MAX) as usize));
    if left == 0 {
        assert!(!PANIC.replace(false), "as asked");
        raise("MemoryError");
    }
    left != 0
}

pub unsafe fn PyDict_New() -> Ptr {
    if memory() { unsafe { dict(&[]) } } else { null_mut() }
}
pub unsafe fn _PyDict_NewPresized(n: isize) -> Ptr {
    unsafe {
        let d = PyDict_New();
        if n > 5 && !d.is_null() {
            let head = d.cast::<DictObject>();
            free_table((*head).keys);
            (*head).keys = table(size_for(n as usize), &[], false);
            (*head).values = null();
        }
        d
    }
}
pub unsafe fn PyDict_Size(d: Ptr) -> isize {
    unsafe { (*d.cast::<DictObject>()).used }
}
/// For a key that is not there yet.
pub unsafe fn PyDict_SetItem(d: Ptr, k: Ptr, v: Ptr) -> c_int {
    unsafe {
        if !memory() {
            return -1;
        }
        let full = &mut *d.cast::<FullDict>();
        if full.head.keys == &raw const EMPTY_KEYS.0 || CHANGE.get() == OwnEmpty && full.entries.is_empty() {
            free_table(full.head.keys);
            full.head.keys = table(8, &[], false);
            full.head.values = null();
        }
        let mut size = size_of_table(full.head.keys);
        if usable(full) == 0 {
            let used = full.head.used as usize;
            size = (3..).map(|log2| 1 << log2).find(|&size| size >= 3 * used).unwrap();
            full.entries.retain(|e| !e.0.is_null());
            free_table(full.head.keys);
            full.head.keys = table(size, &full.entries, false);
        }
        let left = usable(full) - 1;
        full.entries.push((own(k), own(v)));
        full.head.used += 1;
        write_table(full.head.keys.cast_mut().cast(), size, &full.entries, full.entries.len() - 1, left, false);
        0
    }
}
/// How many entries can still be added. `popitem` does not change it.
unsafe fn usable(d: &FullDict) -> usize {
    let popped = POPPED.with_borrow(|p| p.iter().filter(|&&p| p == d.head.keys.addr()).count());
    form(unsafe { size_of_table(d.head.keys) }).room - d.entries.len() - popped
}
unsafe fn same(a: Ptr, b: Ptr) -> bool {
    unsafe {
        let is_text = (*a).ty == &raw mut PyUnicode_Type;
        (*a).ty == (*b).ty && if is_text { text(a) == text(b) } else { PyLong_AsSsize_t(a) == PyLong_AsSsize_t(b) }
    }
}
pub unsafe fn PyDict_DelItem(d: Ptr, k: Ptr) -> c_int {
    unsafe {
        let full = &mut *d.cast::<FullDict>();
        let i = full.entries.iter().position(|e| !e.0.is_null() && same(e.0, k)).expect("a key");
        let left = usable(full);
        let (k, v) = core::mem::replace(&mut full.entries[i], (null_mut(), null_mut()));
        full.head.used -= 1;
        write_table(full.head.keys.cast_mut().cast(), size_of_table(full.head.keys), &full.entries, i, left, false);
        Py_DecRef(k);
        Py_DecRef(v);
        0
    }
}
pub unsafe fn dict_method(d: Ptr, name: &str) -> Ptr {
    unsafe {
        let full = &mut *d.cast::<FullDict>();
        match name {
            _ if !memory() => null_mut(),
            "popitem" => {
                let left = usable(full);
                let (k, v) = full.entries.pop().unwrap();
                assert!(!k.is_null());
                full.head.used -= 1;
                POPPED.with_borrow_mut(|p| p.push(full.head.keys.addr()));
                let size = size_of_table(full.head.keys);
                write_table(full.head.keys.cast_mut().cast(), size, &full.entries, full.entries.len(), left, false);
                tuple(&[k, v])
            }
            _ => panic!("dict.{name}"),
        }
    }
}
pub unsafe fn _PyDict_SizeOf(d: *mut DictObject) -> isize {
    unsafe { (size_of::<DictObject>() + form(size_of_table((*d).keys)).layout().size()) as isize }
}
pub unsafe fn _PyDict_Next(d: Ptr, pos: *mut isize, k: *mut Ptr, v: *mut Ptr, hash: *mut isize) -> c_int {
    unsafe {
        let r = PyDict_Next(d, pos, k, v);
        if r != 0 {
            *hash = PyObject_Hash(*k) + (CHANGE.get() == OtherHashEverywhere) as isize;
        }
        r
    }
}
pub unsafe fn PyLong_AsSsize_t(o: Ptr) -> isize {
    unsafe {
        let o = o.cast::<Long>();
        let digits = o.cast::<u8>().add(offset_of!(Long, digit)).cast::<Digit>();
        let n = (*o).tag;
        let v = (0..n.unsigned_abs().min(64 / DIGIT_BITS + 1))
            .fold(0, |v: u64, i| v.wrapping_add(u64::from(*digits.add(i)).wrapping_shl((DIGIT_BITS * i) as u32)));
        (v as isize).wrapping_mul(n.signum())
    }
}
/// `type(name, (), {})`
pub unsafe fn new_class(_: &CStr) -> Ptr {
    unsafe {
        if !memory() {
            return null_mut();
        }
        let dict: Attr = Rc::new(|_| match CHANGE.get() {
            InstancesAreNotSplit => dict(&[(str("a"), int(1))]),
            NoInstanceDict => own(&raw mut _Py_NoneStruct),
            _ => attributes(),
        });
        function(move |_| instance(&raw mut OtherType, &[("__dict__", dict.clone())]))
    }
}
