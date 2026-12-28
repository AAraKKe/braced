"""Test manylinux wheels on glibc 2.17, the oldest that Rust supports.

    python3 tools/ci/test_old_glibc.py wheelhouse/*.whl

The wheels are built in the manylinux_2_28 image, so the tests that cibuildwheel runs there use glibc
2.28. This runs tools/test_installed.py once more for each wheel of this machine's architecture, or, on
x86-64 if all are for i686, for each of them, in the manylinux2014 image (CentOS 7, glibc 2.17) with the CPython of the
wheel. There is no such image for armv7l. Needs Docker on Linux, and the test data of tools/fetch_test_data.py. The images are pinned here, apart from cibuildwheel's.

The test packages are those of tools/ci/requirements-test.txt, with their hashes. Some of them have no
wheel for glibc 2.17 in the version there; ABSENT lists them, and their tests are skipped. Any other
package that cannot be installed is an error.
"""
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

# The manylinux2014 images that cibuildwheel 4.4.0 pins, 2026.12.09-1.
IMAGES = {
    "x86_64": "quay.io/pypa/manylinux2014_x86_64@sha256:cc6823d5b35a317f75c55431a036eb74dbf8b1e2d1bcdc46da5a6d3033e61e9c",
    "aarch64": "quay.io/pypa/manylinux2014_aarch64@sha256:0cc97fd7dd03b7cc3165d195da5740db842514d4759238b9c33bafefd27529f5",
    "i686": "quay.io/pypa/manylinux2014_i686@sha256:ddf14ac7c39070504ee220bd007e2a00068606fff5418f567f54659e7047846f",
}
# Locked test packages without a wheel for glibc 2.17, by CPython.
ABSENT = {**{f"cp31{n}": {"numpy", "pandas"} for n in range(1, 5)}, "cp315": {"numpy", "orjson", "pandas"},
          "cp314t": {"numpy", "orjson", "pandas"}, "cp315t": {"numpy", "orjson", "pandas", "psutil"}}
ABSENT_I686 = {"psutil"}     # on any CPython; the lock leaves out NumPy and pandas there
ROOT = Path(__file__).resolve().parents[2]


def oldest_glibc(name, machine):
    return min(map(int, re.findall(rf"manylinux_2_(\d+)_{machine}\.", name)), default=99)


def outside(wheels):
    """Start this script in the image, with the repository at /project."""
    machine = platform.machine()
    if machine == "x86_64" and wheels and all(w.endswith("_i686.whl") for w in wheels):
        machine = "i686"
    wheels = [w for w in wheels if re.search(rf"linux\w*_{machine}\.", Path(w).name) and "musllinux" not in Path(w).name]
    if newer := [Path(w).name for w in wheels if oldest_glibc(Path(w).name, machine) > 17]:
        sys.exit(f"no tag manylinux_2_17 or older: {', '.join(newer)}")
    if not wheels:
        sys.exit(f"no wheel for glibc 2.17 on {machine}")
    names = [str(Path(w).resolve().relative_to(ROOT)) for w in wheels]
    # Root in the container: nothing it writes stays in the repository.
    command = ["docker", "run", "--rm", "-v", f"{ROOT}:/project", "-w", "/project",
               "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "BRACED_COMPAT_STAGE=/tmp/compat", IMAGES[machine],
               "/opt/python/cp312-cp312/bin/python", "tools/ci/test_old_glibc.py", "--inside", *names]
    print("+", *command, flush=True)
    sys.exit(subprocess.call(command))


def requirements():
    """The entries of the lock, each with its marker and hashes."""
    text = (ROOT / "tools/ci/requirements-test.txt").read_text(encoding="utf-8")
    return [e.rstrip(" \\") + "\n" for e in re.findall(r"^[A-Za-z0-9][^\n]*(?:\n[ \t]+--hash[^\n]*)*", text, re.M)]


def inside(wheels):
    libc = os.confstr("CS_GNU_LIBC_VERSION")
    print(libc, flush=True)
    if libc != "glibc 2.17":
        sys.exit("not glibc 2.17")
    failed = False
    absent = ABSENT_I686 if sys.maxsize < 2**32 else set()
    for wheel in wheels:
        version, tag = Path(wheel).name.split("-")[2:4]
        print(f"\n{wheel}", flush=True)
        python = Path(f"/opt/python/{version}-{tag}/bin/python")
        env = Path(f"/tmp/glibc217-{tag}")
        subprocess.run([python, "-m", "venv", "--clear", env], check=True)
        pip = [env / "bin/python", "-m", "pip", "install", "-q", "--disable-pip-version-check", "--only-binary", ":all:"]
        subprocess.run([*pip, wheel], check=True)
        # One at a time, so that a package without a wheel here leaves out only itself. The lock has all
        # dependencies, hence --no-deps.
        for r in requirements():
            name = re.match(r"[\w.-]+", r)[0].lower()
            lock = env / "requirement.txt"
            lock.write_text(r, encoding="utf-8")
            if subprocess.call([*pip, "--no-deps", "--require-hashes", "-r", lock]) != 0:
                if name not in ABSENT.get(tag, set()) | absent:
                    sys.exit(f"cannot install {r.splitlines()[0]}")
                print(f"left out: {name}, which has no wheel for {tag} on glibc 2.17", flush=True)
        # Outside the repository, so that the package is imported from the environment.
        failed |= subprocess.call([env / "bin/python", ROOT / "tools/test_installed.py"], cwd="/tmp") != 0
    sys.exit(failed)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inside"]:
        inside(sys.argv[2:])
    else:
        outside(sys.argv[1:])
