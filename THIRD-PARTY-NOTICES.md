# Third-party notices

braced has no run-time dependencies. Parts of its source are derived from the projects below, and
the compiled Rust module contains parts of Rust's standard library. All of it is under the MIT
licence, or can be used under it; the text is at the end of this file. On Linux with musl that module
also contains parts of GCC, under a licence of their own, see below.

## Source code derived from other projects

### zmij

    Copyright (c) 2025 Victor Zverovich

The conversion from a double to its shortest decimal digits is derived from
[zmij](https://github.com/dtolnay/zmij) 1.0.23 by David Tolnay, a Rust port of
[zmij](https://github.com/vitaut/zmij) by Victor Zverovich. The algorithm is based on Schubfach by
Raffaello Giulietti, with optimizations by Xiang JunBo and Dougall Johnson. In braced:

- `rust/braced-core/src/float.rs` and `csrc/dumps/fmt_float.h`: the conversion itself
- `rust/braced-core/src/int.rs` (`bcd8`), `csrc/dumps/fmt_int.h` (`br_bcd8`) and
  `rust/braced-simd/src/neon.rs` (`digits16`): eight and sixteen digits at once
- `rust/braced-tables/src/pow10.rs` and `csrc/dumps/fmt_float_tables.h`: the definitions of the
  tables; the values are computed by `csrc/generate_tables.py`

### fast_float

    Copyright (c) 2021 The fast_float authors

The conversion from decimal digits to a double in `csrc/loads/number.h` (`br_eisel_lemire` and
`br_eisel_lemire_small`) is derived from [fast_float](https://github.com/fastfloat/fast_float),
which is available under Apache-2.0, MIT or BSL-1.0 and used here under MIT. The algorithm is by
Michael Eisel and Daniel Lemire: D. Lemire, "Number Parsing at a Gigabyte per Second", Software:
Practice and Experience 51 (8), 2021. The values of the table in `csrc/loads/pow5_table.h` are
computed by `csrc/generate_tables.py`.

### simdjson

    Copyright 2018-2025 The simdjson authors

The test for four digits at once in `csrc/loads/number.h` (`br_four_digits`) is derived from
[simdjson](https://github.com/simdjson/simdjson), which is available under Apache-2.0 or MIT and
used here under MIT.

### yyjson

    Copyright (c) 2020 YaoYuan <ibireme@gmail.com>

Most error messages of `loads`, in `csrc/loads/loads.c`, are those of
[yyjson](https://github.com/ibireme/yyjson), the parser in orjson, so that programs that look at
the message keep working. The parser of braced is not derived from yyjson.

## Algorithms

- **Digit counting** (`rust/braced-core/src/int.rs`): Daniel Lemire, "Computing the number of
  digits of an integer even faster", 2021, after a method by Kendall Willets.
- **Escape table** (`rust/braced-core/src/string.rs`, `csrc/dumps/str_escape.h`): entries of eight bytes with the
  length in the last one, a layout known from [sonic-rs](https://github.com/cloudwego/sonic-rs) and orjson.

## Interface

braced has the interface of [orjson](https://github.com/ijl/orjson): names, option values, and the texts of error
messages that programs may depend on. Its code is not derived from orjson's.

## Compiled into the Rust module

`_dumps_rs`, in the wheels and in what `setup.py` builds, is statically linked with the parts it
uses of Rust's standard library, and of the libraries that this one depends on:

| Component | Licence | Copyright notice |
|---|---|---|
| [Rust standard library](https://github.com/rust-lang/rust) (core, alloc, std, unwind, panic_unwind) | MIT or Apache-2.0 | Copyright (c) The Rust Project Contributors |
| [compiler_builtins](https://github.com/rust-lang/compiler-builtins) | MIT and Apache-2.0 with the LLVM exception | Copyright (c) 2009-2016 by the contributors listed in its CREDITS.TXT |
| [hashbrown](https://github.com/rust-lang/hashbrown) | MIT or Apache-2.0 | Copyright (c) 2016 Amanieu d'Antras |
| [cfg-if](https://github.com/rust-lang/cfg-if) | MIT or Apache-2.0 | Copyright (c) 2014 Alex Crichton |
| [rustc-demangle](https://github.com/rust-lang/rustc-demangle) | MIT or Apache-2.0 | Copyright (c) 2014 Alex Crichton |
| [libc](https://github.com/rust-lang/libc) | MIT or Apache-2.0 | Copyright (c) The Rust Project Developers |

A build without `BRACED_RUST_STD=private` takes the standard library as it comes with Rust, which
adds the code that prints backtraces:

| Component | Licence | Copyright notice |
|---|---|---|
| [backtrace](https://github.com/rust-lang/backtrace-rs) | MIT or Apache-2.0 | Copyright (c) 2014 Alex Crichton |
| [addr2line](https://github.com/gimli-rs/addr2line) | MIT or Apache-2.0 | Copyright (c) 2016-2018 The gimli Developers |
| [gimli](https://github.com/gimli-rs/gimli) | MIT or Apache-2.0 | Copyright (c) 2015 The Rust Project Developers |
| [object](https://github.com/gimli-rs/object) | MIT or Apache-2.0 | Copyright (c) 2015 The Gimli Developers |
| [miniz_oxide](https://github.com/Frommi/miniz_oxide) | MIT, Zlib or Apache-2.0 | Copyright 2013-2014 RAD Game Tools and Valve Software; Copyright 2010-2014 Rich Geldreich and Tenacious Software LLC; Copyright (c) 2017 Frommi |
| [adler2](https://github.com/oyvindln/adler2) | 0BSD, MIT or Apache-2.0 | Copyright (C) Jonas Schievink |
| [memchr](https://github.com/BurntSushi/memchr) | MIT or Unlicense | Copyright (c) 2015 Andrew Gallant |

Every Rust toolchain has the complete notices for its version of the library, in
`share/doc/rust/COPYRIGHT-library.html`.

On Linux with musl the module also contains the stack unwinder of GCC (`libgcc_eh`), and in some
builds a few functions of `libgcc` that the unwinder calls. Both are under the [GPL 3.0](https://www.gnu.org/licenses/gpl-3.0.html) with the
[GCC Runtime Library Exception 3.1](https://www.gnu.org/licenses/gcc-exception-3.1.html). The
exception allows programs under any licence to contain them.

## Not distributed with braced

The test suite and the benchmarks download, at a pinned commit, the test suite and the benchmark
documents of [orjson](https://github.com/ijl/orjson) (`tools/fetch_test_data.py`). They are not
part of this repository or of the published packages, and remain under their own licences.

## The MIT licence

It applies to the components above, each with its own copyright notice.

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
