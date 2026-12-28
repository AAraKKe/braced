"""The fast-object paths of loads (csrc/loads/fastobj.h): which are active, that they can be
switched off, that shapes never confuse keys, and that the garbage collector works exactly as
often, and frees exactly as much, as without them.

BRACED_GC_DOCS raises the number of documents in the collector tests. Set
BRACED_EXPECT_NO_FAST=1 when running the suite on a BRACED_NO_FAST_OBJECTS build.
"""

import gc
import json
import os
import random
import re
import shutil
import subprocess
import sys
import sysconfig
import types
from pathlib import Path

import pytest

import needs
from test_loads_common import FIXTURE_NAMES, FIXTURES, SANITIZER, child_env, exact, std_loads
from test_loads_keycache import build_variant, run_variant

import braced

ACTIVE = braced._braced.fast_objects
OFF = braced._braced.fast_objects_off
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
DEBUG_BUILD = hasattr(sys, "gettotalrefcount")      # of Python, where objects can have other layouts
V = sys.version_info
TESTS = Path(__file__).resolve().parent


def releases_in_header():
    """BR_TESTED_RELEASES in csrc/loads/fastobj.h: minor version -> [(first, last patch number)]."""
    text = (TESTS.parent / "csrc" / "loads" / "fastobj.h").read_text(encoding="utf-8")
    name = "BR_TESTED_FREE_THREADED" if FREE_THREADED else "BR_TESTED_RELEASES"
    body = text.rsplit(f"#define {name} ", 1)[1].split("#", 1)[0]
    if sys.platform in ("win32", "darwin") and not FREE_THREADED:
        body += text.split("#define BR_TESTED_INSTALLERS", 1)[1].split("#else", 1)[0]
    out = {}
    for pair in re.findall(r"\{0x(\w{8}), 0x(\w{8})\}", body):
        first, last = (bytes.fromhex(v) for v in pair)
        assert first[:2] == last[:2] and first[3] == last[3] == 0xF0, pair     # final releases
        out.setdefault(tuple(first[:2]), []).append((first[2], last[2]))
    return out


TESTED = releases_in_header()


def test_every_supported_version_has_releases_in_header():
    assert list(TESTED) == [(3, minor) for minor in range(14 if FREE_THREADED else 11, 16)]


def test_release_of_the_build():
    """Which release the module was built with, and whether that is listed. tools/test_installed.py relies on it."""
    built = braced._braced.built_with
    assert built >> 16 == sys.hexversion >> 16
    if not knows_layouts():
        assert braced._braced.built_with_tested_release is None
        return
    level, micro = built & 0xF0, built >> 8 & 0xFF
    listed = level == 0xF0 and any(first <= micro <= last for first, last in TESTED.get(V[:2], ()))
    assert braced._braced.built_with_tested_release is listed


def is_tested():
    return V.releaselevel == "final" and any(first <= V.micro <= last for first, last in TESTED.get(V[:2], ()))


def supported():
    """What csrc/loads/fastobj.h whitelists. Versions outside it run on the public API."""
    if (sys.maxsize < 2**32 or DEBUG_BUILD or V[:2] < (3, 11) or V[:2] > (3, 15)
            or (V[:2] == (3, 15) and V.releaselevel != "final")):
        return ()
    out = ["list", "dict"]
    if V >= (3, 12) and not (3, 14, 0) <= V[:3] < (3, 14, 5) and not FREE_THREADED:
        out.append("gc")
    return tuple(out)


def knows_layouts():
    """Whether anything depends on the list of releases: on 32-bit systems it is dumps alone."""
    return not (DEBUG_BUILD or os.environ.get("BRACED_EXPECT_NO_FAST"))


def switched_on(name):
    return os.environ.get(name, "0") not in ("", "0")


def child(code, **env):
    path = os.pathsep.join([str(Path(braced.__file__).resolve().parent.parent), str(TESTS)])
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=1800,
                       env=child_env(PYTHONPATH=path, **env))
    assert p.returncode == 0, (p.returncode, p.stdout[-1000:], p.stderr[-4000:])
    return p.stdout.strip()


# ---- switches ----------------------------------------------------------------

NAMES = ("list", "dict", "gc")


def reasons(why):
    """fast_objects_off when everything this version supports is off because of why."""
    return {n: why if n in supported() else "unsupported version" for n in NAMES}


def installed_reasons(why):
    """The same for the imported module, which may have been built on another patch release."""
    out = reasons(why)
    if (3, 14, 0) <= V[:3] < (3, 14, 5) and OFF.get("gc") == why:
        out["gc"] = why     # built for 3.14.5 or later, so the code for it is there
    return out


def test_active_features():
    if os.environ.get("BRACED_EXPECT_NO_FAST"):
        assert (ACTIVE, OFF) == ((), dict.fromkeys(NAMES, "build switch"))
    elif os.environ.get("BRACED_SAFE_OBJECTS", "0") not in ("", "0"):
        assert ACTIVE == ()
        assert OFF == installed_reasons("kill switch")
    elif not is_tested() and os.environ.get("BRACED_UNTESTED_OBJECTS", "0") in ("", "0"):
        assert (ACTIVE, OFF) == ((), installed_reasons("untested version"))
    else:
        assert ACTIVE == supported()
        assert OFF == {n: "unsupported version" for n in NAMES if n not in ACTIVE}
    with pytest.raises(TypeError):
        OFF["list"] = "x"
    # dumps reads dicts with the structure that loads writes them with, and is on and off with it. The counter of
    # Py_EnterRecursiveCall follows the same conditions, on 32-bit systems, too. Without the GIL, dumps never reads it.
    allowed = (knows_layouts() and not FREE_THREADED and not switched_on("BRACED_SAFE_OBJECTS")
               and (is_tested() or V.releaselevel == "final" and switched_on("BRACED_UNTESTED_OBJECTS")))
    assert braced._braced.layouts_allowed is allowed
    if braced.dumps.__module__ == "braced._dumps_rs":
        assert braced._dumps_rs.fast_dicts is ("dict" in ACTIVE)
        assert braced._dumps_rs.fast_recursion is (allowed and V < (3, 12))
        assert braced._dumps_rs.fast_attributes is ("dict" in ACTIVE and sys.version_info >= (3, 13))


SHOW = "import braced; print(braced._braced.fast_objects)"
STATE = ("import json, sys, braced; j = braced._braced; print(json.dumps([j.fast_objects, dict(j.fast_objects_off)]));"
         "d = [{'a': [i], 'b': {'c': i}} for i in range(200)];"
         "assert all(braced.loads(json.dumps(d)) == d for _ in range(5));"
         "r = getattr(braced, '_dumps_rs', None); assert r is None or r.fast_dicts is ('dict' in j.fast_objects);"
         "assert json.loads(braced.dumps(d)) == d")


def state(lib, code=STATE, **env):
    on, off = json.loads(run_variant(lib, ["-c", code], **{"BRACED_SAFE_OBJECTS": "0", "BRACED_UNTESTED_OBJECTS": "0", **env}))
    return tuple(on), off


def allows(lib, **env):
    """What dumps goes by for the layouts that it knows itself, see test_active_features."""
    return state(lib, "import json, braced; print(json.dumps([[braced._braced.layouts_allowed], None]))", **env)[0][0]


def test_wheel_check():
    """What `tools/test_installed.py --wheel` expects, which does not depend on the tests that somebody selects."""
    sys.path.insert(0, str(TESTS.parent / "tools"))
    try: from test_installed import lacking
    finally: del sys.path[0]
    core = lambda *names: types.SimpleNamespace(fast_objects=names)
    dumps = lambda dicts, attributes: types.SimpleNamespace(fast_dicts=dicts, fast_attributes=attributes)
    assert lacking((3, 11), core("list", "dict"), dumps(True, False), False) == []
    for version in ((3, 12), (3, 13), (3, 14), (3, 15), (3, 16)):
        assert lacking(version, core("list", "dict", "gc"), dumps(True, version > (3, 12)), False) == []
        assert lacking(version, core("list", "dict"), dumps(True, True), False) == ["gc"]
        assert "fast_dicts" in lacking(version, core("list", "dict", "gc"), dumps(False, True), False)
    assert lacking((3, 11), core("list", "dict"), dumps(False, False), False) == ["fast_dicts"]
    assert lacking((3, 13), core("list", "dict", "gc"), dumps(True, False), False) == ["fast_attributes"]
    assert lacking((3, 14), core("list", "dict"), dumps(True, True), True) == []
    assert lacking((3, 15), core("list"), dumps(True, False), True) == ["dict", "fast_attributes"]
    if ACTIVE == supported() and "gc" not in OFF and braced.dumps.__module__ == "braced._dumps_rs":
        assert lacking(V[:2], braced._braced, braced._dumps_rs) == []


def test_kill_switch():
    assert child(SHOW, BRACED_SAFE_OBJECTS="1") == "()"
    if braced.dumps.__module__ == "braced._dumps_rs":
        show = "import braced; r = braced._dumps_rs; print(r.fast_dicts, r.fast_attributes, r.fast_recursion)"
        assert child(show, BRACED_SAFE_OBJECTS="1") == "False False False"
    assert child(SHOW, BRACED_SAFE_OBJECTS="0", BRACED_EXPECT_NO_FAST="") == child(SHOW, BRACED_SAFE_OBJECTS="")
    assert child(SHOW, BRACED_SAFE_OBJECTS="1", BRACED_UNTESTED_OBJECTS="1") == "()"


@pytest.mark.skipif(braced.dumps.__module__ != "braced._dumps_rs", reason="about the dumps in Rust")
def test_debug_build_of_python():
    """A wheel can be installed for one as well: its name is the same."""
    show = "import sys; sys.gettotalrefcount = None; import braced; print(braced._braced.layouts_allowed, braced._dumps_rs.fast_recursion)"
    assert child(show, BRACED_SAFE_OBJECTS="0", BRACED_UNTESTED_OBJECTS="1") == "False False"


def hexv(major, minor, micro, level=0xF, serial=0):
    return major << 24 | minor << 16 | micro << 8 | level << 4 | serial


@pytest.mark.skipif(not knows_layouts() or V.releaselevel != "final", reason="this build never goes by the list")
def test_running_version():
    """A build for a tested release that finds itself on another one."""
    defines = "BR_TEST_RUNNING_VERSION=strtoul(getenv(\"BRACED_TEST_VERSION\"),NULL,16)"
    if not is_tested():     # then at least pretend that the headers are
        defines += " BR_TESTED_RELEASES={0x%x,0x%x}" % (sys.hexversion, sys.hexversion)
    lib = build_variant("running", defines)
    first, last = next((r for r in TESTED.get(V[:2], ()) if r[0] <= V.micro <= r[1]), (V.micro, V.micro))
    major, minor = V[:2]

    def at(v, **env):
        return state(lib, BRACED_TEST_VERSION="%x" % v, **env)
    everything = (supported(), {n: "unsupported version" for n in NAMES if n not in supported()})
    nothing = ((), reasons("untested version"))
    trust = {"BRACED_UNTESTED_OBJECTS": "1"}

    def allowed(v, **env):
        return allows(lib, BRACED_TEST_VERSION="%x" % v, **env)
    assert at(sys.hexversion) == at(sys.hexversion, **trust) == everything
    assert allowed(sys.hexversion) is not FREE_THREADED      # never without the GIL
    assert allowed(sys.hexversion, BRACED_SAFE_OBJECTS="1") is False
    assert allowed(hexv(major, minor, last + 1)) is False
    assert allowed(hexv(major, minor, last + 1), **trust) is not FREE_THREADED
    assert allowed(hexv(major, minor, last + 1, 0xC, 1), **trust) is False
    assert allowed(hexv(major, minor + 1, last), **trust) is False
    for v in (hexv(major, minor, last + 1), hexv(major, minor, 99)):
        assert at(v) == nothing
        assert at(v, **trust) == everything
        assert at(v, BRACED_SAFE_OBJECTS="1", **trust) == ((), reasons("kill switch"))
    if first > 0:
        assert at(hexv(major, minor, first - 1)) == nothing
    # Never on a pre-release, whatever its patch number, nor on another minor version.
    for v in (hexv(major, minor, 0, 0xA, 1), hexv(major, minor, 0, 0xB, 3), hexv(major, minor, 0, 0xC, 2),
              hexv(major, minor, last, 0xC, 1), hexv(major, minor, last + 1, 0xC, 1)):
        assert at(v) == at(v, **trust) == nothing
    for v in (hexv(major, minor + 1, last), hexv(major, minor - 1, last), hexv(major + 1, minor, last)):
        assert at(v) == at(v, **trust) == ((), reasons("unsupported version"))


@pytest.mark.skipif(not supported(), reason="no fast objects on this version")
@pytest.mark.skipif(V[:3] < (3, 14, 5) or V[:2] != (3, 14), reason="about 3.14.5 and later")
def test_running_on_the_incremental_collector():
    """Built for 3.14.5+, running on 3.14.0 to 3.14.4, where the collector is another one."""
    lib = build_variant("running", "BR_TEST_RUNNING_VERSION=strtoul(getenv(\"BRACED_TEST_VERSION\"),NULL,16) "
                        "BR_TESTED_RELEASES={0x030E04F0,0x%x}" % sys.hexversion)
    for v, trust in ((0x030E04F0, "0"), (0x030E00F0, "1")):
        assert state(lib, BRACED_TEST_VERSION="%x" % v, BRACED_UNTESTED_OBJECTS=trust) == (("list", "dict"), {"gc": "unsupported version"})


@pytest.mark.skipif(not knows_layouts() or V.releaselevel != "final", reason="this build never goes by the list")
def test_built_for_an_untested_release():
    lib = build_variant("untested", "BR_TESTED_RELEASES={1,2}")
    assert state(lib) == ((), reasons("untested version"))
    built = run_variant(lib, ["-c", "import braced; print(braced._braced.built_with_tested_release)"])
    assert built.strip() == "False"
    assert state(lib, BRACED_UNTESTED_OBJECTS="1")[0] == supported()
    assert (allows(lib), allows(lib, BRACED_UNTESTED_OBJECTS="1")) == (False, not FREE_THREADED)


# ---- layouts that differ from the headers --------------------------------------

def swap(a, b):
    return re.escape(a) + r"(.*?)" + re.escape(b), b + r"\1" + a


def insert(before, what):
    return re.escape(before), what + " " + before


DRIFT = {   # name: (feature, first version, struct, (pattern, replacement))
    "list_insert": ("list", (3, 11), "PyListObject", insert("PyObject **ob_item;", "void *drift;")),
    "list_swap": ("list", (3, 11), "PyListObject", swap("PyObject **ob_item;", "Py_ssize_t allocated;")),
    "dict_insert": ("dict", (3, 11), "PyDictObject", insert("PyDictKeysObject *ma_keys;", "void *drift;")),
    "dict_swap": ("dict", (3, 11), "PyDictObject", swap("PyDictKeysObject *ma_keys;", "PyDictValues *ma_values;")),
    "dict_used": ("dict", (3, 11), "PyDictObject", swap("Py_ssize_t ma_used;", "PyDictKeysObject *ma_keys;")),
    "keys_insert": ("dict", (3, 11), "_dictkeysobject", insert("char dk_indices[];", "uint64_t drift;")),
    "keys_first": ("dict", (3, 11), "_dictkeysobject", insert("uint8_t dk_log2_size;", "uint64_t drift;")),
    "keys_swap": ("dict", (3, 11), "_dictkeysobject", swap("Py_ssize_t dk_usable;", "Py_ssize_t dk_nentries;")),
    "entry_insert": ("dict", (3, 11), "PyDictUnicodeEntry", insert("PyObject *me_value;", "void *drift;")),
    "entry_swap": ("dict", (3, 11), "PyDictUnicodeEntry", swap("PyObject *me_key;", "PyObject *me_value;")),
    "values_insert": ("dict", (3, 13), "_dictvalues", insert("PyObject *values[1];", "uint64_t drift;")),
    "values_swap": ("dict", (3, 13), "_dictvalues", swap("uint8_t capacity;", "uint8_t size;")),
    # (embedded and valid the other way round cannot be told, and does not matter: both are 0 in
    # the values made here, and CPython itself leaves valid undefined when embedded is 0.)
    "values_flags": ("dict", (3, 13), "_dictvalues", swap("uint8_t size;", "uint8_t embedded;")),
    "gc_enabled": ("gc", (3, 12), "_gc_runtime_state", swap("int enabled;", "int debug;")),
    "gc_shifted": ("gc", (3, 12), "_gc_runtime_state", insert("int enabled;", "uint64_t drift[2];")),
    "gc_generations": ("gc", (3, 12), "_gc_runtime_state",
                       insert("struct gc_generation generations[NUM_GENERATIONS];", "struct gc_generation drift;")),
    "gc_count": ("gc", (3, 12), "gc_generation", swap("int threshold;", "int count;")),
    "gc_stride": ("gc", (3, 12), "gc_generation", insert("int threshold;", "uint64_t drift;")),
    "gc_collecting": ("gc", (3, 12), "_gc_runtime_state", insert("int collecting;", "int drift;")),
    "gc_collecting_far": ("gc", (3, 12), "_gc_runtime_state", insert("int collecting;", "void *drift[3];")),
}


def drifted_headers(out, struct, pattern, replacement):
    """A copy of CPython's headers in which one struct is different."""
    shutil.copytree(sysconfig.get_path("include"), out)
    changed = 0
    for f in out.rglob("*.h"):
        text = f.read_text(encoding="utf-8")
        for m in list(re.finditer(r"typedef struct(?: \w+)? \{(?:(?!\n\}).)*\n\} %s;|struct %s \{.*?\n\};" % (struct, struct),
                                  text, re.S)):
            body, n = re.subn(pattern, replacement, m.group(), count=1, flags=re.S)
            if n:
                text = text.replace(m.group(), body)
                f.write_text(text, encoding="utf-8")
                changed += 1
    assert changed == 1, (struct, changed)


@pytest.mark.parametrize("name", DRIFT)
def test_layout_drift_switches_the_feature_off(name, tmp_path):
    """The headers say one thing and the running CPython does another, as if a patch release had
    changed a struct: the self-test must notice, without writing through a wrong offset first."""
    feature, since, struct, change = DRIFT[name]
    if feature not in supported() or V[:2] < since or FREE_THREADED and struct == "_dictvalues":
        pytest.skip("not used on this version")
    include = tmp_path / "include"
    drifted_headers(include, struct, *change)
    # Before the directories that setup.py passes. clang-cl takes more arguments from CL.
    first = {"CL": '"/I%s"' % include} if sys.platform == "win32" else {"CFLAGS": "-I%s" % include}
    lib = build_variant("drift-" + name, "BRACED_DRIFT", **first)
    code = STATE.split(";d = ")[0] if feature == "list" else STATE   # PyList_SET_ITEM is public API
    on, off = state(lib, code, BRACED_UNTESTED_OBJECTS="1")
    assert off[feature] == "self-test failed"
    assert on == tuple(n for n in supported() if n != feature)
    shutil.rmtree(include)      # 10 MB


def test_reimport_keeps_working():
    child("import sys, braced\na = braced._braced.fast_objects\nx = braced.loads('[{\"a\":1}]' )\n"
          "for m in [m for m in sys.modules if m.startswith('braced')]: del sys.modules[m]\n"
          "import braced\nassert braced._braced.fast_objects == a\n"
          "assert braced.loads('[{\"a\":1}]') == x")


QUICK = ["-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:faulthandler", "tests/test_loads.py",
         "tests/test_loads_differential.py", "tests/test_loads_torture.py"]


def test_kill_switch_passes_the_suite():
    lib = str(Path(braced.__file__).resolve().parent.parent)
    assert "passed" in run_variant(lib, QUICK, BRACED_SAFE_OBJECTS="1", BRACED_FUZZ_N="5000")


def test_build_without_fast_objects():
    lib = build_variant("nofast", "BRACED_NO_FAST_OBJECTS")
    assert state(lib) == ((), dict.fromkeys(NAMES, "build switch"))
    assert allows(lib, BRACED_UNTESTED_OBJECTS="1") is False
    built = run_variant(lib, ["-c", "import braced; print(braced._braced.built_with_tested_release)"])
    assert built.strip() == "None"
    assert "passed" in run_variant(lib, QUICK, BRACED_FUZZ_N="5000")


SMALL_TRIE = "BR_SHAPE_NODES=%d BR_SHAPE_MAX_PAUSE=0"   # and never give up on it


@pytest.mark.parametrize("nodes", (2, 9, 64))
def test_trie_that_is_always_full(nodes):
    """Templates are dropped between almost any two parses while dicts still use them."""
    lib = build_variant("nodes%d" % nodes, SMALL_TRIE % nodes)
    assert "passed" in run_variant(lib, QUICK, BRACED_FUZZ_N="5000", BRACED_TORTURE_N="3000")


# ---- shapes ------------------------------------------------------------------

def check(doc, times=4):
    want = exact(std_loads(doc))
    for _ in range(times):      # learns the shape, makes the template, uses it
        assert exact(braced.loads(doc)) == want, doc


def test_every_size():
    for n in list(range(1, 95)) + [127, 128, 129, 171, 172, 400]:
        check(json.dumps([{"s%d_%d" % (n, i): i for i in range(n)}] * 4))


def test_repeated_keys():
    r = random.Random(3)
    for n in (2, 3, 5, 6, 29, 30, 31, 84, 85, 86):
        ks = ["dup%d" % i for i in range(n)]
        check(json.dumps({k: 0 for k in ks}))       # the shape without repetition is known
        for _ in range(8):
            i, j = r.randrange(n), r.randrange(n + 1)
            pairs = [(k, p) for p, k in enumerate(ks[:j] + [ks[i]] + ks[j:])]
            check("{" + ",".join('"%s":[%d]' % p for p in pairs) + "}")
    # The same key in other spellings: escaped, and after an escaped key.
    check(r'[{"a":1,"a":2},{"a":1,"a":2},{"a":1,"b":2,"a":3,"b":4}]')
    check(r'[{"é":1,"é":2},{"é":1,"é":2},{"é":1,"é":2}]')


def test_one_key_apart():
    """Shapes that differ in one byte of one key, its length, or the order."""
    long = "k" * 63
    families = [["a", "b", "c"], ["a", "b", "d"], ["a", "b", "cc"], ["a", "b"], ["b", "a", "c"], ["a", "b", "c", "d"],
                [long + "x", "v"], [long + "y", "v"], [long, "v"], [long + "xy", "v"], ["k" * 16, "v"],
                ["k" * 17, "v"], ["", "v"], ["v", ""], ["nul\\u0000", "v"], ["nul", "v"], ["é", "v"], ["è", "v"]]
    r = random.Random(4)
    for _ in range(300):
        check("[" + ",".join("{" + ",".join('"%s":%d' % (k, i) for i, k in enumerate(r.choice(families))) + "}"
                             for _ in range(8)) + "]", 1)


def test_shape_changes_inside_nested_objects():
    r = random.Random(5)
    ks = ["a", "b", "c", "d"]

    def rec(d):
        return {k: rec(d - 1) if d and r.random() < 0.5 else [rec(d - 1)] * 2 if d and r.random() < 0.4 else d
                for k in r.sample(ks, r.randrange(0, 5))}
    for _ in range(400):
        check(json.dumps([rec(5), rec(5)]), 2)


def test_many_shapes_in_one_document():
    """Runs out of credit and out of nodes; then ordinary documents must still be right."""
    r = random.Random(6)
    for _ in range(4):
        check(json.dumps([{"%x" % r.getrandbits(40): {"%x" % r.getrandbits(40): i} for _ in range(3)}
                          for i in range(2000)]), 1)
        check(json.dumps([{"id": i, "name": "n", "sub": {"x": 1, "y": [2]}} for i in range(50)]), 2)


def test_more_shapes_than_the_trie_holds():
    """In rotation, so that none is seen twice before the trie is emptied: shapes are paused,
    and come back afterwards."""
    docs = [json.dumps({"k%d_%d" % (i, j): [j] for j in range(6)}) for i in range(400)]
    want = [json.loads(d) for d in docs]
    for _ in range(60):
        assert [braced.loads(d) for d in docs] == want
        check('[{"a":1,"b":{"a":2}},{"a":1,"b":{"a":2}}]', 1)


def test_results_do_not_share_state():
    doc = json.dumps([{"a": 1, "b": [1], "c": {"d": 2}}] * 10 + [{"k%d" % i: i for i in range(50)}] * 10)
    braced.loads(doc)
    for _ in range(3):
        x, y = braced.loads(doc), braced.loads(doc)
        for d in x:
            d["new"] = 1
            d.pop("a", None)
            d.pop("k7", None)
            d["b"] = None
        assert y == json.loads(doc) == braced.loads(doc)


def test_dict_outlives_its_template():
    d = braced.loads('[{"keep":1,"me":2},{"keep":1,"me":2},{"keep":1,"me":2}]')
    r = random.Random(7)
    for _ in range(30):                         # several times the node limit
        braced.loads(json.dumps([{"%x" % r.getrandbits(48): 1} for _ in range(150)]))
    assert d == [{"keep": 1, "me": 2}] * 3 and list(d[2]) == ["keep", "me"]
    d[2]["x"] = 3
    assert d[2] == {"keep": 1, "me": 2, "x": 3}


def test_gc_tracking_is_as_usual():
    """A dict without containers is untracked before 3.14; one with containers never is."""
    doc = json.dumps([{"a": 1, "b": "x"}, {"a": 1, "b": [1]}, {"a": 1, "b": {}}, {"a": {"z": 1}, "b": 1}])
    for _ in range(4):
        got = [gc.is_tracked(d) for d in braced.loads(doc)]
    assert got == [gc.is_tracked(d) for d in json.loads(doc)]


def test_lists_are_known_to_the_collector():
    lists = braced.loads(json.dumps([[None] * n for n in [*range(40), 1000]]))
    assert [len(x) for x in lists] == [*range(40), 1000]
    assert all(map(gc.is_tracked, [lists, *lists]))


# ---- garbage collector -------------------------------------------------------

GC_DOCS = int(os.environ.get("BRACED_GC_DOCS", "60"))

COUNTS = r"""
import collections, gc, json, sys
from pathlib import Path
import braced
out = []
for name in NAMES:
    raw = (Path(DATA) / (name + ".json")).read_bytes()
    for window in (0, 20, 10**9):
        gc.collect(); gc.collect()
        a = [s["collections"] for s in gc.get_stats()]
        q = collections.deque()
        for _ in range(DOCS):
            q.append(braced.loads(raw))
            if len(q) > window: q.popleft()
        b = [s["collections"] for s in gc.get_stats()]
        assert all(x == q[0] for x in q)
        q.clear()
        out.append((name, window, [y - x for x, y in zip(a, b)]))
print(json.dumps(out))
"""


@pytest.mark.skipif(FREE_THREADED, reason="the collector also looks at the memory of the process, so the number varies")
def test_same_number_of_collections():
    """Whether results are dropped or kept, every generation is collected exactly as often as
    on the public-API path: no collection is avoided, postponed or added."""
    needs.data()
    code = COUNTS.replace("NAMES", repr(FIXTURE_NAMES)).replace("DATA", repr(str(FIXTURES))).replace("DOCS", str(GC_DOCS))
    fast, safe = json.loads(child(code)), json.loads(child(code, BRACED_SAFE_OBJECTS="1"))
    print(fast)
    assert fast == safe
    assert sum(sum(c) for _, _, c in fast) > 100 * GC_DOCS / 60


CYCLES = r"""
import gc
from pathlib import Path
import memory
import MODULE as m
raw = (Path(DATA) / "canada.json").read_bytes()
for _ in range(DOCS):
    d = m.loads(raw)
    d["self"] = d
    del d
print(memory.peak())
"""


@pytest.mark.slow
@pytest.mark.skipif(SANITIZER is not None, reason="the sanitizer delays every free")
def test_cyclic_garbage_does_not_pile_up():
    """Documents that the caller turns into cyclic garbage are freed as soon as orjson's."""
    needs.module("orjson")
    needs.data()
    code = CYCLES.replace("DATA", repr(str(FIXTURES))).replace("DOCS", str(GC_DOCS))
    ours, theirs = int(child(code.replace("MODULE", "braced"))), int(child(code.replace("MODULE", "orjson")))
    print("peak RSS KB: braced", ours, "orjson", theirs)
    assert ours < 1.1 * theirs


def due(doc):
    """loads(doc) with a threshold that makes a young collection due inside it."""
    gc.collect()
    gc.set_threshold(1, 10**6, 10**6)
    try:
        return braced.loads(doc)
    finally:
        gc.set_threshold(*THRESHOLDS)


THRESHOLDS = gc.get_threshold()
BIG = json.dumps([{"a": [i], "b": {"c": i}} for i in range(500)])


@pytest.mark.skipif("gc" not in ACTIVE, reason="hand-off not active")
def test_new_objects_end_up_in_generation_one():
    x = due(BIG)
    ids = {id(o) for o in gc.get_objects(generation=1)}
    assert id(x) in ids and all(id(d) in ids and id(d["a"]) in ids for d in x)
    assert not {id(o) for o in gc.get_objects(generation=2)} & {id(d) for d in x}


@pytest.mark.skipif("gc" not in ACTIVE, reason="hand-off not active")
@pytest.mark.parametrize("enabled,threshold", ((False, 1), (True, 0), (True, 10**6)))
def test_hand_off_only_when_a_collection_is_due(enabled, threshold):
    gc.collect()
    gc.disable()
    try:
        gc.set_threshold(threshold)
        if enabled:
            gc.enable()
        x = braced.loads(BIG)
        young = {id(o) for o in gc.get_objects(generation=0)}
    finally:
        gc.set_threshold(*THRESHOLDS)
        gc.enable()
    assert id(x) in young and all(id(d) in young for d in x)


def test_cycles_through_results_are_collected():
    gc.collect()
    before = len(gc.get_objects())
    for _ in range(20):
        x = due(BIG)
        x[0]["a"].append(x)
        x[1]["self"] = x[1]
    del x
    gc.collect()
    assert len(gc.get_objects()) - before < 100


def test_no_foreign_objects_become_visible():
    """The bookkeeping object of the hand-off must not show up in the gc module."""
    gc.collect()
    before = {id(o) for o in gc.get_objects()}
    for doc in (BIG, "[1", BIG[:-1], "[" * 3000):
        try:
            due(doc)
        except braced.JSONDecodeError:
            pass
    gc.collect()
    extra = [o for o in gc.get_objects() if id(o) not in before and type(o) is list and not o]
    assert len(extra) < 3, extra


def test_loads_inside_a_collection():
    """gc callbacks and finalizers run while the collector holds its lists."""
    want, got = json.loads(BIG), []

    def callback(phase, info):
        got.append(braced.loads(BIG) == want)

    class F:
        def __init__(self):
            self.me = self

        def __del__(self):
            got.append(braced.loads(BIG) == want)

    gc.callbacks.append(callback)
    try:
        for g in (0, 1, 2):
            F()
            gc.collect(g)
        F()
        gc.set_threshold(1, 2, 2)
        keep = [braced.loads(BIG) for _ in range(10)]
    finally:
        gc.callbacks.remove(callback)
        gc.set_threshold(*THRESHOLDS)
    gc.collect()
    assert len(got) >= 10 and all(got) and all(k == want for k in keep)


REENTRANT = r"""
import gc, json, random
import braced
r = random.Random(1)
docs = [json.dumps([{"%s%d" % (c, i): [i, {"z%d" % i: {}}] for i in range(n)}] * 12) for c in "abcdef" for n in (1, 3, 7, 35)]
want = [json.loads(d) for d in docs]
calls = 0
class F:
    def __init__(self): self.me = self
    def __del__(self):
        global calls
        i = r.randrange(len(docs)); calls += 1
        assert braced.loads(docs[i]) == want[i]
gc.set_threshold(7, 2, 2)
for n in range(3000):
    F()
    i = r.randrange(len(docs))
    assert braced.loads(docs[i]) == want[i]
gc.collect()
assert calls > 2900, calls
"""


@pytest.mark.parametrize("nodes", (9, 64))
def test_finalizers_that_parse_while_the_trie_is_full(nodes):
    """Before 3.12 a collection, hence a finalizer, can start in the middle of a parse. The
    inner parse must not empty the trie the outer one is walking."""
    run_variant(build_variant("nodes%d" % nodes, SMALL_TRIE % nodes), ["-c", REENTRANT])
