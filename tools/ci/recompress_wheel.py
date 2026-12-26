"""Writes a wheel again with Zopfli, which searches longer than zlib for a short deflate stream: the same
files, names, order, times and attributes, so RECORD stays right, and any program that reads zip files can
read it. The modules get about 5 % smaller than at zlib's highest level.

    python tools/ci/recompress_wheel.py WHEEL DEST_DIR

The last part of the repair commands in pyproject.toml. The wheel can be in DEST_DIR already and is replaced
then. zipfile cannot write data that is compressed already, so this writes the zip file itself; before the
wheel gets its name, zipfile reads it back, and everything in it is compared with the original.
"""
import os
import struct
import sys
import zipfile
from pathlib import Path

ITERATIONS = 15                 # Zopfli's default. More makes braced's modules no smaller


def zopfli(data):
    """The deflate stream alone, without the header and the checksum of zlib."""
    import zopfli.zlib
    return zopfli.zlib.compress(data, numiterations=ITERATIONS)[2:-4]


def write(infos, read, deflate, out):
    """Writes the files of a zip file, given as their ZipInfo and a function for their contents, to `out`."""
    directory = []
    for info in infos:
        data = read(info)
        name = info.filename.encode("ascii")
        packed, method = deflate(data) if data else b"", zipfile.ZIP_DEFLATED
        if len(packed) >= len(data):
            packed, method = data, zipfile.ZIP_STORED
        year, month, day, hour, minute, second = info.date_time
        # Version 2.0, no flags; both headers have these fields.
        common = struct.pack("<5H3L2H", 20, 0, method, hour << 11 | minute << 5 | second // 2,
                             (year - 1980) << 9 | month << 5 | day, info.CRC, len(packed), len(data), len(name), 0)
        directory.append(struct.pack("<4s2B", b"PK\1\2", 20, info.create_system) + common
                         + struct.pack("<3H2L", 0, 0, info.internal_attr, info.external_attr, out.tell()) + name)
        out.write(b"PK\3\4" + common + name + packed)
    start, listing = out.tell(), b"".join(directory)
    out.write(listing + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, len(directory), len(directory), len(listing), start, 0))


def contents(z):
    return [(i.filename, i.date_time, i.create_system, i.external_attr, z.read(i)) for i in z.infolist()]


def recompress(wheel, dest, deflate=zopfli):
    out = Path(dest) / Path(wheel).name
    new = out.with_suffix(".tmp")
    with zipfile.ZipFile(wheel) as old:
        with open(new, "wb") as f:
            write(old.infolist(), old.read, deflate, f)
        with zipfile.ZipFile(new) as z:
            if contents(z) != contents(old):
                sys.exit(f"{new} differs from {wheel}")
    before = Path(wheel).stat().st_size
    os.replace(new, out)
    print(f"{out}: {before} -> {out.stat().st_size} bytes")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    recompress(*sys.argv[1:])
