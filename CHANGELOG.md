# Changelog

Notable changes to braced. Versions follow [Semantic Versioning](https://semver.org); before 1.0, a minor version may change
behaviour.

## 0.1.0 (not released yet)

First version, a proof of concept that is not ready for use.

- `loads`, written in C, and `dumps`, written in Rust, with orjson's interface: the `OPT_*` flags, `default`, `Fragment`,
  `JSONEncodeError` and `JSONDecodeError`. The differences are listed in [docs/compatibility.md](docs/compatibility.md).
- `OPT_SERIALIZE_NUMPY` writes NumPy arrays and scalars. NumPy itself is neither required nor imported.
- `OPT_CACHE_UTF8`, which orjson does not have: keeps the UTF-8 form of non-ASCII strings for later calls.
- CPython 3.10 to 3.15 on Linux (glibc and musl), macOS and Windows, on x86-64 (x86-64-v2, 2009 and later) and arm64,
  and on 32-bit Linux with glibc, on i686 (with SSE4.1) and ARMv7.
- Not supported: free-threaded Python and subinterpreters.
