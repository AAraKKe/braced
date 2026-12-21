"""Writes a wheel again with the strongest compression of deflate: the same files, names, order, times and
attributes, so RECORD stays right.

    python tools/ci/recompress_wheel.py WHEEL DEST_DIR

The repair command for Windows in pyproject.toml. From Python 3.14 on, Python for Windows has zlib-ng, whose
default level compresses the modules about 4 % worse than zlib's; at level 9 both are better than that.
"""
import sys
import zipfile
from pathlib import Path


def main(wheel, dest):
    out = Path(dest) / Path(wheel).name
    if out.resolve() == Path(wheel).resolve():
        sys.exit(f"{out} would replace the wheel that it is read from")
    with zipfile.ZipFile(wheel) as old, zipfile.ZipFile(out, "w") as new:
        for info in old.infolist():
            data = old.read(info)
            copy = zipfile.ZipInfo(info.filename, info.date_time)
            copy.external_attr, copy.create_system = info.external_attr, info.create_system
            copy.compress_type = zipfile.ZIP_DEFLATED if data else zipfile.ZIP_STORED
            new.writestr(copy, data, compresslevel=9)
    print(f"{out}: {Path(wheel).stat().st_size} -> {out.stat().st_size} bytes")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
