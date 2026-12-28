"""Version, changelog and files of a release. .github/RELEASING.md describes the whole process.

    python tools/release.py check [--tag vX.Y.Z]     do the version, the changelog, its entries and the tag agree?
    python tools/release.py prepare [X.Y.Z]          opens the pull request of a release: version and changelog
    python tools/release.py prepare --local [X.Y.Z]  the same changes to the files, and nothing else
    python tools/release.py tag                      signs and pushes the tag of the release, which starts release.yml
    python tools/release.py notes                    the release notes, from the changelog
    python tools/release.py bundle ARTIFACTS OUT     collect the files of a release, with checksums

A change that users notice adds a file to changelog.d/, as CONTRIBUTING.md describes. `prepare` makes a
section of CHANGELOG.md from these files, with towncrier, and removes them. The kinds of the entries
decide the version. pyproject.toml has the version of the last release until then. The commit with the
new version is the release.

CI runs `check` on every change, and .github/workflows/release.yml uses `notes` and `bundle`. The maintainer
runs `prepare` and `tag`, which need git and gh. Only `prepare` needs more than the standard library:
python -m pip install --group changelog
"""
import argparse
import datetime
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
sys.path.append(str(ROOT))
import markdown_links  # noqa: E402

REPOSITORY = markdown_links.REPOSITORY
URL = f"https://github.com/{REPOSITORY}"
# How Git writes the address of the repository: HTTPS, SSH, and SSH through the port of HTTPS.
ORIGIN = re.compile(rf"(?:(?:https|ssh)://(?:[\w.:%~+-]*@)?(?:ssh\.)?github\.com(?::\d+)?/|(?:[\w.-]+@)?github\.com:/?){REPOSITORY}(?:\.git)?/?")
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
    """The versions of CPython that cibuildwheel is told to build for, in pyproject.toml, such as 3.14 and 3.14t."""
    build = re.search(r'^build = "(.+)"$', pyproject, re.M)[1]
    return sorted(("3." + re.fullmatch(r"cp3(\d+t?)-\*", pattern)[1] for pattern in build.split()), key=by_version)


def by_version(python):
    return int(re.fullmatch(r"3\.(\d+)t?", python)[1]), python


def wheels_of(machine, pythons):
    """Those of `pythons` for which a machine in tools/ci/matrix.py builds a wheel. Its `skip` has the same patterns as cibuildwheel."""
    system, processor = machine["name"].split("-")
    system = {"macos": "macosx", "windows": "win"}.get(system, system)
    processor = "amd64" if (system, processor) == ("win", "x86_64") else processor
    names = {p: f"cp{p.replace('.', '')}-{system}_{processor}" for p in pythons}
    return [p for p in pythons if not any(fnmatch.fnmatchcase(names[p], skip) for skip in machine.get("skip", "").split())]


def split(changelog):
    """The changelog as (text above the sections, [(heading, body)], link definitions)."""
    head, *rest = re.split(r"^## ", changelog, flags=re.M)
    sections = [part.partition("\n")[::2] for part in rest]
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
        if not path.is_file():
            raise SystemExit(f"{folder.name}/{path.name} is not a file")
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
    # The section becomes the release notes. Better to find this now than when the tag is there.
    if problems := list(markdown_links.problems(markdown_links.absolute(sections[0][1], version))):
        raise SystemExit(f"CHANGELOG.md: the section of {version} has {'; '.join(problems)}")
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


def run(*command):
    """The output of a command in the repository. If it fails, so does this script, with its message."""
    p = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
    if p.returncode:
        raise SystemExit(f"{' '.join(command[:3])} ... failed:\n{p.stdout}{p.stderr}".rstrip())
    return p.stdout.strip()


def fetch():
    """Brings origin/main and the tags up to date, if origin is the repository that releases."""
    origin = run("git", "remote", "get-url", "--push", "origin")
    if not ORIGIN.fullmatch(origin):
        raise SystemExit(f"the remote origin is {origin}, but releases are made in {URL}")
    run("git", "fetch", "--quiet", "--tags", "origin", "main")


def ready_for_pull_request(entries, version):
    """Refuses to publish what must not be public yet, and to mix the release with other changes."""
    secret = [path.name for path, kind in entries.items() if kind == "security" and path.name.startswith("+")]
    if secret:
        raise SystemExit(f"{', '.join(secret)}: a security fix without the number of a pull request may not be public yet. "
                         "Use `prepare --local`, and see \"A security release\" in .github/RELEASING.md")
    fetch()
    if run("git", "status", "--porcelain"):
        raise SystemExit("there are changes that are not committed")
    if run("git", "rev-parse", "HEAD") != run("git", "rev-parse", "origin/main"):
        raise SystemExit("this is not the newest commit of main: git switch main && git pull")
    branch = f"release-{version}"
    if run("git", "branch", "--list", branch) or run("git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"):
        raise SystemExit(f"there is a branch {branch} already, here or in {URL}. Go on with it, or delete it")


def open_pull_request(version, why):
    """Commits the prepared files to a branch, and opens the pull request. Returns its address."""
    branch, title = f"release-{version}", f"Release {version}"
    body = f"{why}.\n\nThe new section of `CHANGELOG.md` becomes the release notes. After the merge: `python tools/release.py tag`."
    steps = [
        ["git", "switch", "--quiet", "--create", branch],
        ["git", "add", "--all", "pyproject.toml", "CHANGELOG.md", "changelog.d"],
        ["git", "commit", "--quiet", "--message", title],
        ["git", "push", "--quiet", "--set-upstream", "origin", branch],
        ["gh", "pr", "create", "--repo", REPOSITORY, "--base", "main", "--head", branch, "--title", title, "--body", body],
    ]
    for done, step in enumerate(steps):
        try:
            out = run(*step)
        except SystemExit as error:
            left = "\n".join(shlex.join(s) for s in steps[done:])
            raise SystemExit(f"{error}\n\nThe files are prepared. When the cause is gone, go on with these commands:\n\n{left}") from None
    return out


def commit_of_release():
    """The commit on main that set the version. Not simply the newest one: what was merged after it is not in
    its section of the changelog."""
    def version(commit):
        return read_version(run("git", "show", f"{commit}:pyproject.toml"))
    # The search also finds a commit that changes such a line of another table.
    for line in run("git", "log", "--first-parent", "--format=%H %P", "-G^version = ", "origin/main", "--", "pyproject.toml").splitlines():
        commit, *parents = line.split()
        if not parents or version(commit) != version(parents[0]):
            return commit
    raise SystemExit("no commit on main has set a version")


def tag(yes):
    """Signs and pushes the tag for the commit on main that set the version, if ci passed for it."""
    fetch()
    commit = commit_of_release()
    texts = [run("git", "show", f"{commit}:{name}") for name in ("pyproject.toml", "CHANGELOG.md")]
    name = "v" + read_version(texts[0])
    if run("git", "ls-remote", "--tags", "origin", f"refs/tags/{name}"):
        raise SystemExit(f"{name} exists already. For a new release, start with `python tools/release.py prepare`")
    entries = [PurePosixPath(p) for p in run("git", "ls-tree", "-r", "--name-only", commit, "changelog.d/").splitlines() if not PurePosixPath(p).name.startswith(".")]
    check(*texts, entries, name)
    runs = json.loads(run("gh", "api", "--method", "GET", f"repos/{REPOSITORY}/actions/workflows/ci.yml/runs",
                          "-f", "branch=main", "-f", "event=push", "-f", f"head_sha={commit}"))["workflow_runs"]
    if not any(r["conclusion"] == "success" for r in runs):
        states = ", ".join(f"{r['conclusion'] or r['status']}, {r['html_url']}" for r in runs) or "there is no run"
        raise SystemExit(f"ci has not passed for {commit[:7]} on main: {states}")
    before = [v for v in released(split(texts[1])[1]) if "v" + v != name]
    print(run("git", "log", "--oneline", "--no-decorate", f"v{before[0]}..{commit}" if before else commit))
    if not yes and input(f"\nRelease these commits as {name}? The tag can never be moved or deleted. [y/N] ").strip().lower() != "y":
        raise SystemExit("nothing was tagged")
    # A tag may be left from an attempt whose push failed. It is made again, as it may be one without a signature.
    if run("git", "tag", "--list", name) and run("git", "rev-parse", f"{name}^{{commit}}") != commit:
        raise SystemExit(f"there is a tag {name} for another commit, only in this clone. Look at it, and delete it: git tag -d {name}")
    run("git", "tag", "--force", "--sign", name, "--message", f"braced {name[1:]}", commit)
    run("git", "push", "--quiet", "origin", f"refs/tags/{name}")
    print(f"Pushed {name}. When the files are built, approve the upload to PyPI: {URL}/actions/workflows/release.yml")


def notes(pyproject, changelog):
    """The section of the version as Markdown that works outside the repository."""
    version = check(pyproject, changelog)
    text = f"{split(changelog)[1][0][1]}\n\nHow to verify the files: [docs/releases.md](docs/releases.md#verifying-a-download).\n"
    return markdown_links.absolute(text, version)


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
    each version in `expected`, sorted as by `pythons`, that it does not skip. Returns a table of the wheels."""
    sdist = [p.name for p in (artifacts / "sdist").glob("*")]
    if sdist != [f"braced-{version}.tar.gz"]:
        raise SystemExit(f"expected the sdist braced-{version}.tar.gz, found {sdist}")
    files, table = {sdist[0]: artifacts / "sdist" / sdist[0]}, ["| Machine | CPython |", "|---|---|"]
    for machine in machines:
        name, wanted = machine["name"], wheels_of(machine, expected)
        found, platform = [], platform_tag(name)
        for wheel in (artifacts / f"wheels-{name}").glob("*"):
            match = re.fullmatch(rf"braced-{re.escape(version)}-cp3(\d+)-cp3\1(t?)-{platform}(?:\.{platform})*\.whl", wheel.name)
            if not match or wheel.name in files:
                raise SystemExit(f"{name}: unexpected file {wheel.name}")
            files[wheel.name] = wheel
            found.append(f"3.{match[1]}{match[2]}")
        if sorted(found, key=by_version) != wanted:
            raise SystemExit(f"{name}: expected wheels for CPython {wanted}, found {sorted(found, key=by_version)}")
        table.append(f"| {name} | {', '.join(wanted)} |")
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
    p = commands.add_parser("prepare")
    p.add_argument("version", nargs="?")
    p.add_argument("--local", action="store_true", help="only change the files")
    commands.add_parser("tag").add_argument("--yes", action="store_true", help="do not ask")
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
        if not args.local:
            ready_for_pull_request(entries, version)
        new = prepare(*texts, version, render(ROOT, version, datetime.date.today()))
        replace({**dict(zip(paths, new)), **dict.fromkeys(entries)})
        print(f"Prepared {version} ({why}).")
        if not args.local:
            print(open_pull_request(version, why))
    elif args.command == "tag":
        tag(args.yes)
    elif args.command == "notes":
        print(notes(*texts), end="")
    else:
        print(bundle(read_version(texts[0]), pythons(texts[0]), machines(), args.artifacts, args.out))


if __name__ == "__main__":
    main()
