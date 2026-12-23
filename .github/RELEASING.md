# Releasing

For the maintainer. What versions mean, and how users verify a release, is in [docs/releases.md](../docs/releases.md).

| Step | Who | Can it be undone? |
|---|---|---|
| Pull request with version and changelog | maintainer | yes |
| Signed tag `vX.Y.Z` | maintainer | no, the number is used up |
| Build, test, attest, draft release | [`release.yml`](workflows/release.yml), started by the tag | the draft can be deleted |
| Check and publish the draft | maintainer | no |
| Upload to PyPI | [`publish-pypi.yml`](workflows/publish-pypi.yml), started and approved by the maintainer | no, only yanked |

## Once, before the first release

1. The settings of the repository: the rules for `v*` tags, immutable releases, and the environment `pypi` with the maintainer as
   required reviewer, "Prevent self-review" off, and deployments only from tags `v*`. `release.yml` relies on both rules for tags: only
   administrators create them, and nobody moves or deletes them. It checks anyway that the tag belongs to the commit it builds. The
   environment comes before the next two steps, because GitHub creates a missing one by itself, without any protection.
2. On PyPI, the project `braced` belongs to the account `CommitThatLine`. Under **Your projects > braced > Manage > Publishing** it
   needs one trusted publisher, for GitHub: owner `AAraKKe`, repository `braced`, workflow `publish-pypi.yml`, environment `pypi`.
   PyPI accepts uploads only from that workflow file and that environment; if one of them is renamed, change the publisher, too.
3. When PyPI uploads may begin: **Settings > Secrets and variables > Actions > Variables**, set `PUBLISH_ENABLED` to `true`.

## Prepare

1. `main` is green, and the last weekly runs of `packages`, `fuzz` and `audit` are, too.
2. The machines in [`matrix.py`](../tools/ci/matrix.py) are those that this release supports: Linux with glibc and with musl, macOS, and
   Windows, each on x86-64 and 64-bit Arm. A release needs a wheel from each of them for every version of CPython in `pyproject.toml`; if
   one is missing, `release.yml` stops before it attests anything.
3. Update the locked packages with `make locks`, in a pull request of its own, if that was not done lately.
4. In a branch, run

   ```sh
   python -m pip install --group changelog
   python tools/release.py prepare
   ```

   This works out the version from the entries in `changelog.d/` by the [rules](../docs/releases.md#versions), sets it in `pyproject.toml`,
   gives the entries a section with today's date in `CHANGELOG.md`, and removes their files. It prints the version and the reason. To
   choose a higher version, such as 1.0.0, add it: `prepare X.Y.Z`. Read the section and edit it where necessary: it becomes the release notes.
5. Check that the README, the classifiers in `pyproject.toml` and the supported versions in `SECURITY.md` are still true.
6. Open the pull request. Because it changes the version, `ci` builds and tests the wheels for all platforms. Do not merge before that
   has passed: a mistake that is found after tagging costs a version number. If `release.yml` or `release.py` changed since the last release,
   make a dry run on the branch as well. It does all that a tag does, but for the attestations and the draft:

   ```sh
   gh workflow run release.yml --ref BRANCH
   ```

   Its summary shows the wheels and the release notes; the files are in the artifact `release`.
7. Merge, and wait until `ci` has passed on `main`. It builds no wheels there. If a change to the build was merged since the wheels of the pull request
   were built, update its branch first, so that they are built again.

## Tag

Read what is going to be released, then tag exactly that commit:

```sh
git fetch origin
git log --stat vPREVIOUS..origin/main
git tag -s vX.Y.Z -m "braced X.Y.Z" origin/main
git push origin vX.Y.Z
```

The tag starts `release.yml`. It stops unless the tag, the version and the changelog agree, GitHub can verify the signature of the
tag, the tag belongs to the commit of this run, the commit is on `main`, and `ci` passed for it there. It then builds and tests the
sdist and all wheels, writes `SHA256SUMS`, attests all files, and creates a draft release with the notes from the changelog. Nothing is
public at that point except the tag and the attestations.

**If it fails:**

- For a reason that has nothing to do with the code, such as the network: "Re-run failed jobs". Do not start the workflow by hand on the
  tag; it refuses that. If the job `draft` stopped halfway, delete the
  incomplete draft first.
- Because of the code or a workflow: the tag stays, without a release. Fix the problem, with an entry of the kind `fixed` which says that this version
  was not published, and release the next one.

## Check the draft

```sh
mkdir /tmp/vX.Y.Z && cd /tmp/vX.Y.Z
gh release download vX.Y.Z --repo AAraKKe/braced
shasum -a 256 -c SHA256SUMS
for f in *; do
    gh attestation verify "$f" --repo AAraKKe/braced --signer-workflow AAraKKe/braced/.github/workflows/release.yml \
        --source-ref refs/tags/vX.Y.Z || echo "FAILED: $f"
done
python3 -m venv venv && venv/bin/pip install --no-index --find-links . braced
venv/bin/python -c 'import braced; print(braced.__version__, braced.loads(braced.dumps([1])))'
```

This is more than a formality. Anyone with write access to the repository, or a stolen token, can change a draft. `gh attestation
verify` finds that; the checksums alone do not. Compare the list of wheels with the table in the summary of the run as well.

## Publish

1. On GitHub, open the draft and publish it. With immutable releases turned on, its tag and files can no longer be changed.
2. When `PUBLISH_ENABLED` is set, upload to PyPI:

   ```sh
   gh workflow run publish-pypi.yml --ref vX.Y.Z
   ```

   It downloads the files of the release, checks them in the same way as above, and waits. Approve the job `pypi`. If the
   upload stops halfway, start it again with `-f skip_existing=true`. Without the variable, only the check runs.
3. Check the page on PyPI, and install from there in a new environment.

`pyproject.toml` keeps the version of this release until the next one is prepared.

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

A report arrives as a draft [security advisory](https://github.com/AAraKKe/braced/security/advisories). Until the fix is released, nothing about it goes into an
issue, a pull request, a branch or a run of GitHub Actions in this repository.

1. Answer within the time that [SECURITY.md](../SECURITY.md) promises. Determine which versions are affected and how severe it is, and
   request a CVE in the advisory; that can take some days.
2. Start a temporary private fork from the advisory and fix the problem there, with a test. GitHub runs no workflows in it, so run
   everything yourself: `make test test-slow test-asan test-rust`, orjson's suite, and the fuzzing harness.
3. Put the release into the same change: describe the fix in `changelog.d/+NAME.security.md`, without a number because there is no public
   pull request, and run `python tools/release.py prepare`. If other entries are waiting, the release contains those changes as well,
   and their kinds count for the version. Rebase it to one commit on `main`.
4. Merge it from the advisory. GitHub applies no branch rules to that merge, and from now on the fix is public. Go on without a
   break: as there was no pull request, nobody has built the wheels yet. Start `gh workflow run ci.yml --ref main -f platforms=all`, wait
   for it and for the run of the merge, then tag, check and publish as above.
5. When the files can be installed, publish the advisory with the fixed version, and thank the reporter there.

If the problem is in another project, such as CPython or orjson, it is reported to that project in private, and not mentioned here.
