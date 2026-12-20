"""Fetch what the tests and benchmarks need and the repository does not contain: orjson's own
test suite (reference/orjson-git) and the benchmark documents (bench/data). Does nothing for parts
that are already there.

    python tools/fetch_test_data.py
"""
import lzma
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

URL = "https://github.com/ijl/orjson"
TAG = "3.13.0"
COMMIT = "bd00937c5c46ab20eb5d7fe1cfc034b906c4578f"
DOCUMENTS = ("canada", "citm_catalog", "github", "twitter")

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "reference" / "orjson-git"
DATA = ROOT / "bench" / "data"


def check(clone):
    """Its files must be those of COMMIT, without changes."""
    def git(*args):
        # With --git-dir, git does not look for a repository in the folders above. The owner of the
        # folder may be another user in a container.
        return subprocess.run(["git", "-c", f"safe.directory={clone}", "--git-dir", str(clone / ".git"), "--work-tree", str(clone), *args],
                              stdout=subprocess.PIPE, text=True).stdout.strip()
    head = git("rev-parse", "HEAD")
    if head != COMMIT:
        raise SystemExit(f"{clone} is at {head or 'no commit'}, not at {TAG} ({COMMIT}). Remove it and run this again.")
    changed = git("status", "--porcelain", "--untracked-files=no")
    if changed:
        raise SystemExit(f"{clone} has changes. Remove it and run this again.\n{changed}")


def main():
    if not REF.exists():
        REF.parent.mkdir(exist_ok=True)
        # Cloned under another name, so that an interrupted run leaves nothing that looks complete.
        tmp = Path(tempfile.mkdtemp(dir=REF.parent, prefix="incomplete-"))
        try:
            subprocess.run(["git", "-c", "advice.detachedHead=false", "clone", "-c", "core.autocrlf=false", "-q", "--depth", "1", "--branch", TAG, URL, str(tmp / "clone")], check=True)
            check(tmp / "clone")
            os.rename(tmp / "clone", REF)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    check(REF)
    DATA.mkdir(exist_ok=True)
    for name in DOCUMENTS:
        out = DATA / (name + ".json")
        if not out.exists():
            tmp = out.with_suffix(".incomplete")
            tmp.write_bytes(lzma.decompress((REF / "data" / (name + ".json.xz")).read_bytes()))
            os.replace(tmp, out)


if __name__ == "__main__":
    main()
