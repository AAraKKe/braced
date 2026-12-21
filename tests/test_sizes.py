"""The layout of the compiled modules, and tools/sections.py, tools/size_report.py and the checks of
tools/check_wheel.py that look at it."""

import re
import struct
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
    assert kinds["code"] > len(data) // 5
    for offset, length, zeros in sections.gaps(data):
        assert 0 < offset and 0 < zeros <= length


@pytest.mark.skipif(SANITIZER is not None, reason="the sanitizer build is linked in another way")
@pytest.mark.parametrize("path", MODULES)
def test_layout_of_this_build(path):
    """What tools/check_wheel.py requires of the wheels, for the modules that the tests use."""
    data = open(path, "rb").read()
    if data[:4] == b"\x7fELF":
        assert list(check_wheel.layout(data)) == []
    elif data[:4] == b"\xcf\xfa\xed\xfe":
        assert check_wheel.local_symbols(data) == 0
    else:
        pytest.skip("not ELF or Mach-O")


def elf(loads, relro=None, machine=62):
    """A 64-bit ELF header with program headers: loads are (flags, offset, address, size, alignment)."""
    headers = [(1, flags, offset, address, address, size, size, align) for flags, offset, address, size, align in loads]
    if relro:
        headers.append((0x6474E552, 4, relro[0], relro[0], relro[0], relro[1], relro[1], 1))
    head = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, 0, 0, 64, 56, len(headers), 0, 0, 0)
    return head + b"".join(struct.pack("<IIQQQQQQ", *h) for h in headers)


GOOD = [(4, 0, 0, 0x2000, 0x1000), (5, 0x3000, 0x3000, 0x5000, 0x1000), (6, 0x8100, 0x9100, 0x800, 0x1000)]


@pytest.mark.parametrize("loads, relro, machine, problem", [
    (GOOD, (0x9100, 0xF00), 62, None),
    (GOOD, None, 62, "no RELRO"),
    (GOOD, (0x9100, 0x700), 62, "RELRO ends at 0x9800"),
    # code and constants on the same page
    ([(4, 0, 0, 0x3100, 0x1000), *GOOD[1:]], (0x9100, 0xF00), 62, "shares pages"),
    ([GOOD[0], (5, 0x3000, 0x3000, 0x5000, 0x1000), (6, 0x7800, 0x9800, 0x800, 0x1000)], (0x9800, 0x800), 62, "shares pages"),
    ([GOOD[0], (5, 0x3000, 0x3800, 0x5000, 0x1000), GOOD[2]], (0x9100, 0xF00), 62, "not the same modulo"),
    (GOOD, (0x9100, 0xF00), 183, "not 64 KiB"),       # 64-bit Arm
    ([(4, 0, 0, 0x2000, 0x10000), (5, 0x10000, 0x10000, 0x5000, 0x10000), (6, 0x20100, 0x30100, 0x800, 0x10000)],
     (0x30100, 0xFF00), 183, None),
])
def test_layout_rules(loads, relro, machine, problem):
    found = list(check_wheel.layout(elf(loads, relro, machine)))
    assert found == [] if problem is None else len(found) == 1 and problem in found[0], found


def wheel(folder, tag, size):
    path = folder / f"braced-1-{tag}.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("braced/data", bytes(size))  # zeros: compressed it is small
    return path


@pytest.mark.parametrize("tag, platform", [
    ("cp315-cp315-manylinux_2_28_x86_64", ("cp315", "manylinux-x86_64")),
    ("cp310-cp310-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64", ("cp310", "manylinux-aarch64")),
    ("cp313-cp313-musllinux_1_2_aarch64", ("cp313", "musllinux-aarch64")),
    ("cp312-cp312-macosx_11_0_arm64", ("cp312", "macos-arm64")),
    ("cp315-cp315-macosx_10_15_x86_64", ("cp315", "macos-x86_64")),
    ("cp314-cp314-win_amd64", ("cp314", "windows-x86_64")),
    ("cp311-cp311-win_arm64", ("cp311", "windows-arm64")),
])
def test_platform(tag, platform):
    assert size_report.platform(f"braced-1-{tag}.whl") == platform


def test_budget(tmp_path):
    rows = [{"ours": size_report.measure(wheel(tmp_path, "cp315-cp315-manylinux_2_28_x86_64", 50000)), "other": None},
            {"ours": size_report.measure(wheel(tmp_path, "cp314-cp314-win_amd64", 1000)), "other": None}]
    installed = rows[0]["ours"]["installed"]
    budget = {"limits": {"manylinux-x86_64": {"cp315": [100000, installed]}}}
    assert size_report.check_budget(rows, budget) == [f"{rows[1]['ours']['file']}: no limit for windows-x86_64 cp314"]
    budget["limits"]["manylinux-x86_64"]["cp315"][1] -= 1
    budget["limits"]["windows-x86_64"] = {"cp314": [100000, 100000]}
    assert size_report.check_budget(rows, budget) == [
        f"{rows[0]['ours']['file']}: installed {installed} bytes, 1 over the limit of {installed - 1}"]

    text = (needs.ROOT / "tools" / "size_budget.toml").read_text(encoding="utf-8")
    current = tomllib.loads(text)
    size_report.write_budget(rows, current, text, tmp_path / "new.toml")
    new = tomllib.loads((tmp_path / "new.toml").read_text(encoding="utf-8"))
    assert new["margin"] == current["margin"] and new["raised"] == current["raised"]
    assert set(new["limits"]) == {"manylinux-x86_64", "windows-x86_64"}
    assert size_report.check_budget(rows, new) == []
    limit = new["limits"]["manylinux-x86_64"]["cp315"][1]
    assert limit % 1000 == 0 and installed + current["margin"]["installed"] <= limit < installed + current["margin"]["installed"] + 1000


def test_budget_covers_what_ci_builds():
    """Every platform that CI builds wheels for has limits for every Python that it builds them for."""
    budget = tomllib.loads((needs.ROOT / "tools" / "size_budget.toml").read_text(encoding="utf-8"))
    machines = re.findall(r'"name": "([\w-]+)"', (needs.ROOT / "tools" / "ci" / "matrix.py").read_text(encoding="utf-8"))
    assert "manylinux-aarch64" in machines
    pyproject = tomllib.loads((needs.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pythons = {b.split("-")[0] for b in pyproject["tool"]["cibuildwheel"]["build"].split()}
    for machine in machines:
        assert set(budget["limits"].get(machine, {})) >= pythons, machine
