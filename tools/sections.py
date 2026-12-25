"""What the bytes of a compiled module are: its sections sorted into kinds, and the gaps between them.

    python tools/sections.py FILE...

Reads ELF (32 and 64 bit), Mach-O (also universal) and PE files with the standard library only. The kinds of
`kinds()` add up to the size of the file: bytes that belong to no section, header or table are "padding", and
`gaps()` lists the ones between the loadable segments, which a linker adds to align them.
"""
import struct
import sys

KINDS = ("code", "constants", "data", "relocations", "unwind", "symbols", "headers", "other", "padding")


def _kind_elf(name):
    if name in (".text", ".init", ".fini") or name.startswith((".plt", ".iplt", ".text.")):
        return "code"
    if name.startswith((".rodata", ".data.rel.ro", ".srodata")):
        return "constants"
    if name.startswith((".data", ".tdata", ".init_array", ".fini_array", ".got", ".tm_clone")):
        return "data"
    if name.startswith((".rela", ".rel.", ".relr")):
        return "relocations"
    if name.startswith((".eh_frame", ".gcc_except_table", ".ARM.exidx", ".ARM.extab")):
        return "unwind"
    if name in (".dynsym", ".dynstr", ".symtab", ".strtab", ".gnu.hash", ".hash", ".dynamic", ".interp") \
            or name.startswith(".gnu.version"):
        return "symbols"
    return "other"  # .comment, notes, build attributes, .shstrtab, debug information


def _elf(b):
    bits = {1: 32, 2: 64}[b[4]]
    e = "<" if b[5] == 1 else ">"
    if bits == 64:
        phoff, shoff = struct.unpack_from(e + "QQ", b, 32)
        ehsize, phentsize, phnum, shentsize, shnum, shstrndx = struct.unpack_from(e + "6H", b, 52)
    else:
        phoff, shoff = struct.unpack_from(e + "II", b, 28)
        ehsize, phentsize, phnum, shentsize, shnum, shstrndx = struct.unpack_from(e + "6H", b, 40)
    pieces = [("ELF header", "headers", 0, ehsize), ("program headers", "headers", phoff, phentsize * phnum),
              ("section headers", "headers", shoff, shentsize * shnum)]
    sections = []
    for i in range(shnum):
        at = shoff + i * shentsize
        if bits == 64:
            name, kind, _, _, offset, size = struct.unpack_from(e + "IIQQQQ", b, at)
        else:
            name, kind, _, _, offset, size = struct.unpack_from(e + "IIIIII", b, at)
        sections.append((name, kind, offset, size))
    names = sections[shstrndx]
    for name, kind, offset, size in sections:
        if kind in (0, 8) or size == 0:  # SHT_NULL, SHT_NOBITS
            continue
        text = b[names[2] + name:b.index(b"\0", names[2] + name)].decode()
        pieces.append((text, _kind_elf(text), offset, size))
    loads = []
    for i in range(phnum):
        at = phoff + i * phentsize
        if bits == 64:
            kind, flags, offset, vaddr, _, filesz = struct.unpack_from(e + "IIQQQQ", b, at)
        else:
            kind, offset, vaddr, _, filesz, _, flags = struct.unpack_from(e + "7I", b, at)
        if kind == 1:  # PT_LOAD
            loads.append((offset, offset + filesz))
    return pieces, loads


_MACHO_CODE = {"__text", "__stubs", "__stub_helper", "__auth_stubs"}
_MACHO_UNWIND = {"__unwind_info", "__eh_frame", "__gcc_except_tab"}


def _kind_macho(segment, section):
    if section in _MACHO_CODE:
        return "code"
    if section in _MACHO_UNWIND:
        return "unwind"
    if segment == "__TEXT" or section in ("__const", "__cfstring") and segment == "__DATA_CONST":
        return "constants"
    return "data"  # __got, __auth_got, __la_symbol_ptr, __data, __mod_init_func, ...


def _macho(b, base=0):
    magic = struct.unpack_from("<I", b, base)[0]
    if magic != 0xFEEDFACF:
        raise ValueError("not a 64-bit little-endian Mach-O file")
    ncmds, sizeofcmds = struct.unpack_from("<II", b, base + 16)
    pieces = [("Mach-O header and load commands", "headers", base, 32 + sizeofcmds)]
    loads = []
    at = base + 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", b, at)
        if cmd == 0x19:  # LC_SEGMENT_64
            segment = b[at + 8:at + 24].rstrip(b"\0").decode()
            fileoff, filesize = struct.unpack_from("<QQ", b, at + 40)
            nsects = struct.unpack_from("<I", b, at + 64)[0]
            if filesize and segment != "__LINKEDIT":
                loads.append((base + fileoff, base + fileoff + filesize))
            for i in range(nsects):
                s = at + 72 + i * 80
                section = b[s:s + 16].rstrip(b"\0").decode()
                size_, offset = struct.unpack_from("<QI", b, s + 40)
                flags = struct.unpack_from("<I", b, s + 64)[0]
                if flags & 0xFF in (1, 0xC, 0x12) or offset == 0:  # zerofill, thread-local zerofill
                    continue
                pieces.append((f"{segment},{section}", _kind_macho(segment, section), base + offset, size_))
        elif cmd == 0x2:  # LC_SYMTAB
            symoff, nsyms, stroff, strsize = struct.unpack_from("<IIII", b, at + 8)
            pieces += [("symbol table", "symbols", base + symoff, nsyms * 16),
                       ("string table", "symbols", base + stroff, strsize)]
        elif cmd == 0xB:  # LC_DYSYMTAB
            indirectsymoff, nindirect = struct.unpack_from("<II", b, at + 56)
            pieces.append(("indirect symbols", "symbols", base + indirectsymoff, nindirect * 4))
        elif cmd in (0x22, 0x80000022):  # LC_DYLD_INFO(_ONLY)
            v = struct.unpack_from("<10I", b, at + 8)
            for name, kind, (off, n) in zip(("rebase", "bind", "weak bind", "lazy bind", "exports"),
                                            ("relocations",) * 4 + ("symbols",), zip(v[::2], v[1::2])):
                pieces.append((name, kind, base + off, n))
        elif cmd in (0x80000034, 0x80000033, 0x26, 0x29, 0x1D, 0x1E):
            off, n = struct.unpack_from("<II", b, at + 8)
            name, kind = {0x80000034: ("chained fixups", "relocations"), 0x80000033: ("exports trie", "symbols"),
                          0x26: ("function starts", "symbols"), 0x29: ("data in code", "symbols"),
                          0x1D: ("code signature", "other"), 0x1E: ("segment split info", "other")}[cmd]
            pieces.append((name, kind, base + off, n))
        at += size
    return pieces, loads


def _kind_pe(name):
    return {".text": "code", ".rdata": "constants", ".data": "data", ".pdata": "unwind", ".xdata": "unwind",
            ".reloc": "relocations", ".edata": "symbols", ".idata": "symbols"}.get(name, "other")


def _pe(b):
    pe = struct.unpack_from("<I", b, 0x3C)[0]
    nsections, _, _, _, optsize = struct.unpack_from("<HIIIH", b, pe + 6)
    opt = pe + 24
    plus = struct.unpack_from("<H", b, opt)[0] == 0x20B
    dirs = opt + (112 if plus else 96)
    ndirs = struct.unpack_from("<I", b, dirs - 4)[0]
    directories = [struct.unpack_from("<II", b, dirs + 8 * i) for i in range(ndirs)]
    headers_end = struct.unpack_from("<I", b, opt + 60)[0]  # SizeOfHeaders
    pieces = [("PE headers", "headers", 0, min(headers_end, len(b)))]
    loads = []
    table = opt + optsize
    sections = []
    for i in range(nsections):
        s = table + 40 * i
        name = b[s:s + 8].rstrip(b"\0").decode()
        vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", b, s + 8)
        sections.append((name, vsize, vaddr, rawsize, rawptr))
        if rawsize:
            loads.append((rawptr, rawptr + rawsize))
    for name, vsize, vaddr, rawsize, rawptr in sections:
        used = min(vsize, rawsize)
        # Parts of .rdata that the data directories name: exports, imports, debug directory, load
        # configuration, import address table. Unwind codes (.xdata) that a linker merged into .rdata stay there.
        inner = []
        for index, label, kind in ((0, "exports", "symbols"), (1, "imports", "symbols"), (6, "debug", "other"),
                                   (10, "load configuration", "other"), (12, "import addresses", "symbols")):
            if index < len(directories):
                rva, size = directories[index]
                if size and vaddr <= rva < vaddr + used:
                    inner.append((label, kind, rawptr + rva - vaddr, min(size, vaddr + used - rva)))
        pieces += inner
        pieces.append((name, _kind_pe(name), rawptr, used))  # overlaps with `inner`, which take precedence
    # The certificate table is not mapped; its directory gives a file offset.
    if len(directories) > 4 and directories[4][1]:
        pieces.append(("certificates", "other", *directories[4]))
    return pieces, loads


def read(b):
    """Pieces (name, kind, offset, size) and the file ranges of the loadable segments; for a universal Mach-O
    file a list of those ranges for each slice."""
    if b[:4] == b"\x7fELF":
        return _elf(b)
    if b[:2] == b"MZ":
        return _pe(b)
    if struct.unpack_from("<I", b)[0] == 0xFEEDFACF:
        return _macho(b)
    if struct.unpack_from(">I", b)[0] in (0xCAFEBABE, 0xCAFEBABF):  # universal: each slice, and what lies between them
        pieces, loads = [], []
        for offset in _slices(b):
            p, l = _macho(b, offset)
            pieces += p
            loads.append(l)
        n = struct.unpack_from(">I", b, 4)[0]
        pieces.append(("universal header", "headers", 0, 8 + (20 if b[3] == 0xBE else 32) * n))
        return pieces, loads
    raise ValueError("unknown format")


def _slices(b):
    """Offsets of the slices of a universal Mach-O file (fat_arch, or fat_arch_64 for 0xCAFEBABF)."""
    n = struct.unpack_from(">I", b, 4)[0]
    if b[3] == 0xBE:
        return [struct.unpack_from(">I", b, 8 + 20 * i + 8)[0] for i in range(n)]
    return [struct.unpack_from(">Q", b, 8 + 32 * i + 8)[0] for i in range(n)]


def kinds(b):
    """Bytes of each kind, adding up to len(b). Where pieces overlap, the smaller one wins: the directories
    inside the sections of a PE file, for example."""
    pieces, _ = read(b)
    owner = bytearray(len(b))  # index into KINDS + 1, 0 for none
    for name, kind, offset, size in sorted(pieces, key=lambda p: p[3]):  # smaller pieces first: directories
        start, end = max(offset, 0), min(offset + size, len(b))
        if start >= end:
            continue
        span = owner[start:end]
        if span.count(0) == len(span):
            owner[start:end] = bytes([KINDS.index(kind) + 1]) * (end - start)
        else:
            owner[start:end] = bytes(o or KINDS.index(kind) + 1 for o in span)
    counts = {k: 0 for k in KINDS}
    for i, k in enumerate(("padding",) + KINDS):
        if i:
            counts[k] += owner.count(i)
    counts["padding"] += owner.count(0)
    return counts


def gaps(b):
    """(offset, length, how many of them are zero bytes) between consecutive loadable segments."""
    _, loads = read(b)
    out = []
    # of a universal file, within each slice only
    for group in (loads if loads and isinstance(loads[0], list) else [loads]):
        group = sorted(group)
        for (_, end), (start, _) in zip(group, group[1:]):
            if start > end:
                out.append((end, start - end, b[end:start].count(0)))
    return out


def main():
    for path in sys.argv[1:]:
        b = open(path, "rb").read()
        k = kinds(b)
        print(path, len(b), " ".join(f"{n}={v}" for n, v in k.items() if v),
              "gaps=" + ",".join(f"{n}@{o:#x}" for o, n, _ in gaps(b)))


if __name__ == "__main__":
    main()
