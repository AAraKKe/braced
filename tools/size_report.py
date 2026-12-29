"""Size of our wheels, what the modules in them consist of, and whether each wheel is within its budget.

    python tools/size_report.py WHEEL... [--json OUT] [--no-budget] [--new-budget OUT]
                                [--other NAME==VERSION] [--cache DIR]

Prints Markdown. "Installed" is the sum of the files in the wheel, without the .pyc files that pip adds. The
second table sorts the bytes of each module into kinds (see tools/sections.py), for the newest Python of each
platform. With --other, the wheels of another project for the same Python and platform are downloaded from
PyPI with pip and shown next to ours.

tools/size_budget.toml gives the largest compressed and installed size of each wheel. The command fails if a
wheel is larger, or has no limit there. --new-budget writes a copy of that file with limits for the given
wheels: their sizes plus the margins that the file states.
"""
import argparse
import json
import re
import struct
import subprocess
import os
import sys
import tomllib
import zipfile
from pathlib import Path

import sections

BUDGET = Path(__file__).with_name("size_budget.toml")
MODULE = re.compile(r"\.(so|pyd|dylib|dll)(\.|$)")


def platform(wheel):
    """(python, platform) of a wheel's name, for example ("cp315", "manylinux-aarch64"), or "cp315t" for free-threaded Python."""
    _, _, _, python, tags = Path(wheel).stem.rsplit("-", 4)
    tag = tags.split(".")[-1]
    if m := re.fullmatch(r"(many|musl)linux_\d+_\d+_(\w+)", tag) or re.fullmatch(r"(many)linux\d+_(\w+)", tag):
        return python, f"{m[1]}linux-{m[2]}"
    if m := re.fullmatch(r"macosx_\d+_\d+_(\w+)", tag):
        return python, f"macos-{m[1]}"
    if m := re.fullmatch(r"win_?(\w+)", tag):
        return python, "windows-" + {"amd64": "x86_64", "32": "x86"}.get(m[1], m[1])
    return python, tag


def measure(path):
    with zipfile.ZipFile(path) as z:
        modules = [i for i in z.infolist() if MODULE.search(i.filename)]
        parts = {}
        for i in modules:
            data = z.read(i.filename)
            try:
                kinds, gaps = sections.kinds(data), sections.gaps(data)
            except (ValueError, KeyError, IndexError, struct.error):  # a format that sections.py does not know
                continue
            parts[i.filename] = {"size": i.file_size, "compressed": i.compress_size, "kinds": kinds,
                                 "gaps": [{"offset": o, "length": n, "zeros": zeros} for o, n, zeros in gaps]}
        return {"file": Path(path).name, "compressed": Path(path).stat().st_size,
                "installed": sum(i.file_size for i in z.infolist()),
                "modules": {i.filename: i.file_size for i in modules}, "parts": parts}


def download(requirement, wheel, cache):
    """The wheel pip would install where `wheel` is installable, or None."""
    _, _, python, abi, platforms = Path(wheel).stem.rsplit("-", 4)
    dest = cache / f"{python}-{abi}-{platforms}"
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


def kb(n):
    return f"{n / 1000:.1f}"


def sizes_table(rows, name):
    out = [f"| wheel | compressed | {name} | ratio | installed | {name} | ratio |", "|---|--:|--:|--:|--:|--:|--:|"]
    if name is None:
        out = ["| wheel | compressed | installed |", "|---|--:|--:|"]
    for row in rows:
        ours, theirs = row["ours"], row["other"]
        cells = [ours["file"].split("-", 2)[2].removesuffix(".whl")]
        for key in ("compressed", "installed"):
            cells += [f"{ours[key] / 1000:.0f}"]
            if name is not None:
                cells += [f"{theirs[key] / 1000:.0f}", f"{ours[key] / theirs[key]:.2f}"] if theirs else ["none", ""]
        out.append("| " + " | ".join(cells) + " |")
    return out


def parts_table(rows, name):
    """The modules of the newest Python of each platform, and with --other that project's next to them."""
    newest = {}
    rows = [r for r in rows if not platform(r["ours"]["file"])[0].endswith("t")]     # the other project has none
    for row in rows:
        python, plat = platform(row["ours"]["file"])
        if plat not in newest or int(python[2:]) > int(platform(newest[plat]["ours"]["file"])[0][2:]):
            newest[plat] = row
    out = ["| platform | module | size | compressed | " + " | ".join(sections.KINDS) + " | gaps |",
           "|---|---|" + "--:|" * (len(sections.KINDS) + 3)]
    for plat, row in sorted(newest.items()):
        python = platform(row["ours"]["file"])[0]
        for who, label in (("ours", None), ("other", name)):
            for path, p in (row[who] or {"parts": {}})["parts"].items():
                gaps = p["gaps"]
                cells = [f"{plat} {python}", label or Path(path).name.split(".")[0], kb(p["size"]), kb(p["compressed"]),
                         *(kb(p["kinds"][k]) for k in sections.KINDS),
                         f"{kb(sum(g['length'] for g in gaps))} in {len(gaps)}" if gaps else "0"]
                out.append("| " + " | ".join(cells) + " |")
    return out


def check_budget(rows, budget):
    """A line for each wheel that is over a limit or has none."""
    problems = []
    for row in rows:
        ours = row["ours"]
        python, plat = platform(ours["file"])
        limits = budget.get("limits", {}).get(plat, {}).get(python)
        if limits is None:
            problems.append(f"{ours['file']}: no limit for {plat} {python}")
            continue
        for key, limit in zip(("compressed", "installed"), limits):
            if ours[key] > limit:
                problems.append(f"{ours['file']}: {key} {ours[key]} bytes, {ours[key] - limit} over the limit of {limit}")
    return problems


# The names that `platform` gives, for the processors that wheels are made for.
PLATFORM = re.compile(r"(many|musl)linux-(x86_64|aarch64|i686|armv7l|ppc64le|s390x|riscv64)|macos-(arm64|x86_64|universal2)"
                      r"|windows-(x86_64|arm64|x86)")


def margin(budget, plat, kind):
    """The margin for `kind` of a wheel for `plat`: that of the platform, if the budget gives one, or the general one."""
    general = budget.get("margin")
    kinds = ("compressed", "installed")
    if (not isinstance(general, dict) or set(general) != set(kinds)
            or any(type(general[k]) is not int or general[k] < 0 for k in kinds)):
        raise SystemExit(f"margin = {general!r} needs whole numbers for compressed and installed")
    special = budget.get("platform_margin", {})
    if not isinstance(special, dict):
        raise SystemExit("platform_margin is not a table")
    for name, margins in special.items():
        if not PLATFORM.fullmatch(name):
            raise SystemExit(f"platform_margin: {name} is not a platform")
        if not isinstance(margins, dict):
            raise SystemExit(f"platform_margin: {name} is not a table")
        for k, value in margins.items():
            if k not in kinds or type(value) is not int or value < 0:
                raise SystemExit(f"platform_margin: {name}.{k} = {value!r} is not a margin")
    value = special.get(plat, {}).get(kind)
    return general[kind] if value is None else value


def write_budget(rows, budget, text, path):
    """`text` with limits that the given wheels meet with the margins it states, rounded up to 1000 bytes. The
    limits of other platforms and Pythons stay."""
    limits = {plat: dict(pythons) for plat, pythons in budget.get("limits", {}).items()}
    for row in rows:
        python, plat = platform(row["ours"]["file"])
        limits.setdefault(plat, {})[python] = [-(-(row["ours"][k] + margin(budget, plat, k)) // 1000) * 1000
                                               for k in ("compressed", "installed")]
    body = [text.split("\n[limits.", 1)[0].rstrip()]
    for plat in sorted(limits):
        body.append(f"\n[limits.{plat}]")
        body += [f"{python} = [{c}, {i}]" for python, (c, i) in sorted(limits[plat].items(), key=lambda x: (int(x[0][2:].rstrip("t")), x[0]))]
    path.write_text("\n".join(body) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wheels", nargs="+")
    ap.add_argument("--other", metavar="NAME==VERSION")
    ap.add_argument("--cache", type=Path, default=Path("build/other-wheels"))
    ap.add_argument("--json", type=Path)
    ap.add_argument("--no-budget", action="store_true")
    ap.add_argument("--new-budget", type=Path)
    args = ap.parse_args()
    name = args.other.split("==")[0] if args.other else None
    text = BUDGET.read_text(encoding="utf-8")
    if args.no_budget and not args.new_budget:
        budget = {}
    else:
        budget = tomllib.loads(text)
    rows = []
    for w in sorted(args.wheels):
        path = download(args.other, w, args.cache) if args.other else None
        rows.append({"ours": measure(w), "other": measure(path) if path else None})
    problems = [] if args.no_budget else check_budget(rows, budget)
    title = "### Wheel sizes in KB (1000 bytes)" + (f", next to {args.other.replace('==', ' ')}" if args.other else "")
    report = [title + "\n", *sizes_table(rows, name),
              "\n### What the modules consist of, in KB\n",
              "For the newest Python of each platform; the kinds are those of `tools/sections.py`. Padding is what lies outside "
              "every section and table, gaps the part of it between loadable segments.\n", *parts_table(rows, name)]
    if not args.no_budget:
        report += ["\n### Budget\n", "\n".join(f"- {p}" for p in problems) if problems
                   else f"All {len(rows)} wheels are within `tools/size_budget.toml`."]
    print("\n".join(report))
    if problems and os.environ.get("GITHUB_STEP_SUMMARY"):  # the job writes it only when this succeeds
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(report) + "\n")
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1))
    if args.new_budget:
        write_budget(rows, budget, text, args.new_budget)
    if problems:
        sys.exit("\n".join(["Wheels over their limit in tools/size_budget.toml, or without one. A change that needs more "
                            "raises the limit there and says why:", *problems]))


if __name__ == "__main__":
    main()
