"""Print the job matrix of a workflow as a GitHub Actions output line.

    python tools/ci/matrix.py wheels PLATFORMS
    python tools/ci/matrix.py builds|benchmarks PLATFORMS [--pythons 310,315] [--jobs 3]

PLATFORMS is `linux`, `linux-macos`, `linux-32bit`, `windows` or `all`; the first two are only 64-bit systems.
One list for all workflows, so the benchmarks run on exactly the machines that have a wheel. `builds` gives one job for each machine that is measured,
to build wheels for those Pythons only. A machine that has no CPython 3.10 gets its oldest one instead.
"""
import argparse
import json
import re
import sys

MACHINES = [
    # The Rust module is not cross-compiled, so each architecture has its own machine.
    {"name": "manylinux-x86_64", "runner": "ubuntu-24.04", "os": "linux", "build": "*-manylinux_*"},
    {"name": "manylinux-aarch64", "runner": "ubuntu-24.04-arm", "os": "linux", "build": "*-manylinux_*"},
    {"name": "musllinux-x86_64", "runner": "ubuntu-24.04", "os": "linux", "build": "*-musllinux_*"},
    {"name": "musllinux-aarch64", "runner": "ubuntu-24.04-arm", "os": "linux", "build": "*-musllinux_*"},
    # 32-bit systems run in a container on a 64-bit one; `container` is for the benchmarks.
    {"name": "manylinux-i686", "runner": "ubuntu-24.04", "os": "linux-32bit", "build": "*-manylinux_i686", "archs": "i686", "container": "linux/386"},
    {"name": "manylinux-armv7l", "runner": "ubuntu-24.04-arm", "os": "linux-32bit", "build": "*-manylinux_armv7l", "archs": "armv7l"},
    {"name": "macos-arm64", "runner": "macos-15", "os": "macos", "build": "*"},
    {"name": "macos-x86_64", "runner": "macos-15-intel", "os": "macos", "build": "*"},
    {"name": "windows-x86_64", "runner": "windows-2025", "os": "windows", "build": "*"},
    {"name": "windows-arm64", "runner": "windows-11-arm", "os": "windows", "build": "*"},
]
SYSTEMS = {"linux": {"linux"}, "linux-macos": {"linux", "macos"}, "linux-32bit": {"linux-32bit"},
           "windows": {"windows"}, "all": {"linux", "linux-32bit", "macos", "windows"}}
# Where the benchmarks cannot run on CPython 3.10: actions/setup-python has none, and neither does orjson.
OLDEST = {"windows-arm64": "311"}


def available(machine, pythons):
    return list(dict.fromkeys(max(p, OLDEST.get(machine["name"], p)) for p in pythons))


def main():
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("what", choices=["wheels", "builds", "benchmarks"])
    ap.add_argument("platforms", choices=SYSTEMS)
    ap.add_argument("--pythons", default="310,315")     # the oldest and the newest supported CPython
    ap.add_argument("--jobs", type=int, default=1)      # for each machine and Python
    args = ap.parse_args()
    pythons = args.pythons.split(",")
    if not all(re.fullmatch(r"3\d\d", p) for p in pythons):
        ap.error("--pythons takes versions like 310,315")
    if args.jobs < 1:
        ap.error("--jobs must be at least 1")
    machines = [{"archs": "auto64", "container": "", **m} for m in MACHINES if m["os"] in SYSTEMS[args.platforms]]
    if args.what != "wheels":
        # The runners use glibc, so the musllinux wheels are not measured. Only some of the Arm machines
        # run 32-bit programs without QEMU, see arm32.sh.
        machines = [m for m in machines if not m["name"].startswith("musllinux") and m["name"] != "manylinux-armv7l"]
    if args.what == "builds":
        machines = [dict(m, build=" ".join(f"cp{p}-{m['build'].removeprefix('*-')}" for p in available(m, pythons)))
                    for m in machines]
    if args.what == "benchmarks":
        machines = [dict(m, python=p, job=j + 1) for m in machines for p in available(m, pythons) for j in range(args.jobs)]
    print("matrix=" + json.dumps({"include": machines}, separators=(",", ":")))


main()
