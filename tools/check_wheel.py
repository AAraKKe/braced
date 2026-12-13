"""Check that wheels contain what is meant to ship: two extension modules, the licenses, and nothing
unexpected, no C `dumps`, one version number, and no path of the machine that built them.

    python tools/check_wheel.py dist/*.whl
"""
import re
import sys
import zipfile


def problems(path):
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    info = next(n for n in files if n.endswith(".dist-info/METADATA"))
    meta = files[info].decode()
    name = re.search(r"^Name: (.+)$", meta, re.M)[1]
    version = re.search(r"^Version: (.+)$", meta, re.M)[1]
    expected = [r"__init__\.pyi?", r"py\.typed", r"_braced\.[^/]+\.(so|pyd)", r"_dumps_rs\.[^/]+\.(so|pyd)"]
    inside = [n for n in files if ".dist-info/" not in n]
    for pattern in expected:
        if not any(re.fullmatch(f"{name}/{pattern}", n) for n in inside):
            yield f"no {pattern}"
    for text in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
        if not any(n.endswith(".dist-info/licenses/" + text) for n in files):
            yield f"no {text} in .dist-info/licenses/"
    for n in inside:
        if not any(re.fullmatch(f"{name}/{p}", n) for p in expected):
            yield f"unexpected file {n}"
    for n, data in files.items():
        if n.endswith((".so", ".pyd")):
            if re.search(rb"/(Users|home|project|work|root)/", data):
                yield f"{n}: contains a path of the build machine"
        if "/_braced." in n:
            if b"dumps(obj, /, default=None" in data:
                yield f"{n}: contains the C dumps"
            if version.encode() + b"\0" not in data:
                yield f"{n}: __version__ is not {version}"
    if re.search(r"linux_(x86_64|aarch64)\.whl$", path) and "manylinux" not in path and "musllinux" not in path:
        yield "not a manylinux or musllinux wheel"


def main():
    bad = False
    for path in sys.argv[1:]:
        found = list(problems(path))
        bad |= bool(found)
        print(path, "ok" if not found else "\n  " + "\n  ".join(found))
    sys.exit(bad or len(sys.argv) == 1)


if __name__ == "__main__":
    main()
