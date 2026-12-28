# Releasing

For the maintainer. What versions mean, and how users verify a release, is in [docs/releases.md](../docs/releases.md).

```sh
python tools/release.py prepare      # opens the pull request with the version and the changelog
python tools/release.py tag          # after the merge: signs and pushes the tag
```

The tag starts [`release.yml`](workflows/release.yml), which does the rest and waits once, for the approval of the upload to PyPI.

| Step | Who | Can it be undone? |
|---|---|---|
| Pull request with version and changelog | maintainer: `prepare`, then merge | yes |
| Signed tag `vX.Y.Z` | maintainer: `tag` | no, the number is used up |
| Build, test, attest, draft release | `release.yml` | the draft can be deleted |
| Upload to PyPI | `release.yml`, after the approval of the maintainer | no, only yanked |
| The draft becomes public | `release.yml`, when PyPI has all files | no |

The GitHub release comes last, so there is never one without the packages on PyPI.

## Once, before the first release

1. The settings of the repository: the rules for `v*` tags, immutable releases, and the environment `pypi` with the maintainer as
   required reviewer, "Prevent self-review" off, and deployments only from tags `v*`. `release.yml` relies on both rules for tags: only
   administrators create them, and nobody moves or deletes them. It checks anyway that the tag belongs to the commit it builds. The
   environment comes before the next two steps, because GitHub creates a missing one by itself, without any protection.
2. On PyPI, the project `braced` belongs to the account `CommitThatLine`. Under **Your projects > braced > Manage > Publishing** it
   needs one trusted publisher, for GitHub: owner `AAraKKe`, repository `braced`, workflow `release.yml`, environment `pypi`.
   PyPI accepts uploads only from that workflow file and that environment; if one of them is renamed, change the publisher, too.
3. For the two commands: [`git`](https://git-scm.com) with a signing key that GitHub knows, the [GitHub CLI](https://cli.github.com), and
   `python -m pip install --group changelog`.

## Prepare

1. `main` is green, and the last weekly runs of `packages`, `fuzz`, `linux-32bit` and `audit` are, too.
2. The machines in [`matrix.py`](../tools/ci/matrix.py) are those that this release supports: Linux with glibc and with musl, macOS, and
   Windows, each on x86-64 and 64-bit Arm, and Linux with glibc on i686 and armv7l. A release needs a wheel from each
   of them for every version of CPython in `pyproject.toml`, except those that its `skip` leaves out: free-threaded Python on 32-bit
   Linux. If one is missing, `release.yml` stops before it attests anything.
3. Update the locked packages with `make locks`, in a pull request of its own, if that was not done lately.
4. On the newest commit of `main`, run

   ```sh
   python tools/release.py prepare
   ```

   This works out the version from the entries in `changelog.d/` by the [rules](../docs/releases.md#versions), sets it in `pyproject.toml`,
   gives the entries a section with today's date in `CHANGELOG.md`, and removes their files. Then it commits that to the branch
   `release-X.Y.Z` and opens the pull request. To choose a higher version, such as 1.0.0, add it: `prepare X.Y.Z`. Read the section, and edit
   it in the branch where necessary: it becomes the release notes.
5. Check that the README, the classifiers in `pyproject.toml` and the supported versions in `SECURITY.md` are still true.
6. Because the version changes, `ci` builds and tests the wheels for all platforms. Do not merge before that
   has passed: a mistake that is found after tagging costs a version number. If `release.yml` or `release.py` changed since the last release,
   make a dry run on the branch as well. It does what a tag does, up to the files and the release notes:

   ```sh
   gh workflow run release.yml --ref release-X.Y.Z
   ```

   Its summary shows the wheels and the release notes; the files are in the artifact `release`.
7. Merge, and wait until `ci` has passed on `main`. It builds no wheels there. Keep the title `Release X.Y.Z` for the commit: `ci` knows a release by
   it, and does not cancel its run when more is merged while it waits. If commits are pushed without a pull request, the release has to be the last one of
   the push, because `ci` runs only for that one. If a change to the build was merged since the wheels of the pull request
   were built, update its branch first, so that they are built again.

## Tag

```sh
python tools/release.py tag
```

This finds the commit on `main` that set the version, and stops unless `ci` passed for it and the changelog is complete. It lists the
commits since the last release. Read them, then confirm: it signs the tag and pushes it.

The tag starts `release.yml`. It stops unless the tag, the version and the changelog agree, GitHub can verify the signature of the
tag, the tag belongs to the commit of this run, the commit is on `main`, and `ci` passed for it there. It then builds and tests the
sdist and all wheels, writes `SHA256SUMS`, attests all files, and creates a draft release with the notes from the changelog. Nothing is
public at that point except the tag and the attestations.

**If it fails:**

- For a reason that has nothing to do with the code, such as the network, or `manylinux-armv7l` on a machine that is too slow because it
  has to emulate 32-bit Arm: "Re-run failed jobs". Do not start the workflow by hand on the
  tag; it refuses that. If the job `draft` stopped halfway, delete the
  incomplete draft first. The job `pypi` leaves out what an earlier attempt has uploaded.
  Never choose "Re-run all jobs" once `pypi` has started: that builds the files again, and new ones may differ from those that are on PyPI already.
- Because PyPI has files of this version from another build: the job `pypi` lists them and uploads nothing. If they come from an earlier attempt of
  this run, the version cannot be completed: [yank](#a-bad-release) it and release the next one. If `release.yml` did not build them, it is a break-in, see there.
- Because of the code or a workflow: the tag stays, without a release. Fix the problem, with an entry of the kind `fixed` which says that this version
  was not published, and release the next one.

## Approve

The run waits for you before the job `pypi`. This is the last moment to stop: what is on PyPI cannot be replaced. The summary of the run has
the list of wheels, the checksums and the release notes. To try the files first, download the draft:

```sh
mkdir /tmp/vX.Y.Z && cd /tmp/vX.Y.Z
gh release download vX.Y.Z --repo AAraKKe/braced
python3 -m venv venv && venv/bin/pip install --no-index --find-links . braced
venv/bin/python -c 'import braced; print(braced.__version__, braced.loads(braced.dumps([1])))'
```

Then choose **Review deployments** on the page of the run, and approve `pypi`. If you reject it, nothing is published, and the draft stays until you
delete it.

After the upload, the job `publish` compares the files on PyPI and in the draft with those that were built, and makes the draft public. If
one of them differs, it stops and the draft stays a draft. With immutable releases turned on, the tag and the files can no longer be
changed from then on. GitHub shows the release as the latest one, unless a higher version is public already or this is 0.0.x.

Check the [page on PyPI](https://pypi.org/project/braced/). `pyproject.toml` keeps the version of this release until the next one is prepared.

## A bad release

A published version cannot be replaced, neither on GitHub nor on PyPI.

1. On PyPI, [yank](https://docs.pypi.org/project-management/yanking/) the version: **Manage > Releases > Options > Yank**. Who asks for exactly this version
   still gets it, everyone else the one before. Do not delete it, except for something that nobody may install, such as leaked
   data or malicious code.
2. On GitHub, edit the notes of the release and say at the top what is wrong. Leave the release in place.
3. Fix it and release the next patch version.

If files were published that `release.yml` did not build, treat it as a break-in: yank, revoke all tokens and sessions, remove the
trusted publisher on PyPI, and publish a security advisory.

## A security release

A report arrives as a draft [security advisory](https://github.com/AAraKKe/braced/security/advisories). Until the fix is merged, nothing about it goes into an
issue, a pull request, a branch or a run of GitHub Actions in this repository. A problem that input data cannot trigger can be
fixed in a normal pull request instead.

1. Answer within the time that [SECURITY.md](../SECURITY.md) promises. Determine which versions are affected and how severe it is. If the
   advisory is going to be published, request a CVE in it; that can take some days.
2. Start a temporary private fork from the advisory and fix the problem there, with a test. GitHub runs no workflows in it, so run
   everything yourself: `make test test-slow test-asan test-rust`, orjson's suite, and the fuzzing harness.
3. Put the release into the same change: describe the fix in `changelog.d/+NAME.security.md`, without a number because there is no public
   pull request, and run `python tools/release.py prepare --local`, which changes the files and publishes nothing. If other entries are waiting, the release contains those changes as well,
   and their kinds count for the version. Rebase it to one commit on `main`.
4. Merge it from the advisory. GitHub applies no branch rules to that merge, and from now on the fix is public. Go on without a
   break: as there was no pull request, nobody has built the wheels yet. Start `gh workflow run ci.yml --ref main -f platforms=all`, wait
   for it and for the run of the merge, then tag and approve as above.
5. When the files can be installed, tell the reporter. If the advisory is published, name the fixed version and thank the reporter
   there.

If the problem is in another project, such as CPython or orjson, it is reported to that project in private, and not mentioned here.
