"""Hostile objects for every type that the Rust `dumps` adds to the C one.

The rule under test: whatever Python code runs in the middle of a call (and every kind of call into
Python below can be made to do it), the containers being serialised may be cleared, shrunk or
replaced, and the outcome is correct output or an exception. Same runner as test_dumps_hostile."""

import os
import subprocess
import sys

import pytest

import braced

from test_dumps_hostile import child_env, run

pytestmark = pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="Rust dumps not in use")

SANITIZED = "asan" in child_env().get("DYLD_INSERT_LIBRARIES", "") + os.environ.get("LD_PRELOAD", "")

TOOLS = """
import dataclasses, datetime, enum, json, uuid
from braced import *
assert braced.dumps.__module__ == "braced._dumps_rs"
UTC = datetime.timezone.utc
NOON = datetime.datetime(2020, 1, 2, 12)

# Each trigger returns an object (or key) for which dumps calls `act` while it is serialised.
def t_default(act):
    return X(), {"default": lambda o: act()}
def t_default_raises(act):
    def default(o): act(); raise ValueError
    return X(), {"default": default}
def t_enum(act):
    class E(enum.Enum):
        A = 1
        @property
        def value(self): act(); return ["v", {"k": 1.5}]
    return E.A, {}
def t_enum_raises(act):
    class E(enum.Enum):
        A = 1
        @property
        def value(self): act(); raise ValueError
    return E.A, {}
def t_dataclass_dict(act):
    @dataclasses.dataclass
    class D:
        a: object
        @property
        def __dict__(self): act(); return {"a": [1], "b": "x" * 50}
    return D.__new__(D), {}
def t_dataclass_dict_raises(act):
    @dataclasses.dataclass
    class D:
        __slots__ = ("a",)
        a: object
        @property
        def __dict__(self): act(); raise ValueError
    return D([1]), {}
def t_slots(act):
    @dataclasses.dataclass
    class D:
        a: int
        __slots__ = ("b",)
        @property
        def a(self): act(); return ["a" * 50]
        @a.setter
        def a(self, v): pass
    return D(1), {}
def t_slots_raises(act):
    @dataclasses.dataclass
    class D:
        a: int
        __slots__ = ()
        @property
        def a(self): act(); raise ValueError
        @a.setter
        def a(self, v): pass
    return D(1), {}
def t_field_type(act):
    class Field:
        @property
        def _field_type(self): act(); return dataclasses._FIELD
    class D:
        __slots__ = ("a",)
        __dataclass_fields__ = {"a": Field(), "b": Field()}
    d = D(); d.a = "x" * 50; D.b = 2
    return d, {}
def t_namespace_eq(act):
    class Key:
        def __hash__(self): return hash("__dataclass_fields__")
        def __eq__(self, other): act(); return False
    ns = {Key(): 1}
    return type("C", (), ns)(), {"default": lambda o: "c"}
class TZ(datetime.tzinfo):
    def __init__(self, f): self.f = f
    def utcoffset(self, dt): return self.f()
    def dst(self, dt): return None
def t_utcoffset(act):
    return NOON.replace(tzinfo=TZ(lambda: act() or datetime.timedelta(hours=1))), {}
def t_utcoffset_raises(act):
    def f(): act(); raise ValueError
    return NOON.replace(tzinfo=TZ(f)), {}
def t_utcoffset_none(act):
    return NOON.replace(tzinfo=TZ(lambda: act())), {}
def t_tz_getattr(act):
    class Z(TZ):
        def __getattr__(self, name): act(); raise AttributeError(name)
    return NOON.replace(tzinfo=Z(lambda: datetime.timedelta(0))), {}
def t_normalize(act):
    class Z(TZ):
        def normalize(self, dt): act(); return NOON.replace(tzinfo=UTC)
    return NOON.replace(tzinfo=Z(None)), {}
def t_convert(act):
    class Z(TZ):
        convert = None
    return NOON.replace(tzinfo=Z(lambda: act() or datetime.timedelta(0))), {}
def t_del(act):
    class Dying:
        def __del__(self): act()
    class E(enum.Enum):
        A = 1
        @property
        def value(self):
            d = Dying(); r = ["x"]; r.append(Sub([d])); return r
    class Sub(list): pass
    return E.A, {"default": lambda o: 1}
TRIGGERS = [v for k, v in list(globals().items()) if k.startswith("t_")]

def outcome(root, **kwargs):
    try:
        out = dumps(root, **kwargs)
    except (JSONEncodeError, RuntimeError) as e:
        return e
    json.loads(out)
    return out
def outcome2(f):
    try: return f()
    except (JSONEncodeError, RuntimeError, RecursionError) as e: return e
def fresh(n=40): return ["filler %d" % i * 3 for i in range(n)]
"""

# The end of a case with a list `results` of texts.
SAME_WITHOUT_TABLES = """
# The positions in the table are those of the exported function, so without access to it all is the same.
import os, subprocess, zlib
results = zlib.crc32("".join(results).encode())
if "CHECKSUM" in os.environ: assert results == int(os.environ["CHECKSUM"])
else: subprocess.run([sys.executable, "-c", sys.orig_argv[-1]], check=True, stdout=2,
                     env={**os.environ, "CHECKSUM": str(results), "BRACED_SAFE_OBJECTS": "1"})
"""

CASES = {
    "every_callback_mutates_every_container": """
def mutations(box):
    def clear(): box[0].clear()
    def shrink():
        c = box[0]
        if isinstance(c, list): del c[2:]
        else:
            for k in list(c)[2:]: del c[k]
    def replace():
        c = box[0]
        if isinstance(c, list): c[:] = fresh(len(c))
        else:
            n = len(c); c.clear(); c.update((k, k) for k in fresh(n))
    def grow():
        c = box[0]
        if len(c) > 2000: return
        if isinstance(c, list): c.extend(fresh())
        else: c.update((k + str(len(c)), k) for k in fresh())
    def churn():
        clear(); gc.collect(); box.append([bytearray(48) for _ in range(200)])
    return clear, shrink, replace, grow, churn

@dataclasses.dataclass
class Holder:
    a: object = None
def containers(t):
    f = fresh(6)
    yield [f[0], t, *f[1:]], lambda c: c
    yield [f[0], *f[1:], t], lambda c: c
    yield {"a": f[0], "b": t, **{k: k for k in f}}, lambda c: c
    yield [[[t, f[0]]], f], lambda c: c
    yield {"a": {"b": [t]}, "c": f}, lambda c: c
    yield [(f[0], t, f[1]), f], lambda c: c
    class L(list): pass
    class D(dict): pass
    yield L([f[0], t, *f[1:]]), lambda c: c
    yield D({"a": f[0], "b": t, "c": f}), lambda c: c
    h = Holder(); h.__dict__.update({"a": f[0], "b": t, "c": f, "d": f[1]})
    yield h, lambda c: c.__dict__
    inner = [t, f[0]]
    yield [inner, f[1]], lambda c: inner
    yield [[f[0]], {"a": t}, [t, f[1]], {}, [], *map(list, f)], lambda c: c  # only containers
    yield [[t], f[0], [f[1]], t, *f[2:], {"a": t}, f[1]], lambda c: c  # and others after the first one
    for one in ([{"a": f[0], "b": t, "c": f}], [[f[0], t, f[1]]]):  # lists with one container, of which either changes
        yield {"x": one, "y": f}, lambda c, one=one: one
        yield [one, f], lambda c, one=one: one[0]

count = 0
for trigger in TRIGGERS:
    for option in (0, OPT_INDENT_2, OPT_SORT_KEYS, OPT_NON_STR_KEYS, OPT_SORT_KEYS | OPT_NON_STR_KEYS | OPT_STRICT_INTEGER):
        for m in range(5):
            for i in range(16):
                box = []
                def act():
                    if box: mutations(box)[m]()
                t, kwargs = trigger(act)
                root, part = list(containers(t))[i]
                box.append(part(root))
                del t
                outcome(root, option=option, **kwargs)
                count += 1
assert count == len(TRIGGERS) * 400
""",
    "every_callback_changes_attributes": """
# The dict of an instance shares its keys with other instances, and its values may be stored in the instance.
NAMES = ["a", "b", "c", "d", "_e", "f"]
def changes(o):
    def delete(): delattr(o[0], "a")
    def reorder(): v = o[0].a; delattr(o[0], "a"); o[0].a = v
    def replace_all():
        for n in NAMES: setattr(o[0], n, "new " * 20)
    def same_size(): delattr(o[0], "f"); o[0].z = "z" * 50
    def add(): o[0].more = "more" * 10
    def many():
        for i in range(60): setattr(o[0], "n%d" % i, "n" * 50)
    def other_instances():
        for i in range(40):
            x = o[0].__class__(); setattr(x, "key%d" % i, 1); o.append(x)
    def general(): vars(o[0])[1] = 2; del vars(o[0])[1]
    def new_dict(): o[0].__dict__ = dict.fromkeys(NAMES, "other" * 9)
    def drop_dict(): del o[0].__dict__
    def drop_instance(): o.clear(); gc.collect(); o.append([bytearray(64) for _ in range(300)])
    def drop_and_clear(): d = vars(o[0]); o.clear(); d.clear()
    return (delete, reorder, replace_all, same_size, add, many, other_instances, general, new_dict, drop_dict,
            drop_instance, drop_and_clear)
from sys import getrefcount
count = checked = 0
for trigger in TRIGGERS:
    for option in (0, OPT_INDENT_2, OPT_SORT_KEYS, OPT_NON_STR_KEYS):
        for at in (0, 2, 5):
            for m in range(12):
                for which in range(4):
                    o = []
                    def act():
                        if o and type(o[0]) is cls and "a" in vars(o[0]): changes(o)[m]()
                    t, kwargs = trigger(act)
                    class cls: pass  # new each time: the table for its instances never gets smaller, and can be full
                    if which: dataclasses.dataclass(cls)
                    x = cls()
                    for i, n in enumerate(NAMES): setattr(x, n, t if i == at else n * 30)
                    if at == 2:  # now a new attribute ends the sharing
                        for i in range(40): setattr(cls(), "full%d" % i, 1)
                    if which == 3: vars(x)[1] = 2; del vars(x)[1]  # a dict of its own, which is written with its list
                    root = vars(x) if which == 0 else x if which == 1 else [{"k": [vars(x)]}, x, [x, vars(x)]]
                    o[:] = [x]
                    if which >= 2:  # the first callback runs inside the list with only a dict; all references are given back
                        only, attributes = root[0]["k"], root[0]["k"][0]
                        def references():
                            dicts = getrefcount(attributes) - (vars(x) is attributes)
                            return getrefcount(only), dicts, getrefcount(x) - sum(i is x for i in o)
                        before = references()
                        outcome(root, option=option, **kwargs)
                        if FREE_THREADED and references() != before: gc.collect()  # CPython defers the release of a replaced `__dict__` there
                        assert references() == before, (trigger, option, at, m)
                        checked += 1
                        del only, attributes, references
                    del t, x  # if only the dict is written, the list has the last reference to the instance
                    if which < 2: outcome(root, option=option, **kwargs)
                    count += 1
assert count == len(TRIGGERS) * 4 * 3 * 12 * 4 == checked * 2
""",
    "every_callback_mutates_as_a_key": """
for trigger in TRIGGERS:
    for option in (OPT_NON_STR_KEYS, OPT_NON_STR_KEYS | OPT_SORT_KEYS):
        for action in ("clear", "replace", "pop"):
            def act():
                if action == "clear": root.clear()
                elif action == "pop" and root: root.popitem()
                elif action == "replace":
                    root.clear(); root.update((k, k) for k in fresh(4))
            t, kwargs = trigger(lambda: None)
            root = {}
            t, kwargs = trigger(act)
            try: hash(t)
            except (TypeError, ValueError): continue
            root.update({"first": ["x" * 30], t: ["y" * 30], "last": ["z" * 30]})
            del t
            outcome(root, option=option, **kwargs)
""",
    "results_of_callbacks_may_have_no_other_reference": """
class E(enum.Enum):
    A = 1
    @property
    def value(self): return ["x" * 100, {"k" * 40: "y" * 100}]
assert dumps([E.A]) == b'[["%s",{"%s":"%s"}]]' % (b"x" * 100, b"k" * 40, b"y" * 100)
class K(enum.Enum):
    A = 1
    @property
    def value(self): return "x" * 100 + str(time.time())[:0]
assert dumps({K.A: 1}, option=OPT_NON_STR_KEYS) == b'{"%s":1}' % (b"x" * 100)
@dataclasses.dataclass
class S:
    a: int
    __slots__ = ()
    @property
    def a(self): return ["z" * 100]
    @a.setter
    def a(self, v): pass
assert dumps(S(1)) == b'{"a":["%s"]}' % (b"z" * 100)
""",
    "enum_value": """
class Self(enum.Enum):
    A = 1
    @property
    def value(self): return self
assert str(raises(JSONEncodeError, dumps, Self.A)) == "Recursion limit reached"
assert str(raises(JSONEncodeError, dumps, {Self.A: 1}, option=OPT_NON_STR_KEYS)) == "Recursion limit reached"
class Wrapped(enum.Enum):
    A = 1
    @property
    def value(self): return [self]
assert str(raises(JSONEncodeError, dumps, Wrapped.A)) == "Recursion limit reached"
class Bad(enum.Enum):
    A = 1
    @property
    def value(self): raise KeyError("boom")
for f in (lambda: dumps(Bad.A), lambda: dumps({Bad.A: 1}, option=OPT_NON_STR_KEYS)):
    e = raises(JSONEncodeError, f)
    assert str(e) == "Type is not JSON serializable: Bad" and repr(e.__cause__) == "KeyError('boom')"
class Missing(enum.Enum):
    A = 1
del Missing.A._value_
raises(JSONEncodeError, dumps, Missing.A)
class D(enum.Enum):
    A = X()
assert dumps(D.A, default=lambda o: "x") == b'"x"'
""",
    "utcoffset": """
td = datetime.timedelta
class Delta(td): pass
def off(f): return lambda: dumps([NOON.replace(tzinfo=TZ(f))])
assert off(lambda: td(hours=5, minutes=30))() == b'["2020-01-02T12:00:00+05:30"]'
assert off(lambda: Delta(hours=-5))() == b'["2020-01-02T12:00:00-05:00"]'
for bad in (None, 1, "x", (0, 3600), object()):
    e = raises(JSONEncodeError, off(lambda: bad))
    assert str(e).startswith("datetime's timezone library is not supported"), e
def boom(): raise KeyError("boom")
e = raises(JSONEncodeError, off(boom))
assert str(e).startswith("datetime's timezone library") and repr(e.__cause__) == "KeyError('boom')"
# utcoffset() of the datetime checks the range; tzinfo.utcoffset called directly does not
for far in (td(days=1), td(days=-1), td(days=999999999), td.min):
    raises(JSONEncodeError, off(lambda: far))
class Bare(datetime.tzinfo): pass
raises(JSONEncodeError, dumps, NOON.replace(tzinfo=Bare()))
class N(TZ):
    def normalize(self, dt): return self.r
for r in (None, 5, "x", X(), NOON.date(), NOON):
    z = N(None); z.r = r
    raises(JSONEncodeError, dumps, NOON.replace(tzinfo=z))
""",
    "uuid_int": """
for bad in (None, "x", 1.5, -1, 1 << 128, 1 << 500, True, type("I", (int,), {})(5), X()):
    u = uuid.uuid4(); object.__setattr__(u, "int", bad)
    assert str(raises(JSONEncodeError, dumps, [u])) == "Type is not JSON serializable: UUID"
    u = uuid.uuid4(); bad_key = {u: 1}; object.__setattr__(u, "int", bad)
    raises(JSONEncodeError, dumps, bad_key, option=OPT_NON_STR_KEYS)
u = uuid.uuid4(); object.__delattr__(u, "int")
raises(JSONEncodeError, dumps, u)
for v in (0, 1, 1 << 15, (1 << 30) - 1, 1 << 30, (1 << 120) - 1, 1 << 120, (1 << 128) - 1):
    assert dumps(uuid.UUID(int=v)) == b'"%s"' % str(uuid.UUID(int=v)).encode()
# a hook that mutates the list while the UUID is being read
class Hook:
    def __get__(self, o, t): root.clear(); return 7
    def __set__(self, o, v): pass
old = uuid.UUID.__dict__["int"]
root = [uuid.uuid4(), "x" * 50]
uuid.UUID.int = Hook()
assert dumps(root) == b'["00000000-0000-0000-0000-000000000007"]'
uuid.UUID.int = old
""",
    "dataclass_shapes": """
class D:
    __dataclass_fields__ = 5
d = D(); d.a = 1
assert dumps(d) == b'{"a":1}'
class S:
    __slots__ = ("a",)
    __dataclass_fields__ = 5
raises(JSONEncodeError, dumps, S())
class T:
    __slots__ = ("a",)
    __dataclass_fields__ = {"a": 1}
assert repr(raises(JSONEncodeError, dumps, T()).__cause__).startswith("AttributeError")
class U:
    __slots__ = ("a",)
    __dataclass_fields__ = {1: 1}
assert str(raises(JSONEncodeError, dumps, U())) == "Dict key must be str"
class V:
    __dataclass_fields__ = {}
    __dict__ = 7
assert dumps(V()) == b"{}"
d = D(); d.__dict__[1] = 2
assert str(raises(JSONEncodeError, dumps, d)) == "Dict key must be str"
d = D(); d.__dict__[""] = 2
assert dumps(d) == b'{"":2}'
@dataclasses.dataclass
class Unset:
    __slots__ = ("a",)
    a: int
assert repr(raises(JSONEncodeError, dumps, Unset.__new__(Unset)).__cause__).startswith("AttributeError")
@dataclasses.dataclass
class R:
    r: object = None
r = R(); r.r = r
assert str(raises(JSONEncodeError, dumps, r)) == "Recursion limit reached"
@dataclasses.dataclass
class RS:
    __slots__ = ("r",)
    r: object
r = RS(None); r.r = [r]
assert str(raises(JSONEncodeError, dumps, r)) == "Recursion limit reached"
""",
    "monkeypatched_modules": """
import sys
real = datetime.datetime
class Fake(real): pass
datetime.datetime = Fake
datetime.date = object
dumps([real(2020, 1, 1), 1])
raises(JSONEncodeError, dumps, [Fake(2020, 1, 1)])
datetime.datetime = real
uuid.UUID, keep = 5, uuid.UUID
raises(JSONEncodeError, dumps, X())
sys.modules["enum"] = None
raises(JSONEncodeError, dumps, X())
class M:
    def __getattr__(self, n): raise ValueError
sys.modules["uuid"] = M()
raises(JSONEncodeError, dumps, X())
""",
    "dataclass_changes_while_enum_is_looked_up": """
import sys
class M:
    act = staticmethod(lambda: None)
    def __getattr__(self, n): self.act(); raise AttributeError(n)
Plain = type("Plain", (), {})
def no_fields(): del Data.__dataclass_fields__
def other_class(): d.__class__ = Plain
cases = [(dataclasses.make_dataclass("Data", ["a"], slots=slots), change)
         for slots, change in ((False, no_fields), (False, other_class), (True, no_fields))]
module = sys.modules["enum"] = M()  # from here on, every search for EnumMeta runs __getattr__
for Data, change in cases:
    first, d = Data(1), Data(2)
    def default(o):
        if type(o) is not object: return "default"
        def act(): module.act = lambda: None; change()
        module.act = act
        return "now"
    assert dumps([first, object(), d], default=default) == b'[{"a":1},"now","default"]'
""",
    "str_subclass": """
class S(str):
    def __str__(self): raise ValueError
    def encode(self, *a): raise ValueError
    def __hash__(self): return 1
    def __eq__(self, o): root.clear(); return False
for t in ("", "a", "x" * 100, "\\xe9" * 9, "\\u65e5" * 33, "\\U0001f680a", 'q"\\\\'):
    assert json.loads(dumps([S(t)])) == [t]
    assert json.loads(dumps({S(t): S(t)}, option=OPT_NON_STR_KEYS | OPT_SORT_KEYS)) == {t: t}
root = {}
root = {S("b"): 1, S("a"): 2, "c": 3}
assert dumps(root, option=OPT_NON_STR_KEYS | OPT_SORT_KEYS) == b'{"a":2,"b":1,"c":3}'
assert str(raises(JSONEncodeError, dumps, root)) == "Dict key must be str"
raises(JSONEncodeError, dumps, S("\\ud800"))
raises(JSONEncodeError, dumps, {S("\\ud800"): 1}, option=OPT_NON_STR_KEYS | OPT_SORT_KEYS)
""",
    "int_subclass": """
class I(int):
    def __int__(self): raise ValueError
    def __index__(self): raise ValueError
    def __str__(self): raise ValueError
for v in (0, 1, -1, (1 << 15) - 1, 1 << 15, -(1 << 15), 1 << 29, 1 << 30, (1 << 45) - 1, 1 << 45, (1 << 60) - 1, -(1 << 60), (1 << 63) - 1, -(1 << 63), 1 << 63, (1 << 64) - 1):
    assert dumps([I(v)]) == b"[%d]" % v
    assert dumps({I(v): 0}, option=OPT_NON_STR_KEYS) == b'{"%d":0}' % v
for v in (1 << 64, -(1 << 63) - 1, 1 << 90, 1 << 200):
    assert "64-bit" in str(raises(JSONEncodeError, dumps, I(v)))
    assert "64-bit" in str(raises(JSONEncodeError, dumps, {I(v): 0}, option=OPT_NON_STR_KEYS))
for v in ((1 << 53), -(1 << 53), 1 << 63, 1 << 64):
    assert "53-bit" in str(raises(JSONEncodeError, dumps, I(v), option=OPT_STRICT_INTEGER))
    assert "53-bit" in str(raises(JSONEncodeError, dumps, v, option=OPT_STRICT_INTEGER))
""",
    "container_subclass_overrides": """
class L(list):
    def __len__(self): return 10**9
    def __iter__(self): raise ValueError
    def __getitem__(self, i): raise ValueError
class D(dict):
    def __len__(self): return 10**9
    def __iter__(self): raise ValueError
    def items(self): raise ValueError
    def keys(self): raise ValueError
assert dumps([L([1, "a"]), D({"a": L()})]) == b'[[1,"a"],{"a":[]}]'
assert dumps(D({"b": 1, "a": 2}), option=OPT_SORT_KEYS) == b'{"a":2,"b":1}'
""",
    "error_releases_everything": """
# errors at every depth of a document whose entries have been copied, and no reference may leak
class K(enum.Enum):
    A = 1
leaf = object()
doc = {("k%d" % i): {"z": [leaf, 1], K.A: leaf, 5: {"a": leaf, (1,): 2}} for i in range(5)}
good = {("k%d" % i): {"z": [1, "x"], K.A: 1, 5: {"a": "b"}} for i in range(5)}
opt = OPT_NON_STR_KEYS | OPT_SORT_KEYS
def once():
    raises(JSONEncodeError, dumps, doc, option=opt, default=lambda o: 1)
    raises(JSONEncodeError, dumps, doc, option=opt)
    raises(JSONEncodeError, dumps, {"a": doc}, option=OPT_SORT_KEYS)
    dumps(good, option=opt)
once()
before = sys.getrefcount(leaf), sys.getrefcount(K.A), sys.getrefcount("z")
for _ in range(200): once()
assert (sys.getrefcount(leaf), sys.getrefcount(K.A), sys.getrefcount("z")) == before
""",
    "dict_changes_its_form_while_it_is_written": """
# The entries of a dict are read from its table, which every one of these replaces or rearranges. Either the
# size is another afterwards, or the writing goes on at the same position of the new table.
def other_kind(d): del d["b"]; d[5] = [1]
def deleted_and_added(d): del d["a"]; d["new"] = [1]
def rebuilt(d): items = list(d.items()); d.clear(); junk = [bytearray(64 * i) for i in range(50)]; d.update(items)
def replaced(d): d.clear(); d.update({"x%d" % i: i for i in range(len(KEYS))})
def larger(d): d.update({"x%d" % i: "y" * i for i in range(1000)})
def larger_and_back(d):
    d.update({"x%d" % i: "y" * i for i in range(1000)})
    for i in range(1000): del d["x%d" % i]
def cleared(d): d.clear()
def values_only(d):
    for k in d: d[k] = "new"
class Instance: pass
def makers():
    yield lambda t: {k: t if k == "b" else [k] for k in KEYS}
    def shared(t):
        o = Instance()
        for k in KEYS: setattr(o, k, t if k == "b" else [k])
        return vars(o)
    yield shared
    yield lambda t: (lambda d: (d.pop("zero"), d)[1])({"zero": 1, **{k: t if k == "b" else [k] for k in KEYS}})
    yield lambda t: (lambda d: (d.pop(0), d)[1])({0: 1, **{k: t if k == "b" else [k] for k in KEYS}})  # the other kind
results = []
for n in (2, 3, 5, 6, 11, 30, 200):
    KEYS = [chr(97 + i) if i < 26 else "k%d" % i for i in range(n)]
    for make in makers():
        for act in (other_kind, deleted_and_added, rebuilt, replaced, larger, larger_and_back, cleared, values_only):
            for option in (0, OPT_INDENT_2, OPT_SORT_KEYS, OPT_NON_STR_KEYS):
                d = make(X())
                r = outcome([d, 1], option=option, default=lambda o: act(d))
                results.append(repr(r))
                if option in (OPT_SORT_KEYS, OPT_NON_STR_KEYS):  # these work on a copy
                    assert type(r) is bytes and json.loads(r) == [{k: None if k == "b" else [k] for k in KEYS}, 1]
                elif act in (larger, cleared): assert type(r) is RuntimeError, (act, r)
                elif act is values_only:
                    assert json.loads(r) == [{k: ["a"] if k == "a" else None if k == "b" else "new" for k in KEYS}, 1]
                elif act in (rebuilt, larger_and_back) and make.__name__ != "shared" and n < 200:
                    assert type(r) is bytes and json.loads(r)[0]["a"] == ["a"], (act, r)
                else: assert type(r) in (bytes, JSONEncodeError), (act, r)
            # the same from further inside, where an inner dict is open as well
            d = make({"x": 1, "y": [{"z": X(), "zz": 2}]})
            inner = d["b"]
            r = outcome([d, 1], default=lambda o: (act(d), inner.clear(), act(d)) and None)
            results.append(repr(r))
            assert type(r) in (bytes, JSONEncodeError, RuntimeError)
""" + SAME_WITHOUT_TABLES,
    "keys_that_change_the_dict_when_they_are_compared": """
# While a dict is written, `default` looks something up in it. This runs __hash__ and __eq__ of the keys, which change
# the dict as well, so its table can go away in the middle of both.
class K(str):
    armed = None
    def __hash__(self): self.act(); return 7
    def __eq__(self, other): self.act(); return str.__eq__(self, other)
    def act(self):
        if K.armed:
            act, K.armed = K.armed, None
            act()
def cleared(d): d.clear()
def larger(d): d.update({"x%d" % i: [i] for i in range(300)})
def rebuilt(d): items = list(d.items()); d.clear(); d.update(items)
def replaced(d): d.clear(); d.update({i: "y" * i for i in range(300)})
def popped(d): d.popitem(); d.popitem()
results = []
compared = 0
for first in (0, 1, 3):  # position of the first key that is not a str, which is an error without OPT_NON_STR_KEYS
    for n in (3, 5, 6, 11, 90, 180):
        for act in (cleared, larger, rebuilt, replaced, popped):
            for use in (lambda d, k: d.get(k), lambda d, k: d.pop(k, None), lambda d, k: d.__setitem__(k, 1), lambda d, k: k in d):
                for skip in (0, 1, 2):  # calls of __hash__ and __eq__ before the one that changes the dict
                    for option in (0, OPT_NON_STR_KEYS):
                        d = {(str if i < first else K)("k%d" % i): [str(i)] if i else X() for i in range(n)}
                        def later(calls):
                            def run():
                                global compared
                                if calls: K.armed = later(calls - 1)
                                else: compared += skip > 0; act(d)
                            return run
                        def default(o):
                            K.armed = later(skip)
                            try: use(d, K("k%d" % (n - 1)))
                            except RuntimeError: pass
                            finally: K.armed = None
                        r = outcome([d, 1], default=default, option=option)
                        results.append(repr(r))
                        assert type(r) in (bytes, JSONEncodeError, RuntimeError), r
                        assert type(r) is not bytes or json.loads(r)[1] == 1
assert compared and all(any(t in r for r in results) for t in ("b'", "RuntimeError", "JSONEncodeError"))
""" + SAME_WITHOUT_TABLES,
    "callbacks_under_other_threads": """
stop = False
shared = {"list": list(range(50)), "dict": {str(i): [i] for i in range(50)}}
def mutate():
    while not stop:
        shared["list"].clear(); shared["list"].extend([str(i) * 5 for i in range(50)])
        shared["dict"].clear(); shared["dict"].update({str(i): ["v" * i] for i in range(50)})
class E(enum.Enum):
    A = 1
    @property
    def value(self): time.sleep(0); return "v"
other = threading.Thread(target=mutate, daemon=True)
other.start()
end = time.time() + 2
root = [E.A, shared, E.A, shared["list"], E.A, NOON.replace(tzinfo=TZ(lambda: time.sleep(0) or datetime.timedelta(0)))]
while time.time() < end:
    for i in range(40): shared["list"].append(E.A); shared["dict"]["e%d" % i] = E.A
    outcome(root); outcome(root, option=OPT_SORT_KEYS)
stop = True
other.join()
""",
    "reentrant_through_every_callback": """
for trigger in TRIGGERS:
    inner = []
    t, kwargs = trigger(lambda: inner.append(dumps(["x" * 20000, {"b": 1, "a": 2}], option=OPT_SORT_KEYS)) and None)
    outcome(["y" * 100, t, "z" * 100], **kwargs)
    assert inner and all(len(i) == 20018 for i in inner), trigger
# unbounded
class E(enum.Enum):
    A = 1
    @property
    def value(self): return dumps([E.A])
raises((JSONEncodeError, RecursionError), dumps, E.A)
""",
    "every_open_container_loses_its_parent": """
# dumps takes references to the containers it is inside of only when Python code is about to run
def build(t, depth, shape):
    chain = [[1, t, "gone" * 9]]
    for i in range(1, depth):
        o, after = chain[-1], "after %d" % i
        chain.append([[o, after], {"k": o, "l": after}, (o, after)][shape if shape < 3 else i % 3])
    return chain
for trigger in TRIGGERS:
    for depth in (1, 2, 15, 16, 17, 33, 120):
        for shape in range(4):
            chain = []
            def act():
                if not chain: return
                held = list(reversed(chain)); chain.clear()
                while held:
                    c = held.pop(0)
                    if not isinstance(c, tuple): c.clear()
                    del c
                gc.collect(); junk = [bytearray(56) for _ in range(300)]
            t, kwargs = trigger(act)
            chain += build(t, depth, shape)
            root = chain[-1]
            del t
            outcome(root, **kwargs)
            assert not chain
# the list, the dict in it and the value lose their last references from outside at once
for trigger in TRIGGERS:
    for outer in range(3):
        root = []
        def act():
            root.clear(); gc.collect(); junk = [bytearray(56) for _ in range(300)]
        t, kwargs = trigger(act)
        root.append([{"a": t, "b": "x" * 50}] if outer == 0 else [{"b": [{"a": t}], "c": "x" * 50}] if outer == 1
                    else {"b": [{"a": "x" * 50, "c": t, "d": [1]}]})
        del t
        outcome(root, **kwargs)
        assert not root
# one list open many times at once
def default(o):
    calls.append(1)
    if len(calls) < 100: return root
    root.clear()
root, calls = [X(), "gone"], []
assert dumps(root, default=default) == b"[" * 100 + b"null" + b"]" * 100
# the same for every key and value of a large document, which needs no Python code at all
for n, size in ((5, 10), (60, 10), (60, 2000), (400, 10), (400, 2000), (3, 100000)):
    keys = ["key %d" % i for i in range(n)]; vals = [["v %d" % i, {"x" * size: (1, "y")}] for i in range(n)]
    every = keys + vals + [v[0] for v in vals] + [v[1] for v in vals]
    docs = dict(zip(keys, vals)), {"a": dict(zip(keys, vals)), "b": vals}, vals, [[vals], vals], {i: v for i, v in enumerate(vals)}
    before = [sys.getrefcount(o) for o in every]
    for doc in docs:
        for option in (0, OPT_SORT_KEYS, OPT_NON_STR_KEYS, OPT_SORT_KEYS | OPT_NON_STR_KEYS, OPT_INDENT_2):
            outcome(doc, option=option)
            assert [sys.getrefcount(o) for o in every] == before, (n, size, option)
# counts are exact afterwards, whether or not Python code ran
inner = ["x"]; mid = {"a": inner, "b": (inner, [inner])}; root = [mid, inner, mid]
before = [sys.getrefcount(o) for o in (inner, mid, root)]
for tail in ([], [X()], [1 << 70]):
    for option in (0, OPT_SORT_KEYS, OPT_INDENT_2):
        outcome(root + tail, option=option, default=lambda o: root)
        outcome(root + tail, option=option)
assert [sys.getrefcount(o) for o in (inner, mid, root)] == before
""",
    "reference_counts_are_exact_for_random_documents": """
import random
class E(enum.Enum):
    A = "member" * 9
    B = 7
class L(list): pass
class D(dict): pass
class S(str): pass
@dataclasses.dataclass
class C:
    a: object
    _p: object = None
@dataclasses.dataclass
class CS:
    __slots__ = ("a",)
    a: object
def leaf(r):
    return r.choice([
        lambda: "s" * r.choice((0, 3, 17, 300, 9000)), lambda: r.choice(("\xe9", "\u65e5", "\U0001f680")) * r.randrange(1, 40), lambda: r.random(), lambda: r.getrandbits(62),
        lambda: None, lambda: uuid.UUID(int=r.getrandbits(128)), lambda: NOON.replace(tzinfo=TZ(lambda: datetime.timedelta(hours=1))),
        lambda: NOON, lambda: E.A, lambda: S("sub" * 5), lambda: Fragment(b"[0]"), X, lambda: NOON.replace(tzinfo=TZ(lambda: 5))])()
def key(r):
    k = r.choice("kkk\xe9") + "%d" % r.randrange(1000) * r.choice((1, 1, 9))
    return k if r.random() < 0.97 else r.choice((5, None, 1.5, E.A, E.B, NOON, S(k), (1, 2)))
def node(r, depth, pool):
    if pool and r.random() < 0.15: return r.choice(pool)  # shared, and so possibly open twice
    if depth == 0 or r.random() < 0.3: o = leaf(r) if r.random() < 0.9 else r.choice((L, D, list, dict, tuple))()
    else:
        n = r.choice((1, 2, 3, 8, 40))
        kids = [node(r, depth - 1 if i < 4 else 0, pool) for i in range(n)]
        o = r.choice([lambda: kids, lambda: tuple(kids), lambda: L(kids), lambda: {key(r): v for v in kids},
                      lambda: {"k%d" % i: v for i, v in enumerate(kids)}, lambda: D((key(r), v) for v in kids),
                      lambda: C(kids[0]), lambda: CS(kids[0])])()
    pool.append(o)
    return o
def children(o):
    if isinstance(o, dict): return [*o.keys(), *o.values()]
    if isinstance(o, (list, tuple)): return list(o)
    if isinstance(o, C): return [o.a, o.__dict__]
    if isinstance(o, CS): return [o.a]
    return []
def every(root):
    seen, todo = {}, [root]
    while todo:
        o = todo.pop()
        if id(o) not in seen: seen[id(o)] = o; todo += children(o)
    # Before 3.12 these are counted, and used by everything in the process. That includes the names
    # of the dataclass fields: CPython's method cache holds a reference to any name looked up.
    return [o for o in seen.values() if o is not None and type(o) is not int and not (type(o) is str and o in ("a", "_p"))]
def text(r): return str(r) if isinstance(r, Exception) else r  # an exception refers to the frames, and they to everything
failures = successes = 0
end = time.monotonic() + SECONDS
seed = 0
while seed < 300 or time.monotonic() < end:
    r = random.Random(seed); seed += 1
    root = node(r, r.choice((1, 2, 4, 6)), [])
    objs = every(root)
    result = r.choice((None, "x", root, ["r"], [root]))
    for option in r.sample((0, OPT_SORT_KEYS, OPT_NON_STR_KEYS, OPT_INDENT_2, OPT_SORT_KEYS | OPT_NON_STR_KEYS, OPT_PASSTHROUGH_SUBCLASS, OPT_STRICT_INTEGER), 3):
        for kwargs in ({}, {"default": lambda o: result}):
            before = list(map(sys.getrefcount, objs))
            plain = text(outcome(root, option=option, **kwargs))
            failed = type(plain) is str
            failures += failed; successes += not failed
            assert list(map(sys.getrefcount, objs)) == before, (seed - 1, option, kwargs)
            for _ in range(2):  # stores the UTF-8 forms, then uses them
                assert text(outcome(root, option=option | OPT_CACHE_UTF8, **kwargs)) == plain, (seed - 1, option, kwargs)
                assert list(map(sys.getrefcount, objs)) == before, (seed - 1, option, kwargs)
    result = None
assert successes > 100 and failures > 100, (successes, failures)
""".replace("SECONDS", os.environ.get("BRACED_FUZZ_SECONDS", "2")),
    "a_dict_that_changes_size_is_an_error": """
def grow(d): d["new"] = 1
def shrink(d): del d["c"]
def replace(d): d["c"] = "replaced"
for trigger in (t_default, t_enum, t_dataclass_dict, t_utcoffset, t_slots):
    for change in (grow, shrink, replace, dict.clear):
        for where in (lambda d: d, lambda d: [d], lambda d: {"x": (d,)}):
            t, kwargs = trigger(lambda: change(d))
            d = {"a": 1, "b": t, "c": "x" * 50}
            r = outcome(where(d), **kwargs)
            if change is replace: assert b"replaced" in r
            else: assert type(r) is RuntimeError and str(r) == "dictionary changed size during iteration", r
            # with sorting all entries are copied first
            t, kwargs = trigger(lambda: change(d))
            d = {"a": 1, "b": t, "c": "x" * 50}
            assert b"x" * 50 in outcome(where(d), option=OPT_SORT_KEYS, **kwargs)
""",
    "a_list_that_grows_is_cut": """
# At its first length, whether the new items fit in the old storage or move it. The second half grows
# with every item, so without the cut it would not end.
class S(list): pass
for trigger in (t_default, t_enum, t_dataclass_dict, t_utcoffset, t_slots):
    for kind in (list, S):
        for option in (0, OPT_SORT_KEYS, OPT_NON_STR_KEYS, OPT_INDENT_2, OPT_CACHE_UTF8):
            for more in (1, 1000):
                t, kwargs = trigger(lambda: l.extend(["new"] * more))
                l = kind([1, t, "last"])
                r = outcome([l, "after"], option=option, **kwargs)
                assert b"last" in r and b"new" not in r and b"after" in r, (trigger, kind, option, more, r)
                assert len(l) == 3 + more or len(l) == 3 + 2 * more, len(l)
class Unknown: pass
for kind in (list, S):
    for option in (0, OPT_SORT_KEYS):
        def default(o):
            if len(l) < 5000: l.append(Unknown())
            return 7
        l = kind([Unknown(), Unknown(), Unknown()])
        assert dumps(l, default=default, option=option) == b"[7,7,7]"
        assert len(l) == 6
""",
    "strings_that_go_away_after_their_utf8_form_was_stored": """
# The string is the last thing that the callback's container has, and the callback is in between.
for text in ("\xe9" * 50, "\u65e5" * 50, "\U0001f680" * 50):
    new = lambda: "".join(list(text))
    for trigger in (t_default, t_enum, t_dataclass_dict, t_utcoffset, t_slots, t_del):
        for build in (lambda t: [new(), t, new(), new()], lambda t: {new(): new(), "t": t, new() + "x": new()}):
            for option in (OPT_CACHE_UTF8, OPT_CACHE_UTF8 | OPT_SORT_KEYS):
                box = []
                t, kwargs = trigger(lambda: box[0].clear())
                box.append(build(t)); del t
                outcome([box[0], new()], option=option, **kwargs)
""",
    "utf8_forms_are_stored_at_the_end": """
# Many strings wait until the document is finished. Each has to survive its container until then, and
# to get its reference back whether the call succeeds or fails, also with another call in between.
import sys
for count in (1, 255, 256, 257, 3000):
    for option in (OPT_CACHE_UTF8, OPT_CACHE_UTF8 | OPT_SORT_KEYS, OPT_CACHE_UTF8 | OPT_INDENT_2):
        for fails in (False, True):
            strings = ["\u65e5" * (i % 40 + 1) + str(i) for i in range(count)]
            before = list(map(sys.getrefcount, strings))
            class Unknown: pass
            def default(o):
                d.clear(); l.clear()            # only the writer holds them now, but for `strings`
                dumps([strings, {s: s for s in strings}], option=option)
                if fails: raise ValueError
                return "\xe9"
            l = list(strings); d = {s: s for s in strings}
            r = outcome([l, d, strings[0], Unknown(), strings], default=default, option=option)
            assert (type(r) is JSONEncodeError) if fails else (r.count(strings[-1].encode()) >= 3), r
            del l, d, r     # an exception refers to the frames, and one of them has the document
            assert list(map(sys.getrefcount, strings)) == before, (count, option, fails)
            # strings that nothing else refers to
            l = ["".join(["\xfc", s]) for s in strings]
            outcome([l, Unknown()], default=lambda o: l.clear(), option=option)
# one with surrogates, after and before others, is an error, and is not given a form
for doc in (["\xe9", "\\ud800", "\xe9"], {"\xe9": 1, "\\ud800": 2}, {"a": "\\ud800\u65e5"}):
    for option in (OPT_CACHE_UTF8, OPT_CACHE_UTF8 | OPT_SORT_KEYS):
        for _ in range(2): assert type(outcome(doc, option=option)) is JSONEncodeError
""",
    "deepest_documents_on_any_stack": """
# Correct output or RecursionError, however small the stack of the thread. If this is broken after
# all, the signal handler needs a stack of its own, or macOS writes a crash report.
import ctypes
libc = None if sys.platform == "win32" else ctypes.CDLL(None)
def alternate_stack(): pass
if sys.platform == "darwin" and not SANITIZED:
    class Action(ctypes.Structure): _fields_ = [("f", ctypes.c_void_p), ("mask", ctypes.c_uint32), ("flags", ctypes.c_int)]
    class Stack(ctypes.Structure): _fields_ = [("sp", ctypes.c_void_p), ("size", ctypes.c_size_t), ("flags", ctypes.c_int)]
    for s in (4, 10, 11): libc.sigaction(s, ctypes.byref(Action(ctypes.cast(libc._exit, ctypes.c_void_p).value, 0, 1)), None)
    keep = []
    def alternate_stack():
        keep.append(ctypes.create_string_buffer(65536))
        assert libc.sigaltstack(ctypes.byref(Stack(ctypes.addressof(keep[-1]), 65536, 0)), None) == 0
class L(list): pass
@dataclasses.dataclass
class C: a: object
class Again: pass
class Instance:
    def __init__(self, d): self.k = d
CACHE = OPT_CACHE_UTF8
shapes = [(lambda d: [d], 0), (lambda d: (d,), 0), (lambda d: {"k": d}, 0), (lambda d: {"k": d}, OPT_SORT_KEYS | OPT_INDENT_2),
          (lambda d: {5: d}, OPT_NON_STR_KEYS), (lambda d: L([d]), 0), (C, 0), (lambda d: {"\u65e5": d}, CACHE),
          (lambda d: [{"k": d}], 0), (lambda d: [vars(Instance(d))], 0)]  # these two add two levels
docs = []
for make, option in shapes:
    for leaf in (["leaf", 1.5, 2**63, NOON, uuid.UUID(int=0)], [Again()]):
        d = leaf
        for _ in range(253 // (2 if type(make(0)) is list and type(make(0)[0]) is dict else 1)): d = make(d)
        docs.append((d, option, leaf))
done = {True: 0, False: 0}
def work(d, option):
    alternate_stack()
    def default(o): return dumps(d, default, option)
    try: ok = len(dumps(d, default, option)) > 500
    except (RecursionError, JSONEncodeError): ok = False
    done[ok] += 1
def usable(size):   # are exceptions possible at all? With musl, the smallest sizes may be too small
    good, hook = [], threading.excepthook
    def f():
        try: raise ValueError
        except (KeyError, ValueError): good.append(1)
    threading.excepthook = lambda args: None
    try: stacks.run(size, f)
    except ValueError: raise            # this size is not allowed
    except BaseException: pass          # f could not even catch its own exception
    finally: threading.excepthook = hook
    return bool(good)
sizes = [*range(32, 400, 12), 512, 1024, 0]     # 0: Python's default
default_is_roomy = True
def look():     # with musl, threads have 128 KiB before Python 3.14
    global default_is_roomy
    attr, addr, size = ctypes.create_string_buffer(128), ctypes.c_void_p(), ctypes.c_size_t()
    libc.pthread_self.restype = ctypes.c_ulong
    assert libc.pthread_getattr_np(ctypes.c_ulong(libc.pthread_self()), attr) == 0
    libc.pthread_attr_getstack(attr, ctypes.byref(addr), ctypes.byref(size))
    default_is_roomy = size.value >= ROOMY << 10
if sys.platform == "linux":
    t = threading.Thread(target=look); t.start(); t.join()
tried = 0
for size in sizes:
    try: ok = usable(size << 10)
    except ValueError: continue     # since 3.14 the minimum is higher
    if size and size < 128 and not ok: continue
    tried += 1
    for d, option, leaf in docs:
        before = done[True]
        stacks.run(size << 10, work, d, option)
        if (size >= ROOMY or size == 0 and default_is_roomy) and type(leaf[0]) is str: assert done[True] == before + 1, (size, option)
assert sum(done.values()) == tried * len(docs), done  # every thread came back
assert done[True] > 100 and done[False] > 100, done
""".replace("ROOMY", "1024" if SANITIZED else "400").replace("SANITIZED", str(SANITIZED)),
    "unbounded_reentrancy_with_a_raised_recursion_limit": """
# Before 3.14 only the check of the stack itself stands between this and the end of the stack.
sys.setrecursionlimit(10**6)
class Again: pass
def nest(make, n):
    d = Again()
    for _ in range(n): d = make(d)
    return d
def work(d, option):
    depth = [0, 0]
    def default(o):
        depth[0] += 1; depth[1] = max(depth)
        try: return dumps(d, default, option)
        finally: depth[0] -= 1
    try: dumps(d, default, option)
    except (RecursionError, JSONEncodeError): reached.append(depth[1])
for size in (0, 256, 1024):
    reached = []
    for n in (0, 1, 14, 15, 16, 100, 250):
        for make, option in ((lambda d: [d], 0), (lambda d: {"k": d}, 0), (lambda d: {"k": d}, OPT_SORT_KEYS)):
            stacks.run(size << 10, work, nest(make, n), option)
    assert len(reached) == 21, (size, reached)      # an exception each time
work(nest(lambda d: [d], 250), 0)                   # and on the main thread
assert len(reached) == 22
""",
    "the_collector_runs_while_the_recursion_check_fails": """
# Before 3.12 the exception of a failed recursion check is made at once, and making it can start the garbage collector.
# Its callbacks, and the finalizers they cause, take the containers that are open away from their parents. Each of
# these holds an object that records when it dies. Inside the callback only the container that the failed check was
# for and those in it may die: the containers above it are open, and dumps has a reference to each.
# The document comes from `default`, which arms the callback, so that nothing before can start it. The call is made
# while another exception is handled: then the new one is made at once, not when it is next looked at.
import gc, re
class Canary(int):      # written without Python code
    def __del__(self): deaths.append((inside[0], int(self)))
class Unlinks:
    def __del__(self): unlink()
def build(n):
    inner = [1, Canary(n - 1)]
    path = [inner]
    for i in range(1, n):
        inner = [inner, Canary(n - 1 - i)] if i % 2 else {"k": inner, "c": Canary(n - 1 - i)}
        path.append(inner)
    path.reverse()      # from the root
    return path
def unlink():
    held = path[:]; path.clear()
    for c in held:
        if isinstance(c, list): c[0] = None
        else: c["k"] = None
    while held: held.pop(0)     # the last reference from outside, from the root inwards
def callback(phase, info):
    # Only the first collection after `default` returned; later ones may come after dumps has let go of everything.
    if phase != "start" or not armed or not path or sys.getrefcount(path[0]) < 3: return   # dumps holds the root
    how = armed.pop()
    inside[0] = True
    try:
        if how == "callback": unlink()
        else: box.clear()       # the finalizer of the object in it does it
    finally: inside[0] = False
deaths, inside, armed, path, box, junk = [], [False], [], [], [], []
gc.callbacks.append(callback)
fired = {}
def attempt(n, how, limit, from_default):
    global path
    path = build(n); root = [path[0]]
    del deaths[:]; box[:] = [Unlinks()]; mode = [how]
    old = sys.getrecursionlimit()
    def default(o):
        if from_default:
            try: sys.setrecursionlimit(limit)
            except RecursionError: pass
        r = root.pop()
        # Objects that the collector counts, and stay: the first one made after this starts a collection.
        junk[:] = [[] for _ in range(50)]
        gc.set_threshold(1)
        armed[:] = mode     # nothing after this can fail its own recursion check
        return r
    if not from_default:
        try: sys.setrecursionlimit(limit)
        except RecursionError: return "too low"
    try:
        try: raise LookupError
        except LookupError:
            gc.set_threshold(10**6)
            out = dumps([X()], default=default)
            armed[:] = []
        assert len(re.findall(rb"\\d+", out)) == n + 1 and json.loads(out), out
        result = "ok"
    except (RecursionError, JSONEncodeError):
        result = "failed"
    finally:
        armed[:] = []; gc.set_threshold(700, 10, 10); sys.setrecursionlimit(old); junk[:] = []
    if not path: fired[result] = fired.get(result, 0) + 1
    path = []; box[:] = []
    # The check is made before the containers of the document with the indices 15, 31, 47 and so on (from the root,
    # which came from `default`). Only the one it failed for and those in it may die.
    died = sorted(i for during, i in deaths if during)
    assert not died or died == list(range(died[0], n)) and died[0] % 16 == 15, (n, how, limit, from_default, died)
    return result
def tries(n, how, from_default):
    base = 2            # the lowest limit that can be set here
    while True:
        try: sys.setrecursionlimit(base); break
        except RecursionError: base += 1
    sys.setrecursionlimit(1000)
    return [attempt(n, how, limit, from_default) for limit in [*range(base, base + 16), 1000]]
# Calling `default` takes a few levels, so the checks of dumps fail only in documents that need more.
for n in (15, 16, 17, 47, 48, 49, 63, 64, 65, 79, 80, 81, 95, 96, 97, 127, 128, 129):
    for how in ("callback", "finalizer"):
        for from_default in (False, True):     # the limit lowered before the call, or from inside it
            r = tries(n, how, from_default)
            assert r[-1] == "ok", (n, how, from_default, r)
gc.callbacks.remove(callback)
if sys.version_info < (3, 12):
    assert fired.get("failed", 0) > 20, fired   # the collector did run inside failed checks
""",
    "arguments_that_go_away": """
# functools.partial passes the contents of its tuple without references of its own.
def forget(p): p.__setstate__((dumps, (), {}, None)); gc.collect(); return fresh()
for trigger in (t_enum, t_dataclass_dict, t_utcoffset, t_slots, t_default):
    for build in (lambda t: t, lambda t: [t, fresh(), t], lambda t: (fresh(), {"k": t}, fresh()), lambda t: {"a": [[t]], "b": fresh()}):
        for option in (OPT_SORT_KEYS, OPT_NON_STR_KEYS, OPT_CACHE_UTF8, int("1") << 24 | 1):
            box = []
            t, kwargs = trigger(lambda: forget(box[0]))
            default = kwargs.get("default") or (lambda o: None)
            box.append(functools.partial(dumps, build(t), lambda o, d=default: d(o), option)); del t, default, kwargs
            outcome2(box[0])
""",
    "circular_through_new_types": """
class L(list): pass
class D(dict): pass
a = L(); a.append(a)
assert str(raises(JSONEncodeError, dumps, a)) == "Recursion limit reached"
b = D(); b["b"] = [b]
assert str(raises(JSONEncodeError, dumps, b)) == "Recursion limit reached"
assert str(raises(JSONEncodeError, dumps, b, option=OPT_SORT_KEYS | OPT_INDENT_2)) == "Recursion limit reached"
""",
}


SLOW = ("callbacks_under_other_threads",)


@pytest.mark.parametrize("name", [pytest.param(n, marks=pytest.mark.slow) if n in SLOW else n for n in CASES])
def test_hostile(name):
    run(TOOLS + CASES[name])


def test_names_not_imported_yet():
    """uuid.UUID is recognised although the module is imported after braced and the first call."""
    code = """if True:
        import sys, braced
        assert "uuid" not in sys.modules and "dataclasses" not in sys.modules
        class X: pass
        try: braced.dumps(X())
        except braced.JSONEncodeError: pass
        import uuid
        assert braced.dumps(uuid.UUID(int=1)) == b'"00000000-0000-0000-0000-000000000001"'
    """
    p = subprocess.run([sys.executable, "-S", "-c", code], capture_output=True, text=True,
                       env={**child_env(), "PYTHONPATH": os.path.dirname(os.path.dirname(braced.__file__))})
    assert p.returncode == 0, p.stderr
