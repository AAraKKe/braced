"""Check that wheels contain what is meant to ship: two extension modules, the licenses, and nothing
unexpected, no C `dumps`, one version number, a description whose links work on PyPI, no path of the machine that built them, for the
manylinux wheels on x86-64 and AArch64 nothing that glibc 2.17 lacks, and for Windows no libraries
that a computer with Python may not have. On Linux the modules must keep code on pages of its own and
protect all of RELRO with the largest pages of the processor; on macOS they must have no local symbols,
and for Intel Macs the functions of the C module, and most of its innermost loops that the compiler aligns, must
begin at a multiple of 32 bytes.
The Rust module must have the tables through which a panic unwinds, as the panic becomes SystemError
only then.

    python tools/check_wheel.py dist/*.whl
"""
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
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
    relro = [address + memsz for kind, _, _, address, _, memsz, _ in headers if kind == 0x6474E552]   # PT_GNU_RELRO
    if not relro:
        yield "no RELRO"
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


def unwinding(module):
    """What is missing in a module for a panic to unwind through its frames, which needs a table that
    describes them: .eh_frame, found through PT_GNU_EH_FRAME, on Linux, or .ARM.exidx and PT_ARM_EXIDX on
    32-bit Arm; __unwind_info or __eh_frame on macOS; .pdata on Windows. Having the table does not show that
    a panic unwinds; tests/security/test_dumps_panic.py does."""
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
        pe, = struct.unpack_from("<I", module, 0x3C)
        count, optional = struct.unpack_from("<H12xH", module, pe + 6)
        found = [struct.unpack_from("<8sI", module, pe + 24 + optional + 40 * i) for i in range(count)]
        if not any(name.rstrip(b"\0") == b".pdata" and size for name, size in found):
            yield "no .pdata, so a panic cannot unwind"
        return
    yield "not ELF, 64-bit Mach-O or PE, so its unwind tables were not found"


def function_starts(macho):
    """Where the functions of a 64-bit Mach-O file begin, relative to the start of the file in memory."""
    count, = struct.unpack_from("<I", macho, 16)
    at, starts = 32, []
    for _ in range(count):
        command, size, offset, length = struct.unpack_from("<4I", macho, at)
        if command == 0x26:                                         # LC_FUNCTION_STARTS: differences, in ULEB128
            address = value = shift = 0
            for byte in macho[offset:offset + length]:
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


def alignment(macho):
    """What is wrong with the alignment of functions and innermost loops to 32 bytes in the C module for Intel Macs. The
    options are in setup.py, which gives the reason. The one for loops is an internal option of LLVM, so a newer compiler
    may ignore it."""
    starts = function_starts(macho)
    if off := sum(start % 32 != 0 for start in starts):
        yield f"{off} of {len(starts)} functions do not begin at a multiple of 32: the option for functions had no effect on them"
    if len(starts) < 20:
        yield f"only {len(starts)} functions found, so the table of functions was not read correctly"
    tool = shutil.which("llvm-objdump") or shutil.which("objdump")          # not that of GNU, which writes another format
    if tool is None:
        yield "no objdump of LLVM, which comes with Xcode, so the alignment of loops was not checked"
        return
    with tempfile.TemporaryDirectory() as directory:
        name = os.path.join(directory, "module")
        with open(name, "wb") as f:
            f.write(macho)
        run = subprocess.run([tool, "-d", "--no-show-raw-insn", name], capture_output=True, text=True)
    if run.returncode:
        yield f"{tool} could not read it, so the alignment of loops was not checked: {run.stderr.strip()}"
        return
    yield from loop_problems(*padded_loops(run.stdout))


def loop_problems(off, loops):
    """What the two numbers from padded_loops say."""
    if loops < 20:
        yield f"only {loops} innermost loops found, so the disassembly was not read correctly"
    elif off * 4 > loops:                                           # about half without the option, a few percent with it
        yield (f"{off} of {loops} innermost loops begin 16 bytes past a multiple of 32: the option "
               "-x86-experimental-pref-innermost-loop-alignment had no effect")


def padded_loops(disassembly):
    """Of the innermost loops that have padding in front of them, how many begin at 16 bytes past a multiple of 32, and
    how many there are, from the output of LLVM's objdump -d --no-show-raw-insn. A loop is found as the target of a
    conditional jump back over at most 1 KiB. It is innermost if no other jump back lands inside it, from inside or from
    code placed after it, where a compiler puts rare paths and sometimes inner loops. That leaves out some innermost
    loops too, but needs no symbols and no knowledge of the code that a compiler makes."""
    code = [(int(m[1], 16), m[2], m[3]) for line in disassembly.splitlines()
            if (m := re.match(r"\s*([0-9a-f]+):\s+(\S+)\s*(.*)", line))]
    at = {address: i for i, (address, _, _) in enumerate(code)}
    back = [(a, int(m[1], 16), op != "jmp") for a, op, rest in code
            if op.startswith("j") and (m := re.match(r"0x([0-9a-f]+)\b", rest)) and 0 <= a - int(m[1], 16) <= 1024]
    end = {}
    for a, t, conditional in back:
        if conditional and t in at:
            end[t] = max(end.get(t, a), a)
    heads = [t for t in end if not any(t < t2 <= end[t] for _, t2, _ in back)]
    padded = [t for t in heads if at[t] and code[at[t] - 1][1].startswith(("nop", "data16"))]
    return sum(t % 32 == 16 for t in padded), len(padded)


def relative_links(meta):
    """Links in the description of the package that lead nowhere on PyPI, which has only the text."""
    if "\nDescription-Content-Type: text/markdown" not in meta or "\n# " not in meta and "\n## " not in meta:
        yield "no description in Markdown"
    text = re.sub(r"^```.*?^```|`[^`\n]+`", "", meta.split("\n\n", 1)[-1], flags=re.M | re.S)     # without code
    for link in re.findall(r'(?:\]\(|\b(?:src|srcset|href)="|^ {0,3}\[[^\]]+\]: *)(?! |https://|#)([^)"\s]*)', text, re.M):
        yield f"the description has the relative link {link}"
    # Forms that setup.py does not make absolute.
    for link in re.findall(r'<[^>]*\b((?:src|srcset|href)\s*=(?!")[^>]*|srcset="[^",]*,[^"]*)', text):
        yield f"the description has a link in a form that setup.py does not know: {link}"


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
    for n, data in files.items():
        if n.endswith((".so", ".pyd")):
            if re.search(rb"/(Users|home|project|work|root)/|[A-Z]:[\\/][\w .-]{2,40}[\\/]", data):
                yield f"{n}: contains a path of the build machine"
        if n.endswith(".so") and data[:4] == b"\x7fELF":
            for problem in layout(data):
                yield f"{n}: {problem}"
        if n.endswith(".so") and data[:4] == b"\xcf\xfa\xed\xfe" and (count := local_symbols(data)):
            yield f"{n}: {count} local symbols"
        if n.endswith(".pyd"):
            needs = list(imports(data))
            for dll in needs:
                if not re.fullmatch(DLLS, dll, re.I):
                    yield f"{n}: needs {dll}"
            if not any(re.fullmatch(r"python3\d\d\.dll", dll, re.I) for dll in needs):
                yield f"{n}: does not need Python, so its imports were not read correctly"
        if n.endswith(".so") and data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
            yield f"{n}: for several architectures, which setup.py does not build, so it was not checked"
        if "/_braced." in n and data[:8] == b"\xcf\xfa\xed\xfe\x07\0\0\1":         # 64-bit Mach-O for x86-64
            for problem in alignment(data):
                yield f"{n}: {problem}"
        if "/_dumps_rs." in n:
            for problem in unwinding(data):
                yield f"{n}: {problem}"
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
