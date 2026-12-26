# Security policy

braced parses and writes untrusted data, so a crash, a hang, memory corruption or wrong output
caused by any input or any Python object is treated as a security bug, not as an ordinary one.

## Reporting a vulnerability

Please do not open a public issue.

Report it privately through GitHub: on the repository page, **Security** > **Report a
vulnerability** ([direct link](https://github.com/AAraKKe/braced/security/advisories/new)).

Include what you can of:

- the braced version, the CPython version (`python -VV`) and the platform;
- a minimal script or input that shows the problem;
- what happens (crash, wrong output, hang) and what you expected.

You can expect an acknowledgement within 7 days. The report stays private while the problem is being
fixed. The fix becomes public when it is merged, and a release follows as soon as possible. After the
release, a GitHub security advisory may be published, which credits you unless you prefer otherwise.
Please do not publish details before the release.

Problems that input data cannot trigger may be fixed in a normal public pull request.

## Supported versions

Until 1.0, only the latest release receives fixes, as a new version. [docs/releases.md](docs/releases.md)
describes how versions are numbered and how to verify a download.

## Scope

In scope: anything reachable through `braced.loads` and `braced.dumps` with any arguments,
including objects with hostile `default` callbacks, properties, subclasses and finalizers.

Out of scope: problems that need a modified CPython, a debugger or `ctypes` access to the
interpreter, and resource use that is proportional to the size of the input.

How the library is designed and tested against these problems is described in
[docs/security.md](docs/security.md).
