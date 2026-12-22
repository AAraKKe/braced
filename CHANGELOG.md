# Changelog

Notable changes to braced, in the format of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow
[Semantic Versioning](https://semver.org); [docs/releases.md](docs/releases.md) says what that covers. Before 1.0, a minor
version may change behaviour.

## [Unreleased]

First version, a proof of concept that is not ready for use.

### Added

- `loads`, written in C, and `dumps`, written in Rust, with orjson's interface: the `OPT_*` flags, `default`, `Fragment`,
  `JSONEncodeError` and `JSONDecodeError`. The differences are listed in [docs/compatibility.md](docs/compatibility.md).
- `OPT_SERIALIZE_NUMPY` writes NumPy arrays and scalars. NumPy itself is neither required nor imported.
- `OPT_CACHE_UTF8`, which orjson does not have: keeps the UTF-8 form of non-ASCII strings for later calls.
- CPython 3.10 to 3.15 on Linux (glibc and musl), macOS and Windows, on x86-64 and arm64. On x86-64 the processor needs SSE4.2 and POPCNT
  (the level x86-64-v2); without them the import raises `ImportError`.
- Not supported: free-threaded Python and subinterpreters.

[Unreleased]: https://github.com/AAraKKe/braced/commits/main
