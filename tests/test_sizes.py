"""The layout of the compiled modules, tools/sections.py, tools/size_report.py and the checks of
tools/check_wheel.py that look at it, and the description of the package."""

import os
import re
import shutil
import struct
import subprocess
import sys
import tomllib
import zipfile

import needs
import pytest
from test_loads_common import SANITIZER

import braced

if not (needs.ROOT / "tools" / "sections.py").is_file():
    pytest.skip("the source distribution has no tools", allow_module_level=True)
sys.path.insert(0, str(needs.ROOT / "tools"))
try:
    import check_wheel
    import release
    import sections
    import size_report
finally:
    sys.path.remove(str(needs.ROOT / "tools"))

MODULES = [m.__file__ for m in (braced._braced, getattr(braced, "_dumps_rs", None)) if m is not None]


@pytest.mark.parametrize("path", MODULES)
def test_kinds_add_up(path):
    data = open(path, "rb").read()
    kinds = sections.kinds(data)
    assert set(kinds) == set(sections.KINDS)
    assert sum(kinds.values()) == len(data)
    if SANITIZER is None:                                   # not with debug information and instrumentation
        assert kinds["code"] > len(data) // 10
    for offset, length, zeros in sections.gaps(data):     # lld on x86-64 fills gaps after code with int3
        assert 0 < offset and zeros + data[offset:offset + length].count(0xCC) == length, (offset, length, zeros)


@pytest.mark.skipif(SANITIZER is not None, reason="the sanitizer build is linked in another way")
@pytest.mark.parametrize("path", MODULES)
def test_layout_of_this_build(path):
    """What tools/check_wheel.py requires of the wheels, for the modules that the tests use."""
    data = open(path, "rb").read()
    if data[:4] == b"\x7fELF":
        if check_wheel.elf_tables(data)[0] not in check_wheel.PAGES or not sys.platform.startswith("linux"):
            pytest.skip("no wheels are built for this processor or system")
        assert list(check_wheel.layout(data)) == []
    elif data[:4] == b"\xcf\xfa\xed\xfe":
        assert check_wheel.local_symbols(data) == 0
    else:
        pytest.skip("not ELF or Mach-O")


def elf(loads, relro=None, machine=62, now=True, sections=((6, 0x3000, 0x4000),), eh_frame=None, stack=6, dynamic=()):
    """A 64-bit ELF file with program headers and sections: loads are (flags, offset, address, size, alignment),
    sections (flags, offset, size). eh_frame is (whether the program header is there, size of the section), for
    .eh_frame or, on 32-bit Arm, .ARM.exidx. stack: the flags of PT_GNU_STACK. dynamic: more (tag, value).
    relro is (address, size in memory); as in a module linked by lld, its offset in the file is another, and its
    size in the file is smaller. The offset differs by part of a page, so that a reader that took either for the
    end would find it within a page."""
    headers = [(1, flags, offset, address, address, size, size, align) for flags, offset, address, size, align in loads]
    if relro:
        headers.append((0x6474E552, 4, relro[0] - 0x1100, relro[0], relro[0], max(relro[1] - 0x100, 0), relro[1], 1))
    if stack is not None:
        headers.append((0x6474E551, stack, 0, 0, 0, 0, 0, 16))
    sections = [(0, flags, offset, size) for flags, offset, size in sections]
    arm = machine == 40
    names = b"\0.ARM.exidx\0.shstrtab\0" if arm else b"\0.eh_frame\0.shstrtab\0"
    if eh_frame:
        if eh_frame[0]:
            headers.append((0x70000001 if arm else 0x6474E550, 4, 0x1000, 0x1000, 0x1000, 0x10, 0x10, 4))
        sections.append((1, 2, 0x1000, eh_frame[1]))
    dynamic = b"".join(struct.pack("<qQ", *d) for d in [(30, 8 if now else 0), *dynamic, (0, 0)])  # DT_FLAGS: DF_BIND_NOW
    at = 64 + 56 * (len(headers) + 1)
    headers.append((2, 6, at, at, at, len(dynamic), len(dynamic), 8))
    shoff = at + len(dynamic) + (len(names) if eh_frame else 0)
    if eh_frame:
        sections.append((names.index(b".shstrtab"), 0, at + len(dynamic), len(names)))
    head = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, shoff, 0, 64, 56,
                                                             len(headers), 64, len(sections),
                                                             len(sections) - 1 if eh_frame else 0)
    table = b"".join(struct.pack("<IIQQQQIIQQ", name, 1, flags, 0, offset, size, 0, 0, 1, 0)
                     for name, flags, offset, size in sections)
    return (head + b"".join(struct.pack("<IIQQQQQQ", *h) for h in headers) + dynamic + (names if eh_frame else b"")
            + table)


GOOD = [(4, 0, 0, 0x2000, 0x1000), (5, 0x3000, 0x3000, 0x5000, 0x1000), (6, 0x8100, 0x9100, 0x800, 0x1000)]
RELRO = (0x9100, 0xF00)


@pytest.mark.parametrize("change, problem", [
    ({}, None),
    ({"relro": None}, "no RELRO"),
    ({"relro": (0x9000, 0)}, "no RELRO, or an empty one"),
    ({"relro": (0x9100, 0x700)}, "RELRO ends at 0x9800"),
    ({"sections": ()}, "no section headers"),
    ({"sections": ((0, 0, 0), (0, 0x3000, 0x4000), (6, 0x3000, 0))}, "no section headers"),
    ({"now": False}, "bound lazily"),
    ({"loads": [(4, 0, 0, 0x3100, 0x1000), *GOOD[1:]]}, "shares pages"),            # constants on the first page of code
    ({"loads": [GOOD[0], GOOD[1], (6, 0x7800, 0x9800, 0x800, 0x1000)], "relro": (0x9800, 0x800)}, "shares pages"),
    ({"loads": [(5, 0, 0, 0x8000, 0x1000), GOOD[2]]}, "shares pages"),               # headers and code in one segment
    ({"sections": [(6, 0x3000, 0x4000), (2, 0x7000, 0x1000)]}, "shares pages"),        # constants in the code segment
    ({"sections": [(6, 0x3000, 0x4000), (3, 0x7000, 0x1000)]}, "shares pages"),
    ({"sections": [(6, 0x3000, 0x5000), (2, 0x8100, 0x100), (3, 0x8200, 0x100)]}, None),
    ({"loads": [GOOD[0], (7, 0x3000, 0x3000, 0x5000, 0x1000), GOOD[2]]}, "writable and executable"),
    ({"loads": [GOOD[0], (5, 0x3000, 0x3800, 0x5000, 0x1000), GOOD[2]]}, "not the same modulo"),
    ({"loads": [GOOD[0], GOOD[1], (6, 0x8100, 0x208100, 0x800, 0x200000)], "relro": (0x208100, 0xF00)}, None),
    ({"stack": 7}, "stack is executable"),
    ({"stack": None}, "no PT_GNU_STACK"),
    ({"dynamic": [(22, 0)]}, "relocations"),                                          # DT_TEXTREL
    ({"dynamic": [(30, 4 | 8)]}, "relocations"),                                      # DF_TEXTREL with DF_BIND_NOW
    ({"loads": [GOOD[0], (5, 0x3000, 0x3000, 0x5000, 0), GOOD[2]]}, "aligned to 0 bytes"),
    ({"machine": 21}, "page size of processor 21 is not known"),                      # 64-bit PowerPC
    ({"machine": 183}, "not 65536"),                                                  # 64-bit Arm
    ({"machine": 40}, "not 65536"),                                                   # 32-bit Arm
    ({"machine": 183, "loads": [(4, 0, 0, 0x2000, 0x10000), (5, 0x10000, 0x10000, 0x5000, 0x10000),
                                (6, 0x20100, 0x30100, 0x800, 0x10000)], "relro": (0x30100, 0xFF00)}, None),
    ({"machine": 183, "loads": [(4, 0, 0, 0x2000, 0x10000), (5, 0x3000, 0x13000, 0x5000, 0x10000),
                                (6, 0x20100, 0x30100, 0x800, 0x10000)], "relro": (0x30100, 0xFF00)}, "shares pages"),
])
def test_layout_rules(change, problem):
    arguments = {"loads": GOOD, "relro": RELRO, **change}
    found = list(check_wheel.layout(elf(**arguments)))
    assert found == [] if problem is None else any(problem in f for f in found), found


def pe(directory, section=b".pdata", size=0x100, stored=0x200, magic=0x20B, signature=b"PE\0\0", count=16,
       stated=16):
    """A DLL for 64-bit Windows: the exception directory (address, size), and a section at 0x3000. count: how many
    directories there are, stated: how many it says there are."""
    directories = ([(0, 0)] * 3 + [directory] + [(0, 0)] * 12)[:count]
    optional = struct.pack("<H106xI", magic, stated) + b"".join(struct.pack("<II", *d) for d in directories)
    head = b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x40) + signature
    sections = [(b".text", 0x1000, 0x1000, 0x1000), (section, size, 0x3000, stored)]
    return (head + struct.pack("<HHIIIHH", 0x8664, len(sections), 0, 0, 0, len(optional), 0x2022) + optional
            + b"".join(struct.pack("<8s4I16x", *s, 0x400) for s in sections))


@pytest.mark.parametrize("arguments, good", [
    ({"directory": (0x3000, 0x100)}, True),
    ({"directory": (0x3010, 0xC)}, True),
    ({"directory": (0, 0)}, False),
    ({"directory": (0x3000, 0)}, False),
    ({"directory": (0x1000, 0x100)}, False),                                            # in another section
    ({"directory": (0x2FFC, 0x100)}, False),
    ({"directory": (0x3010, 0x100)}, False),                                            # beyond its end
    ({"directory": (0x3000, 0x100), "stored": 0x80}, False),                          # not all of it in the file
    ({"directory": (0x3000, 0x100), "section": b".none"}, False),
])
def test_unwinding_on_windows(arguments, good):
    found = list(check_wheel.unwinding(pe(**arguments)))
    assert found == ([] if good else ["no .pdata, or no exception directory in it, so a panic cannot unwind"])


@pytest.mark.parametrize("change", [
    {"magic": 0x10B},                                                                 # 32 bits
    {"signature": b"NE\0\0"},
    {"stated": 0},
    {"stated": 3},
    {"count": 0},                                                                     # the sections follow at once
    {"count": 0, "stated": 0},
])
def test_unwinding_of_another_kind_of_file(change):
    """There the exception directory is at another place, or there is none."""
    module = pe((0x3000, 0x100), **change)
    assert list(check_wheel.unwinding(module)) == ["not a DLL for 64-bit Windows, so its unwind tables were not found"]
    with pytest.raises(ValueError):
        list(check_wheel.imports(module))


def test_unwinding_of_a_file_that_ends_early():
    module = pe((0x3000, 0x100))
    for length in range(2, len(module) - 16):               # the last 16 bytes of a section header say nothing about its place
        assert list(check_wheel.unwinding(module[:length])) != []


def needing(*dlls):
    """A DLL for 64-bit Windows with an import table for these. It is at the start of `.text`, which follows the headers."""
    module = bytearray(pe((0x3000, 0x100), count=16))
    module += bytes(0x400 - len(module))
    at = 0x1000 + 20 * (len(dlls) + 1)
    table, names = b"", b""
    for dll in dlls:
        table += struct.pack("<5I", 0x1F00, 0, 0, at + len(names), 0x1F00)
        names += dll.encode() + b"\0"
    module += (table + bytes(20) + names).ljust(0x1000, b"\0")
    struct.pack_into("<2I", module, 0x40 + 24 + 112 + 8, 0x1000, len(table) + 20)
    return bytes(module)


@pytest.mark.parametrize("abi, dlls, problems", [
    ("cp314", ["python314.dll", "KERNEL32.dll", "VCRUNTIME140.dll"], []),
    ("cp314t", ["python314t.dll", "KERNEL32.dll"], []),
    ("cp314", ["python314t.dll"], ["needs python314t.dll", "does not need python314.dll"]),
    ("cp314t", ["python314.dll"], ["needs python314.dll", "does not need python314t.dll"]),
    ("cp314", ["python315.dll"], ["needs python315.dll", "does not need python314.dll"]),
    ("cp314", ["python314.dll", "python3.dll"], ["needs python3.dll"]),
    ("cp314", ["KERNEL32.dll"], ["does not need python314.dll"]),
])
def test_libraries_on_windows(tmp_path, abi, dlls, problems):
    """A module needs the DLL of the Python that the wheel is for, and besides only those that every system has."""
    assert list(check_wheel.imports(needing(*dlls))) == dlls
    path = tmp_path / f"braced-1-cp314-{abi}-win_amd64.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("braced-1.dist-info/METADATA", "Name: braced\nVersion: 1\n\n")
        z.writestr("braced/_braced.pyd", needing(*dlls))
    found = [p.removeprefix("braced/_braced.pyd: ").partition(",")[0] for p in check_wheel.problems(str(path)) if "need" in p]
    assert found == problems


def problems_with(folder, platform, module):
    """What check_wheel.py says about the C module in a wheel for this platform."""
    path = folder / f"braced-1-cp314-cp314-{platform}.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("braced-1.dist-info/METADATA", "Name: braced\nVersion: 1\n\n")
        z.writestr("braced/_braced.so", module)
    return [p for p in check_wheel.problems(str(path)) if p.startswith("braced/_braced.so: ")]


@pytest.mark.parametrize("magic, good", [
    (b"\xcf\xfa\xed\xfe", True),
    (b"\xca\xfe\xba\xbe", False),                                                       # universal
    (b"\xca\xfe\xba\xbf", False),
    (b"\xce\xfa\xed\xfe", False),                                                       # 32 bits
    (b"\xfe\xed\xfa\xcf", False),                                                       # big-endian
])
def test_only_modules_for_one_processor(tmp_path, magic, good):
    found = problems_with(tmp_path, "macosx_11_0_arm64", magic + b"\x0c\0\0\1" + bytes(24) + b"\0" + b"1\0")
    assert found == ([] if good else ["braced/_braced.so: not a module for arm64 alone, which the wheel is for",
                                      "braced/_braced.so: neither ELF nor 64-bit Mach-O for one processor, so it was not checked"])


@pytest.mark.parametrize("versions, refused", [
    ("2.2.5 2.3 2.3.4 2.14 2.17", ""),
    ("2.17 2.18", "2.18"),
    ("2.4 2.28", "2.28"),
    ("2.17.1", "2.17.1"),
    ("2.34.1", "2.34.1"),
    ("3.0", "3.0"),
    ("3.4.5", "3.4.5"),
    ("2.17 PRIVATE", "PRIVATE"),
    ("ABI_DT_RELR", "ABI_DT_RELR"),
    ("2", "2"),
    ("", ""),
])
def test_versions_of_glibc(tmp_path, versions, refused):
    names = b"\0" + b"".join(b"GLIBC_%s\0" % v.encode() for v in versions.split())
    platform = "manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64"
    found = [p for p in problems_with(tmp_path, platform, elf(GOOD, RELRO) + names) if "GLIBC" in p]
    assert found == ([f"braced/_braced.so: needs GLIBC_{refused}, which glibc 2.17 does not offer"] if refused else [])


@pytest.mark.parametrize("platforms, problems", [
    ("manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64", []),
    ("musllinux_1_2_aarch64", []),
    ("manylinux_2_17_i686.manylinux_2_28_x86_64", ["tags for more than one processor"]),
    ("manylinux_2_28_x86_64.manylinux_2_17_i686", ["tags for more than one processor"]),
    ("manylinux2014_aarch64.manylinux_2_17_x86_64", ["tags for more than one processor"]),
    ("manylinux2014_x86_64", []),                                                  # the same as manylinux_2_17
    ("manylinux_2_28_x86_64", ["the oldest glibc in the name is 2.28, not 2.17"]),
])
def test_platforms_in_the_name(tmp_path, platforms, problems):
    path = tmp_path / f"braced-1-cp314-cp314-{platforms}.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("braced-1.dist-info/METADATA", "Name: braced\nVersion: 1\n\n")
    assert [p for p in check_wheel.problems(str(path)) if p.startswith(("tags for", "the oldest glibc"))] == problems


def elf32(machine, align, relro_end, big=False):
    """A 32-bit ELF file: headers, code at 0x10000, data with RELRO from 0x20000 to `relro_end`, a stack that
    is not executable, `-z now`, and `.ARM.exidx` or `.eh_frame` with its program header. RELRO has another
    offset than address and a smaller size in the file than in memory, as in `elf`. The dynamic section
    has another address than offset, as in a real module, so that a reader that took the address for the offset
    would fail; and the bytes after it in the file are an entry that is not part of it, which a reader that took
    the size in memory for the size in the file would see as relocations in the code."""
    o = ">" if big else "<"
    table = ".ARM.exidx" if machine == 40 else ".eh_frame"
    names = b"\0" + table.encode() + b"\0.shstrtab\0"
    headers = [(1, 0, 0, 0, 0x1000, 0x1000, 4, align), (1, 0x10000, 0x10000, 0, 0x1000, 0x1000, 5, align),
               (1, 0x20000, 0x20000, 0, 0x1000, 0x1000, 6, align),
               (0x6474E552, 0x1EF00, 0x20000, 0, relro_end - 0x20100, relro_end - 0x20000, 4, 1),
               (0x6474E551, 0, 0, 0, 0, 0, 6, 16), (0x70000001 if machine == 40 else 0x6474E550, 0x800, 0x800, 0, 8, 8, 4, 4)]
    dynamic = struct.pack(o + "iIiI", 30, 8, 0, 0)
    beyond = struct.pack(o + "iI", 22, 0)                                             # DT_TEXTREL
    at = 52 + 32 * (len(headers) + 1)
    headers.append((2, at, at + 0x20000, 0, len(dynamic), len(dynamic) + len(beyond), 6, 4))
    shoff = at + len(dynamic) + len(beyond) + len(names)
    sections = [(1, 1, 2, 0x800, 0x80), (len(table) + 2, 3, 0, at + len(dynamic) + len(beyond), len(names))]
    head = b"\x7fELF\x01" + (b"\x02" if big else b"\x01") + b"\x01" + bytes(9) + struct.pack(
        o + "HHIIIIIHHHHHH", 3, machine, 1, 0, 52, shoff, 0, 52, 32, len(headers), 40, len(sections), 1)
    body = b"".join(struct.pack(o + "8I", *h) for h in headers) + dynamic + beyond + names
    table = b"".join(struct.pack(o + "10I", name, kind, flags, 0, offset, size, 0, 0, 1, 0)
                     for name, kind, flags, offset, size in sections)
    return head + body + table


@pytest.mark.parametrize("machine, align, relro_end, big, problem", [
    (3, 0x1000, 0x21000, False, None),                                                # x86
    (40, 0x10000, 0x30000, False, None),                                              # 32-bit Arm
    (40, 0x10000, 0x30000, True, None),                                               # big-endian
    (40, 0x1000, 0x21000, False, "not 65536"),
    (40, 0x10000, 0x21000, False, "RELRO ends at 0x21000"),
])
def test_layout_32_bit(machine, align, relro_end, big, problem):
    module = elf32(machine, align, relro_end, big)
    found = list(check_wheel.layout(module))
    assert found == [] if problem is None else any(problem in f for f in found), found
    assert list(check_wheel.unwinding(module)) == []


@pytest.mark.parametrize("eh_frame, problems", [
    ((True, 0x100), []),
    ((False, 0x100), ["no PT_GNU_EH_FRAME"]),
    ((True, 0), ["no .eh_frame"]),
    (None, ["no PT_GNU_EH_FRAME", "no .eh_frame"]),
    ((True, 0x100, 40), []),                                                          # 32-bit Arm
    ((False, 0x100, 40), ["no PT_ARM_EXIDX"]),
    ((True, 0, 40), ["no .ARM.exidx"]),
])
def test_unwinding_rules(eh_frame, problems):
    machine = eh_frame[2] if eh_frame and len(eh_frame) > 2 else 62
    module = elf(GOOD, RELRO, machine=machine, eh_frame=eh_frame and eh_frame[:2])
    if machine == 62:                                       # the other tables are those of 4 KiB pages
        assert list(check_wheel.layout(module)) == []
    found = list(check_wheel.unwinding(module))
    assert len(found) == len(problems) and all(p in f for p, f in zip(problems, found)), found


def macho_with_functions(starts, processor=7):
    """A 64-bit Mach-O file with nothing but the table of where its functions begin."""
    table = bytearray()
    for last, start in zip([0, *starts], starts):
        value = start - last
        while value > 0x7F:
            table.append(value & 0x7F | 0x80)
            value >>= 7
        table.append(value)
    table += bytes(8 - len(table) % 8)
    header = struct.pack("<8I", 0xFEEDFACF, 0x01000000 | processor, 3, 6, 1, 16, 0, 0)
    return header + struct.pack("<4I", 0x26, 16, 48, len(table)) + bytes(table)


@pytest.mark.parametrize("starts, problem", [
    (range(0x1000, 0x9000, 64), None),
    ([*range(0x1000, 0x9000, 64), 0x9020], "1 of 513 functions do not begin"),
    (range(0x1010, 0x9010, 64), "512 of 512 functions do not begin"),
    (range(0x1000, 0x1100, 64), "only 4 functions found"),
    ([], "only 0 functions found"),
])
def test_alignment_rules(starts, problem):
    module = macho_with_functions(starts)
    assert check_wheel.function_starts(module) == list(starts)
    found = list(check_wheel.alignment(module))
    assert found == [] if problem is None else len(found) == 1 and problem in found[0], found
    # Only the modules for Intel Macs are made that way.
    assert list(check_wheel.alignment(macho_with_functions(starts, processor=12))) == []
    assert list(check_wheel.alignment(elf(GOOD, RELRO))) == []


def test_functions_of_a_damaged_file():
    table = macho_with_functions(range(0x1000, 0x9000, 64))
    no_table = table[:32] + struct.pack("<I", 0x27) + table[36:]
    assert "only 0 functions" in next(check_wheel.alignment(no_table))
    # A command without a length, and more of them than the file has room for
    endless = table[:16] + struct.pack("<I", 2**32 - 1) + table[20:32] + struct.pack("<2I", 0x27, 0) + table[40:]
    beyond = table[:36] + struct.pack("<I", 2**31) + table[40:]
    short = table[:32] + struct.pack("<2I", 0x26, 8) + table[40:]
    cut = [table[:-1], table[:-8], table[:44] + struct.pack("<I", 100) + table[48:]]       # the last one says so itself
    for damaged, problem in [(endless, "wrong size"), (beyond, "wrong size"), (short, "wrong size"), (table[:40], "wrong size"),
                             *((c, "cut off") for c in cut)]:
        with pytest.raises(ValueError, match=problem):
            list(check_wheel.alignment(damaged))
    with pytest.raises(struct.error):
        list(check_wheel.alignment(table[:36]))


@pytest.mark.parametrize("tag, processor, problems", [
    ("macosx_10_12_x86_64", 7, 0), ("macosx_11_0_arm64", 12, 0), ("macosx_10_12_x86_64", 12, 2), ("macosx_11_0_arm64", 7, 2),
    ("macosx_11_0_universal2", 12, 2), ("macosx_10_12_x86_64.macosx_11_0_x86_64", 7, 0),
    # No module fits both, whichever comes last.
    ("macosx_10_15_x86_64.macosx_11_0_arm64", 12, 2), ("macosx_11_0_arm64.macosx_10_15_x86_64", 12, 2),
    ("macosx_10_15_x86_64.macosx_11_0_arm64", 7, 2),
])
def test_processor_of_a_mac_wheel(tmp_path, tag, processor, problems):
    path = tmp_path / f"braced-1-cp314-cp314-{tag}.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("braced-1.dist-info/METADATA", "Name: braced\nVersion: 1\n\n")
        for name in ("_braced", "_dumps_rs"):
            z.writestr(f"braced/{name}.cpython-314-darwin.so", macho_with_functions(range(0x1000, 0x9000, 64), processor))
    found = [p for p in check_wheel.problems(str(path)) if "not a module for" in p]
    assert len(found) == problems, found


def test_alignment_of_this_build():
    module = getattr(braced, "_dumps_rs", None)
    if module is None:
        pytest.skip("Rust dumps not in use")
    data = open(module.__file__, "rb").read()
    if data[:8] != check_wheel.PROCESSORS["x86_64"]:
        pytest.skip("only modules for Intel Macs are made that way")
    if os.environ.get("PROFILE") == "asan":
        pytest.skip("without link-time optimization, the functions of the standard library stay as they were compiled")
    build = needs.rust_build()
    env = build.toolchain_env(os.environ)
    # Without a toolchain the module comes from a wheel, which must have it.
    toolchain = all(shutil.which(program, path=env.get("PATH")) for program in ("rustc", "cargo"))
    if toolchain and not build.accepted(env, build.ALIGN_FUNCTIONS):
        pytest.skip("this rustc does not know the option, so rust/build.py leaves it out")
    assert list(check_wheel.alignment(data)) == []


def test_unwinding_of_this_build():
    """The Rust module has the tables through which its panics unwind, and check_wheel.py finds them."""
    module = getattr(braced, "_dumps_rs", None)
    if module is None:
        pytest.skip("Rust dumps not in use")
    data = open(module.__file__, "rb").read()
    assert list(check_wheel.unwinding(data)) == []
    if data[:4] == b"\xcf\xfa\xed\xfe":                       # the check fails without its table
        for name in (b"__unwind_info", b"__eh_frame"):
            data = data.replace(name + b"\0", b"__nothing_" + bytes(len(name) - 9))
        assert list(check_wheel.unwinding(data)) != []
    elif data[:2] == b"MZ":
        assert list(check_wheel.unwinding(data.replace(b".pdata\0", b".none\0\0"))) != []
    assert list(check_wheel.unwinding(b"\0" * 64)) != []


@pytest.mark.parametrize("platforms, needs_glibc, problems", [
    ("manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64", 17, []),
    ("manylinux2014_i686.manylinux_2_17_i686", 4, []),
    ("manylinux_2_31_armv7l", 30, []),
    ("manylinux1_i686.manylinux_2_28_i686.manylinux_2_5_i686", 4, ["2.5, not 2.17"]),
    ("manylinux2010_x86_64", 12, ["2.12, not 2.17"]),
    ("manylinux_2_28_aarch64", 17, ["2.28, not 2.17"]),
    ("manylinux2014_i686.manylinux_2_17_i686", 28, ["needs GLIBC_2.28, which glibc 2.17"]),
    ("manylinux2014_armv7l.manylinux_2_17_armv7l", 17, ["2.17, not 2.31"]),
    ("manylinux_2_31_armv7l", 34, ["needs GLIBC_2.34, which glibc 2.31"]),
])
def test_glibc_of_a_wheel(tmp_path, platforms, needs_glibc, problems):
    path = tmp_path / f"braced-1-cp314-cp314-{platforms}.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("braced-1.dist-info/METADATA", "Name: braced\nVersion: 1\n\n")
        z.writestr("braced/_braced.so", b"\0GLIBC_2.4\0GLIBC_2.%d\0" % needs_glibc)
    found = [p for p in check_wheel.problems(str(path)) if "glibc" in p.lower()]
    assert len(found) == len(problems) and all(p in f for p, f in zip(problems, found)), found


def wheel(folder, tag, size):
    path = folder / f"braced-1-{tag}.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("braced/data", bytes(size))  # zeros: compressed it is small
    return path


@pytest.mark.parametrize("tag, platform", [
    ("cp315-cp315-manylinux_2_28_x86_64", ("cp315", "manylinux-x86_64")),
    ("cp315-cp315t-manylinux_2_28_x86_64", ("cp315t", "manylinux-x86_64")),
    ("cp311-cp311-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64", ("cp311", "manylinux-aarch64")),
    ("cp313-cp313-musllinux_1_2_aarch64", ("cp313", "musllinux-aarch64")),
    ("cp312-cp312-macosx_11_0_arm64", ("cp312", "macos-arm64")),
    ("cp315-cp315-macosx_10_15_x86_64", ("cp315", "macos-x86_64")),
    ("cp314-cp314-win_amd64", ("cp314", "windows-x86_64")),
    ("cp311-cp311-win_arm64", ("cp311", "windows-arm64")),
])
def test_platform(tag, platform):
    assert size_report.platform(f"braced-1-{tag}.whl") == platform


def test_report_compares_with_others_only_when_asked(tmp_path, monkeypatch, capsys):
    ours = wheel(tmp_path, "cp315-cp315-win_amd64", 50000)
    (tmp_path / "other").mkdir()
    other = wheel(tmp_path / "other", "cp315-cp315-win_amd64", 25000)
    asked = []
    monkeypatch.setattr(size_report, "download", lambda requirement, *_: asked.append(requirement) or other)
    monkeypatch.setattr(sys, "argv", ["size_report.py", "--no-budget", str(ours)])
    size_report.main()
    lines = capsys.readouterr().out.splitlines()
    assert asked == []
    assert lines[0] == "### Wheel sizes in KB (1000 bytes)"
    assert lines[2:5] == ["| wheel | compressed | installed |", "|---|--:|--:|", "| cp315-cp315-win_amd64 | 50 | 50 |"]
    sys.argv += ["--other", "json-in-c==1.0"]
    size_report.main()
    lines = capsys.readouterr().out.splitlines()
    assert asked == ["json-in-c==1.0"]
    assert lines[0].endswith(", next to json-in-c 1.0")
    assert lines[4] == "| cp315-cp315-win_amd64 | 50 | 25 | 2.00 | 50 | 25 | 2.00 |"


def test_download_for_each_abi(tmp_path, monkeypatch):
    """A project may have a wheel for the build with the GIL only. That one is not taken for the other build."""
    asked = []

    def pip(command, **_):
        abi, folder = command[command.index("--abi") + 1], command[command.index("-d") + 1]
        asked.append(abi)
        if abi == "cp314":
            os.makedirs(folder)
            open(os.path.join(folder, "other-1-cp314-cp314-win_amd64.whl"), "w").close()
        return subprocess.CompletedProcess(command, abi != "cp314")

    monkeypatch.setattr(size_report.subprocess, "run", pip)
    for _ in range(2):
        found = [size_report.download("other==1", f"braced-1-cp314-{abi}-win_amd64.whl", tmp_path) for abi in ("cp314", "cp314t")]
        assert found[0].name == "other-1-cp314-cp314-win_amd64.whl" and found[1] is None
    assert asked == ["cp314", "cp314t", "cp314t"]


def test_budget(tmp_path):
    rows = [{"ours": size_report.measure(wheel(tmp_path, "cp315-cp315-manylinux_2_28_x86_64", 50000)), "other": None},
            {"ours": size_report.measure(wheel(tmp_path, "cp314-cp314-win_amd64", 1000)), "other": None},
            {"ours": size_report.measure(wheel(tmp_path, "cp313-cp313-musllinux_1_2_aarch64", 70000)), "other": None}]
    installed = rows[0]["ours"]["installed"]
    budget = {"limits": {"manylinux-x86_64": {"cp315": [100000, installed]}}}
    assert size_report.check_budget(rows, budget) == [f"{rows[1]['ours']['file']}: no limit for windows-x86_64 cp314",
                                                      f"{rows[2]['ours']['file']}: no limit for musllinux-aarch64 cp313"]
    budget["limits"]["manylinux-x86_64"]["cp315"][1] -= 1
    budget["limits"]["windows-x86_64"] = {"cp314": [100000, 100000]}
    budget["limits"]["musllinux-aarch64"] = {"cp313": [100000, 100000]}
    assert size_report.check_budget(rows, budget) == [
        f"{rows[0]['ours']['file']}: installed {installed} bytes, 1 over the limit of {installed - 1}"]

    text = (needs.ROOT / "tools" / "size_budget.toml").read_text(encoding="utf-8")
    current = tomllib.loads(text)
    size_report.write_budget(rows, current, text, tmp_path / "new.toml")
    new = tomllib.loads((tmp_path / "new.toml").read_text(encoding="utf-8"))
    assert new["margin"] == current["margin"] and new["raised"] == current["raised"]
    assert new["platform_margin"] == current["platform_margin"]
    assert new["limits"]["macos-arm64"] == current["limits"]["macos-arm64"]  # platforms without a wheel keep theirs
    assert size_report.check_budget(rows, new) == []
    assert list(new["limits"]["macos-arm64"]) == sorted(new["limits"]["macos-arm64"])
    limit = new["limits"]["manylinux-x86_64"]["cp315"][1]
    assert limit % 1000 == 0 and installed + current["margin"]["installed"] <= limit < installed + current["margin"]["installed"] + 1000
    for plat in ("manylinux-aarch64", "musllinux-aarch64"):                         # one page of 64 KiB more
        assert size_report.margin(current, plat, "installed") >= 65536 + current["margin"]["installed"]
    wide = current["platform_margin"]["musllinux-aarch64"]["installed"]
    arm = rows[2]["ours"]
    compressed, limit = new["limits"]["musllinux-aarch64"]["cp313"]
    assert arm["installed"] + wide <= limit < arm["installed"] + wide + 1000       # the margin of the platform
    assert arm["compressed"] + current["margin"]["compressed"] <= compressed < arm["compressed"] + current["margin"]["compressed"] + 1000


@pytest.mark.parametrize("budget, problem", [
    ({"platform_margin": {"manylinux-aarch64": 90000}}, "manylinux-aarch64"),
    ({"platform_margin": {"manylinux-aarch64": {"installed": True}}}, "installed"),
    ({"platform_margin": {"manylinux-aarch64": {"installed": 9.5}}}, "installed"),
    ({"platform_margin": {"manylinux-aarch64": {"installed": -1}}}, "installed"),
    ({"margin": {"compressed": 4000}}, "margin"),
    ({"margin": {"compressed": 4000, "installed": 24000.5}}, "margin"),
    ({"margin": {"compressed": -1, "installed": 24000}}, "margin"),
    ({"margin": 4000}, "margin"),
    ({"margin": {"compressed": 4000, "installed": 24000, "instaled": 5}}, "margin"),
    ({"margin": {"compressed": 4000, "installed": True}}, "margin"),
    ({"margin": None}, "margin"),
    ({"platform_margin": {"manylinux-aarch64": {"instaled": 90000}}}, "instaled"),
    ({"platform_margin": {"manylinux-arch64": {"installed": 90000}}}, "manylinux-arch64"),
    ({"platform_margin": 90000}, "platform_margin"),
])
def test_bad_margins(budget, problem):
    with pytest.raises(SystemExit, match=problem):
        size_report.margin({"margin": {"compressed": 4000, "installed": 24000}, **budget}, "manylinux-aarch64", "installed")


@pytest.mark.parametrize("machine, page", [
    ("aarch64-unknown-linux-gnu", 65536), ("aarch64-unknown-linux-musl", 65536), ("aarch64_be-unknown-linux-gnu", 65536),
    ("armv7-unknown-linux-gnueabihf", 65536), ("arm-unknown-linux-gnueabi", 65536), ("armeb-unknown-linux-gnueabi", 65536),
    ("armv5te-unknown-linux-gnueabi", 65536), ("thumbv7neon-unknown-linux-gnueabihf", 65536), ("armv7l", 65536),
    ("x86_64-unknown-linux-gnu", 4096), ("i686-unknown-linux-gnu", 4096), ("i586-unknown-linux-gnu", 4096),
    ("x86_64", 4096), ("powerpc64le-unknown-linux-gnu", None), ("riscv64gc-unknown-linux-gnu", None),
])
def test_page_size_of_the_link(machine, page):
    """The pages that the modules are laid out for, by the target triple or the machine's name."""
    options = needs.rust_build().linux_link(machine)
    assert options[0] == "-Wl,-z,relro,-z,now,-z,separate-code"
    assert options[1:] == ([f"-Wl,-z,max-page-size={page},-z,common-page-size={page}"] if page else [])


def test_budget_covers_what_ci_builds():
    """Every platform that CI builds wheels for has limits for every Python that it builds them for."""
    budget = tomllib.loads((needs.ROOT / "tools" / "size_budget.toml").read_text(encoding="utf-8"))
    machines = release.machines()
    assert "manylinux-aarch64" in {m["name"] for m in machines}
    pythons = release.pythons((needs.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for machine in machines:
        built = {"cp" + p.replace(".", "") for p in release.wheels_of(machine, pythons)}
        assert set(budget["limits"].get(machine["name"], {})) == built, machine["name"]


def test_links_of_the_description():
    """PyPI shows the README without the files next to it, so setup.py makes its links absolute."""
    env = {**os.environ, "BRACED_NO_RUST": "1", "BRACED_C_DUMPS": "1", "PYTHONUTF8": "1"}   # needs no toolchain
    p = subprocess.run([sys.executable, "setup.py", "--quiet", "--long-description"], cwd=needs.ROOT, env=env, capture_output=True, encoding="utf-8", check=True)
    meta = "\nDescription-Content-Type: text/markdown\n\n"
    assert list(check_wheel.relative_links(meta + p.stdout)) == []
    readme = (needs.ROOT / "README.md").read_text(encoding="utf-8")
    assert p.stdout.count("](") == readme.count("](") and p.stdout.count('src="') == readme.count('src="')
    # What the check finds, with the README as it is: images and links, each of which leads to something.
    found = [text.rpartition(" ")[2] for text in check_wheel.relative_links(meta + readme)]
    assert {"assets/wordmark.svg", "docs/", "LICENSE"} <= set(found)
    tag = f"/AAraKKe/braced/{{}}v{braced.__version__}/"
    for path in found:
        if (needs.ROOT / "docs").is_dir():                  # not in the source distribution
            assert (needs.ROOT / path).is_dir() if path.endswith("/") else (needs.ROOT / path).is_file(), path
        host, kind = ("raw.githubusercontent.com", "") if path.endswith(".svg") else ("github.com", "tree/" if path.endswith("/") else "blob/")
        assert f"https://{host}{tag.format(kind)}{path}" in p.stdout, path


def test_a_link_in_the_description_that_does_not_work_is_found():
    """tests/test_markdown_links.py has the forms of links."""
    meta = "Name: a\nDescription-Content-Type: text/markdown\n\n## A\n\n[a](docs/a.md) `x[0](y)`"
    assert list(check_wheel.relative_links(meta)) == ["the description has the relative link docs/a.md"]


def test_a_missing_description_is_found():
    assert list(check_wheel.relative_links("Name: braced\n\n")) == ["no description in Markdown"]
