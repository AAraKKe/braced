"""Version, changelog and files of a release. .github/RELEASING.md describes the whole process.

    python tools/release.py check [--tag vX.Y.Z]     do the version, the changelog, its entries and the tag agree?
    python tools/release.py prepare [X.Y.Z]          for a release: sets the version, writes its section of the changelog
    python tools/release.py notes                    the release notes, from the changelog
    python tools/release.py bundle ARTIFACTS OUT     collect the files of a release, with checksums

A change that users notice adds a file to changelog.d/, as CONTRIBUTING.md describes. `prepare` makes a
section of CHANGELOG.md from these files, with towncrier, and removes them. The kinds of the entries
decide the version. pyproject.toml has the version of the last release until then. The commit with the
new version is the release.

CI runs `check` on every change, and .github/workflows/release.yml uses the rest except `prepare`. Only
`prepare` needs more than the standard library: python -m pip install --group changelog
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "https://github.com/AAraKKe/braced"
NUMBER = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
VERSION_LINE = re.compile(r'^version = "(.+)"$', re.M)

# The kinds of entries, and which part of the version each one raises: before 1.0, and from 1.0 on.
# These are the rules in docs/releases.md, and [tool.towncrier] in pyproject.toml has the headings.
# tests/test_release.py compares the three.
MAJOR, MINOR, PATCH = 0, 1, 2
KINDS = {
    "added": (MINOR, MINOR),
    "changed": (MINOR, MAJOR),
    "removed": (MINOR, MAJOR),
    "eol": (MINOR, MINOR),          # support for a version of CPython that has reached its end of life
    "fixed": (PATCH, PATCH),
    "security": (PATCH, PATCH),
}
# The number of the pull request, or + and any name. A number after the kind tells two entries apart.
ENTRY = re.compile(r"(?:[1-9]\d*|\+[\w-]+)\.([a-z]+)(?:\.[1-9]\d*)?\.md", re.A)


def number(version):
    return tuple(map(int, version.split(".")))


def read_version(pyproject):
    version = VERSION_LINE.search(pyproject)[1]
    if not re.fullmatch(NUMBER, version):
        raise SystemExit(f"pyproject.toml: the version {version} is not of the form X.Y.Z")
    return version


def with_version(pyproject, version):
    if not re.fullmatch(NUMBER, version):
        raise SystemExit(f"the version {version!r} is not of the form X.Y.Z")
    return VERSION_LINE.sub(f'version = "{version}"', pyproject, count=1)


def pythons(pyproject):
    """The minor versions of CPython that cibuildwheel is told to build for, in pyproject.toml."""
    build = re.search(r'^build = "(.+)"$', pyproject, re.M)[1]
    return sorted(int(re.fullmatch(r"cp3(\d+)-\*", pattern)[1]) for pattern in build.split())


def split(changelog):
    """The changelog as (text above the sections, [(heading, body)], link definitions)."""
    head, *rest = re.split(r"^## ", changelog, flags=re.M)
    sections = [tuple(part.split("\n", 1)) for part in rest]
    if not sections:
        raise SystemExit("CHANGELOG.md has no sections")
    title, last = sections[-1]
    links = re.search(r"^\[[^\]\n]+\]: ", last, re.M)
    at = links.start() if links else len(last)
    sections[-1] = title, last[:at]
    return head, [(title.strip(), body.strip()) for title, body in sections], last[at:].strip()


def links(versions):
    """The link definitions that belong to these released versions, newest first."""
    return "\n".join(f"[{version}]: {URL}/" + (f"compare/v{before}...v{version}" if before else f"releases/tag/v{version}")
                     for version, before in zip(versions, [*versions[1:], None]))


def released(sections):
    """The versions that have a section, newest first."""
    versions = []
    for title, body in sections:
        match = re.fullmatch(rf"\[({NUMBER})\] - (\d{{4}}-\d\d-\d\d)", title)
        if not match:
            raise SystemExit(f"CHANGELOG.md: the heading `## {title}` is not of the form `## [X.Y.Z] - YYYY-MM-DD`")
        datetime.date.fromisoformat(match[2])
        if not body:
            raise SystemExit(f"CHANGELOG.md: the section of {match[1]} is empty")
        versions.append(match[1])
    return versions


def read_entries(folder):
    """The entries for the next release as {path: kind}. Git does not keep the folder when it is empty."""
    entries = {}
    for path in sorted(folder.glob("[!.]*")):
        match = ENTRY.fullmatch(path.name)
        if not match or match[1] not in KINDS:
            raise SystemExit(f"{folder.name}/{path.name}: the name must be NUMBER.KIND.md or +NAME.KIND.md, where KIND is one of {', '.join(KINDS)}")
        if not path.read_text(encoding="utf-8").strip():
            raise SystemExit(f"{folder.name}/{path.name} is empty")
        entries[path] = match[1]
    return entries


def next_version(version, kinds):
    """The version that follows `version` with changes of these kinds."""
    parts = number(version)
    part = min(KINDS[kind][parts >= (1, 0, 0)] for kind in kinds)
    return ".".join(map(str, (*parts[:part], parts[part] + 1, 0, 0)[:3]))


def check(pyproject, changelog, entries=(), tag=None):
    """Returns the version, which is that of the newest section of the changelog."""
    version = read_version(pyproject)
    _, sections, defined = split(changelog)
    versions = released(sections)
    numbers = [number(v) for v in versions]
    if numbers != sorted(set(numbers), reverse=True):
        raise SystemExit("CHANGELOG.md: the versions must be in falling order, each once")
    if defined != links(versions):
        raise SystemExit(f"CHANGELOG.md must end with these links:\n\n{links(versions)}")
    if version != versions[0]:
        raise SystemExit(f"pyproject.toml has the version {version}, but the newest section of CHANGELOG.md is {versions[0]}. "
                         "Only `python tools/release.py prepare` changes the two")
    if tag is not None and tag != "v" + version:
        raise SystemExit(f"the tag {tag} needs the version {tag[1:]} in pyproject.toml and a section for it in CHANGELOG.md")
    if tag is not None and entries:
        raise SystemExit(f"the tag {tag} needs a changelog with all changes, but these are not in it: {', '.join(p.name for p in entries)}")
    return version


def render(root, version, today):
    """The section of the changelog that towncrier makes from the entries."""
    command = [sys.executable, "-m", "towncrier", "build", "--draft", "--dir", str(root), "--version", version, "--date", str(today)]
    # As a draft, towncrier only prints the section: it would also stage its changes in Git, and it does not know about the links.
    p = subprocess.run(command, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
    if p.returncode:
        raise SystemExit(f"{p.stderr}towncrier failed. If it is not installed: python -m pip install --group changelog")
    return p.stdout.strip()


def prepare(pyproject, changelog, version, section):
    """Both files for the release of `version`, whose section of the changelog is `section`."""
    before = links(released(split(changelog)[1]))
    at = re.search(r"^## ", changelog, re.M).start()
    text = f"{changelog[:at]}{section}\n\n{changelog[at:]}".rstrip().removesuffix(before)
    new = with_version(pyproject, version), text + links(released(split(text)[1])) + "\n"
    check(*new, tag="v" + version)
    return new


def choose(version, entries, wanted=None):
    """The version of the next release, and why it is that one."""
    if not entries:
        raise SystemExit("there is nothing to release: changelog.d/ has no entries")
    kinds = sorted(set(entries.values()), key=list(KINDS).index)
    derived = next_version(version, kinds)
    why = f"{derived} follows from {version} and the kinds of the entries: {', '.join(kinds)}"
    if wanted is None:
        return derived, why
    if not re.fullmatch(NUMBER, wanted):
        raise SystemExit(f"the version {wanted!r} is not of the form X.Y.Z")
    if number(wanted) <= number(version):
        raise SystemExit(f"the version {wanted} is not higher than {version}, the last one released")
    return wanted, f"as given; {why}"


def replace(files):
    """Writes the files in {path: text}, and removes those whose text is None: all of them, or none."""
    before = {path: path.read_bytes() for path in files}
    try:
        for path, text in files.items():
            if text is None:
                path.unlink()
            else:
                path.write_bytes(text.encode())
    except BaseException:
        for path, content in before.items():
            path.write_bytes(content)
        raise


def notes(pyproject, changelog):
    """The section of the version as Markdown that works outside the repository."""
    blob = f"{URL}/blob/v{check(pyproject, changelog)}"
    body = re.sub(r"\]\((?![a-z]+:|#)", f"]({blob}/", split(changelog)[1][0][1])
    return f"{body}\n\nHow to verify the files: [docs/releases.md]({blob}/docs/releases.md#verifying-a-download).\n"


def machines():
    out = subprocess.run([sys.executable, str(ROOT / "tools/ci/matrix.py"), "wheels", "all"], stdout=subprocess.PIPE, text=True, check=True).stdout
    return json.loads(out.split("=", 1)[1])["include"]


def platform_tag(machine):
    """A pattern for the platform in the names of the wheels of a machine in tools/ci/matrix.py."""
    system, processor = machine.split("-")
    if system == "windows":
        return {"x86_64": "win_amd64", "arm64": "win_arm64"}[processor]
    return {"manylinux": r"manylinux(?:2014|_\d+_\d+)", "musllinux": r"musllinux_\d+_\d+", "macos": r"macosx_\d+_\d+"}[system] + "_" + processor


def bundle(version, expected, machines, artifacts, out):
    """Copies the sdist and the wheels of all machines to `out` and writes SHA256SUMS.
    `artifacts` has one folder for each artifact of wheels.yml. Each machine must have one wheel for
    each minor version in `expected`. Returns a table of the wheels."""
    sdist = [p.name for p in (artifacts / "sdist").glob("*")]
    if sdist != [f"braced-{version}.tar.gz"]:
        raise SystemExit(f"expected the sdist braced-{version}.tar.gz, found {sdist}")
    files, table = {sdist[0]: artifacts / "sdist" / sdist[0]}, ["| Machine | CPython |", "|---|---|"]
    for machine in machines:
        name = machine["name"]
        found, platform = [], platform_tag(name)
        for wheel in (artifacts / f"wheels-{name}").glob("*"):
            match = re.fullmatch(rf"braced-{re.escape(version)}-cp3(\d+)-cp3\1-{platform}(?:\.{platform})*\.whl", wheel.name)
            if not match or wheel.name in files:
                raise SystemExit(f"{name}: unexpected file {wheel.name}")
            files[wheel.name] = wheel
            found.append(int(match[1]))
        if sorted(found) != expected:
            raise SystemExit(f"{name}: expected wheels for CPython 3.{expected}, found 3.{sorted(found)}")
        table.append(f"| {name} | {', '.join(f'3.{minor}' for minor in expected)} |")
    out.mkdir(parents=True)
    sums = []
    for name, path in sorted(files.items()):
        shutil.copyfile(path, out / name)
        sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}\n")
    (out / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return "\n".join(table)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = ap.add_subparsers(dest="command", required=True)
    commands.add_parser("check").add_argument("--tag")
    commands.add_parser("prepare").add_argument("version", nargs="?")
    commands.add_parser("notes")
    b = commands.add_parser("bundle")
    b.add_argument("artifacts", type=Path)
    b.add_argument("out", type=Path)
    args = ap.parse_args()
    paths = [ROOT / "pyproject.toml", ROOT / "CHANGELOG.md"]
    texts = [p.read_text(encoding="utf-8") for p in paths]
    if args.command == "check":
        entries = read_entries(ROOT / "changelog.d")
        version = check(*texts, entries, args.tag)
        print(f"{version} has its section in the changelog. Entries since then:", f"{len(entries)}, which make {choose(version, entries)[0]}" if entries else "none")
    elif args.command == "prepare":
        entries = read_entries(ROOT / "changelog.d")
        version, why = choose(check(*texts, entries), entries, args.version)
        new = prepare(*texts, version, render(ROOT, version, datetime.date.today()))
        replace({**dict(zip(paths, new)), **dict.fromkeys(entries)})
        print(f"Prepared {version} ({why}).")
    elif args.command == "notes":
        print(notes(*texts), end="")
    else:
        print(bundle(read_version(texts[0]), pythons(texts[0]), machines(), args.artifacts, args.out))


if __name__ == "__main__":
    main()
