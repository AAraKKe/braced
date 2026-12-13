"""Size of our wheels next to those of orjson for the same Python and platform.

    python tools/size_report.py WHEEL... [--other orjson==3.13.0] [--cache DIR] [--json OUT]

Prints a Markdown table. The other wheels are downloaded from PyPI with pip. "Installed" is the sum
of the files in the wheel, without the .pyc files that pip adds.
"""
import argparse
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path


def measure(path):
    with zipfile.ZipFile(path) as z:
        return {"file": Path(path).name, "compressed": Path(path).stat().st_size,
                "installed": sum(i.file_size for i in z.infolist()),
                "modules": {i.filename: i.file_size for i in z.infolist()
                            if re.search(r"\.(so|pyd|dylib|dll)(\.|$)", i.filename)}}


def download(requirement, wheel, cache):
    """The wheel pip would install where `wheel` is installable, or None."""
    _, _, python, abi, platforms = Path(wheel).stem.rsplit("-", 4)
    dest = cache / f"{python}-{platforms}"
    if not list(dest.glob("*.whl")):
        tags = []
        # The best match on a current system, not what the oldest one gets: some projects have a
        # universal2 wheel for old versions of macOS and a smaller arm64 one for new ones.
        for p in platforms.split("."):
            if m := re.fullmatch(r"manylinux_2_\d+_(\w+)", p):
                tags += [f"manylinux_2_{v}_{m[1]}" for v in (39, 34, 28, 17)]
            if m := re.fullmatch(r"macosx_\d+_\d+_(\w+)", p):
                tags += [f"macosx_{v}_{k}" for v in ("26_0", "15_0", "14_0", "11_0", "10_15", "10_12")
                         for k in (m[1], "universal2")]
            tags.append(p)
        tags = [a for tag in dict.fromkeys(tags) for a in ("--platform", tag)]
        r = subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:", "--python-version",
                            python[2] + "." + python[3:], "--implementation", "cp", "--abi", abi, *tags, "-d", str(dest), requirement])
        if r.returncode:
            return None
    return next(dest.glob("*.whl"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wheels", nargs="+")
    ap.add_argument("--other", default="orjson==3.13.0")
    ap.add_argument("--cache", type=Path, default=Path("build/other-wheels"))
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    name = args.other.split("==")[0]
    rows = []
    print(f"### Wheel sizes in KB (1000 bytes), next to {args.other.replace('==', ' ')}\n")
    print(f"| wheel | compressed | {name} | ratio | installed | {name} | ratio |\n|---|--:|--:|--:|--:|--:|--:|")
    for w in sorted(args.wheels):
        ours, path = measure(w), download(args.other, w, args.cache)
        theirs = measure(path) if path else None
        rows.append({"ours": ours, "other": theirs})
        cells = [ours["file"].split("-", 2)[2].removesuffix(".whl")]
        for key in ("compressed", "installed"):
            cells += [f"{ours[key] / 1000:.0f}"]
            cells += [f"{theirs[key] / 1000:.0f}", f"{ours[key] / theirs[key]:.2f}"] if theirs else ["none", ""]
        print("| " + " | ".join(cells) + " |")
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
