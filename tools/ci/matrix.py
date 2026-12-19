"""Print the job matrix of a workflow as a GitHub Actions output line.

    python tools/ci/matrix.py wheels|benchmarks PLATFORMS

PLATFORMS is `linux`, `linux-macos` or `all`. One list for both workflows, so the benchmarks run
on exactly the machines that have a wheel.
"""
import json
import sys

MACHINES = [
    # The Rust module is not cross-compiled, so each architecture has its own machine.
    {"name": "manylinux-x86_64", "runner": "ubuntu-24.04", "os": "linux", "skip": "*-musllinux_*"},
    {"name": "manylinux-aarch64", "runner": "ubuntu-24.04-arm", "os": "linux", "skip": "*-musllinux_*"},
    {"name": "musllinux-x86_64", "runner": "ubuntu-24.04", "os": "linux", "skip": "*-manylinux_*"},
    {"name": "musllinux-aarch64", "runner": "ubuntu-24.04-arm", "os": "linux", "skip": "*-manylinux_*"},
    {"name": "macos-arm64", "runner": "macos-15", "os": "macos"},
    {"name": "macos-x86_64", "runner": "macos-15-intel", "os": "macos"},
    # Not ported yet: the job is allowed to fail.
    {"name": "windows-x86_64", "runner": "windows-2025", "os": "windows", "experimental": True},
]
SYSTEMS = {"linux": {"linux"}, "linux-macos": {"linux", "macos"}, "all": {"linux", "macos", "windows"}}
# The oldest and the newest supported CPython.
BENCHMARK_PYTHONS = ("310", "315")


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("wheels", "benchmarks") or sys.argv[2] not in SYSTEMS:
        sys.exit(__doc__)
    machines = [dict(m, experimental=m.get("experimental", False)) for m in MACHINES if m["os"] in SYSTEMS[sys.argv[2]]]
    if sys.argv[1] == "benchmarks":
        # The runners use glibc, so the musllinux wheels are not measured.
        machines = [dict(m, python=p) for m in machines if not m["name"].startswith("musllinux")
                    for p in BENCHMARK_PYTHONS]
    print("matrix=" + json.dumps({"include": machines}, separators=(",", ":")))


main()
