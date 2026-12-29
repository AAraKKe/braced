"""Hostile objects and callbacks around NumPy arrays. Same runner as test_dumps_hostile.

Two rules are under test: an object that is not NumPy's own is never read as if it were, and what is
read of an array is what the array is at that moment, whatever Python code has run in between."""

import pytest

import needs

import braced

from test_dumps_hostile import run

np = needs.numpy()

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

TOOLS = """
import ctypes, datetime, json, types, warnings
import numpy as np
from braced import *
assert braced.dumps.__module__ == "braced._dumps_rs"
N = OPT_SERIALIZE_NUMPY
V2 = int(np.__version__.split(".")[0]) >= 2
# Dimensions that go with others and elements of 8 bytes: NumPy limits the product without the zeros.
BIG, SQUARE = (2**40, 2**31) if sys.maxsize > 2**32 else (2**27, 2**15)
BOOL = "numpy.bool" if V2 else "numpy.bool_"
def dump(o, **kw): return braced.dumps(o, option=N | kw.pop("option", 0), **kw)
def message(o, **kw): return str(raises(JSONEncodeError, dump, o, **kw))
NOT = "Type is not JSON serializable: "
LAYOUT = "numpy array is not C contiguous; use ndarray.tolist() in default"
DTYPE = "unsupported datatype in numpy array"
"""

# Objects that are not arrays, however much they look like one.
FAKES = """
class Interface(ctypes.Structure):
    _fields_ = [("two", ctypes.c_int), ("nd", ctypes.c_int), ("typekind", ctypes.c_char), ("itemsize", ctypes.c_int),
                ("flags", ctypes.c_int), ("shape", ctypes.c_void_p), ("strides", ctypes.c_void_p),
                ("data", ctypes.c_void_p), ("descr", ctypes.c_void_p)]
new = ctypes.pythonapi.PyCapsule_New
new.restype, new.argtypes = ctypes.py_object, [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
def capsule(shape=(3,), strides=(8,), nd=1, kind=b"i", size=8, flags=0x501 | 0x200, two=2, data=0x10):
    s, t = (ctypes.c_ssize_t * 64)(*shape), (ctypes.c_ssize_t * 64)(*strides)
    i = Interface(two, nd, kind, size, flags, ctypes.addressof(s), ctypes.addressof(t), data, None)
    keep.append((s, t, i))
    return new(ctypes.addressof(i), None, None)
keep = []
capsules = [capsule(), capsule(shape=(-1,)), capsule(shape=(sys.maxsize // 2 + 1,) * 2, strides=(0, 0), nd=2), capsule(nd=-1),
            capsule(nd=10**6), capsule(size=-8), capsule(size=3), capsule(flags=0), capsule(two=3), capsule(kind=b"O"),
            capsule(shape=(BIG,), data=None), capsule(strides=(-8,)), None, 5, "x"]
asked = []
def make(name, base=object, **ns):
    def get(self, key):
        asked.append(key)
        return base.__getattribute__(self, key)
    return type(name, (base,), {"__module__": "numpy", "__getattribute__": get, **ns})
interface = {"shape": (BIG,), "typestr": "<i8", "data": (16, False), "version": 3}
"""

CASES = {
    "fakes_are_not_asked": FAKES + """
for c in capsules:
    for name in ("ndarray", "numpy.ndarray", "int64", "numpy.int64", "datetime64"):
        T = make(name, __array_struct__=c, __array_interface__=interface, shape=(3,), dtype=np.dtype("i8"), ndim=1)
        o = T()
        assert message(o) == NOT + name
        assert dump([o], default=lambda o: "d") == b'["d"]'
assert not {"__array_struct__", "__array_interface__", "shape", "dtype"} & set(asked), asked
# the same with a real array behind it, and as a buffer
class A:
    __array_struct__ = property(lambda self: np.arange(3).__array_struct__)
    __class__ = property(lambda self: np.ndarray)
assert isinstance(A(), np.ndarray) and message(A()) == NOT + "A"
for o in (memoryview(bytes(8)), bytearray(8), (ctypes.c_longlong * 3)()):
    assert message(o) == NOT + type(o).__name__
""",
    "names_of_types": """
# Python code can give its types any name, but it cannot make static types
for name in ("ndarray", "int64", "bool", "bool_", "datetime64", "float64"):
    for base in (object, int, dict, np.generic, np.ndarray):
        T = type("numpy." + name, (base,), {"__slots__": ()}) if base is not int else type("numpy." + name, (int,), {})
        T.__module__ = "numpy"; T.__name__ = "numpy." + name
        try: o = T() if base is not np.ndarray else T(3)
        except TypeError: continue
        if base in (int, dict): assert dump(o) == (b"0" if base is int else b"{}")
        else: assert message(o).startswith(NOT), message(o)
    try: getattr(np, name, np.int64).__name__ = "x"
    except TypeError: pass
    else: raise AssertionError("the name can be changed")
class P: pass
for cls in (np.ndarray, np.int64):
    raises(TypeError, setattr, P(), "__class__", cls)
""",
    "numpy_replaced": """
a, i = np.arange(3), np.int64(5)
real = np.ndarray, np.int64
class Fake: pass
np.ndarray = np.int64 = np.dtype = Fake
# without the GIL, the version decides about arrays: test_numpy_without_a_lock
sys.modules["numpy"] = types.SimpleNamespace(ndarray=Fake, int64=Fake, bool=Fake, __version__=np.__version__)
assert dump([a, i]) == b"[[0,1,2],5]"
assert message(Fake()) == NOT + "Fake"
for m in [m for m in sys.modules if m.startswith("numpy")]: del sys.modules[m]
assert dump([a, i, a > 1]) == b"[[0,1,2],5,[false,false,true]]"
""",
    "subclasses": """
class S(np.ndarray):
    def __getattribute__(self, k): raise RuntimeError(k)
s = np.ndarray.view(np.arange(3), S)
assert message(s).startswith(NOT)
assert dump(s, default=lambda o: "d") == b'"d"'
for T in (np.int64, np.float32, np.float64):
    class I(T): pass
    assert type(I(1)) is I and message(I(1)) == NOT + "I"
""",
    "layouts": """
from numpy.lib.stride_tricks import as_strided
a = np.arange(24.0).reshape(2, 3, 4)
for b in (a.T, a[::-1], a[:, ::-1], a[..., ::-1], a[:, :, ::2], a[:, 1:2], np.asfortranarray(a), a.swapaxes(0, 1),
          np.broadcast_to(a, (5, 2, 3, 4)), np.broadcast_to(np.float64(1), (BIG,)),
          as_strided(a, (3,), (1,)), as_strided(a, (3,), (0,)), as_strided(a, (3, 3), (24, 8))[:, :2]):
    if b.flags.c_contiguous: continue
    assert message(b) == LAYOUT
    assert dump(b, default=lambda o: [o.ndim]) == b"[%d]" % b.ndim
    assert dump(b[:1].copy()) == json.dumps(b[:1].tolist(), separators=(",", ":")).encode()
# not from the flag, which is right here
assert as_strided(a, (3, 2), (16, 8)).flags.c_contiguous and dump(as_strided(a, (3, 2), (16, 8))) == b"[[0.0,1.0],[2.0,3.0],[4.0,5.0]]"
for dtype in (">i8", ">f2", ">M8[s]"):
    for o in (np.zeros(3, dtype), np.zeros((), dtype), np.zeros(0, dtype)):
        assert message(o) == message(o, default=str) == "numpy array is not native-endianness"
""",
    "shapes": """
assert dump(np.zeros((1,) * np.arange(1).reshape((1,) * 32).ndim)) == b"[" * 32 + b"0.0" + b"]" * 32
if V2:
    a = np.zeros((1,) * 64, "i1")
    deep = a
    for _ in range(190): deep = [deep]
    for option in (0, OPT_INDENT_2):
        assert json.loads(dump(deep, option=option)) == json.loads("[" * 254 + "0" + "]" * 254)
        assert message([deep], option=option) == "Recursion limit reached"
    assert dump(np.zeros((1,) * 63 + (0,))) == b"[" * 64 + b"]" * 64
# no elements, whatever the other dimensions are
for shape in ((0,), (0, 5), (0, BIG), (0, SQUARE, SQUARE), (3, 0), (3, 0, BIG)):
    a = np.empty(shape, "i1")
    assert dump(a) == (b"[]" if shape[0] == 0 else b"[[],[],[]]"), shape
    assert json.loads(dump(a, option=OPT_INDENT_2)) == json.loads(dump(a))
# their text can be longer than any memory
for shape in ((BIG, 0), (SQUARE, SQUARE, 0), (2**20, BIG >> 20, 0), (2**25, 0, 5)):
    for option in (0, OPT_INDENT_2):
        for kw in ({}, {"default": lambda o: o.tolist()}):
            assert "without elements is too large" in message(np.empty(shape, "i1"), option=option, **kw)
assert dump(np.empty((2**20, 0))) == b"[" + b"[]," * (2**20 - 1) + b"[]]"
a = np.empty((2**20, 0))
for _ in range(190): a = [a]
assert "without elements is too large" in message(a, option=OPT_INDENT_2)
""",
    "first_object_of_a_type": """
import subprocess, os
firsts = {
    "np.array(5)": "numpy array has no dimensions; use ndarray.item() in default", "np.array([1j])": DTYPE, "np.array([None])": DTYPE, "np.array(['a'])": DTYPE,
    "np.zeros(3, '>i8')": "numpy array is not native-endianness", "np.arange(4)[::2]": LAYOUT,
    "np.zeros((2, 2), order='F')": LAYOUT, "np.empty(0)": None, "np.array([7])": None,
    "np.zeros(1, 'm8[s]')": DTYPE, "np.zeros(1, 'M8[ps]')": "unsupported numpy.datetime64 unit: picoseconds",
    "np.zeros(2, [('a', 'i4')])": DTYPE, "np.int64(0)": None, "np.bool_(False)": None, "np.float64(0)": None,
    "np.datetime64('NaT')": "unsupported numpy.datetime64 unit: NaT",
    "np.datetime64(0, 'ps')": "unsupported numpy.datetime64 unit: picoseconds", "np.datetime64(0, 's')": None,
}
if V2: firsts["np.array(['a'], np.dtypes.StringDType())"] = DTYPE
for text, want in firsts.items():
    code = '''if True:
        import sys, numpy as np, braced
        o, want = %s, %r
        for _ in range(2):
            try: r = braced.dumps(o, option=braced.OPT_SERIALIZE_NUMPY)
            except braced.JSONEncodeError as e: assert str(e) == want, str(e)
            else: assert want is None and braced.loads(r) is not None
        assert braced.dumps(np.array([[1, 2]]), option=braced.OPT_SERIALIZE_NUMPY) == b"[[1,2]]"
        ''' % (text, want)
    subprocess.run([sys.executable, "-c", code], check=True, env=os.environ)
""",
    "memory_replaced_in_default": """
def junk(): return [np.full(64, 0x4141414141414141) for _ in range(50)]
changes = {
    "freed": lambda a: a.resize(1, refcheck=False),
    "longer": lambda a: a.resize(100_000, refcheck=False),
    "empty": lambda a: a.resize(0, refcheck=False),
    "reshaped": lambda a: setattr(a, "shape", (8, -1)),
    "narrower": lambda a: setattr(a, "dtype", "i1"),
    "wider": lambda a: setattr(a, "dtype", "c16"),
    "objects": lambda a: setattr(a, "dtype", "V16"),
    "swapped": lambda a: setattr(a, "dtype", ">i8"),
    "moments": lambda a: setattr(a, "dtype", "M8[ps]"),
    "strides": lambda a: setattr(a, "strides", (0,)),
}
warnings.simplefilter("ignore")
done = 0
for name, change in changes.items():
    for size in (2, 64, 1000):
        for nest in (lambda a, x: [a, x, a], lambda a, x: {"1": a, "2": x, "3": a}, lambda a, x: [x, [a, [a]]]):
            a = np.arange(size, dtype="i8")
            def default(o):
                if type(o) is X:
                    try: change(a)
                    except (ValueError, AttributeError): return None
                    keep = junk()
                    return None
                return [list(o.shape), str(o.dtype)]
            doc = nest(a, X())
            try: out = dump(doc, default=default)
            except JSONEncodeError as e: assert str(e) in (DTYPE, "numpy array is not native-endianness", "unsupported numpy.datetime64 unit: picoseconds"), e
            else: json.loads(out); done += 1
assert done > 40
""",
    "array_freed_in_default": """
# the list has the only reference to its items
for size in (3, 5000):
    doc = [np.arange(size)[::2], *(np.arange(size) for _ in range(20))]
    def default(o):
        n = sys.getrefcount(o)
        doc.clear(); gc.collect()
        junk = [np.ones(size) for _ in range(30)]
        return o.tolist() and [1]
    assert dump(doc, default=default) == b"[[1]]"
    doc = [X(), np.arange(size), np.int64(5), np.arange(size)]
    def default(o):
        doc[1] = np.ones(2); doc[2] = np.float32(0.5); del doc[3]; gc.collect()
        return np.arange(2)
    assert dump(doc, default=default) == b"[[0,1],[1.0,1.0],0.5]"
# results that nothing else refers to
assert dump(X(), default=lambda o: np.arange(3)) == b"[0,1,2]"
assert dump([X()] * 3, default=lambda o: np.datetime64(0, "s")) == b'["1970-01-01T00:00:00","1970-01-01T00:00:00","1970-01-01T00:00:00"]'
assert str(raises(JSONEncodeError, dump, np.arange(4)[::2], default=lambda o: o)) == "default serializer exceeds recursion limit"
""",
    "finalisers": """
class Dying(list):
    def __init__(self, a): super().__init__([X()]); self.a = a
    def __del__(self): self.a.resize(1, refcheck=False); self.a[0] = 9; junk.append(bytearray(8000))
junk = []
for _ in range(50):
    a = np.arange(1000)
    def default(o): return Dying(a) if type(o) is Y else 1
    class Y: pass
    assert dump([Y(), a, Y(), a], default=default) == b"[[1],[9],[1],[9]]"
""",
    "data_type_replaced_by_the_collector": """
# The garbage collector replaces the data type of the array just before or during the call, by finalising a cycle. No
# Python code runs between reading the units of a datetime64 and its elements, so the output is that of a type the array
# had. Had the type changed in between, braced would refuse the array, and `default` would make it null. When the cycle
# is found depends on the collector: the one of CPython 3.14.0 to 3.14.4 finds it near the call far less often, and
# finalises several at once. So the loop runs until enough calls saw a change and gave several outcomes.
units = ["M8[%d%s]" % (n, u) for n in (1, 2, 25) for u in ("s", "ms", "ns", "ps")] + ["i8", "f8", "u8"]
class Cycle:
    def __init__(self, f): self.me, self.f = self, f
    def __del__(self): self.f()
warnings.simplefilter("ignore")
old = gc.get_threshold()
results, rounds, during = set(), 0, None
def call(a):
    try: return dump([a, X()], default=lambda o: None)
    except JSONEncodeError as e: return str(e)
def texts(dtype):  # the output when the array has this data type throughout
    return call(np.array([1, 2, 3], "i8").view(dtype))
before = texts("M8[25s]")
for i in range(30000):
    if i >= 3000 and rounds >= 300 and len(results) > 3:
        break
    a = np.array([1, 2, 3]).astype("M8[25s]")
    def change():  # the array of this round, also from the cycle of an earlier round
        try: a.dtype = np.dtype(units[i % len(units)])
        except Exception: return
        if during is not None:
            during.append(a.dtype)
    Cycle(change)
    gc.set_threshold(1 + i % 7)
    during, start = [], a.dtype
    try: out = call(a)
    finally:
        types, during = during, None
        gc.set_threshold(*old)
    rounds += bool(types)
    # the type at the start or after any change, or a refusal if it changed
    assert out in {*map(texts, [start, *types]), *[b"[null,null]"] * bool(types)}, (out, start, types)
    results.add(out)
assert before == b'[["1970-01-01T00:00:25","1970-01-01T00:00:50","1970-01-01T00:01:15"],null]'
assert rounds >= 300 and before in results and len(results) > 3, (results, rounds)
""",
    "writers": """
# NumPy writes without the GIL. The output has some value for each element.
sys.setswitchinterval(1e-5)
n = 200_000
specials = {"f8": [1.5, np.nan, np.inf, 1e300, 5e-324, 0.1], "f4": [1.5, np.nan, np.inf, 1e-45, 0.1], "f2": [1.5, np.nan, 6e-8],
            "i8": [0, -2**63, 7, 2**63 - 1], "u8": [0, 2**64 - 1], "u1": [0, 255], "bool": [False, True]}
for dtype, values in specials.items():
    a = np.full(n, values[0], dtype)
    stop = False
    def write():
        while not stop:
            for v in values: np.copyto(a, v)
    t = threading.Thread(target=write); t.start()
    try:
        for _ in range(15):
            out = dump(a)
            assert out[:1] == b"[" and out[-1:] == b"]" and out.count(b",") == n - 1
            json.loads(out)
    finally:
        stop = True; t.join()
# not a date for a moment
a = np.full(n, 0).astype("M8[s]")
stop = False
def write():
    while not stop:
        np.copyto(a, np.datetime64("NaT")); np.copyto(a, np.datetime64(2**60, "s")); np.copyto(a, np.datetime64(5, "s"))
t = threading.Thread(target=write); t.start()
try:
    for _ in range(40):
        try: assert len(json.loads(dump(a))) == n
        except JSONEncodeError as e: assert str(e).startswith("unrepresentable numpy.datetime64: ")
finally:
    stop = True; t.join()
""",
    "memory_of_others": """
import mmap, tempfile
b = bytearray(range(256)) * 8
a = np.frombuffer(b, "u1")
assert dump(a) == json.dumps(list(b), separators=(",", ":")).encode()
raises(BufferError, b.clear)
del b; gc.collect()
assert dump(a[:3]) == b"[0,1,2]"
m = mmap.mmap(-1, 4096); m[:2] = b"ab"
a = np.frombuffer(m, "u1")
assert dump(a).startswith(b"[97,98,0,0,")
raises(BufferError, m.close)
with tempfile.TemporaryDirectory() as folder:
    name = folder + "/numbers"
    with open(name, "wb") as f: f.write(bytes(8000))
    a = np.memmap(name, "i8", "r")
    assert message(a) == NOT + "memmap"         # a subclass
    assert dump(a.view(np.ndarray)) == b"[" + b"0," * 999 + b"0]"
    del a; gc.collect()                         # Windows does not delete the file of a mapping
""",
    "moments": """
# in integers: NumPy's own conversions overflow, and what they do then depends on the version
import datetime
SECONDS = {"W": 7 * 86400, "D": 86400, "h": 3600, "m": 60, "s": 1}
PARTS = {"ms": 10**3, "us": 10**6, "ns": 10**9}
def want(v, unit):
    if v == NAT: return None
    if unit in "YM":
        year, month = (v, 0) if unit == "Y" else divmod(v, 12)
        return "%04d-%02d-01T00:00:00" % (year + 1970, month + 1) if 0 <= year + 1970 <= 9999 else None
    micros = v * SECONDS[unit] * 10**6 if unit in SECONDS else v * 10**6 // PARTS[unit]
    # 400 years later, for year 0
    try: t = datetime.datetime(2370, 1, 1) + datetime.timedelta(days=micros // 86400_000000, microseconds=micros % 86400_000000)
    except OverflowError:
        if micros < 0: return None
        t, year = datetime.datetime(1970, 1, 1), 1970
        try: t += datetime.timedelta(days=micros // 86400_000000, microseconds=micros % 86400_000000)
        except OverflowError: return None
        return t.isoformat()
    return "%04d" % (t.year - 400) + t.isoformat()[4:] if t.year >= 400 else None
NAT = -2**63
assert want(-(2**63 - 1), "ns") == "1677-09-21T00:12:43.145224" and want(0, "D") == "1970-01-01T00:00:00"
assert want(-719528, "D") == "0000-01-01T00:00:00" and want(-719529, "D") is None and want(2932897, "D") is None
edge = 2**63 - 1
for unit in ("Y", "M", "W", "D", "h", "m", "s", "ms", "us", "ns"):
    for multiple in (1, 2, 25, 1000, 10**9, 2**31 - 1):
        dtype = "M8[%d%s]" % (multiple, unit)
        for v in (0, 1, -1, edge, -edge, -edge - 1, 2**53, -2**53, 2**31, 10**15, 253402300799, 253402300800, -62167219200, -62167219201):
            a = np.array([v], "i8").astype(dtype)
            got = []
            for o in (a, a[0], [a], np.repeat(a, 100)):
                try: out = json.loads(dump(o))
                except JSONEncodeError as e:
                    assert str(e).startswith("unrepresentable numpy.datetime64: %d " % v), (dtype, v, e)
                    got.append(None)
                else:
                    while isinstance(out, list): out = out[0]
                    got.append(out)
            assert len(set(got)) == 1
            text = want(v * multiple if v != NAT else v, unit)
            assert got[0] == text, (dtype, v, got[0], text)
for multiple in ("0s", "-1s", "-2147483648D"):  # accepted by some versions of NumPy
    try: dtype = np.dtype("M8[%s]" % multiple); a = np.zeros(1, "i8").view(dtype); docs = [a, a[0]]
    except (TypeError, ValueError): continue
    for o in docs: message(o)
""",
    "keys": """
import enum
class E(enum.Enum): A = np.int64(1)
for k in (np.int64(1), np.uint8(1), np.bool_(True), np.float32(1), np.float64(1), np.datetime64(0, "s"), E.A):
    for option in (OPT_NON_STR_KEYS, OPT_NON_STR_KEYS | OPT_SORT_KEYS):
        assert message({k: 1}, option=option) == "Dict key must a type serializable with OPT_NON_STR_KEYS"
        assert message({"a": 1, k: 1, "b": [2]}, option=option) == "Dict key must a type serializable with OPT_NON_STR_KEYS"
assert dump({np.str_("a"): np.int64(1)}, option=OPT_NON_STR_KEYS) == b'{"a":1}'
""",
    "references": """
warnings.simplefilter("ignore")
arrays = [np.arange(5), np.arange(6)[::2], np.zeros(3, ">i8"), np.zeros(3, "M8[7D]"), np.zeros(3, "M8[ps]"), np.empty((BIG, 0)),
          np.array([2**60]).astype("M8[s]"), np.array(1), np.array([None])]
dtypes = [a.dtype for a in arrays]
def call(o, **kw):
    try: dump(o, **kw)
    except JSONEncodeError: pass
def counts(): return [sys.getrefcount(o) for o in arrays + dtypes]
def bad(o): raise ValueError
for kw in ({}, {"default": lambda o: 1}, {"default": bad}, {"option": OPT_INDENT_2}):
    for a in arrays: call([a, [a]], **kw)
    before = counts()
    for _ in range(100):
        for a in arrays:
            call(a, **kw); call([a, {"a": a}], **kw)
    assert counts() == before
""",
    "nested_calls": """
a = np.arange(1000)
def default(o):
    return [len(dump([a, a])), dump(np.float32(0.1)).decode()]
assert dump([a[:2], X(), a[:2]], default=default) == b'[[0,1],[7785,"0.1"],[0,1]]'
""",
    "strings_of_types": """
# more objects whose types come from NumPy
for o in (np.longlong(1), np.ulonglong(1), np.longdouble(1), np.clongdouble(1), np.intc(1), np.void(b"x"), np.timedelta64(1, "s")):
    name = type(o).__name__
    try: out = dump(o)
    except JSONEncodeError as e: assert str(e) == NOT + "numpy." + name, e
    else: assert name in ("int32", "int64", "uint64", "float64") and out in (b"1", b"1.0"), name
for c in "gGqQlLiI":
    a = np.ones(2, c)
    try: out = dump(a)
    except JSONEncodeError as e: assert str(e) == DTYPE and c in "gG"
    else: assert out == (b"[1.0,1.0]" if c == "g" else b"[1,1]")
assert dump(np.array([0, 1, 2, 127, 128, 255], "u1").view(bool)) == b"[false,true,true,true,true,true]"
for bits, dtype in ((0x7ff0000000000001, "f8"), (0xfff8000000000000, "f8"), (0x7f800001, "f4"), (0xffc00000, "f4"), (0x7c01, "f2"), (0xfe00, "f2")):
    a = np.array([bits], "u" + dtype[1:]).view(dtype)
    assert dump([a, a[0]]) == b"[[null],null]"
""",
}


@pytest.mark.parametrize("name", CASES)
def test_dumps_numpy_hostile(name):
    if needs.FREE_THREADED and name == "data_type_replaced_by_the_collector":
        pytest.skip("a thread makes 512 new containers before the collector can start, and a call here makes only a few")
    run(TOOLS + CASES[name])


def test_other_threads_use_the_array():
    """What programs do with arrays that several threads share: write to them, replace them, let go of them. The output has
    the shape that the array had. An element that is written meanwhile can be a mixture of the bytes from before and after."""
    run(TOOLS + """
import random
warnings.simplefilter("ignore")
sys.setswitchinterval(1e-5)
SHAPES = [(6000,), (60, 100), (20, 30, 10), (3,)]
TYPES = ["i8", "f8", "i4", "f4", "u1", "bool", "M8[s]"]
def new(r): return np.full(r.choice(SHAPES), r.randrange(2)).astype(r.choice(TYPES))
shared = [new(random.Random(i)) for i in range(12)]
failures, written, refused, stop = [], [0], [0], False
def flat(x):
    while type(x) is list and x and type(x[0]) is list: x = [z for y in x for z in y]
    return x
def shape(x): return (len(x), *shape(x[0])) if type(x) is list else ()
def write(r):
    a = r.choice(shared)
    for doc in (a, [a, 1], {"a": a}):
        out = json.loads(dump(doc, option=r.choice((0, OPT_INDENT_2))))
        out = out if doc is a else out[0] if type(doc) is list else out["a"]
        assert shape(out) == a.shape, (shape(out), a.shape)
        kinds = {type(v) for v in flat(out)}
        assert len(kinds) == 1 and (a.itemsize > 1 or set(flat(out)) <= {0, 1}), (a.dtype, set(flat(out)))
    written[0] += 1
def views(r):   # which go at once, and with them maybe the last reference to the memory
    a = np.arange(5000)
    lists = [a[10:4000].reshape(-1, 10), a[:7]]
    del a
    assert dump(lists[1]) == b"[0,1,2,3,4,5,6]"
    assert dump(lists).startswith(b"[[[10,11,")
def change(r):
    a = r.choice(shared)
    k = r.randrange(4)
    if k == 0: a[...] = r.randrange(2)
    elif k == 1: a[..., 1:] = a[..., :-1].copy()
    elif k == 2: np.copyto(a, a[..., ::-1].copy())
    else:
        try: a.resize(7)            # NumPy sees that others use it
        except ValueError: refused[0] += 1
def replace(r):
    shared[r.randrange(len(shared))] = new(r)
    time.sleep(0.0005)
def loop(f, i):
    r = random.Random(i)
    try:
        while not stop: f(r)
    except BaseException as e: failures.append(repr(e)[:300])
threads = [threading.Thread(target=loop, args=v) for v in zip((write, write, write, views, change, change, replace), range(7))]
for t in threads: t.start()
end = time.monotonic() + 2
while not failures and (time.monotonic() < end or not (written[0] > 20 and refused[0])) and time.monotonic() < end + 60: time.sleep(0.05)
stop = True
for t in threads: t.join()
assert not failures, failures
assert written[0] > 20 and refused[0], (written, refused)
""")


@pytest.mark.skipif(not needs.FREE_THREADED, reason="with the GIL, no array is exported")
def test_exports_end():
    """The export goes with the call. The collector never sees what holds it, so other threads cannot find that either."""
    run(TOOLS + """
class Y: pass
arrays = [np.arange(3000), np.zeros(3000, "M8[s]"), np.arange(6)[::2], np.zeros((), "i8"), np.zeros(2, ">i8"), np.zeros(1, "M8[ps]"), np.zeros(1, "m8[s]")]
seen = []
def look(o):
    seen.append([x for x in gc.get_objects() if type(x).__name__ == "PyCapsule" and "NULL" in repr(x)])
    return 1
before = [sys.getrefcount(a) for a in arrays]
look(None)
for a in arrays:
    for kw in ({}, {"default": look}):
        for _ in range(3):
            try: dump([a, Y()] if kw else a, **kw)
            except JSONEncodeError: pass
del a
assert [sys.getrefcount(a) for a in arrays] == before
assert len(seen) > 20 and all(len(s) == len(seen[0]) for s in seen)
a = np.arange(3000); dump(a); a.resize(5, refcheck=False); assert dump(a) == b"[0,1,2,3,4]"
""")


@pytest.mark.parametrize("version", ['"2.4.1"', '"2.3.5"', "None", "2.5", "gone"])
def test_numpy_without_a_lock(version):
    """Older versions of NumPy do not lock an array that they export, so without the GIL it goes to `default`."""
    change = 'del sys.modules["numpy"]' if version == "gone" else f"np.__version__ = {version}"
    run(TOOLS + f"""
{change}
arrays = [np.arange(3), np.arange(4)[::2], np.zeros(2, "M8[s]"), np.zeros(0)]
if {needs.FREE_THREADED}:
    assert [message(a) for a in arrays] == [NOT + "numpy.ndarray"] * 4
    assert dump(arrays, default=lambda a: a.tolist() if a.dtype.kind != "M" else "d") == b'[[0,1,2],[0,2],"d",[]]'
else:
    assert dump(arrays[0]) == b"[0,1,2]"
assert dump([np.int64(5), np.float32(0.5), np.datetime64(0, "s")]) == b'[5,0.5,"1970-01-01T00:00:00"]'
""")


def test_allocation_failures(tmp_path):
    """Memory runs out at each point of the first calls that see NumPy's types, and of later ones."""
    library = needs.library(needs.ROOT / "fuzz" / "alloc_failures.c", tmp_path)
    run(TOOLS + f"""
lib = ctypes.PyDLL({library!r})
lib.oom_call.restype = ctypes.py_object
lib.oom_call.argtypes = [ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_long, ctypes.c_int]
""" + """
warnings.simplefilter("ignore")
docs = [(np.array([1, 2]), b"[1,2]"), (np.array([1]).astype("M8[25s]"), b'["1970-01-01T00:00:25"]'), (np.int64(5), b"5"),
        (np.datetime64(0, "s"), b'"1970-01-01T00:00:00"'), (np.arange(20000), braced.dumps(list(range(20000)))),
        (np.arange(4)[::2], LAYOUT), (np.zeros(1, "M8[ps]"), "unsupported numpy.datetime64 unit: picoseconds")]
docs = [(doc, want, N) for doc, want in docs]
# the output grows while the array, and the type of its elements, are held
moments = np.arange(3000).astype("M8[25s]")
texts = [(datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=25 * i)).isoformat() for i in range(3000)]
numbers = np.arange(6000).reshape(60, 50, 2)
prices = np.arange(6000).reshape(60, 100) / 8
for option in (N, N | braced.OPT_INDENT_2):
    docs += [(moments, braced.dumps(texts, option=option), option), (numbers, braced.dumps(numbers.tolist(), option=option), option),
             (prices, braced.dumps(prices.tolist(), option=option), option)]
injected = 0
for once in (0, 1):
    for doc, want, option in docs:
        before = sys.getrefcount(doc), sys.getrefcount(doc.dtype), sys.getrefcount(type(doc))
        for k in range(400):
            result, exc, failures = lib.oom_call(braced.dumps, (doc,), {"option": option}, k, once)
            if failures == 0: break
            injected += 1
            assert result == want or isinstance(exc, (MemoryError, JSONEncodeError)), (result, exc)
            del exc, result
        else: raise AssertionError("never ran out of failure points")
        assert (sys.getrefcount(doc), sys.getrefcount(doc.dtype), sys.getrefcount(type(doc))) == before, (doc, before)
        try: assert braced.dumps(doc, option=option) == want
        except JSONEncodeError as e: assert str(e) == want, e
assert injected > 20, injected
""")
