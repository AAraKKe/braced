# Changelog

Notable changes to braced, in the format of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow
[Semantic Versioning](https://semver.org); [docs/releases.md](docs/releases.md) says what that covers. Before 1.0, a minor
version may change behaviour.

## [0.0.2] - 2026-12-25

### Fixed

- The images and links in the description on PyPI work. ([#53](https://github.com/AAraKKe/braced/pull/53))
- `dumps` no longer ends the process, mostly with "FATAL: exception not rethrown", when Python ends while a daemon thread is in Python code that `dumps` has called, such as a `default` function. The thread now waits until the process ends, as it does with later releases of Python. This concerned Linux with glibc and Python 3.10 to 3.12, and early releases of 3.13.

### Security

- In rare cases braced could use memory that had already been released, which could end the process or give wrong results; JSON data alone could not cause this. `dumps` on Python 3.10 and 3.11 was affected if no memory was left for the result and the garbage collector ran code of the program, such as a finalizer, at that moment. `loads` was affected on every version if its input was released during the call, which an ordinary call prevents. Code that runs while Python is ending, such as a finalizer, could also be affected. The other cases need unusual code: strings made with the old `wchar_t` functions of CPython, changes to internal objects, a second import of the extension modules, or a program that ends Python and starts it again.

## [0.0.1] - 2026-12-22

First version: an early one, not yet recommended for production.

### Added

- `loads`, written in C, and `dumps`, written in Rust, with orjson's interface: the `OPT_*` flags, `default`, `Fragment`,
  `JSONEncodeError` and `JSONDecodeError`. The differences are listed in [docs/compatibility.md](docs/compatibility.md).
- `OPT_SERIALIZE_NUMPY` writes NumPy arrays and scalars. NumPy itself is neither required nor imported.
- `OPT_CACHE_UTF8`, which orjson does not have: keeps the UTF-8 form of non-ASCII strings for later calls.
- CPython 3.10 to 3.15 on Linux (glibc and musl), macOS and Windows, on x86-64 and arm64. On x86-64 the processor needs SSE4.2 and POPCNT
  (the level x86-64-v2); without them the import raises `ImportError`.
- Not supported: free-threaded Python and subinterpreters.

[0.0.2]: https://github.com/AAraKKe/braced/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/AAraKKe/braced/releases/tag/v0.0.1
