"""Check that wheels contain what is meant to ship: two extension modules, the licenses, and nothing
unexpected, no C `dumps`, one version number, a description whose links work on PyPI, no path of the machine that built them, for the
manylinux wheels nothing that the glibc in their name lacks (2.17, on ARMv7 2.31) and no older one there, for Windows no libraries
that a computer with Python may not have. On Linux the modules must keep code on pages of its own and
protect all of RELRO with the largest pages of the processor; on macOS they must be for the processor in the name
of the wheel, and have no local symbols.
The Rust module must have the tables through which a panic unwinds, as the panic becomes SystemError
only then, and its functions begin at multiples of 64 bytes in the wheels for Intel Macs.

    python tools/check_wheel.py dist/*.whl
"""
import os
import re
import struct
import sys
import zipfile
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))
import markdown_links  # noqa: E402


# vcruntime140.dll comes with Python, the others with Windows. Besides, a module needs the DLL of its Python.
DLLS = r"vcruntime140\.dll|api-ms-win-[\w-]+\.dll|(kernel32|ntdll|bcryptprimitives)\.dll"


def pe_tables(dll):
    """Data directories (address, size) and sections (name, size in memory, address, size in the file, offset) of a
    DLL for 64-bit Windows. An exception if it is not one."""
    pe, = struct.unpack_from("<I", dll, 0x3C)
    count, optional, magic = struct.unpack_from("<H12xH2xH", dll, pe + 6)
    directories, = struct.unpack_from("<I", dll, pe + 24 + 108)
    if dll[:2] != b"MZ" or dll[pe:pe + 4] != b"PE\0\0" or magic != 0x20B or directories != 16 or optional != 112 + 8 * 16:
        raise ValueError("not a DLL for 64-bit Windows")
    return ([struct.unpack_from("<2I", dll, pe + 24 + 112 + 8 * i) for i in range(directories)],
            [struct.unpack_from("<8s4I", dll, pe + 24 + optional + 40 * i) for i in range(count)])


def imports(dll):
    """The libraries that a DLL for 64-bit Windows needs. An exception if it is not one."""
    directories, sections = pe_tables(dll)

    def at(rva):
        return next(raw + rva - start for _, _, start, stored, raw in sections if start <= rva < start + stored)
    for directory, entry, name in ((1, 20, 12), (13, 32, 4)):     # imports, delayed imports
        table, _ = directories[directory]
        while table and (rva := struct.unpack_from("<I", dll, at(table) + name)[0]):
            yield dll[at(rva):].split(b"\0", 1)[0].decode()
            table += entry


def elf_tables(elf):
    """Machine, program headers (type, flags, offset, address, size in the file, size in memory, alignment),
    sections (flags, type, offset, size, name) and the entries (tag, value) of the dynamic section of an ELF file."""
    wide, order = elf[4] == 2, "<" if elf[5] == 1 else ">"
    machine, = struct.unpack_from(order + "H", elf, 18)
    if wide:
        phoff, shoff = struct.unpack_from(order + "QQ", elf, 32)
        phsize, phnum, shsize, shnum, names = struct.unpack_from(order + "HHHHH", elf, 54)
        headers = [struct.unpack_from(order + "IIQQ8xQQQ", elf, phoff + i * phsize) for i in range(phnum)]
        sections = [struct.unpack_from(order + "IIQ8xQQ", elf, shoff + i * shsize) for i in range(shnum)]
        entry = order + "qQ"
    else:
        phoff, shoff = struct.unpack_from(order + "II", elf, 28)
        phsize, phnum, shsize, shnum, names = struct.unpack_from(order + "HHHHH", elf, 42)
        headers = []
        for i in range(phnum):
            kind, offset, address, _, filesz, memsz, flags, align = struct.unpack_from(order + "8I", elf, phoff + i * phsize)
            headers.append((kind, flags, offset, address, filesz, memsz, align))
        sections = [struct.unpack_from(order + "III4xII", elf, shoff + i * shsize) for i in range(shnum)]
        entry = order + "iI"
    names = sections[names][3] if 0 < names < shnum else None       # the section of section names
    sections = [(flags, kind, offset, size, elf[names + name:].split(b"\0", 1)[0].decode() if names else "")
                for name, kind, flags, offset, size in sections]
    dynamic = []
    for kind, _, offset, _, filesz, _, _ in headers:
        if kind == 2:                                               # PT_DYNAMIC
            step = struct.calcsize(entry)
            dynamic = [struct.unpack_from(entry, elf, at) for at in range(offset, offset + filesz - step + 1, step)]
    return machine, headers, sections, dynamic


# The largest page size of each processor that wheels are built for: x86-64, x86, and 64 KiB for 32-bit and
# 64-bit Arm, as kernels for 64-bit Arm may use pages of 16 or 64 KiB. rust/build.py links for the same.
PAGES = {62: 4096, 3: 4096, 40: 65536, 183: 65536}


def layout(elf):
    """What is wrong with the layout of a module for Linux."""
    machine, headers, sections, dynamic = elf_tables(elf)
    if machine not in PAGES:
        yield f"the largest page size of processor {machine} is not known"
        return
    page = PAGES[machine]
    if not any(flags & 2 and size for flags, _, _, size, _ in sections):
        yield "no section headers that tell code from other contents"
    loads = [h for h in headers if h[0] == 1]                       # PT_LOAD
    for kind, flags, offset, address, filesz, memsz, align in loads:
        if align < page:
            yield f"the segment at {address:#x} is aligned to {align} bytes, not {page}"
        elif offset % align != address % align:
            yield f"the segment at {address:#x} is at {offset:#x} in the file, which is not the same modulo {align:#x}"
        if flags & 3 == 3:
            yield f"the segment at {address:#x} is writable and executable"
        if flags & 1:                                               # executable: nothing else on its pages
            start, end = offset // page * page, -(-(offset + filesz) // page) * page
            others = [(o, n) for _, f, o, _, n, _, _ in loads if not f & 1 and n]
            # allocated sections that are no code; NOBITS takes no room in the file
            others += [(o, n) for f, k, o, n, _ in sections if f & 2 and not f & 4 and k != 8 and n]
            if start < 64 or any(o < end and start < o + n for o, n in others):
                yield f"the code at {address:#x} shares pages of {page} bytes with other contents"
    relro = [address + memsz for kind, _, _, address, _, memsz, _ in headers if kind == 0x6474E552 and memsz]   # PT_GNU_RELRO
    if not relro:
        yield "no RELRO, or an empty one"
    elif relro[0] % page:
        yield f"RELRO ends at {relro[0]:#x}, within a page of {page:#x} bytes, whose rest stays writable"
    stack = [flags for kind, flags, *_ in headers if kind == 0x6474E551]            # PT_GNU_STACK
    if not stack or stack[0] & 1:
        yield "the stack is executable" if stack else "no PT_GNU_STACK, so the stack may be executable"
    tags = dict(dynamic)
    if 22 in tags or tags.get(30, 0) & 4:                           # DT_TEXTREL, DF_TEXTREL
        yield "the code has relocations, so it is writable while they are applied"
    if not (24 in tags or tags.get(30, 0) & 8 or tags.get(0x6FFFFFFB, 0) & 1):   # DT_BIND_NOW, DF_BIND_NOW, DF_1_NOW
        yield "symbols are bound lazily, so part of the global offset table stays writable"


def local_symbols(macho):
    """How many local symbols a 64-bit Mach-O file has."""
    count, = struct.unpack_from("<I", macho, 16)
    at = 32
    for _ in range(count):
        command, size = struct.unpack_from("<II", macho, at)
        if command == 0xB:                                          # LC_DYSYMTAB: ilocalsym, nlocalsym
            return struct.unpack_from("<I", macho, at + 12)[0]
        at += size
    return 0


def function_starts(macho):
    """Where the functions of a 64-bit Mach-O file begin, relative to the start of the file in memory. An exception if the
    load commands or the table of the functions are damaged."""
    count, = struct.unpack_from("<I", macho, 16)
    at, starts = 32, []
    for _ in range(count):
        command, size = struct.unpack_from("<II", macho, at)
        if size < 8 or at + size > len(macho):
            raise ValueError("a load command has a wrong size")
        if command == 0x26:                                         # LC_FUNCTION_STARTS: differences, in ULEB128
            if size != 16:
                raise ValueError("the load command of the table of functions has a wrong size")
            offset, length = struct.unpack_from("<II", macho, at + 8)
            table = macho[offset:offset + length]
            if len(table) != length or table[-1:] != b"\0":         # the linker ends it with 0, then padding
                raise ValueError("the table of functions is cut off")
            address = value = shift = 0
            for byte in table:
                value |= (byte & 0x7F) << shift
                shift += 7
                if byte < 0x80:
                    if value == 0:                                  # the end, then padding
                        break
                    address += value
                    starts.append(address)
                    value = shift = 0
        at += size
    return starts


MACHO = b"\xcf\xfa\xed\xfe"                                        # a 64-bit Mach-O file for one processor
PROCESSORS = {"x86_64": MACHO + b"\7\0\0\1", "arm64": MACHO + b"\x0c\0\0\1"}      # by the tag of the wheel


def alignment(module):
    """Whether the functions of the Rust module for Intel Macs begin at multiples of 64, for the reason in
    docs/building.md. The option for that is an internal one of LLVM, and rust/build.py leaves it out if LLVM does not
    know it."""
    if module[:8] != PROCESSORS["x86_64"]:
        return
    starts = function_starts(module)
    if len(starts) < 100:
        yield f"only {len(starts)} functions found, so the table of functions was not read correctly"
    if off := sum(start % 64 != 0 for start in starts):
        yield f"{off} of {len(starts)} functions do not begin at a multiple of 64"


def unwinding(module):
    """What is missing in a module for a panic to unwind through its frames, which needs a table that
    describes them: .eh_frame, found through PT_GNU_EH_FRAME, on Linux, or .ARM.exidx and PT_ARM_EXIDX on
    32-bit Arm; __unwind_info or __eh_frame on macOS; .pdata, found through the exception directory, on
    Windows. Having the table does not show that a panic unwinds; tests/security/test_dumps_panic.py does."""
    if module[:4] == b"\x7fELF":
        machine, headers, sections, _ = elf_tables(module)
        segment, table = (0x70000001, ".ARM.exidx") if machine == 40 else (0x6474E550, ".eh_frame")
        if not any(h[0] == segment for h in headers):
            yield f"no {'PT_ARM_EXIDX' if machine == 40 else 'PT_GNU_EH_FRAME'}, so a panic cannot unwind"
        if not any(name == table and kind != 8 and size for _, kind, _, size, name in sections):
            yield f"no {table}, so a panic cannot unwind"
        return
    if module[:4] == b"\xcf\xfa\xed\xfe":
        count, = struct.unpack_from("<I", module, 16)
        found, at = [], 32
        for _ in range(count):
            command, size = struct.unpack_from("<II", module, at)
            if command == 0x19:                                     # LC_SEGMENT_64, then its sections
                sections, = struct.unpack_from("<I", module, at + 64)
                for i in range(sections):
                    name, length = struct.unpack_from("<16s24xQ", module, at + 72 + 80 * i)
                    found += [name.rstrip(b"\0")] if length else []
            at += size
        if not {b"__unwind_info", b"__eh_frame"} & set(found):
            yield "no __unwind_info or __eh_frame, so a panic cannot unwind"
        return
    if module[:2] == b"MZ":
        try:
            directories, sections = pe_tables(module)
        except (ValueError, struct.error):
            yield "not a DLL for 64-bit Windows, so its unwind tables were not found"
            return
        table, length = directories[3]                              # the exception directory
        if not length or not any(name.rstrip(b"\0") == b".pdata" and start <= table and table + length <= start + min(size, stored)
                                 for name, size, start, stored, _ in sections):
            yield "no .pdata, or no exception directory in it, so a panic cannot unwind"
        return
    yield "not ELF, 64-bit Mach-O or PE, so its unwind tables were not found"


def newer_glibc(module, minor):
    """The versions of glibc that a module names and glibc 2.`minor` does not offer to programs: later ones, and
    names that are no version, such as GLIBC_PRIVATE."""
    names = {n.decode("utf-8", "replace") for n in re.findall(rb"(?<=\0)GLIBC_([^\0]*)(?=\0)", module)}
    return sorted(n for n in names if not re.fullmatch(r"2(\.[0-9]+)+", n) or tuple(map(int, n.split("."))) > (2, minor))


def relative_links(meta):
    """Links in the description of the package that lead nowhere on PyPI, which has only the text."""
    if "\nDescription-Content-Type: text/markdown" not in meta or "\n# " not in meta and "\n## " not in meta:
        yield "no description in Markdown"
    for problem in markdown_links.problems(meta.split("\n\n", 1)[-1]):
        yield f"the description has {problem}"


def problems(path):
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    info = next(n for n in files if n.endswith(".dist-info/METADATA"))
    meta = files[info].decode().replace("\r\n", "\n")     # as written on Windows
    name = re.search(r"^Name: (.+)$", meta, re.M)[1]
    version = re.search(r"^Version: (.+)$", meta, re.M)[1]
    expected = [r"__init__\.pyi?", r"py\.typed", r"_braced\.[^/]+\.(so|pyd)", r"_dumps_rs\.[^/]+\.(so|pyd)"]
    inside = [n for n in files if ".dist-info/" not in n]
    yield from relative_links(meta)
    for pattern in expected:
        if not any(re.fullmatch(f"{name}/{pattern}", n) for n in inside):
            yield f"no {pattern}"
    for text in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
        if not any(n.endswith(".dist-info/licenses/" + text) for n in files):
            yield f"no {text} in .dist-info/licenses/"
    for n in inside:
        if not any(re.fullmatch(f"{name}/{p}", n) for p in expected):
            yield f"unexpected file {n}"
    for tag in sorted(set(re.findall(r"[-.]macosx_\d+_\d+_(\w+)", os.path.basename(path)))):      # a wheel can have several
        for n, data in files.items():
            if n.endswith(".so") and data[:8] != PROCESSORS.get(tag):
                yield f"{n}: not a module for {tag} alone, which the wheel is for"
    for n, data in files.items():
        if n.endswith((".so", ".pyd")):
            if re.search(rb"/(Users|home|project|work|root)/|[A-Z]:[\\/][\w .-]{2,40}[\\/]", data):
                yield f"{n}: contains a path of the build machine"
        if n.endswith(".so") and data[:4] == b"\x7fELF":
            for problem in layout(data):
                yield f"{n}: {problem}"
        if n.endswith(".so") and data[:4] == b"\xcf\xfa\xed\xfe" and (count := local_symbols(data)):
            yield f"{n}: {count} local symbols"
        if n.endswith(".so") and data[:4] not in (b"\x7fELF", b"\xcf\xfa\xed\xfe"):     # such as a universal one
            yield f"{n}: neither ELF nor 64-bit Mach-O for one processor, so it was not checked"
        if n.endswith(".pyd"):
            needs = list(imports(data))
            python = f"python{os.path.basename(path).split('-')[-2].removeprefix('cp')}.dll"      # python314t.dll for cp314t
            for dll in needs:
                if dll.lower() != python and not re.fullmatch(DLLS, dll, re.I):
                    yield f"{n}: needs {dll}"
            if python not in map(str.lower, needs):
                yield f"{n}: does not need {python}, so it is for another Python, or its imports were not read correctly"
        if "/_dumps_rs." in n:
            for problem in (*unwinding(data), *alignment(data)):
                yield f"{n}: {problem}"
        if "/_braced." in n:
            if b"dumps(obj, /, default=None" in data:
                yield f"{n}: contains the C dumps"
            if version.encode() + b"\0" not in data:
                yield f"{n}: __version__ is not {version}"
    if re.search(r"linux_(x86_64|aarch64|i686|armv7l)\.whl$", path) and "manylinux" not in path and "musllinux" not in path:
        yield "not a manylinux or musllinux wheel"
    platforms = os.path.basename(path)[:-4].split("-")[-1].split(".")
    if len({re.sub(r"^\w*linux(_\d+_\d+|\d*)_", "", p) for p in platforms if "linux" in p}) > 1:
        yield "tags for more than one processor"
    # Built on glibc 2.28, but only with symbols that glibc 2.17 has, so that pip installs it there too. The name promises
    # no older one: Rust does not support it, and it is not tested. For ARMv7 there is no image with 2.17.
    if m := re.search(r"manylinux.*_(x86_64|aarch64|i686|armv7l)\.whl$", os.path.basename(path)):
        yield from glibc(os.path.basename(path), 31 if m[1] == "armv7l" else 17, files)


def glibc(name, oldest, files):
    """What is wrong with a manylinux wheel that is meant for glibc 2.`oldest` and later."""
    old = {"manylinux1": 5, "manylinux2010": 12, "manylinux2014": 17}
    versions = [int(m[1]) if m[1] else old.get(m[0], 0) for m in re.finditer(r"manylinux(?:_2_(\d+)(?=_)|\d+)", name)]
    if min(versions, default=99) != oldest:
        yield f"the oldest glibc in the name is 2.{min(versions, default='?')}, not 2.{oldest}"
    for n, data in files.items():
        newer = newer_glibc(data, oldest)
        if n.endswith(".so") and newer:
            yield f"{n}: needs GLIBC_{', GLIBC_'.join(newer)}, which glibc 2.{oldest} does not offer"


def main():
    bad = False
    for path in sys.argv[1:]:
        found = list(problems(path))
        bad |= bool(found)
        print(path, "ok" if not found else "\n  " + "\n  ".join(found))
    sys.exit(bad or len(sys.argv) == 1)


if __name__ == "__main__":
    main()
