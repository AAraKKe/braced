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

URL = release.URL
TODAY = datetime.date(2027, 2, 3)


def workflow(name):
    return (needs.ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def project(version):
    return f'[project]\nname = "braced"\nversion = "{version}"\n'


def changelog(*sections, unreleased="", links=None):
    """`sections` are (version, date, body), newest first."""
    text = f"# Changelog\n\n## [Unreleased]\n\n{unreleased}\n\n"
    text += "".join(f"## [{v}] - {date}\n\n{body}\n\n" for v, date, body in sections)
    return text + (release.links([s[0] for s in sections]) if links is None else links) + "\n"


ONE = ("0.1.0", "2027-01-02", "- First.")
TWO = ("0.2.0", "2027-01-09", "- Second.")


def test_this_repository():
    release.check(*[(needs.ROOT / name).read_text(encoding="utf-8") for name in ("pyproject.toml", "CHANGELOG.md")])


def test_links():
    assert release.links([]) == f"[Unreleased]: {URL}/commits/main"
    assert release.links(["0.2.0", "0.1.0"]).split("\n") == [
        f"[Unreleased]: {URL}/compare/v0.2.0...main",
        f"[0.2.0]: {URL}/compare/v0.1.0...v0.2.0",
        f"[0.1.0]: {URL}/releases/tag/v0.1.0",
    ]


@pytest.mark.parametrize("version, text, done", [
    ("0.1.0", changelog(unreleased="- New."), False),               # before the first release
    ("0.1.0", changelog(), False),
    ("0.1.0", changelog(ONE), True),                                # the released commit
    ("0.1.1", changelog(ONE), False),
    ("0.10.0", changelog(TWO, ONE, unreleased="- New."), False),
])
def test_check_accepts(version, text, done):
    assert release.check(project(version), text) == (version, done)


@pytest.mark.parametrize("version, text, message", [
    ("0.1", changelog(), "not of the form"),
    ("0.1.0rc1", changelog(), "not of the form"),
    ("0.1.0.dev0", changelog(), "not of the form"),                 # orjson's tests want digits only
    ("0.01.0", changelog(), "not of the form"),
    ("0.1.9", changelog(TWO, ONE), "already in"),
    ("0.1.0", changelog(ONE, unreleased="- New."), "next version"), # forgotten after a release
    ("0.2.0", changelog(ONE, TWO), "falling order"),
    ("0.1.0", changelog(ONE, ONE), "falling order"),
    ("0.1.0", changelog(("0.1.0", "soon", "- First.")), "YYYY-MM-DD"),
    ("0.1.0", changelog(("0.1.0", "2027-01-02", "")), "is empty"),
    ("0.1.0", changelog(ONE, links=f"[Unreleased]: {URL}/commits/main"), "must end with these links"),
    ("0.1.0", changelog(ONE).replace("[Unreleased]\n", "[0.2.0] - 2027-01-09\n", 1), "first section"),
    ("0.1.0", "# Changelog\n", "no sections"),
])
def test_check_rejects(version, text, message):
    with pytest.raises(SystemExit, match=message):
        release.check(project(version), text)


def test_date_must_exist():
    with pytest.raises(ValueError):
        release.check(project("0.1.0"), changelog(("0.1.0", "2027-02-30", "- First.")))


def test_tag():
    assert release.check(project("0.2.0"), changelog(TWO, ONE), "v0.2.0") == ("0.2.0", True)
    for version, text, tag in [
        ("0.2.0", changelog(TWO, ONE), "v0.1.0"),
        ("0.2.0", changelog(TWO, ONE), "0.2.0"),
        ("0.2.0", changelog(TWO, ONE), "v0.2.0rc1"),
        ("0.2.0", changelog(TWO, ONE), ""),
        ("0.3.0", changelog(TWO, ONE), "v0.3.0"),                   # still in development
    ]:
        with pytest.raises(SystemExit, match="needs the version"):
            release.check(project(version), text, tag)


def test_two_releases():
    files = project("0.1.0"), changelog(unreleased="### Added\n\n- First.")
    files = release.prepare(*files, "0.1.0", TODAY)
    assert files == (project("0.1.0"), changelog(("0.1.0", TODAY, "### Added\n\n- First.")).replace("\n\n\n\n", "\n\n"))
    release.check(*files, "v0.1.0")

    pyproject, text = release.after(*files, "0.2.0")
    assert (pyproject, text) == (project("0.2.0"), files[1])
    text = text.replace("## [Unreleased]\n", "## [Unreleased]\n\n- Second.\n")
    assert release.check(pyproject, text) == ("0.2.0", False)
    # What was planned as 0.2.0 may become a patch release.
    pyproject, text = release.prepare(pyproject, text, "0.1.1", TODAY)
    release.check(pyproject, text, "v0.1.1")
    assert re.findall(r"^## .*|^- .*", text, re.M) == [
        "## [Unreleased]", f"## [0.1.1] - {TODAY}", "- Second.", f"## [0.1.0] - {TODAY}", "- First."]


def test_prepare_and_after_refuse():
    for version, text, new in [
        ("0.1.0", changelog(), "0.1.0"),                                     # nothing to release
        ("0.1.0", changelog(ONE), "0.2.0"),                                  # the same, after a release
        ("0.2.0", changelog(ONE, unreleased="- New."), "0.1.0"),             # released before
        ("0.2.0", changelog(ONE, unreleased="- New."), "0.2"),
    ]:
        with pytest.raises(SystemExit):
            release.prepare(project(version), text, new, TODAY)
    for new in ("0.1.0", "0.0.9"):
        with pytest.raises(SystemExit, match="already in"):
            release.after(project("0.1.0"), changelog(ONE), new)


@pytest.mark.parametrize("new", ["", "0.2", "0.2.0.dev0", "0.2.0\n", r"\g<0>", '0.2.0"\ndescription = "x'])
def test_only_a_version_is_written(new):
    with pytest.raises(SystemExit, match="not of the form"):
        release.after(project("0.1.0"), changelog(ONE), new)
    with pytest.raises(SystemExit, match="not of the form"):
        release.prepare(project("0.1.0"), changelog(unreleased="- New."), new, TODAY)


def test_notes():
    body = "See [a](docs/a.md#b), [c](https://example.org/x) and [d](#e)."
    text = changelog(("0.1.0", "2027-01-02", body), unreleased="- Later.")
    out = release.notes(project("0.1.0"), text.replace("- Later.", ""))
    assert out.startswith(f"See [a]({URL}/blob/v0.1.0/docs/a.md#b), [c](https://example.org/x) and [d](#e).\n")
    assert "[0.1.0]:" not in out
    assert release.notes(project("0.1.1"), text).startswith("- Later.\n")


MACHINES = [{"name": "manylinux-x86_64"}, {"name": "windows-arm64"}]


def artifacts(root, names):
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(name.encode())
    return root


COMPLETE = ["sdist/braced-0.1.0.tar.gz", "wheels-manylinux-x86_64/braced-0.1.0-cp310-cp310-manylinux_2_28_x86_64.whl",
            "wheels-manylinux-x86_64/braced-0.1.0-cp39-cp39-manylinux_2_28_x86_64.whl", "wheels-windows-arm64/braced-0.1.0-cp310-cp310-win_arm64.whl",
            "wheels-windows-arm64/braced-0.1.0-cp39-cp39-win_arm64.whl"]


def test_bundle(tmp_path):
    table = release.bundle("0.1.0", [9, 10], MACHINES, artifacts(tmp_path / "in", COMPLETE), tmp_path / "out")
    assert "| manylinux-x86_64 | 3.9, 3.10 |\n| windows-arm64 | 3.9, 3.10 |" in table
    sums = (tmp_path / "out" / "SHA256SUMS").read_text()
    assert sums == "".join(f"{hashlib.sha256(n.encode()).hexdigest()}  {n.split('/')[1]}\n" for n in sorted(COMPLETE, key=lambda n: n.split("/")[1]))
    assert {p.name for p in (tmp_path / "out").iterdir()} == {"SHA256SUMS", *(n.split("/")[1] for n in COMPLETE)}


@pytest.mark.parametrize("names", [
    COMPLETE[1:],                                                                                   # no sdist
    COMPLETE[:-2],                                                                                  # a machine without wheels
    COMPLETE[:-1],                                                                                  # a version is missing
    [*COMPLETE, "wheels-windows-arm64/braced-0.1.0-cp311-cp311-win_arm64.whl"],                     # a version too many
    [*COMPLETE, "wheels-windows-arm64/braced-0.1.0-cp310-cp310-win_arm64.win_arm64.whl"],           # a version twice
    [*COMPLETE, "sdist/other.tar.gz"],
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0.1.1-cp311-cp311-manylinux_2_28_x86_64.whl"],      # another version
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0x1.0-cp311-cp311-manylinux_2_28_x86_64.whl"],
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0.1.0-cp311-cp310-manylinux_2_28_x86_64.whl"],
    [*COMPLETE, "wheels-manylinux-x86_64/braced-0.1.0-cp310-cp310-manylinux_2_17_x86_64.whl"],      # twice
    [*COMPLETE, "wheels-manylinux-x86_64/readme.txt"],
])
def test_bundle_rejects(tmp_path, names):
    with pytest.raises(SystemExit):
        release.bundle("0.1.0", [9, 10], MACHINES, artifacts(tmp_path / "in", names), tmp_path / "out")


@pytest.mark.parametrize("machine, good, bad", [
    ("manylinux-x86_64", ["manylinux_2_24_x86_64.manylinux_2_28_x86_64", "manylinux2014_x86_64"],
     ["manylinux_2_28_aarch64", "musllinux_1_2_x86_64", "linux_x86_64", "manylinux_2_28_x86_64.musllinux_1_2_x86_64"]),
    ("manylinux-aarch64", ["manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64"], ["manylinux_2_28_x86_64"]),
    ("musllinux-x86_64", ["musllinux_1_2_x86_64"], ["manylinux_2_17_x86_64", "musllinux_1_2_aarch64"]),
    ("macos-arm64", ["macosx_11_0_arm64"], ["macosx_11_0_universal2", "macosx_11_0_x86_64"]),
    ("macos-x86_64", ["macosx_10_12_x86_64"], ["macosx_11_0_arm64"]),
    ("windows-x86_64", ["win_amd64"], ["win32", "win_arm64"]),
    ("windows-arm64", ["win_arm64"], ["win_amd64", "win_arm64.win_amd64"]),
])
def test_bundle_wants_the_platform_of_the_machine(tmp_path, machine, good, bad):
    def run(tag):
        names = ["sdist/braced-0.1.0.tar.gz", f"wheels-{machine}/braced-0.1.0-cp310-cp310-{tag}.whl"]
        release.bundle("0.1.0", [10], [{"name": machine}], artifacts(tmp_path / tag / "in", names), tmp_path / tag / "out")

    for tag in good:
        run(tag)
    for tag in bad:
        with pytest.raises(SystemExit, match="unexpected file"):
            run(tag)


def test_pythons_are_those_of_pyproject():
    text = (needs.ROOT / "pyproject.toml").read_text(encoding="utf-8")
    classifiers = re.findall(r'"Programming Language :: Python :: 3\.(\d+)"', text)
    assert release.pythons(text) == sorted(map(int, classifiers))


def test_wheels_yml_builds_those_pythons():
    """CIBW_BUILD would replace the list in pyproject.toml."""
    assert "CIBW_BUILD:" not in workflow("wheels.yml")


def test_cibuildwheel_checks_every_package_it_installs():
    """cibuildwheel installs `build` and its dependencies without hashes, and pip keeps an installed package unchecked."""
    text = (needs.ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for key in ("before-build", "before-test"):
        command = re.search(rf"^{key} = '(.*)'$", text, re.M)[1]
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


def test_publish_pypi_yml_takes_the_same_tags():
    text = workflow("publish-pypi.yml")
    number = re.search(r"^ +number='(.+?)'", text, re.M)[1]
    pattern = re.search(r'"\$GITHUB_REF_NAME" =~ (\S+) ', text)[1].replace("$number", number)
    for tag in ("v0.1.0", "v10.20.30", "v0.1", "v0.1.0.1", "v01.0.0", "v0.1.0rc1", "0.1.0", "xv0.1.0", "v0x1x0", "latest"):
        assert bool(re.search(pattern, tag)) == bool(re.fullmatch("v" + release.NUMBER, tag)), tag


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


def test_command_line(capsys, monkeypatch, tmp_path):
    for name in ("pyproject.toml", "CHANGELOG.md"):
        (tmp_path / name).write_text({"pyproject.toml": project("0.1.0")}.get(name) or changelog(unreleased="- First."), encoding="utf-8")
    monkeypatch.setattr(release, "ROOT", tmp_path)

    def run(*args):
        monkeypatch.setattr("sys.argv", ["release.py", *args])
        release.main()
        return capsys.readouterr().out

    assert run("check") == "0.1.0 is in development\n"
    run("prepare", "0.1.0")
    assert "has its section" in run("check", "--tag", "v0.1.0") and run("notes").startswith("- First.\n")
    run("next", "0.2.0")
    assert run("check") == "0.2.0 is in development\n"


def test_machines_are_those_of_the_matrix():
    assert {m["name"] for m in release.machines()} == {
        f"{system}-{processor}" for system in ("manylinux", "musllinux") for processor in ("x86_64", "aarch64")} | {
        f"{system}-{processor}" for system in ("macos", "windows") for processor in ("x86_64", "arm64")}
