"""tools/release.py, which decides what a release contains and whether it may be made."""
import datetime
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

import needs


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = load(needs.ROOT / "tools" / "release.py")
matrix = load(needs.ROOT / "tools" / "ci" / "matrix.py")
old_glibc = load(needs.ROOT / "tools" / "ci" / "test_old_glibc.py")

URL = release.URL
TODAY = datetime.date(2027, 2, 3)


def workflow(name):
    return (needs.ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def project(version):
    return f'[project]\nname = "braced"\nversion = "{version}"\n'


def changelog(*sections, links=None):
    """`sections` are (version, date, body), newest first."""
    text = "# Changelog\n\nAbout it.\n\n" + "".join(f"## [{v}] - {date}\n\n{body}\n\n" for v, date, body in sections)
    return text + (release.links([s[0] for s in sections]) if links is None else links) + "\n"


def entries(folder, **files):
    """A folder with these entries. `_` in a name stands for a dot, `p` before it for a plus sign."""
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        name = name.replace("_", ".").replace("p", "+", 1) + ".md"
        (folder / name).write_text(text, encoding="utf-8")
    return folder


ONE = ("0.1.0", "2027-01-02", "- First.")
TWO = ("0.2.0", "2027-01-09", "- Second.")


def test_this_repository():
    release.check(*[(needs.ROOT / name).read_text(encoding="utf-8") for name in ("pyproject.toml", "CHANGELOG.md")])
    release.read_entries(needs.ROOT / "changelog.d")


def test_links():
    assert release.links(["0.1.0"]) == f"[0.1.0]: {URL}/releases/tag/v0.1.0"
    assert release.links(["0.2.0", "0.1.0"]).split("\n") == [
        f"[0.2.0]: {URL}/compare/v0.1.0...v0.2.0",
        f"[0.1.0]: {URL}/releases/tag/v0.1.0",
    ]


@pytest.mark.parametrize("version, text", [("0.1.0", changelog(ONE)), ("0.2.0", changelog(TWO, ONE))])
def test_check_accepts(version, text):
    assert release.check(project(version), text) == version


@pytest.mark.parametrize("version, text, message", [
    ("0.1", changelog(ONE), "not of the form"),
    ("0.1.0rc1", changelog(ONE), "not of the form"),
    ("0.1.0.dev0", changelog(ONE), "not of the form"),              # orjson's tests want digits only
    ("0.01.0", changelog(ONE), "not of the form"),
    ("0.1.0", changelog(TWO, ONE), "newest section"),
    ("0.2.0", changelog(ONE), "newest section"),                    # not set by `prepare`
    ("0.1.0", changelog(ONE, TWO), "falling order"),
    ("0.1.0", changelog(ONE, ONE), "falling order"),
    ("0.1.0", changelog(("0.1.0", "soon", "- First.")), "YYYY-MM-DD"),
    ("0.1.0", changelog(("0.1.0", "2027-01-02", "")), "is empty"),
    ("0.1.0", changelog(ONE, links=f"[0.1.0]: {URL}"), "must end with these links"),
    ("0.1.0", changelog(ONE).replace("## ", "## [Unreleased]\n\n- New.\n\n## "), "YYYY-MM-DD"),
    ("0.1.0", "# Changelog\n", "no sections"),
    ("0.1.0", "# Changelog\n\n## [0.1.0] - 2027-01-02", "is empty"),
    ("0.1.0", changelog(("0.1.0", "2027-01-02", "- See [a](../a.md).")), r"the section of 0\.1\.0 has the relative link \.\./a\.md"),
    ("0.1.0", changelog(("0.1.0", "2027-01-02", "- A.\n\n  ```\n  x")), "code without an end"),
])
def test_check_rejects(version, text, message):
    with pytest.raises(SystemExit, match=message):
        release.check(project(version), text)


def test_date_must_exist():
    with pytest.raises(ValueError):
        release.check(project("0.1.0"), changelog(("0.1.0", "2027-02-30", "- First.")))


def test_tag(tmp_path):
    files = project("0.2.0"), changelog(TWO, ONE)
    assert release.check(*files, tag="v0.2.0") == "0.2.0"
    for tag in ("v0.1.0", "0.2.0", "v0.2.0rc1", "", "v0.3.0"):
        with pytest.raises(SystemExit, match="needs the version"):
            release.check(*files, tag=tag)
    # Between releases there may be entries, but not at a tag.
    left = release.read_entries(entries(tmp_path / "changelog.d", **{"7_fixed": "Left."}))
    assert release.check(*files, left) == "0.2.0"
    with pytest.raises(SystemExit, match=r"not in it: 7\.fixed\.md"):
        release.check(*files, left, "v0.2.0")


def test_entries(tmp_path):
    folder = tmp_path / "changelog.d"
    assert release.read_entries(folder) == {}
    entries(folder, **{"51_fixed": "A.", "51_fixed_1": "B.", "7_added": "C.", "pbig-numbers_eol": "D."})
    (folder / ".DS_Store").write_bytes(b"\xff")
    assert {p.name: kind for p, kind in release.read_entries(folder).items()} == {
        "51.fixed.md": "fixed", "51.fixed.1.md": "fixed", "7.added.md": "added", "+big-numbers.eol.md": "eol"}


@pytest.mark.parametrize("name, text, message", [
    ("51.feature.md", "Text.", "KIND is one of added, "),
    ("51.Fixed.md", "Text.", "KIND is one of"),
    ("51.md", "Text.", "KIND is one of"),
    ("51.fixed", "Text.", "KIND is one of"),
    ("51.fixed.rst", "Text.", "KIND is one of"),
    ("051.fixed.md", "Text.", "KIND is one of"),                    # towncrier takes it for 51.fixed.md
    ("numbers.fixed.md", "Text.", "KIND is one of"),
    ("51.fixed.md", "", "is empty"),
    ("+a.fixed.md", " \n\n", "is empty"),
])
def test_entries_are_rejected(tmp_path, name, text, message):
    entries(tmp_path / "changelog.d", **{"1_fixed": "Good."})
    (tmp_path / "changelog.d" / name).write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit, match=message):
        release.read_entries(tmp_path / "changelog.d")


def test_an_entry_must_be_a_file(tmp_path):
    (tmp_path / "changelog.d" / "51.fixed.md").mkdir(parents=True)
    with pytest.raises(SystemExit, match=r"51\.fixed\.md is not a file"):
        release.read_entries(tmp_path / "changelog.d")


@pytest.mark.parametrize("kinds, before, after", [
    (["security"], "0.3.5", "2.3.5"),
    (["fixed"], "0.3.5", "2.3.5"),
    (["added"], "0.4.0", "2.4.0"),
    (["eol"], "0.4.0", "2.4.0"),
    (["changed"], "0.4.0", "3.0.0"),
    (["removed"], "0.4.0", "3.0.0"),
    (["fixed", "security", "fixed"], "0.3.5", "2.3.5"),             # the highest wins
    (["fixed", "added", "security"], "0.4.0", "2.4.0"),
    (["added", "removed", "eol", "fixed"], "0.4.0", "3.0.0"),
])
def test_next_version(kinds, before, after):
    assert release.next_version("0.3.4", kinds) == before
    assert release.next_version("2.3.4", kinds) == after


@pytest.mark.skipif(not (needs.ROOT / "docs").is_dir(), reason="the source distribution has no documentation")
def test_every_kind_is_documented_and_known_to_towncrier():
    assert set(release.KINDS) == {"security", "fixed", "added", "eol", "changed", "removed"}
    text = (needs.ROOT / "pyproject.toml").read_text(encoding="utf-8").split("[tool.towncrier]\n", 1)[1].split("\n[", 1)[0]
    assert re.findall(r'\{ directory = "(\w+)", name = "', text) == list(release.KINDS)
    # The rows look like: | what changes | `kind`, `kind` | from 1.0 on | before 1.0 |
    rows = re.findall(r"^\| .+ \| (`\w+`(?:, `\w+`)*) \| (\w+) \| (\w+) \|$", (needs.ROOT / "docs" / "releases.md").read_text(encoding="utf-8"), re.M)
    part = {"major": release.MAJOR, "minor": release.MINOR, "patch": release.PATCH}
    documented = [(kind, (part[before], part[after])) for kinds, after, before in rows for kind in re.findall(r"\w+", kinds)]
    assert len(documented) == len(release.KINDS) and dict(documented) == release.KINDS
    contributing = (needs.ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert re.findall(r"^\| `(\w+)` \|", contributing, re.M) == list(release.KINDS)


def test_choose():
    some = {"a": "fixed", "b": "added"}
    assert release.choose("0.1.2", some) == ("0.2.0", "0.2.0 follows from 0.1.2 and the kinds of the entries: added, fixed")
    assert release.choose("0.1.2", some, "1.0.0") == ("1.0.0", "as given; 0.2.0 follows from 0.1.2 and the kinds of the entries: added, fixed")
    assert release.choose("0.1.2", some, "0.1.10")[0] == "0.1.10"
    for wanted in ("0.1.2", "0.1.1", "0.0.9"):
        with pytest.raises(SystemExit, match="not higher than 0.1.2"):
            release.choose("0.1.2", some, wanted)
    for wanted in ("", "0.2", "v0.2.0", "0.2.0.dev0", "0.2.0\n", r"\g<0>", '0.2.0"\ndescription = "x'):
        with pytest.raises(SystemExit, match="not of the form"):
            release.choose("0.1.2", some, wanted)
    for wanted in (None, "0.2.0"):
        with pytest.raises(SystemExit, match="nothing to release"):
            release.choose("0.1.2", {}, wanted)


def test_prepare_keeps_what_is_there():
    section = f"## [0.2.0] - {TODAY}\n\n### Added\n\n- Second."
    pyproject, text = release.prepare(project("0.1.0"), changelog(ONE), "0.2.0", section)
    assert (pyproject, text) == (project("0.2.0"), changelog(("0.2.0", TODAY, "### Added\n\n- Second."), ONE))
    with pytest.raises(SystemExit, match="is empty"):
        release.prepare(project("0.1.0"), changelog(ONE), "0.2.0", f"## [0.2.0] - {TODAY}")


def test_notes():
    """tests/test_markdown_links.py has the forms of links."""
    body = "See [a](./docs/a.md#b), [c](docs/) and `d[0](e)`."
    out = release.notes(project("0.2.0"), changelog(("0.2.0", "2027-01-09", body), ONE))
    assert out.startswith(f"See [a]({URL}/blob/v0.2.0/docs/a.md#b), [c]({URL}/tree/v0.2.0/docs/) and `d[0](e)`.\n")
    assert out.endswith(f"[docs/releases.md]({URL}/blob/v0.2.0/docs/releases.md#verifying-a-download).\n")
    assert "[0.2.0]:" not in out and "First" not in out


MACHINES = [{"name": "manylinux-x86_64"}, {"name": "windows-arm64"}]


def artifacts(root, names):
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(name.encode())
    return root


COMPLETE = ["sdist/braced-0.1.0.tar.gz", "wheels-manylinux-x86_64/braced-0.1.0-cp310-cp310-manylinux_2_28_x86_64.whl",
            "wheels-manylinux-x86_64/braced-0.1.0-cp39-cp39-manylinux_2_28_x86_64.whl", "wheels-windows-arm64/braced-0.1.0-cp310-cp310-win_arm64.whl",
            "wheels-windows-arm64/braced-0.1.0-cp39-cp39-win_arm64.whl",
            "wheels-manylinux-x86_64/braced-0.1.0-cp310-cp310t-manylinux_2_28_x86_64.whl", "wheels-windows-arm64/braced-0.1.0-cp310-cp310t-win_arm64.whl"]
PYTHONS = ["3.9", "3.10", "3.10t"]


def test_bundle(tmp_path):
    table = release.bundle("0.1.0", PYTHONS, MACHINES, artifacts(tmp_path / "in", COMPLETE), tmp_path / "out")
    assert "| manylinux-x86_64 | 3.9, 3.10, 3.10t |\n| windows-arm64 | 3.9, 3.10, 3.10t |" in table
    sums = (tmp_path / "out" / "SHA256SUMS").read_text()
    assert sums == "".join(f"{hashlib.sha256(n.encode()).hexdigest()}  {n.split('/')[1]}\n" for n in sorted(COMPLETE, key=lambda n: n.split("/")[1]))
    assert {p.name for p in (tmp_path / "out").iterdir()} == {"SHA256SUMS", *(n.split("/")[1] for n in COMPLETE)}


@pytest.mark.parametrize("names", [
    COMPLETE[1:],                                                                                   # no sdist
    [n for n in COMPLETE if "windows" not in n],                                                    # a machine without wheels
    COMPLETE[:-1],                                                                                  # a version is missing
    [n for n in COMPLETE if "cp39-win" not in n],
    [*COMPLETE, "wheels-windows-arm64/braced-0.1.0-cp311-cp311-win_arm64.whl"],                     # a version too many
    [*COMPLETE, "wheels-windows-arm64/braced-0.1.0-cp310-cp310-win_arm64.win_arm64.whl"],           # a version twice
    [*COMPLETE, "wheels-windows-arm64/braced-0.1.0-cp39-cp39t-win_arm64.whl"],
    [*COMPLETE, "sdist/other.tar.gz"],
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0.1.1-cp311-cp311-manylinux_2_28_x86_64.whl"],      # another version
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0x1.0-cp311-cp311-manylinux_2_28_x86_64.whl"],
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0.1.0-cp311-cp310-manylinux_2_28_x86_64.whl"],
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0.1.0-cp310-cp310-manylinux_2_17_x86_64.whl"],      # twice
    [*COMPLETE, "wheels-manylinux-x86_64/readme.txt"],
])
def test_bundle_rejects(tmp_path, names):
    with pytest.raises(SystemExit):
        release.bundle("0.1.0", PYTHONS, MACHINES, artifacts(tmp_path / "in", names), tmp_path / "out")


def test_bundle_without_the_wheels_that_a_machine_skips(tmp_path):
    machines = [*MACHINES, {"name": "manylinux-i686", "skip": "*-musllinux_* cp3??t-*"}]
    names = [*COMPLETE, *(f"wheels-manylinux-i686/braced-0.1.0-{p}-{p}-manylinux_2_17_i686.whl" for p in ("cp39", "cp310"))]
    table = release.bundle("0.1.0", PYTHONS, machines, artifacts(tmp_path / "in", names), tmp_path / "out")
    assert "3.10t |\n| manylinux-i686 | 3.9, 3.10 |" in table
    names.append("wheels-manylinux-i686/braced-0.1.0-cp310-cp310t-manylinux_2_17_i686.whl")
    with pytest.raises(SystemExit):
        release.bundle("0.1.0", PYTHONS, machines, artifacts(tmp_path / "more", names), tmp_path / "out2")


@pytest.mark.parametrize("machine, name", [
    ("manylinux-x86_64", "manylinux_x86_64"), ("musllinux-aarch64", "musllinux_aarch64"), ("macos-arm64", "macosx_arm64"),
    ("macos-x86_64", "macosx_x86_64"), ("windows-x86_64", "win_amd64"), ("windows-arm64", "win_arm64"),
])
def test_skip_has_the_names_of_cibuildwheel(machine, name):
    for skip, left in ((f"cp310-{name}", ["3.9", "3.10t"]), (f"*-{name}", []), (f"cp3??t-{name} cp39-*", ["3.10"]), ("*-other_*", PYTHONS)):
        assert release.wheels_of({"name": machine, "skip": skip}, PYTHONS) == left


@pytest.mark.parametrize("machine, good, bad", [
    ("manylinux-x86_64", ["manylinux_2_24_x86_64.manylinux_2_28_x86_64", "manylinux2014_x86_64"],
     ["manylinux_2_28_aarch64", "musllinux_1_2_x86_64", "linux_x86_64", "manylinux_2_28_x86_64.musllinux_1_2_x86_64"]),
    ("manylinux-aarch64", ["manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64"], ["manylinux_2_28_x86_64"]),
    ("manylinux-i686", ["manylinux2014_i686.manylinux_2_17_i686"], ["manylinux_2_28_x86_64", "linux_i686", "manylinux1_i686.manylinux_2_17_i686"]),
    ("manylinux-armv7l", ["manylinux_2_31_armv7l"], ["manylinux_2_31_aarch64", "musllinux_1_2_armv7l"]),
    ("musllinux-x86_64", ["musllinux_1_2_x86_64"], ["manylinux_2_17_x86_64", "musllinux_1_2_aarch64"]),
    ("macos-arm64", ["macosx_11_0_arm64"], ["macosx_11_0_universal2", "macosx_11_0_x86_64"]),
    ("macos-x86_64", ["macosx_10_12_x86_64"], ["macosx_11_0_arm64"]),
    ("windows-x86_64", ["win_amd64"], ["win32", "win_arm64"]),
    ("windows-arm64", ["win_arm64"], ["win_amd64", "win_arm64.win_amd64"]),
])
def test_bundle_wants_the_platform_of_the_machine(tmp_path, machine, good, bad):
    def run(tag):
        names = ["sdist/braced-0.1.0.tar.gz", f"wheels-{machine}/braced-0.1.0-cp310-cp310-{tag}.whl"]
        release.bundle("0.1.0", ["3.10"], [{"name": machine}], artifacts(tmp_path / tag / "in", names), tmp_path / tag / "out")

    for tag in good:
        run(tag)
    for tag in bad:
        with pytest.raises(SystemExit, match="unexpected file"):
            run(tag)


OLD, NEW = "manylinux2014_{0}.manylinux_2_17_{0}.manylinux_2_28_{0}", "manylinux_2_28_{0}"


@pytest.mark.parametrize("platforms, tested, message", [
    ([OLD, OLD], [0, 1], None),
    ([OLD, "musllinux_1_2_{0}", "macosx_10_12_{0}", "win_amd64", "manylinux_2_28_ppc64le"], [0], None),     # not for here
    ([OLD, NEW], [], r"no tag manylinux_2_17 or older: braced-1-cp311-cp311-manylinux_2_28_x86_64\.whl$"),
    ([NEW, OLD, "linux_{0}"], [], r"cp310-manylinux_2_28_x86_64\.whl, braced-1-cp312-cp312-linux_x86_64\.whl$"),
    ([OLD, "manylinux_2_17_i686." + NEW], [], r"older: braced-1-cp311-cp311-manylinux_2_17_i686.manylinux_2_28_x86_64\.whl$"),
    ([OLD, NEW + ".manylinux_2_17_i686"], [], r"older: braced-1-cp311-cp311-manylinux_2_28_x86_64.manylinux_2_17_i686\.whl$"),
    ([OLD, "manylinux2014_{0}"], [], r"older: braced-1-cp311-cp311-manylinux2014_x86_64\.whl$"),       # ours have both
    (["musllinux_1_2_{0}"], [], "no wheel for glibc 2.17 on x86_64"),
    ([], [], "no wheel for glibc 2.17 on x86_64"),
])
def test_no_wheel_is_left_out_on_the_old_glibc(monkeypatch, platforms, tested, message):
    asked = []
    monkeypatch.setattr(old_glibc.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(old_glibc.subprocess, "call", lambda command: asked.append(command) or 0)
    wheels = [f"wheelhouse/braced-1-cp31{i}-cp31{i}-{p.format('x86_64')}.whl" for i, p in enumerate(platforms)]
    with pytest.raises(SystemExit, match=message) as end:
        old_glibc.outside([str(needs.ROOT / w) for w in wheels])
    if message:
        assert asked == []
    else:
        assert end.value.code == 0
        assert [os.path.basename(a) for a in asked[0] if a.endswith(".whl")] == [os.path.basename(wheels[i]) for i in tested]


def test_pythons_are_those_of_pyproject():
    text = (needs.ROOT / "pyproject.toml").read_text(encoding="utf-8")
    classifiers = re.findall(r'"Programming Language :: Python :: 3\.(\d+)"', text)
    pythons = release.pythons(text)
    assert [p for p in pythons if not p.endswith("t")] == [f"3.{minor}" for minor in sorted(map(int, classifiers))]
    assert [p for p in pythons if p.endswith("t")] == ["3.14t", "3.15t"]
    assert pythons == ["3.11", "3.12", "3.13", "3.14", "3.14t", "3.15", "3.15t"]


def test_free_threaded_wheels_are_for_64_bit_systems():
    pythons = release.pythons((needs.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    normal = [p for p in pythons if not p.endswith("t")]
    for machine in release.machines():
        small = machine["name"].endswith(("i686", "armv7l"))
        assert release.wheels_of(machine, pythons) == (normal if small else pythons), machine["name"]


def test_wheels_yml_builds_those_pythons():
    """CIBW_BUILD would replace the list in pyproject.toml."""
    assert "CIBW_BUILD:" not in workflow("wheels.yml")


def test_cibuildwheel_checks_every_package_it_installs():
    """cibuildwheel installs `build` and its dependencies without hashes, and pip keeps an installed package unchecked."""
    text = (needs.ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for key in ("before-build", "before-test"):
        commands = re.findall(rf"^{key} = '(.*)'$", text, re.M)
        assert len(commands) == (2 if key == "before-test" else 1)      # and one for free-threaded Python
        for command in commands:
            assert "--force-reinstall" in command.split() and "--require-hashes" in command.split(), key


# On Windows, CreateProcess looks in System32 before the PATH, and the bash there is WSL's, not Git's.
@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="the step runs on Linux")
@pytest.mark.parametrize("answer, passed", [("1", True), ("3", True), ("0", False), ("null", False), ("", False), ("-1", False), ("1 2", False)])
def test_release_yml_needs_a_successful_run_of_ci(answer, passed):
    condition = re.search(r"^ +(if \[\[ ! \"\$passed\" =~ .*; then)$", workflow("release.yml"), re.M)[1]
    script = f"passed=$1\n{condition} exit 1; fi"
    assert (subprocess.run(["bash", "-c", script, "bash", answer]).returncode == 0) == passed


def test_release_yml_checks_the_wheels_as_ci_yml_does():
    """The same reusable workflows build the wheels and check their sizes, and the files wait for both."""
    release, ci = workflow("release.yml"), workflow("ci.yml")
    for called in ("./.github/workflows/wheels.yml", "./.github/workflows/sizes.yml"):
        assert f"uses: {called}" in release and f"uses: {called}" in ci, called
    assert re.search(r"^  bundle:\n    needs: \[build, sizes\]$", release, re.M)


def plan_of_ci_yml():
    """The step of ci.yml that decides for which platforms it builds wheels."""
    return workflow("ci.yml").split("        id: wheels\n", 1)[1].split("run: |\n", 1)[1].split("\n\n", 1)[0]


def test_ci_yml_looks_at_files_that_exist():
    """A file that is renamed must not silently stop to count."""
    files = re.search(r"files=\((.*?)\n +\)", plan_of_ci_yml(), re.S)[1]
    paths = [p.strip("'") for p in re.sub(r"#.*", "", files).split()]
    assert len(paths) > 10
    for path in paths:
        assert list(needs.ROOT.glob(path)), path


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux")
@pytest.mark.parametrize("event, asked, changed, platforms", [
    ("pull_request", "none", "src/a.py", "none"),
    ("pull_request", "none", "pyproject.toml", "all"),                          # as every release does
    ("pull_request", "none", "rust/braced-py/Cargo.toml", "all"),
    ("pull_request", "none", "tools/ci/matrix.py", "all"),
    ("push", "none", "pyproject.toml", "none"),
    ("workflow_dispatch", "none", "pyproject.toml", "none"),
    ("workflow_dispatch", "linux", "src/a.py", "linux"),
])
def test_ci_yml_builds_wheels_when_it_matters(tmp_path, event, asked, changed, platforms):
    for program in ("bash", "git"):
        if not shutil.which(program):
            needs.missing(program)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "EVENT": event, "PLATFORMS": asked,
           "GITHUB_OUTPUT": str(tmp_path / "output"),
           **{f"GIT_{who}_{what}": "a@example.org" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}
    folder = tmp_path / "repository"
    file = folder / changed
    file.parent.mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", *args], cwd=folder, env=env, check=True, capture_output=True)
    git("init", "-q")
    for text in ("before", "after"):
        file.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", text)
    subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", plan_of_ci_yml()], cwd=folder, env=env, check=True, capture_output=True)
    assert (tmp_path / "output").read_text(encoding="utf-8") == f"platforms={platforms}\n"


def step_of(name, title):
    """The script of a step of a workflow."""
    text = workflow(name).split(f"- name: {title}\n", 1)[1].split("run: |\n", 1)[1]
    return re.split(r"\n(?:      - |\n)", text, maxsplit=1)[0]


def test_release_yml_publishes_last():
    """The release becomes public after the upload to PyPI, and nothing goes on after a failure or without a pushed tag."""
    text = workflow("release.yml")
    jobs = dict(re.findall(r"^  (\w+):\n((?:    .*\n|\n|  #.*\n)+)", text.split("\njobs:\n", 1)[1] + "\n", re.M))
    for job, before in (("draft", "attest"), ("pypi", "draft"), ("publish", "pypi")):
        assert f"    needs: {before}\n" in jobs[job] and "    if: github.event_name == 'push'\n" in jobs[job], job
    assert "      name: pypi " in jobs["pypi"] and "id-token: write" in jobs["pypi"]
    assert [job for job, body in jobs.items() if "--draft=false" in body] == ["publish"]


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux")
@pytest.mark.parametrize("change, accepted", [
    (None, True),
    ("another version as well", True),
    ("missing", False),
    ("other contents", False),
    ("one more", False),
    ("no answer", False),
])
def test_release_yml_compares_with_pypi(tmp_path, change, accepted):
    for program in ("bash", "jq"):
        if not shutil.which(program):
            needs.missing(program)
    ours = {f"braced-0.1.0{end}": hashlib.sha256(end.encode()).hexdigest() for end in (".tar.gz", "-cp310-cp310-win_amd64.whl", "-cp315-cp315-win_amd64.whl")}
    (tmp_path / "release" / "files").mkdir(parents=True)
    (tmp_path / "release" / "files" / "SHA256SUMS").write_text("".join(f"{digest}  {name}\n" for name, digest in ours.items()), encoding="utf-8")
    theirs = dict(ours)
    if change == "another version as well":
        theirs |= {"braced-0.1.0.1.tar.gz": "0" * 64, "braced-0.0.9-cp310-cp310-win_amd64.whl": "0" * 64}
    elif change == "missing":
        del theirs["braced-0.1.0.tar.gz"]
    elif change == "other contents":
        theirs["braced-0.1.0.tar.gz"] = "0" * 64
    elif change == "one more":
        theirs["braced-0.1.0-cp39-cp39-win_amd64.whl"] = "0" * 64
    (tmp_path / "answer").write_text(json.dumps({"files": [{"filename": n, "hashes": {"sha256": d}} for n, d in theirs.items()]}), encoding="utf-8")
    for name, script in (("curl", "exit 22" if change == "no answer" else f"cat '{tmp_path}/answer'"), ("sleep", "exit 0")):
        (tmp_path / name).write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_REF_NAME": "v0.1.0"}
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step_of("release.yml", "PyPI has exactly the files of this run")],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert (p.returncode == 0) == accepted, p.stdout + p.stderr
    assert accepted or "::error::PyPI does not have the files" in p.stdout


def stand_in(folder, **programs):
    """Shell scripts that take the place of programs. Returns the environment in which they do."""
    for name, script in programs.items():
        (folder / name).write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        (folder / name).chmod(0o755)
    return {"PATH": f"{folder}:{os.environ['PATH']}"}


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux")
@pytest.mark.parametrize("status, theirs, accepted", [
    ("404", "", True),                                                          # the project is new
    ("200", {}, True),                                                          # the version is new
    ("200", {"braced-0.1.0.tar.gz": "1"}, True),                                # an earlier attempt stopped halfway
    ("200", {"braced-0.1.0.tar.gz": "1", "braced-0.1.0-cp310-cp310-win_amd64.whl": "2"}, True),
    ("200", {"braced-0.0.9.tar.gz": "3", "braced-0.1.0.1.tar.gz": "3", "braced-0.1.01-cp310-cp310-win_amd64.whl": "3"}, True),     # others
    ("200", {"braced-0.1.0.tar.gz": "3"}, False),                               # another build
    ("200", {"braced-0.1.0.tar.gz": "2"}, False),
    ("200", {"braced-0.1.0.tar.gz": "1", "braced-0.1.0-cp39-cp39-win_amd64.whl": "3"}, False),
    ("200", "<html>", False),
    ("200", "{}", False),
    ("200", "", False),
    ("200", "[]", False),
    ("200", '{"files": null}', False),
    ("200", '{"files": {}}', False),
    ("200", '{"files": []} {"files": []}', False),
    ("301", {}, False),
    ("403", {}, False),
    ("503", {}, False),
    ("", {}, False),                                                            # no answer
])
def test_release_yml_does_not_mix_two_builds_on_pypi(tmp_path, status, theirs, accepted, grep=None):
    for program in ("bash", "jq"):
        if not shutil.which(program):
            needs.missing(program)
    sums = tmp_path / "release" / "files" / "SHA256SUMS"
    sums.parent.mkdir(parents=True)
    sums.write_text(f"{'2' * 64}  braced-0.1.0-cp310-cp310-win_amd64.whl\n{'1' * 64}  braced-0.1.0.tar.gz\n", encoding="utf-8")
    if not isinstance(theirs, str):
        theirs = json.dumps({"files": [{"filename": n, "hashes": {"sha256": d * 64}} for n, d in theirs.items()]})
    (tmp_path / "theirs").write_text(theirs, encoding="utf-8")
    curl = f"cp theirs answer; printf %s '{status}'" if status else "printf 000; exit 28"
    env = {**stand_in(tmp_path, curl=curl, **({"grep": grep} if grep else {})), "GITHUB_REF_NAME": "v0.1.0"}
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step_of("release.yml", "PyPI has no other files of this version")],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert (p.returncode == 0) == accepted, p.stdout + p.stderr
    assert sums.exists() != accepted                                            # PyPI does not take it


def test_release_yml_uploads_nothing_if_the_comparison_fails(tmp_path):
    test_release_yml_does_not_mix_two_builds_on_pypi(tmp_path, "200", {}, False, grep="exit 2")


def test_release_yml_looks_at_pypi_right_before_the_upload():
    names = re.findall(r"^      - (?:name|uses): (.*?)(?:@.*)?$", workflow("release.yml").split("\n  pypi:\n", 1)[1].split("\n  publish:\n", 1)[0], re.M)
    assert names[-2:] == ["PyPI has no other files of this version", "pypa/gh-action-pypi-publish"]


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux")
@pytest.mark.parametrize("tag, public, latest", [
    ("v0.0.3", "", True),
    ("v0.10.0", "v0.9.1 v0.2.0", True),
    ("v0.9.2", "v0.10.0 v0.9.1", False),
    ("v1.0.0", "v0.10.0", True),
])
def test_release_yml_marks_only_the_highest_version_as_the_latest(tmp_path, tag, public, latest):
    if not shutil.which("bash"):
        needs.missing("bash")
    gh = f"""case "$*" in
  api*) printf '%s\\n' {public};;
  *isDraft*) echo true;;
  *isImmutable*) echo true;;
  *) echo "$@" >> asked;;
esac"""
    env = {**stand_in(tmp_path, gh=gh), "GITHUB_REF_NAME": tag, "GITHUB_REPOSITORY": "o/r"}
    step = workflow("release.yml").split("- name: Publish it\n", 1)[1].split("run: |\n", 1)[1]
    subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step], cwd=tmp_path, env=env, check=True)
    assert (tmp_path / "asked").read_text(encoding="utf-8") == f"release edit {tag} --draft=false{'' if latest else ' --latest=false'}\n"


COMMIT, OBJECT = "c" * 40, "d" * 40
REF = {"object": {"type": "tag", "sha": OBJECT}}
TAG = {"tag": "v0.1.0", "object": {"type": "commit", "sha": COMMIT}, "verification": {"verified": True}}


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux")
@pytest.mark.parametrize("ref, tag, accepted", [
    (REF, TAG, True),
    (REF, {**TAG, "verification": {"verified": False}}, False),
    (REF, {**TAG, "tag": "v0.0.9"}, False),                                     # another tag under this name
    (REF, {**TAG, "object": {"type": "commit", "sha": "e" * 40}}, False),       # moved after the run began
    (REF, {**TAG, "object": {"type": "tag", "sha": COMMIT}}, False),
    ({"object": {"type": "commit", "sha": COMMIT}}, TAG, False),                # not annotated
    (REF, None, False),                                                         # the request fails
])
def test_release_yml_binds_the_tag_to_the_commit(tmp_path, ref, tag, accepted):
    """The step of release.yml itself, with a `gh` that answers from files."""
    for program in ("bash", "jq"):
        if not shutil.which(program):
            needs.missing(program)
    step = workflow("release.yml").split("- name: The tag is signed for this commit", 1)[1].split("run: |\n", 1)[1].split("\n      - ", 1)[0]
    for name, answer in (("ref", ref), ("tag", tag)):
        if answer:
            (tmp_path / name).write_text(json.dumps(answer), encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text(f"""#!/bin/bash
case "$1 $2 $3" in
  "api repos/o/r/git/ref/tags/v0.1.0 --jq") exec jq -r "$4" '{tmp_path}/ref';;
  "api repos/o/r/git/tags/{OBJECT} --jq") exec jq -r "$4" '{tmp_path}/tag';;
esac
exit 1
""", encoding="utf-8")
    gh.chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "o/r", "GITHUB_REF_NAME": "v0.1.0", "GITHUB_SHA": COMMIT}
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step], env=env, capture_output=True, text=True)
    assert (p.returncode == 0) == accepted, p.stdout + p.stderr
    assert accepted or "::error::v0.1.0 is not a signed tag" in p.stdout


def test_all_means_all_machines():
    assert {m["os"] for m in matrix.MACHINES} == matrix.SYSTEMS["all"]


@pytest.mark.parametrize("pythons", ["315,315", "3.15", ""])
def test_matrix_rejects(monkeypatch, pythons):
    monkeypatch.setattr("sys.argv", ["matrix.py", "benchmarks", "all", "--pythons", pythons])
    with pytest.raises(SystemExit):
        matrix.main()


@pytest.fixture
def copy(tmp_path, monkeypatch):
    """What a release changes, with the settings of this repository."""
    for name in ("pyproject.toml", "CHANGELOG.md"):
        shutil.copyfile(needs.ROOT / name, tmp_path / name)
    monkeypatch.setattr(release, "ROOT", tmp_path)
    return tmp_path


@pytest.fixture
def run(copy, capsys, monkeypatch):
    def run(*args):
        monkeypatch.setattr("sys.argv", ["release.py", *args])
        release.main()
        return capsys.readouterr().out
    return run


def contents(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def section_of(version):
    """What stands in for towncrier where the tests are not about it."""
    return lambda *_: f"## [{version}] - {TODAY}\n\n### Fixed\n\n- New."


def test_command_line(copy, run, monkeypatch):
    version = release.read_version((copy / "pyproject.toml").read_text(encoding="utf-8"))
    new = release.next_version(version, ["fixed"])
    assert run("check") == f"{version} has its section in the changelog. Entries since then: none\n"
    assert run("check", "--tag", "v" + version)
    entries(copy / "changelog.d", **{"1_fixed": "New."})
    assert run("check").endswith(f": 1, which make {new}\n")
    with pytest.raises(SystemExit, match="not in it: 1.fixed.md"):
        run("check", "--tag", "v" + version)
    monkeypatch.setattr(release, "render", section_of(new))
    assert run("prepare", "--local").startswith(f"Prepared {new} ({new} follows from {version} ")
    assert set(contents(copy)) == {"pyproject.toml", "CHANGELOG.md"}
    assert run("check", "--tag", "v" + new) and run("notes").startswith("### Fixed\n\n- New.\n")
    for path in ("pyproject.toml", "CHANGELOG.md"):
        assert b"\r" not in (copy / path).read_bytes()


def test_a_failure_changes_nothing(copy, run, monkeypatch):
    before = contents(copy)
    for args in ([], ["9.0.0"]):
        with pytest.raises(SystemExit, match="nothing to release"):
            run("prepare", "--local", *args)
    entries(copy / "changelog.d", **{"1_fixed": "One.", "2_fixed": "Two."})
    before = contents(copy)
    with pytest.raises(SystemExit, match="not higher than"):
        run("prepare", "--local", "0.0.0")
    monkeypatch.setattr(release, "render", section_of("8.0.0"))
    with pytest.raises(SystemExit):
        run("prepare", "--local", "9.0.0")
    monkeypatch.setattr(release, "render", section_of("9.0.0"))
    unlink = release.Path.unlink

    def fail(path):
        if path.name == "2.fixed.md":
            raise PermissionError(path)
        unlink(path)
    monkeypatch.setattr(release.Path, "unlink", fail)
    with pytest.raises(PermissionError):
        run("prepare", "--local", "9.0.0")
    assert contents(copy) == before


@pytest.fixture
def github(tmp_path, monkeypatch, capsys):
    """A clone of a repository that has v0.1.0, with a `gh` that answers from files and notes what it is
    asked, a `gpg` that signs nothing, and an `ssh` that finds GitHub in a folder. Returns functions for git and
    for the script."""
    if sys.platform == "win32":
        pytest.skip("the programs that stand in for others are shell scripts")
    if not shutil.which("git"):
        needs.missing("git")
    programs, clone, origin = tmp_path / "bin", tmp_path / "clone", tmp_path / "AAraKKe" / "braced.git"
    programs.mkdir()
    for name, script in {
        "gh": f"""echo "$@" >> '{tmp_path}/asked'; if [ "$1" = api ]; then cat '{tmp_path}/runs'; else echo https://example.org/pull/1; fi""",
        "gpg": """cat > /dev/null; printf '\\n[GNUPG:] SIG_CREATED \\n' >&2; printf -- '-----BEGIN PGP SIGNATURE-----\\n\\nx\\n-----END PGP SIGNATURE-----\\n'""",
        "ssh": f"""cd '{tmp_path}' && for command; do :; done && eval "git ${{command#git-}}\"""",
    }.items():
        (programs / name).write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        (programs / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_SSH", str(programs / "ssh"))
    monkeypatch.setenv("GIT_SSH_VARIANT", "simple")
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    for who in ("AUTHOR", "COMMITTER"):
        for what in ("NAME", "EMAIL"):
            monkeypatch.setenv(f"GIT_{who}_{what}", "a@example.org")

    def git(*args):
        return subprocess.run(["git", *args], cwd=clone, check=True, capture_output=True, encoding="utf-8").stdout.strip()

    def commit(message, **files):
        for name, text in files.items():
            (clone / name).write_text(text, encoding="utf-8")
        git("add", "--all")
        git("commit", "--quiet", "--message", message)
        return git("rev-parse", "HEAD")

    def ci(*conclusions):
        runs = [{"conclusion": c, "status": "completed" if c else "in_progress", "html_url": "https://example.org/run"} for c in conclusions]
        (tmp_path / "runs").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")

    def script(*args):
        monkeypatch.setattr("sys.argv", ["release.py", *args])
        release.main()
        return capsys.readouterr().out
    clone.mkdir()
    git("init", "--quiet", "--bare", str(origin))
    git("init", "--quiet", "--initial-branch", "main")
    git("config", "gpg.program", str(programs / "gpg"))
    git("remote", "add", "origin", "git@github.com:AAraKKe/braced.git")
    commit("Release 0.1.0", **{"pyproject.toml": project("0.1.0"), "CHANGELOG.md": changelog(ONE)})
    git("tag", "v0.1.0")
    entries(clone / "changelog.d", **{"7_fixed": "New."})
    commit("Fix it")
    git("push", "--quiet", "--tags", "origin", "main")
    monkeypatch.setattr(release, "ROOT", clone)
    monkeypatch.setattr(release, "render", section_of("0.1.1"))
    git.folder, git.commit, git.ci, git.asked = clone, commit, ci, tmp_path / "asked"
    return git, script


def merge_release(git, script):
    """`prepare`, and the pull request merged as one commit. Returns the commit."""
    script("prepare")
    git("switch", "--quiet", "main")
    git("merge", "--quiet", "--squash", "release-0.1.1")
    git("commit", "--quiet", "--message", "Release 0.1.1 (#8)")
    git("push", "--quiet", "origin", "main")
    return git("rev-parse", "HEAD")


def test_prepare_opens_a_pull_request(github):
    git, script = github
    out = script("prepare")
    assert out.startswith("Prepared 0.1.1 (") and out.endswith("https://example.org/pull/1\n")
    assert git("log", "--format=%s", "origin/main..origin/release-0.1.1") == "Release 0.1.1"
    assert git("diff", "--name-status", "origin/main", "origin/release-0.1.1").split() == ["M", "CHANGELOG.md", "D", "changelog.d/7.fixed.md", "M", "pyproject.toml"]
    assert git("status", "--porcelain") == ""
    asked = git.asked.read_text(encoding="utf-8")
    assert asked.startswith("pr create --repo AAraKKe/braced --base main --head release-0.1.1 --title Release 0.1.1 --body 0.1.1 follows from 0.1.0")


def test_ci_yml_does_not_cancel_the_run_of_a_release(github):
    """The group of a release is its own. ci.yml knows it by its title."""
    group = re.search(r"^concurrency:\n.*?^  group: >-\n(.*?)^  #", workflow("ci.yml"), re.M | re.S)[1]
    titles = re.findall(r"startsWith\(github\.event\.head_commit\.message, '([^']+)'\)", group)
    assert titles == ["Release ", "Merge commit from fork"] and re.search(r"&& github\.sha \|\| 'any' \}\}$", group.rstrip())
    git, script = github
    script("prepare")
    assert git("log", "-1", "--format=%s", "origin/release-0.1.1").startswith(titles[0])
    assert " --title Release 0.1.1 " in git.asked.read_text(encoding="utf-8")


WEEKLY = sorted(p.name for p in (needs.ROOT / ".github" / "workflows").glob("*.yml") if "  schedule:\n" in p.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", WEEKLY)
def test_forks_run_the_weekly_workflows_only_by_hand(name):
    """The first job has the condition, and all others wait for one that has it."""
    guard = "    if: github.event_name != 'schedule' || !github.event.repository.fork\n"
    text = workflow(name)
    jobs = re.split(r"^  (?=[\w-]+:\n)", text.split("\njobs:\n", 1)[1], flags=re.M)[1:]
    first = jobs[0].split(":", 1)[0]
    assert {"audit.yml", "fuzz.yml", "linux-32bit.yml", "packages.yml"} <= set(WEEKLY)
    assert guard in jobs[0]
    assert all(guard in job or f"    needs: {first}\n" in job for job in jobs)


@pytest.mark.parametrize("address, accepted", [
    ("https://github.com/AAraKKe/braced", True),
    ("https://github.com/AAraKKe/braced.git", True),
    ("https://github.com/AAraKKe/braced/", True),
    ("https://name@github.com/AAraKKe/braced.git", True),
    ("https://name:token@github.com/AAraKKe/braced.git", True),
    ("git@github.com:AAraKKe/braced.git", True),
    ("git@github.com:/AAraKKe/braced", True),
    ("github.com:AAraKKe/braced.git", True),
    ("ssh://git@github.com/AAraKKe/braced.git", True),
    ("ssh://git@github.com:22/AAraKKe/braced.git", True),
    ("ssh://git@ssh.github.com:443/AAraKKe/braced.git", True),
    ("https://github.com/someone/braced.git", False),
    ("https://github.com/AAraKKe/braced-py", False),
    ("https://github.com/AAraKKe/bracedXgit", False),
    ("https://example.org/AAraKKe/braced.git", False),
    ("https://example.org/github.com/AAraKKe/braced.git", False),
    ("https://github.com.example.org/AAraKKe/braced.git", False),
    ("https://github.com@example.org/AAraKKe/braced.git", False),
    ("https://example.org?@github.com/AAraKKe/braced.git", False),              # the address ends before the @
    ("https://example.org#@github.com/AAraKKe/braced.git", False),
    ("https://example.org\\@github.com/AAraKKe/braced.git", False),
    ("ssh://example.org?@github.com/AAraKKe/braced.git", False),
    ("https://notgithub.com/AAraKKe/braced.git", False),
    ("git@example.org:AAraKKe/braced.git", False),
    ("git@example.org:github.com/AAraKKe/braced.git", False),
    ("ssh://git@example.org/AAraKKe/braced.git", False),
    ("/home/me/AAraKKe/braced.git", False),
])
def test_the_remote_must_be_on_github(monkeypatch, address, accepted):
    asked = []
    monkeypatch.setattr(release, "run", lambda *command: asked.append(command[1]) or address)
    if accepted:
        release.fetch()
    else:
        with pytest.raises(SystemExit, match="releases are made in"):
            release.fetch()
    assert asked == ["remote", "fetch"][:1 + accepted]


@pytest.mark.parametrize("problem, message", [
    ("uncommitted", "not committed"),
    ("behind", "not the newest commit of main"),
    ("another branch", "not the newest commit of main"),
    ("a fork", "releases are made in"),
    ("the branch exists", "there is a branch release-0.1.1 already"),
    ("the branch exists on GitHub", "there is a branch release-0.1.1 already"),
    ("a secret", r"\+hole\.security\.md: a security fix"),
])
def test_prepare_refuses_and_changes_nothing(github, problem, message):
    git, script = github
    if problem == "uncommitted":
        (git.folder / "notes.txt").write_text("x", encoding="utf-8")
    elif problem == "behind":
        git("reset", "--quiet", "--hard", "HEAD^")
        entries(git.folder / "changelog.d", **{"7_fixed": "New."})
        git("add", "--all")
        git("commit", "--quiet", "--message", "Mine")
    elif problem == "another branch":
        git("switch", "--quiet", "--create", "change")
        git.commit("More", more="x")
    elif problem == "a fork":
        git("remote", "set-url", "origin", "https://github.com/someone/braced.git")
    elif problem == "the branch exists":
        git("branch", "release-0.1.1")
    elif problem == "the branch exists on GitHub":
        git("push", "--quiet", "origin", "main:refs/heads/release-0.1.1")
        git("update-ref", "-d", "refs/remotes/origin/release-0.1.1")
    else:
        entries(git.folder / "changelog.d", phole_security="A hole.")
    before = contents(git.folder / "changelog.d"), git("rev-parse", "HEAD"), git("status", "--porcelain")
    with pytest.raises(SystemExit, match=message):
        script("prepare")
    assert (contents(git.folder / "changelog.d"), git("rev-parse", "HEAD"), git("status", "--porcelain")) == before
    assert not git.asked.exists() and ("the branch exists" in problem or "release-0.1.1" not in git("branch", "--all"))
    if problem == "a secret":                                       # for the private fork of the advisory
        assert script("prepare", "--local").startswith("Prepared 0.1.1 (")
        assert not git.asked.exists() and "release-0.1.1" not in git("branch", "--all")


def test_prepare_says_how_to_go_on(github):
    git, script = github
    hook = git.folder / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho no network >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    with pytest.raises(SystemExit, match="no network") as error:
        script("prepare")
    hook.unlink()
    left = str(error.value).split("go on with these commands:\n\n")[1]
    assert left.startswith("git push ") and "\ngh pr create " in left
    subprocess.run(["sh", "-ec", left], cwd=git.folder, check=True, capture_output=True)
    assert git("log", "--format=%s", "origin/main..origin/release-0.1.1") == "Release 0.1.1"
    assert git.asked.read_text(encoding="utf-8").startswith("pr create ")


def test_tag(github, monkeypatch):
    git, script = github
    with pytest.raises(SystemExit, match="v0.1.0 exists already"):
        script("tag", "--yes")
    commit = merge_release(git, script)
    git.commit("Merged after the release", more="x")
    git("push", "--quiet", "origin", "main")
    for conclusions, message in (((), "there is no run"), ((None,), "in_progress"), (("failure", "cancelled"), "failure, .*cancelled")):
        git.ci(*conclusions)
        with pytest.raises(SystemExit, match=f"ci has not passed for {commit[:7]} on main: .*{message}"):
            script("tag", "--yes")
    git.ci("failure", "success")
    for answer in ("", "n", "v0.1.1"):
        monkeypatch.setattr("builtins.input", lambda _, answer=answer: answer)
        with pytest.raises(SystemExit, match="nothing was tagged"):
            script("tag")
    assert git("tag", "--list") == "v0.1.0"
    monkeypatch.setattr("builtins.input", lambda _: "y")
    out = script("tag")
    assert "Release 0.1.1 (#8)" in out and "Fix it" in out and "Merged after" not in out and "Pushed v0.1.1." in out
    assert git("ls-remote", "origin", "refs/tags/v0.1.1^{}").split()[0] == commit
    assert git("cat-file", "-t", "v0.1.1") == "tag" and "BEGIN PGP SIGNATURE" in git("cat-file", "tag", "v0.1.1")
    assert f"head_sha={commit}" in git.asked.read_text(encoding="utf-8")
    with pytest.raises(SystemExit, match="v0.1.1 exists already"):
        script("tag", "--yes")


def test_tag_goes_on_after_a_failed_push(github):
    git, script = github
    commit = merge_release(git, script)
    git.ci("success")
    git("tag", "v0.1.1", "v0.1.0")
    with pytest.raises(SystemExit, match="for another commit"):
        script("tag", "--yes")
    git("tag", "--force", "v0.1.1", commit)                         # without a signature, which release.yml would refuse
    script("tag", "--yes")
    assert git("ls-remote", "origin", "refs/tags/v0.1.1^{}").split()[0] == commit
    assert "BEGIN PGP SIGNATURE" in git("cat-file", "tag", "v0.1.1")


def test_tag_takes_the_commit_that_set_the_version(github):
    git, script = github
    commit = merge_release(git, script)
    git.commit("Another table", **{"pyproject.toml": project("0.1.1") + '\n[tool.other]\nversion = "3"\n'})
    entries(git.folder / "changelog.d", **{"9_fixed": "Later."})
    (git.folder / "changelog.d" / ".gitkeep").write_text("", encoding="utf-8")
    git.commit("Later")
    git("push", "--quiet", "origin", "main")
    git.ci("success")
    script("tag", "--yes")
    assert git("ls-remote", "origin", "refs/tags/v0.1.1^{}").split()[0] == commit


def test_tag_refuses_entries_that_are_left(github):
    git, script = github
    git.commit("Release by hand", **{"pyproject.toml": project("0.1.1"), "CHANGELOG.md": changelog(("0.1.1", "2027-01-09", "- By hand."), ONE)})
    git("push", "--quiet", "origin", "main")
    with pytest.raises(SystemExit, match=r"not in it: 7\.fixed\.md"):
        script("tag", "--yes")


@pytest.fixture
def towncrier():
    """The workflow `changelog` is sure to run these tests: it installs towncrier. The test packages of `ci`
    do not include it, so BRACED_REQUIRE_ALL does not ask for it."""
    return pytest.importorskip("towncrier", reason="needs towncrier (pip install --group changelog)")


def test_prepare_with_towncrier(copy, run, towncrier, monkeypatch):
    class date(datetime.date):
        today = classmethod(lambda cls: TODAY)
    monkeypatch.setattr(release.datetime, "date", date)
    settings = (copy / "pyproject.toml").read_text(encoding="utf-8")
    (copy / "pyproject.toml").write_text(re.sub(r'(?m)^version = ".*"$', 'version = "0.1.0"', settings), encoding="utf-8")
    (copy / "CHANGELOG.md").write_text(changelog(ONE), encoding="utf-8")
    entries(copy / "changelog.d", **{
        "61_security": "`loads` refuses it.", "9_fixed": "`dumps` writes “é” as [documented](docs/a.md)\nin the second line.\n",
        "10_fixed": "Ten.", "15_fixed_2": "Fifteen.", "pname_added": "An option.\n\n```python\nx = 1\n```", "12_eol": "CPython 3.10.",
        "13_changed": "Changed.", "14_removed": "Removed."})
    assert run("prepare", "--local") == "Prepared 0.2.0 (0.2.0 follows from 0.1.0 and the kinds of the entries: added, changed, removed, eol, fixed, security).\n"

    def link(number):
        return f"([#{number}]({URL}/pull/{number}))"
    body = f"""### Added

- An option.

  ```python
  x = 1
  ```

### Changed

- Changed. {link(13)}

### Removed

- Removed. {link(14)}

### End of support

- CPython 3.10. {link(12)}

### Fixed

- `dumps` writes “é” as [documented](docs/a.md)
  in the second line. {link(9)}
- Ten. {link(10)}
- Fifteen. {link(15)}

### Security

- `loads` refuses it. {link(61)}"""
    assert (copy / "CHANGELOG.md").read_bytes().decode() == changelog(("0.2.0", TODAY, body), ONE)
    assert set(contents(copy)) == {"pyproject.toml", "CHANGELOG.md"}
    assert run("check", "--tag", "v0.2.0")

    # The next one, with a version of the maintainer's choice.
    entries(copy / "changelog.d", **{"70_fixed": "More."})
    assert run("prepare", "--local", "1.0.0").startswith("Prepared 1.0.0 (as given; 0.2.1 follows from 0.2.0 ")
    assert (copy / "CHANGELOG.md").read_bytes().decode() == changelog(
        ("1.0.0", TODAY, f"### Fixed\n\n- More. {link(70)}"), ("0.2.0", TODAY, body), ONE)


def test_a_failure_of_towncrier_changes_nothing(copy, run, towncrier):
    entries(copy / "changelog.d", **{"1_fixed": "One."})
    settings = (copy / "pyproject.toml").read_text(encoding="utf-8")
    (copy / "pyproject.toml").write_text(settings.replace("[tool.towncrier]\n", '[tool.towncrier]\ntemplate = "missing.md"\n'), encoding="utf-8")
    before = contents(copy)
    with pytest.raises(SystemExit, match="towncrier failed"):
        run("prepare", "--local")
    assert contents(copy) == before


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux")
@pytest.mark.parametrize("changes, passed", [
    ({"src/a.py": "2"}, False),
    ({"csrc/a.c": "2", "tests/a.py": "2"}, False),
    ({"rust/a.rs": "2"}, False),
    ({"src/a.py": None}, False),
    ({"src/a.py": "2", "changelog.d/1.fixed.md": "Old."}, True),
    ({"src/a.py": "2", "changelog.d/2.fixed.md": "New."}, True),
    ({"src/a.py": "2", "changelog.d/+name.added.md": "New."}, True),
    ({"src/a.py": "2", "changelog.d/1.fixed.md": None}, False),
    ({"src/a.py": "2", "CHANGELOG.md": "- New."}, False),                                           # the old way
    ({"tests/a.py": "2", "docs/a.md": "2", "tools/a.py": "2", "CHANGELOG.md": "2"}, True),
    ({"pyproject.toml": "0.0.1", "CHANGELOG.md": "2", "changelog.d/1.fixed.md": None}, True),       # a release
    ({"pyproject.toml": "0.0.1", "CHANGELOG.md": "2", "src/a.py": "2"}, True),                      # with its fix
])
def test_changelog_yml_wants_an_entry(tmp_path, towncrier, changes, passed):
    """The step of changelog.yml itself, on the merge of a pull request."""
    for program in ("bash", "git"):
        if not shutil.which(program):
            needs.missing(program)
    step = workflow("changelog.yml").split("- name: A change to src/, csrc/ or rust/ has an entry\n", 1)[1].split("run: |\n", 1)[1].split("\n      # ", 1)[0]
    settings = re.sub(r'(?m)^version = ".*"$', 'version = "0.0.0"', (needs.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    env = {"PATH": f"{os.path.dirname(sys.executable)}:{os.environ['PATH']}", "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1",
           **{f"GIT_{who}_{what}": "a@example.org" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True, capture_output=True)

    def commit(files):
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(exist_ok=True)
            if text is None:
                path.unlink()
            else:
                path.write_text(settings.replace('"0.0.0"', f'"{text}"') if name == "pyproject.toml" else text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "x")

    git("init", "-q", "-b", "main")
    commit({"pyproject.toml": "0.0.0", "CHANGELOG.md": "1", "src/a.py": "1", "changelog.d/1.fixed.md": "Before."})
    git("switch", "-q", "-c", "change")
    commit(changes)
    git("switch", "-q", "main")
    commit({"src/b.py": "1", "changelog.d/3.fixed.md": "Merged in between."})
    git("merge", "-q", "--no-ff", "-m", "x", "change")
    p = subprocess.run(["bash", "-e", "-c", step], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert (p.returncode == 0) == passed, p.stdout + p.stderr
    assert passed or "::error::" in p.stdout


def test_machines_are_those_of_the_matrix():
    assert {m["name"] for m in release.machines()} == {
        f"{system}-{processor}" for system in ("manylinux", "musllinux") for processor in ("x86_64", "aarch64")} | {
        "manylinux-i686", "manylinux-armv7l"} | {
        f"{system}-{processor}" for system in ("macos", "windows") for processor in ("x86_64", "arm64")}


@pytest.mark.parametrize("machine, processors, tested", [
    ("x86_64", ["x86_64", "x86_64"], "x86_64"),
    ("x86_64", ["i686", "i686"], "i686"),
    ("x86_64", ["i686", "x86_64"], "x86_64"),       # one for i686 does not take the place of the machine's own
    ("x86_64", ["x86_64", "i686"], "x86_64"),
    ("aarch64", ["x86_64", "aarch64"], "aarch64"),
    ("aarch64", ["x86_64"], None),
    ("aarch64", ["i686"], None),                    # that would need an emulator
    ("x86_64", [], None),
])
def test_wheels_that_are_tested_on_an_old_glibc(monkeypatch, machine, processors, tested):
    old = load(needs.ROOT / "tools" / "ci" / "test_old_glibc.py")
    commands = []
    monkeypatch.setattr(old.platform, "machine", lambda: machine)
    monkeypatch.setattr(old.subprocess, "call", lambda command: commands.append(command) or 0)
    wheels = [f"braced-1-cp31{i}-cp31{i}-manylinux2014_{p}.manylinux_2_17_{p}.whl" for i, p in enumerate(processors)]
    with pytest.raises(SystemExit) as end:
        old.outside([str(needs.ROOT / "wheelhouse" / w) for w in wheels])
    if tested is None:
        assert end.value.code == f"no wheel for glibc 2.17 on {machine}" and not commands
    else:
        assert end.value.code == 0 and old.IMAGES[tested] in commands[0]
        assert [os.path.basename(a) for a in commands[0] if a.endswith(".whl")] == [w for w in wheels if w.endswith(f"_{tested}.whl")]
