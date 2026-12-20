"""Version, changelog and files of a release. .github/RELEASING.md describes the whole process.

    python tools/release.py check [--tag vX.Y.Z]     do the version, the changelog and the tag agree?
    python tools/release.py prepare X.Y.Z            for a release: sets the version, dates the changelog
    python tools/release.py next X.Y.Z               after a release: sets the version that comes next
    python tools/release.py notes                    the release notes, from the changelog
    python tools/release.py bundle ARTIFACTS OUT     collect the files of a release, with checksums

The version in pyproject.toml is the next one, and changes are listed under "Unreleased" in
CHANGELOG.md, until `prepare` gives the version a section of its own. That commit is the release.
CI runs `check` on every change, and .github/workflows/release.yml uses the rest.
"""
import argparse
import datetime
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "https://github.com/AAraKKe/braced"
NUMBER = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
VERSION_LINE = re.compile(r'^version = "(.+)"$', re.M)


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
    newest = f"compare/v{versions[0]}...main" if versions else "commits/main"
    lines = [f"[Unreleased]: {URL}/{newest}"]
    for version, before in zip(versions, [*versions[1:], None]):
        lines.append(f"[{version}]: {URL}/" + (f"compare/v{before}...v{version}" if before else f"releases/tag/v{version}"))
    return "\n".join(lines)


def released(sections):
    """The versions that have a section, newest first."""
    versions = []
    for title, body in sections[1:]:
        match = re.fullmatch(rf"\[({NUMBER})\] - (\d{{4}}-\d\d-\d\d)", title)
        if not match:
            raise SystemExit(f"CHANGELOG.md: the heading `## {title}` is not of the form `## [X.Y.Z] - YYYY-MM-DD`")
        datetime.date.fromisoformat(match[2])
        if not body:
            raise SystemExit(f"CHANGELOG.md: the section of {match[1]} is empty")
        versions.append(match[1])
    return versions


def check(pyproject, changelog, tag=None):
    """Returns the version and whether it is released, that is, has a section in the changelog."""
    version = read_version(pyproject)
    _, sections, defined = split(changelog)
    if sections[0][0] != "[Unreleased]":
        raise SystemExit("CHANGELOG.md: the first section must be `## [Unreleased]`")
    versions = released(sections)
    numbers = [number(v) for v in versions]
    if numbers != sorted(set(numbers), reverse=True):
        raise SystemExit("CHANGELOG.md: the versions must be in falling order, each once")
    if defined != links(versions):
        raise SystemExit(f"CHANGELOG.md must end with these links:\n\n{links(versions)}")
    if numbers and number(version) < numbers[0]:
        raise SystemExit(f"pyproject.toml has {version}, but {versions[0]} is already in CHANGELOG.md")
    done = versions[:1] == [version]
    if done and sections[0][1]:
        raise SystemExit(f"{version} has a section in CHANGELOG.md, and more changes are listed under Unreleased. Move them to that "
                         "section if it is not released yet. Otherwise choose the next version: python tools/release.py next X.Y.Z")
    if tag is not None and (tag != "v" + version or not done):
        raise SystemExit(f"the tag {tag} needs the version {tag[1:]} in pyproject.toml and a section for it in CHANGELOG.md")
    return version, done


def prepare(pyproject, changelog, version, today):
    """Both files for the release of `version`: what is listed under Unreleased becomes its section."""
    _, done = check(pyproject, changelog)
    head, sections, _ = split(changelog)
    if done or not sections[0][1]:
        raise SystemExit("there is nothing to release: no change is listed under Unreleased in CHANGELOG.md")
    sections[:1] = [("[Unreleased]", ""), (f"[{version}] - {today}", sections[0][1])]
    text = "\n\n".join(f"## {title}\n\n{body}".strip() for title, body in sections)
    new = with_version(pyproject, version), f"{head}{text}\n\n{links(released(sections))}\n"
    check(*new, "v" + version)
    return new


def after(pyproject, changelog, version):
    """Both files after a release, when `version` is what comes next."""
    new = with_version(pyproject, version), changelog
    if check(*new)[1]:
        raise SystemExit(f"{version} is already in CHANGELOG.md")
    return new


def notes(pyproject, changelog):
    """The section of the version as Markdown that works outside the repository."""
    version, done = check(pyproject, changelog)
    ref = "v" + version if done else "main"
    body = split(changelog)[1][1 if done else 0][1]
    body = re.sub(r"\]\((?![a-z]+:|#)", f"]({URL}/blob/{ref}/", body)
    return f"{body}\n\nHow to verify the files: [docs/releases.md]({URL}/blob/{ref}/docs/releases.md#verifying-a-download).\n"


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
    commands.add_parser("prepare").add_argument("version")
    commands.add_parser("next").add_argument("version")
    commands.add_parser("notes")
    b = commands.add_parser("bundle")
    b.add_argument("artifacts", type=Path)
    b.add_argument("out", type=Path)
    args = ap.parse_args()
    paths = [ROOT / "pyproject.toml", ROOT / "CHANGELOG.md"]
    texts = [p.read_text(encoding="utf-8") for p in paths]
    if args.command == "check":
        version, done = check(*texts, args.tag)
        print(version, "has its section in the changelog" if done else "is in development")
    elif args.command in ("prepare", "next"):
        new = prepare(*texts, args.version, datetime.date.today()) if args.command == "prepare" else after(*texts, args.version)
        for path, text in zip(paths, new):
            path.write_text(text, encoding="utf-8")
    elif args.command == "notes":
        print(notes(*texts), end="")
    else:
        print(bundle(read_version(texts[0]), pythons(texts[0]), machines(), args.artifacts, args.out))


if __name__ == "__main__":
    main()
