"""docs/inventory.md against the source that it describes."""

import shutil
import subprocess
import sys

import needs
import pytest

if not (needs.ROOT / "docs").is_dir():
    pytest.skip("the source distribution has no documentation", allow_module_level=True)


def check(root):
    r = subprocess.run([sys.executable, str(root / "tools" / "inventory.py"), "--check"], stderr=subprocess.PIPE, encoding="utf-8")
    return r.returncode, r.stderr


def test_up_to_date():
    assert check(needs.ROOT) == (0, "")


@pytest.fixture(scope="module")
def copy(tmp_path_factory):
    root = tmp_path_factory.mktemp("inventory")
    ignore = shutil.ignore_patterns("target", "__pycache__")
    for folder in ("csrc", "rust"):
        shutil.copytree(needs.ROOT / folder, root / folder, ignore=ignore)
    for file in ("tools/inventory.py", "docs/inventory.md"):
        (root / file).parent.mkdir()
        shutil.copy(needs.ROOT / file, root / file)
    assert check(root) == (0, "")
    return root


OBJECT, BUILD = "rust/braced-py/src/object.rs", "rust/braced-py/build.rs"
FASTOBJ, PARSER = "csrc/loads/fastobj.c", "csrc/loads/parser.c"


@pytest.mark.parametrize("file, old, new, message", [
    (OBJECT, "// SAFETY: R4.", "// SAFETY: R4, certainly.", "does not match"),
    (OBJECT, "// SAFETY: R4.", "// R4.", "without a SAFETY comment"),
    (OBJECT, "Owned<Any>> {\n        let at = self.settle();", "Owned<Any>> {\n        let at = Settled(PhantomData);", "without `settle`"),
    (OBJECT, "pub enum Exc<", "fn other(gil: &mut Gil) {\n    // SAFETY: none.\n    unsafe { f() }\n}\npub enum Exc<", "'other'"),
    (FASTOBJ, "o->allocated = n;", "o->allocated = n; o->other = n;", "not described ['other']"),
    (PARSER, "? _PyDict_NewPresized(", "? _PyDict_NewUnheardOf(", "_PyDict_NewUnheardOf"),
    (PARSER, "? _PyDict_NewPresized(", "? _Py_UnheardOf(", "_Py_UnheardOf"),
    (FASTOBJ, "DICT_KEYS_UNICODE", "DICT_KEYS_GENERAL", "DICT_KEYS_GENERAL"),
    (PARSER, '#include "', '#define Py_BUILD_CORE 1\n#include "', "internal headers"),
    (BUILD, "dk_nentries)\", 24)", "dk_usable)\", 24)", "does not match"),
    (BUILD, "DICT_KEYS_SPLIT", "DICT_KEYS_OTHER", "DICT_KEYS_OTHER"),
    ("csrc/loads/fastobj.h", "/* 3.15.2, 3.15.3 */", "/* 3.15.2 to 3.15.4 */", "does not match"),
])
def test_differences_are_found(copy, file, old, new, message):
    path = copy / file
    text = path.read_bytes()
    assert old.encode() in text
    path.write_bytes(text.replace(old.encode(), new.encode(), 1))
    try:
        status, error = check(copy)
    finally:
        path.write_bytes(text)
    assert status == 1 and message in error
