# Releases

What a version number promises, what a release contains, and how to check that a file comes from this repository. How a
release is made is in [`.github/RELEASING.md`](../.github/RELEASING.md).

## Versions

braced follows [Semantic Versioning](https://semver.org). The public interface is:

- the names in `braced.__all__`, their signatures and the type stubs; the options and their integer values; the
  exceptions and their base classes;
- the bytes that `dumps` returns for an object and a set of options;
- which documents `loads` accepts, and the values it returns;
- the differences from orjson listed in [compatibility.md](compatibility.md), and the version of orjson named there;
- the supported versions of CPython, platforms and processors.

Not part of it: the text of error messages, the modules `braced._braced` and `braced._dumps_rs`, the variables that begin with
`BRACED_`, how the package is built, and speed, size and memory use. Nor is the support for free-threaded Python, as long as it is
experimental: what is different there can change in any version.

| Change | Kind | From 1.0 on | Before 1.0 |
|---|---|---|---|
| removes or changes something in the list above | `removed`, `changed` | major | minor |
| adds something, for example an option or a platform | `added` | minor | minor |
| ends support for a version of CPython that has reached its end of life | `eol` | minor | minor |
| corrects a result that contradicts the documentation, or improves something that is not in the list above | `fixed` | patch | patch |
| fixes a security problem | `security` | patch | patch |

The kind is that of the entry in `changelog.d/` which [comes with the change](../CONTRIBUTING.md#changelog-entries). The entries since
the last release decide the next version: it is the highest that one of them asks for. The maintainer may choose a higher one.

Compatibility with orjson does not change these rules. If a newer orjson behaves differently, braced takes that over in a
version that permits the change.

**Security fixes** are patch releases of the newest version, unless changes that need a higher one are already waiting for the next
release. A fix may change behaviour, if the old behaviour is the problem;
the changelog then says so under "Security". [SECURITY.md](../SECURITY.md) says which versions get fixes.

[CHANGELOG.md](../CHANGELOG.md) lists the changes of each release. Those that are not released yet are the files in `changelog.d/`, if
there are any. A version number is used once: a bad release is followed by a new version, never
replaced.

## Contents of a release

Each [GitHub Release](https://github.com/AAraKKe/braced/releases) belongs to a signed tag `vX.Y.Z` and has

- a wheel for each supported version of CPython on each platform: Linux with glibc and with musl, macOS, and Windows, all on x86-64 and
  64-bit Arm, and 32-bit Linux with glibc on i686 and ARMv7; on the 64-bit ones also a wheel each for free-threaded 3.14
  and 3.15, see [building.md](building.md#wheels-and-source-distribution),
- the source distribution,
- `SHA256SUMS`, with the checksums of these files.

The workflow [`release.yml`](../.github/workflows/release.yml) builds them from the tagged commit on machines of GitHub, and tests every
wheel on its platform with the tests of braced and of orjson, and checks its contents and size as `ci.yml` does. PyPI gets the same files, not a second build, and
the release on GitHub becomes public when they are there.

## Verifying a download

For every file there is a signed statement, an
[attestation](https://docs.github.com/en/actions/concepts/security/artifact-attestations), about the workflow, the commit and the tag
it was built from. To check one, with the [GitHub CLI](https://cli.github.com):

```sh
gh attestation verify braced-X.Y.Z-cp314-cp314-manylinux_2_28_x86_64.whl --repo AAraKKe/braced \
    --signer-workflow AAraKKe/braced/.github/workflows/release.yml --source-ref refs/tags/vX.Y.Z
```

`--source-ref` is important: test runs of the workflow can make attestations as well, but only for a branch. One for a tag
`vX.Y.Z` comes from the run that the tag started, after it had checked the tag, its signature and the tests of the commit.

The attestation proves where a file was built, not that the code is free of errors. A checksum alone only shows that a
download is complete, because whoever can replace a file can replace `SHA256SUMS`, too.

## How reproducible the build is

Fixed for a given commit: the version of Rust, the checksum of its installer on Linux, the version of
[cibuildwheel](https://cibuildwheel.pypa.io) with the digests of its Linux images, and the Python packages used in the build and the tests,
with their checksums ([`tools/ci/`](../tools/ci)). That includes what pip needs to build a package that has no wheel for a
platform: pip refuses a build dependency that is not in the list or has another checksum. That is pip 26.3, the version that
cibuildwheel sets; it is not certain that later versions do the same. cibuildwheel comes from a fixed commit, and the packages
that it needs to run have checksums, too. What it then installs next to each Python has a fixed version but no checksum: `pip`, `build` and
`virtualenv` with what they need, `delocate` on macOS and `delvewheel` on Windows. The same goes for Python on Windows,
which comes from NuGet. Neither the version nor the checksum is fixed for `nuget.exe`, and for `certifi`, which cibuildwheel installs
together with the Python from python.org on macOS: both are the newest ones. The dates of the files in a wheel are that of the
commit. No cache is used, so nothing from another run can get into a release.

Not fixed: the machines that GitHub provides, and with them the compiler and SDK on macOS and Windows. Some of its Arm machines cannot
run 32-bit code. There the armv7l wheels are built and tested with QEMU, from an image with a fixed digest
([`arm32.sh`](../tools/ci/arm32.sh)). The log of the job says which it was. The test that an i686 wheel refuses old processors
installs QEMU from Debian's package archive, in whatever version that has. It runs in a container that can only read the project, so it
cannot change the wheels.

For 32-bit Linux, some of the test packages have no wheels. They are compiled in the container that builds the wheels, between the builds,
from sources with the checksums of the list.

In practice, two runs of the workflow for the same commit in December 2026 gave byte for byte the same wheels on Linux and on
macOS for Intel. The source distribution had the same contents, but not the same checksum, because the archive
contains the time at which it was made. Nothing in the release process depends on this: what is published are the files that were
built, tested and attested once.
