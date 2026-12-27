# Development targets, for Linux and macOS, and for Windows with the programs of Git (sh, cp, rm) on the
# PATH. CONTRIBUTING.md explains how to set up.
#
#   make build       both modules, in place in src/braced/: what ships, plus the C dumps, which the
#                    tests compare with
#   make data        downloads orjson's test suite and the benchmark documents, if missing
#   make test        build and data, then the tests; those that take long are not included
#   make test-slow   the tests that take long
#   make test-asan   the C code under AddressSanitizer and UndefinedBehaviorSanitizer
#   make test-rust   unit tests of the Rust crates
#   make rust        only the Rust module, in place
#   make wheel       a wheel in dist/; BRACED_RUST_STD=private makes the small one that is released
#   make sdist       the source distribution, in dist/
#   make bench       build and data, then a comparison with orjson
#   make locks       the versions with hashes that CI installs, in tools/ci/
#   make clean       removes build/ and the modules in src/braced/
#
# Variables:
#   PY               the Python to build for and to test with, python3 by default
#   PYASAN           the same for test-asan. On macOS it must not be a framework build.
#   BUILD            directory for build files. Use one for each Python version:
#                        make test PY=python3.13 BUILD=build/py313
#   ARGS             more arguments for pytest, or for cargo in test-rust
PY ?= python3
PYASAN ?= $(PY)
BUILD ?= build
ARGS ?=

# The Rust toolchain in .rust/, if there is one.
RUSTENV := . tools/rustenv.sh &&
PYTEST := -m pytest -q $(ARGS)
PKG := src/braced/__init__.py src/braced/__init__.pyi src/braced/py.typed
ASAN := $(BUILD)/asan/lib

# The sanitizer libraries have to be loaded before Python.
ifeq ($(shell uname -s),Darwin)
PRELOAD := DYLD_INSERT_LIBRARIES
PRELOAD_LIBS = clang -print-file-name=libclang_rt.asan_osx_dynamic.dylib
else
PRELOAD := LD_PRELOAD
PRELOAD_LIBS = ldd $(ASAN)/braced/_braced*.so | grep -oE '/[^ ]*lib(a|ub)san[^ ]*' | tr '\n' ' '
endif

# The versions that CI installs, for all supported Pythons and platforms: the newest that have been
# on PyPI for a week. Needs uv.
LOCK := uv pip compile -q pyproject.toml --universal --python-version 3.11 --generate-hashes --exclude-newer "1 week" --upgrade --custom-compile-command "make locks"
locks:
	$(LOCK) --group build --only-binary :all: --emit-build-options -o tools/ci/requirements-build.txt
	$(LOCK) --group test -o tools/ci/requirements-test.txt
	$(LOCK) --group bench -c tools/ci/requirements-test.txt --only-binary :all: --emit-build-options -o tools/ci/requirements-bench.txt
	$(LOCK) --group numpy1 --only-binary :all: --emit-build-options -o tools/ci/requirements-numpy1.txt
	$(LOCK) --group changelog --only-binary :all: --emit-build-options -o tools/ci/requirements-changelog.txt

.PHONY: build data test test-slow asan test-asan test-rust rust wheel sdist bench locks clean

build:
	$(RUSTENV) BRACED_C_DUMPS=1 $(PY) setup.py -q build_ext --inplace --build-temp $(BUILD)/release

data:
	$(PY) tools/fetch_test_data.py

test: build data
	PYTHONPATH="$(CURDIR)/src" $(PY) $(PYTEST) tests

test-slow: build data
	PYTHONPATH="$(CURDIR)/src" $(PY) $(PYTEST) -m slow tests

# Without the Rust module, so this build is used with BRACED_DUMPS=c.
asan:
	BRACED_SANITIZE=1 BRACED_C_DUMPS=1 BRACED_NO_RUST=1 $(PYASAN) setup.py -q build_ext --build-lib $(ASAN) --build-temp $(BUILD)/asan/tmp
	cp $(PKG) $(ASAN)/braced/

# A report goes to stderr and ends the process with an error. full_address_space is for 32-bit programs
# under QEMU: AddressSanitizer takes the last GiB for the kernel's there, and fails when the program gets memory in it.
# Such a program also keeps less of the memory that it has freed, which would take up most of its addresses.
test-asan: asan data
	@$(PYASAN) -c 'import sys, sysconfig; sys.exit("make test-asan needs a Python that is not a framework build, see CONTRIBUTING.md" if sysconfig.get_config_var("PYTHONFRAMEWORK") else 0)'
	libs="$$($(PRELOAD_LIBS))"; test -n "$$libs" || { echo "no sanitizer libraries found" >&2; exit 1; }; \
	less="$$($(PYASAN) -c 'import sys; print("" if sys.maxsize > 2**32 else ":quarantine_size_mb=64")')"; \
	ASAN_OPTIONS=detect_leaks=0:abort_on_error=0:allocator_may_return_null=1:detect_stack_use_after_return=0:full_address_space=1$$less \
	PYTHONMALLOC=malloc PYTHONPATH="$(abspath $(ASAN))" BRACED_DUMPS=c BRACED_UNTESTED_OBJECTS=1 \
	$(PRELOAD)="$$libs" $(PYASAN) $(PYTEST) -p no:cacheprovider tests

test-rust:
	PY="$(PY)" BUILD="$(BUILD)" sh rust/test.sh $(ARGS)

# Goes next to the C module; DEST puts it into another copy of the package.
DEST ?= src/braced
rust:
	BUILD="$(BUILD)" $(PY) rust/build.py $(DEST)

wheel:
	$(RUSTENV) $(PY) -m pip wheel -q --no-deps -w dist .

sdist:
	$(PY) setup.py -q sdist

bench: build data
	PYTHONPATH="$(CURDIR)/src" $(PY) bench/bench.py --libs orjson,braced

clean:
	rm -rf build src/braced/*.so src/braced/*.pyd
