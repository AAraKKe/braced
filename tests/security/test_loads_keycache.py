"""The key and value caches must never substitute one string for another.

If a match of the hash were enough, a colliding key in a later request would yield the earlier
request's key. braced compares bytes on every hit.
Real collisions are impractical to produce for a seeded hash, so these tests build a
variant in which every string hashes to the same slot (and tag).
"""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

import children
import needs
from test_loads_common import SANITIZER, THREAD_SANITIZER, child_env, exact, std_loads

import braced

ROOT = Path(__file__).resolve().parent.parent.parent


def build_variant(name, defines, **extra):
    """Build a variant of the C extension; returns its import path. extra: environment
    variables for the build."""
    if os.environ.get("BRACED_INSTALLED_ONLY"):     # set by tools/test_installed.py
        pytest.skip("tests a rebuilt C module, not the installed one")
    needs.build()
    # Patch releases share a file name suffix but not necessarily struct layouts.
    version = "%d.%d.%d" % sys.version_info[:3]
    worker = os.environ.get("PYTEST_XDIST_WORKER", "")      # they must not build into the same directory
    sanitize = "1" if SANITIZER else "thread" if THREAD_SANITIZER else "0"
    kind = {"1": "-asan", "thread": "-tsan"}.get(sanitize, "")
    out = ROOT / "build" / ("variant-%s-%s%s%s" % (name, version, kind, worker and "-" + worker))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "LD_PRELOAD"))}
    env.update(extra, BRACED_C_DUMPS="1", BRACED_NO_RUST="1", BRACED_DEFINES=defines,
               BRACED_SANITIZE=sanitize)
    p = subprocess.run([sys.executable, "setup.py", "-q", "build_ext", "--build-lib", str(out / "lib"),
                        "--build-temp", str(out / "tmp")], cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-4000:]
    for f in ("__init__.py", "__init__.pyi", "py.typed"):
        (out / "lib" / "braced" / f).write_bytes((ROOT / "src" / "braced" / f).read_bytes())
    return str(out / "lib")


def run_variant(lib, args, **env):
    if args[:2] == ["-m", "pytest"]:
        # Otherwise pytest keeps file descriptor 2, with the report of a sanitizer that ends the process.
        args = [*args, "--capture=sys"]
    p = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=1800,
                       env=child_env(PYTHONPATH=lib, **env))
    return output(p)


def run_code(lib, code, limit=children.LIMIT, native=False, **env):
    """The same for a program that could wait for ever."""
    return output(children.run(code, child_env(PYTHONPATH=lib, **env), limit, ROOT, native))


def output(p):
    # A report begins with what matters, and a traceback ends with it.
    err = p.stderr if len(p.stderr) <= 8000 else p.stderr[:4000] + "\n[...]\n" + p.stderr[-4000:]
    detail = "exit %d\n%s\n%s" % (p.returncode, p.stdout[-4000:], err)     # pytest shortens a tuple
    assert not needs.memory_fault(p.returncode), detail
    assert p.returncode == 0, detail
    return p.stdout


@pytest.fixture(scope="module")
def colliding():
    return build_variant("collide", "BRACED_TEST_HASH=0")


def test_cross_request_key_confusion(colliding):
    run_variant(colliding, ["-c", """
import braced
assert braced.__file__.startswith(%r)
for a, b in (('admin', 'guest'), ('admin', 'admim'), ('admin', 'admin '), ('a', 'b'), ('', 'a'),
             ('x' * 64, 'x' * 63 + 'y'), ('x' * 17, 'x' * 16 + 'y'), ('x' * 16, 'x' * 17),
             ('k' * 40, 'k' * 39), ('é', 'è'), ('ab\\0', 'ab'), ('日本', '日木')):
    import json
    for k in (a, b, a, a, b, b, a):
        doc = json.dumps({k: False}, ensure_ascii=False)
        for d in (doc, json.dumps({k: False})):
            got = braced.loads(d)
            assert list(got) == [k], (a, b, got)
            got = braced.loads(json.dumps([k, k], ensure_ascii=False))
            assert got == [k, k]
""" % str(ROOT)])


def test_whole_suite_with_every_slot_colliding(colliding):
    out = run_variant(colliding, ["-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:faulthandler", "tests/test_loads.py",
                                  "tests/test_loads_differential.py"], BRACED_FUZZ_N="20000")
    assert "passed" in out and "failed" not in out


def test_portable_build():
    """-DBRACED_NO_SIMD, the reference implementation, passes the same tests."""
    lib = build_variant("nosimd", "BRACED_NO_SIMD")
    # In two processes: AddressSanitizer keeps freed memory, and one process for all has too few addresses on 32-bit systems.
    for files in (["tests/test_loads.py", "tests/test_loads_differential.py"],
                  ["tests/test_loads_numbers.py", "tests/security/test_loads_hostile.py"]):
        out = run_variant(lib, ["-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:faulthandler", *files], BRACED_FUZZ_N="20000")
        assert "passed" in out and "failed" not in out


def test_same_key_after_many_others():
    assert braced.loads(b'{"admin":false}') == {"admin": False}
    for i in range(50_000):
        k = "k%d" % i
        assert braced.loads('{"%s":false}' % k) == {k: False}
    assert braced.loads(b'{"admin":false}') == {"admin": False}


def test_keys_survive_eviction():
    """More distinct keys than slots inside one document, nested so that outer keys are
    held while their cache entries are replaced."""
    r = random.Random(11)
    inner = "{" + ",".join('"e%d":"v%d"' % (i, i) for i in range(9000)) + "}"
    doc = '{"outer":{"outer2":[%s,%s]},"tail":{"outer":1}}' % (inner, inner)
    for _ in range(3):
        assert exact(braced.loads(doc)) == exact(std_loads(doc))
    keys = ["%x" % r.getrandbits(r.choice((20, 60, 64, 128, 240, 260))) for _ in range(6000)]
    for _ in range(3):
        r.shuffle(keys)
        doc = "{" + ",".join('"%s":["%s"]' % (k, k[:15]) for k in keys) + "}"
        assert exact(braced.loads(doc)) == exact(std_loads(doc))


def json_object(pairs, ascii):
    return "{" + ",".join(json.dumps(k, ensure_ascii=ascii) + ":" + json.dumps(v) for k, v in pairs) + "}"


def test_objects_with_more_keys_than_slots():
    """From there on, keys are not looked up in the cache."""
    r = random.Random(13)
    special = ["", "é", "é" * 40, 'q"\\', "x" * 63, "x" * 64, "x" * 65, "k1", "k2047", "k2048", "k2049", "\u2028", "\x7f"]
    for n in (2047, 2048, 2049, 2050, 5000):
        keys = ["k%d" % i for i in range(n)]
        pairs = [(k, i) for i, k in enumerate(keys)]
        for ascii in (True, False):
            # the same keys again: the last value counts, and the first position
            doc = json_object(pairs + [(k, "again") for k in special + r.sample(keys, 50)] + pairs[:3], ascii)
            for text in (doc, "[%s,%s,%s]" % (doc, '{"k1":{"k1":1}}', doc)):
                assert exact(braced.loads(text)) == exact(std_loads(text))
    wide = json_object(pairs, True)
    for end in ("", '"', '"a', '"a"', '"a":', '"a\\', '"a\n":1}', '"\\x":1}', '"a":1,}', ',"a":1}', "'a':1}"):
        with pytest.raises(braced.JSONDecodeError) as e:
            braced.loads(wide[:-1] + "," + end)
        with pytest.raises(braced.JSONDecodeError) as short:
            braced.loads('{"k":0,' + end)
        assert (e.value.msg, e.value.pos - len(wide)) == (short.value.msg, short.value.pos - 7)
    # at the longest keys that are cached, with the end of the input near and far
    for n in (1, 63, 64, 65, 66):
        for after in ('"', "\x01", "\\x", '":x', '"', ""):
            for rest in ("", " " * 200):
                end = "k" * n + after + rest
                with pytest.raises(braced.JSONDecodeError) as e:
                    braced.loads(wide[:-1] + ',"' + end)
                with pytest.raises(braced.JSONDecodeError) as short:
                    braced.loads('{"k":0,"' + end)
                assert (e.value.msg, e.value.pos - len(wide)) == (short.value.msg, short.value.pos - 7)


def test_only_the_keys_of_the_object_itself_count():
    """An object inside a large one, or after many items of a list, has few keys and shares them."""
    small = '{"shared_1":{"shared_2":1},"shared_2":[{"shared_1":2}]}'
    many = ",".join('"k%d":%d' % (i, i) for i in range(5000))
    for doc in ("{%s,%s}" % (many, '"a":%s,"b":%s' % (small, small)), "[%s,%s]" % (",".join(map(str, range(9000))), ",".join([small] * 5)),
                '{%s,"in":{%s,"a":%s},"b":%s}' % (many, many, small, small)):
        got = braced.loads(doc)
        assert exact(got) == exact(std_loads(doc))
        inner = got[9000:] if type(got) is list else [got["b"]] * 2 if "in" in got else [got["a"], got["b"]]
        first, second = (next(iter(d)) for d in inner[:2])
        assert first == "shared_1" and first is second


def test_wrong_predictions_are_harmless():
    """Keys that share a prefix with, extend, or truncate the predicted one."""
    ks = ["a", "ab", "abc", "abcdefgh", "abcdefghi", "abcdefghijklmnop", "abcdefghijklmnopq", "abcdefghijklmnopr",
          "abcdefghijklmnopqrstuvwxyzabcdef", "abcdefghijklmnopqrstuvwxyzabcdeg", "", "é", "éa", "x" * 64, "x" * 65]
    r = random.Random(12)
    for _ in range(5000):
        pairs = [(r.choice(ks), i) for i in range(r.randrange(1, 9))]
        doc = "{" + ",".join('"%s":%d' % p for p in pairs) + "}"
        assert list(braced.loads(doc).items()) == list(dict(pairs).items())
    for doc, want in ((r'{"a":1,"b\n":2}', {"a": 1, "b\n": 2}), (r'{"a":1,"b\"c":2}', {"a": 1, 'b"c': 2}),
                      (r'{"a":1,"b\u0000":2}', {"a": 1, "b\0": 2}), (r'{"a":1,"b":2}', {"a": 1, "b": 2})):
        for _ in range(3):
            assert braced.loads(doc) == want
