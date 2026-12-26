"""Compare, between releases of CPython, the struct layouts that csrc/loads/fastobj.c relies on, as
the C compiler sees them in each release's own headers.

    git clone --filter=blob:none --no-checkout https://github.com/python/cpython /tmp/cpython
    python3.13 tools/cpython_layouts.py /tmp/cpython v3.13.14 v3.13.18 ...

Prints one line per release with a hash of all offsets and sizes; releases of one line are the same.
Use a Python of the same minor version: its pyconfig.h is used for all of them. With a free-threaded
Python, the layouts are those of free-threaded builds. --show prints the numbers. This is no substitute
for running the tests, see BR_TESTED_RELEASES and BR_TESTED_FREE_THREADED.
"""
import hashlib
import io
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from pathlib import Path

PROGRAM = r"""
#define Py_BUILD_CORE_MODULE 1
#include <Python.h>
#include <stddef.h>
#include <stdio.h>
#include "internal/pycore_dict.h"
#include "internal/pycore_gc.h"
#include "internal/pycore_interp.h"
#define F(t, f) printf(#t "." #f " %zu+%zu\n", offsetof(t, f), sizeof(((t *)0)->f))
#define S(t) printf("sizeof " #t " %zu\n", sizeof(t))
#define V(v) printf(#v " %ld\n", (long)(v))
int main(void)
{
    S(PyObject); F(PyObject, ob_type); F(PyVarObject, ob_size);
    S(PyListObject); F(PyListObject, ob_item); F(PyListObject, allocated);
    S(PyDictObject); F(PyDictObject, ma_used); F(PyDictObject, ma_keys); F(PyDictObject, ma_values);
    S(PyDictKeysObject); F(PyDictKeysObject, dk_refcnt); F(PyDictKeysObject, dk_log2_size);
    F(PyDictKeysObject, dk_log2_index_bytes); F(PyDictKeysObject, dk_kind); F(PyDictKeysObject, dk_version);
    F(PyDictKeysObject, dk_usable); F(PyDictKeysObject, dk_nentries); V(offsetof(PyDictKeysObject, dk_indices));
    S(PyDictUnicodeEntry); F(PyDictUnicodeEntry, me_key); F(PyDictUnicodeEntry, me_value);
    V(DICT_KEYS_GENERAL); V(DICT_KEYS_UNICODE); V(DICT_KEYS_SPLIT); V(offsetof(PyDictValues, values));
#if PY_VERSION_HEX >= 0x030D0000
    S(PyDictValues); F(PyDictValues, capacity); F(PyDictValues, size); F(PyDictValues, embedded); F(PyDictValues, valid);
    V(SHARED_KEYS_MAX_SIZE);
#endif
#ifdef Py_GIL_DISABLED
    F(PyDictKeysObject, dk_mutex); F(PyObject, ob_gc_bits); F(PyObject, ob_mutex);
#else /* the feature gc is not used without the GIL */
    S(PyGC_Head); F(PyGC_Head, _gc_next); F(PyGC_Head, _gc_prev); V(_PyGC_PREV_SHIFT); V(_PyGC_PREV_MASK_COLLECTING);
    F(PyInterpreterState, gc); F(struct _gc_runtime_state, enabled); F(struct _gc_runtime_state, collecting);
#if !INCREMENTAL
    F(struct _gc_runtime_state, generations); F(struct gc_generation, head); F(struct gc_generation, threshold); F(struct gc_generation, count);
#endif
#endif
    return 0;
}
"""


def layout(clone, tag, tmp):
    tar = subprocess.run(["git", "-C", clone, "archive", tag, "Include"], check=True, stdout=subprocess.PIPE).stdout
    root = Path(tmp) / tag
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(root, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    (root / "Include" / "pyconfig.h").write_bytes(Path(sysconfig.get_config_h_filename()).read_bytes())
    exe = root / "layout"
    (root / "layout.c").write_text(PROGRAM)
    # 3.14.0 to 3.14.4 have another collector, with which the hand-off is not used.
    headers = "".join(p.read_text() for p in (root / "Include/internal").glob("*.h"))
    incremental = "generations[NUM_GENERATIONS]" not in headers
    subprocess.run(["cc", "-w", "-std=c11", f"-DINCREMENTAL={int(incremental)}", "-I", root / "Include", "-I",
                    root / "Include" / "internal", root / "layout.c", "-o", exe], check=True)
    return subprocess.run([exe], check=True, stdout=subprocess.PIPE, text=True).stdout + f"incremental collector {incremental}\n"


def main():
    args = [a for a in sys.argv[1:] if a != "--show"]
    mine = "v%d.%d." % sys.version_info[:2]
    if len(args) < 2 or not all(t.startswith(mine) for t in args[1:]):
        sys.exit(__doc__)
    groups = {}
    with tempfile.TemporaryDirectory() as tmp:
        for tag in args[1:]:
            groups.setdefault(layout(args[0], tag, tmp), []).append(tag)
    for text, tags in groups.items():
        print(hashlib.sha256(text.encode()).hexdigest()[:12], *tags)
        if "--show" in sys.argv:
            print(text)
    if len(groups) > 1:  # what differs
        for a, b in zip(list(groups), list(groups)[1:]):
            print(f"{groups[a][-1]} -> {groups[b][0]}:", *sorted(set(b.splitlines()) ^ set(a.splitlines())), sep="\n  ")


if __name__ == "__main__":
    main()
