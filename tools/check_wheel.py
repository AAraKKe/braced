"""Check that wheels contain what is meant to ship: two extension modules, the licenses, and nothing
unexpected, no C `dumps`, one version number, no path of the machine that built them, for the
manylinux wheels on x86-64 and AArch64 nothing that glibc 2.17 lacks, and for Windows no libraries
that a computer with Python may not have.

    python tools/check_wheel.py dist/*.whl
"""
import os
import re
import struct
import sys
import zipfile


# vcruntime140.dll comes with Python, the others with Windows.
DLLS = r"python3\d\d\.dll|vcruntime140\.dll|api-ms-win-[\w-]+\.dll|(kernel32|ntdll|bcryptprimitives)\.dll"


def imports(dll):
    """The libraries that a DLL for 64-bit Windows needs. An exception if it is not one."""
    pe, = struct.unpack_from("<I", dll, 0x3C)
    count, optional, magic = struct.unpack_from("<H12xH2xH", dll, pe + 6)
    directories, = struct.unpack_from("<I", dll, pe + 24 + 108)
    if dll[:2] != b"MZ" or dll[pe:pe + 4] != b"PE\0\0" or magic != 0x20B or directories != 16:
        raise ValueError("not a DLL for 64-bit Windows")
    sections = [struct.unpack_from("<4I", dll, pe + 24 + optional + 40 * i + 8) for i in range(count)]

    def at(rva):
        return next(raw + rva - start for _, start, stored, raw in sections if start <= rva < start + stored)
    for directory, entry, name in ((1, 20, 12), (13, 32, 4)):     # imports, delayed imports
        table, = struct.unpack_from("<I", dll, pe + 24 + 112 + 8 * directory)
        while table and (rva := struct.unpack_from("<I", dll, at(table) + name)[0]):
            yield dll[at(rva):].split(b"\0", 1)[0].decode()
            table += entry


def problems(path):
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    info = next(n for n in files if n.endswith(".dist-info/METADATA"))
    meta = files[info].decode().replace("\r\n", "\n")     # as written on Windows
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
            if re.search(rb"/(Users|home|project|work|root)/|[A-Z]:[\\/][\w .-]{2,40}[\\/]", data):
                yield f"{n}: contains a path of the build machine"
        if n.endswith(".pyd"):
            needs = list(imports(data))
            for dll in needs:
                if not re.fullmatch(DLLS, dll, re.I):
                    yield f"{n}: needs {dll}"
            if not any(re.fullmatch(r"python3\d\d\.dll", dll, re.I) for dll in needs):
                yield f"{n}: does not need Python, so its imports were not read correctly"
        if "/_braced." in n:
            if b"dumps(obj, /, default=None" in data:
                yield f"{n}: contains the C dumps"
            if version.encode() + b"\0" not in data:
                yield f"{n}: __version__ is not {version}"
    if re.search(r"linux_(x86_64|aarch64)\.whl$", path) and "manylinux" not in path and "musllinux" not in path:
        yield "not a manylinux or musllinux wheel"
    # Built on glibc 2.28, but only with symbols that glibc 2.17 has, so that pip installs it there too.
    name = os.path.basename(path)
    if re.search(r"manylinux.*_(x86_64|aarch64)\.whl$", name):
        if min(map(int, re.findall(r"manylinux_2_(\d+)_", name)), default=99) > 17:
            yield "no tag manylinux_2_17 or older: the wheel would not install on glibc 2.17"
        for n, data in files.items():
            newer = sorted({int(v) for v in re.findall(rb"(?<=\0)GLIBC_2\.(\d+)(?=\0)", data) if int(v) > 17})
            if n.endswith(".so") and newer:
                yield f"{n}: needs GLIBC_2.{newer[-1]}, which glibc 2.17 does not have"


def main():
    bad = False
    for path in sys.argv[1:]:
        found = list(problems(path))
        bad |= bool(found)
        print(path, "ok" if not found else "\n  " + "\n  ".join(found))
    sys.exit(bad or len(sys.argv) == 1)


if __name__ == "__main__":
    main()
