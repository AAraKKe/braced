"""Builds the two extension modules: `_braced` (C: loads, exceptions, Fragment, options) and
`_dumps_rs` (Rust: dumps). The Rust crate is a plain cdylib, which rust/build.py builds and copies
under the right name. docs/building.md describes the builds and all variables.

BRACED_RUST_STD=private builds the smaller `_dumps_rs` of the released wheels, with a standard
library of its own. That takes the rustc version it was made for, the component rust-src and
network access; by default any stable toolchain does and nothing is downloaded. The code of braced
is the same in both.

The other variables are for development:

BRACED_C_DUMPS=1     also build the C `dumps`, the test oracle that BRACED_DUMPS=c selects at import
BRACED_NO_RUST=1     no Rust module: the package then only imports with BRACED_DUMPS=c
BRACED_SANITIZE=1    ASan+UBSan for the C module (see Makefile)
BRACED_DEFINES="A B=1"  extra preprocessor defines, for test variants such as BRACED_NO_SIMD or
                      BRACED_TEST_HASH=0 (every cached string in one slot)
"""
import glob
import importlib.util
import os
import platform
import re
import subprocess
import sys
import sysconfig

env = os.environ

# The Rust module is only built for this machine's architecture. A universal2 Python would have
# setuptools build the C module for two and label the wheel accordingly.
if sys.platform == "darwin" and sysconfig.get_platform().endswith("universal2"):
    env.setdefault("ARCHFLAGS", "-arch " + platform.machine())
    env.setdefault("_PYTHON_HOST_PLATFORM",
                   sysconfig.get_platform().replace("universal2", platform.machine()))

from setuptools import Extension, setup  # noqa: E402
from setuptools.command.build_ext import build_ext  # noqa: E402

PACKAGE = "braced"

spec = importlib.util.spec_from_file_location("braced_rust_build", "rust/build.py")
rust_build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rust_build)

sanitize = env.get("BRACED_SANITIZE") == "1"
c_dumps = env.get("BRACED_C_DUMPS") == "1"
rust = env.get("BRACED_NO_RUST") != "1"
if not (rust or c_dumps):
    raise SystemExit("BRACED_NO_RUST=1 needs BRACED_C_DUMPS=1: there would be no dumps at all")


def small_lld(build_env):
    """Whether both modules are linked with the lld that comes with Rust: in the small build for Linux on 64-bit Arm.
    It ends RELRO on a page boundary with padding in memory, where GNU ld puts up to a page of zeros into the file,
    64 KiB here. On processors with 4 KiB pages the difference is small, and on Alpine for x86-64 the startup files have
    compressed debug information, which this lld cannot read."""
    return (env.get("BRACED_RUST_STD") == "private" and sys.platform.startswith("linux")
            and rust_build.target(build_env).startswith("aarch64"))


def rust_lld(build_env):
    """The options with which the C compiler links with it."""
    sysroot = rust_build.ask_rustc(build_env, "--print", "sysroot").strip()
    gcc_ld = os.path.join(sysroot, "lib", "rustlib", rust_build.target(build_env), "bin", "gcc-ld")
    if not os.path.exists(os.path.join(gcc_ld, "ld.lld")):
        raise SystemExit(f"{gcc_ld}/ld.lld is missing: the Rust toolchain has no lld")
    return ["-fuse-ld=lld", "-B" + gcc_ld]


class RustExtension(Extension):
    """The crate in rust/braced-py."""

    def __init__(self, name):
        super().__init__(name, sources=[])


class BuildExt(build_ext):
    def finalize_options(self):
        super().finalize_options()
        self.force = True  # the variables above are not among the dependencies that it checks

    def build_extensions(self):
        if sys.platform == "win32":
            self.use_clang_cl()
        super().build_extensions()

    def use_clang_cl(self):
        """In place of cl.exe, which knows neither the builtins nor the attributes that csrc/ uses.
        Where the libraries of the system are remains the work of setuptools."""
        compiler = self.compiler
        if not compiler.initialized:
            compiler.initialize()
        compiler.cc = rust_build.clang_cl()
        compiler.linker = os.path.join(os.path.dirname(compiler.cc), "lld-link.exe")
        compiler.compile_options = ["/nologo", "/O2", "/DNDEBUG", "/MD", "--target=" + rust_build.target(env)]
        # Without what is meant for link.exe: its own link-time optimisation, and a manifest.
        compiler.ldflags_shared = ["/nologo", "/INCREMENTAL:NO", "/DLL"]

    def build_extension(self, ext):
        if isinstance(ext, RustExtension):
            self.build_rust(ext)
        else:
            version = self.distribution.get_version()  # from pyproject.toml
            ext.define_macros.append(("BRACED_VERSION", f'"{version}"'))
            if rust and not sanitize and small_lld(build_env := rust_build.toolchain_env(env)):
                self.use_rust_lld(ext, build_env)
            super().build_extension(ext)

    def use_rust_lld(self, ext, build_env):
        """The C module with the linker of the Rust module. lld cannot read the objects of GCC's link-time optimization,
        so GCC first makes one ordinary object of them (`-r`), with the optimization over all files as before. What it
        otherwise hears from the linker, `-fwhole-program` tells it: only the init function is called from outside.
        Other compilers have no such step; for them the linker stays."""
        compiler = self.compiler.compiler_so
        if "Free Software Foundation" not in subprocess.run([*compiler, "--version"], capture_output=True, text=True).stdout:
            return
        link = self.compiler.link_shared_object

        def link_with_lld(objects, *args, **kw):
            whole = os.path.join(self.build_temp, "braced.o")
            # The files have been compiled with all warnings; here, GCC only misses that br_shape_fill_slow() sets its keys.
            command = [*compiler, *ext.extra_compile_args, "-Wno-maybe-uninitialized", "-fwhole-program", "-r", "-nostdlib",
                       "-flinker-output=nolto-rel", *objects, "-o", whole]
            print(*command, flush=True)
            subprocess.run(command, check=True)
            link([whole], *args, **kw)
        self.compiler.link_shared_object = link_with_lld
        ext.extra_link_args = [a for a in ext.extra_link_args if a != "-flto"] + ["-fno-lto", *rust_lld(build_env)]

    def build_rust(self, ext):
        build_env = rust_build.toolchain_env(env)
        triple = rust_build.target(build_env)
        out = os.path.abspath(self.get_ext_fullpath(ext.name))
        private = env.get("BRACED_RUST_STD") == "private"
        # With an explicit --target the flags are for the module only, not for build scripts.
        flags = env.get("RUSTFLAGS", "").split()
        build_env.update(STD="private" if private else "prebuilt", TRIPLE=triple,
                         BUILD=os.path.abspath(self.build_temp),
                         CARGO_ARGS="" if private else "--locked --offline")
        if sys.platform == "darwin":
            archs = env.get("ARCHFLAGS", "").replace("-arch", "").split()
            if archs not in ([], [platform.machine()]):
                raise SystemExit(f"{ext.name} can only be built for {platform.machine()}, not for {archs}")
            minimum = sysconfig.get_config_var("MACOSX_DEPLOYMENT_TARGET")
            if minimum:
                build_env.setdefault("MACOSX_DEPLOYMENT_TARGET", str(minimum))
            # rustc's default is the absolute path of the file in the build directory.
            build_env["BRACED_LINK_ARGS"] = "-Wl,-install_name,@rpath/" + os.path.basename(out)
        link = [] if sys.platform == "darwin" else env.get("BRACED_LINK_ARGS", "").splitlines()
        if triple.endswith("-musl"):
            # The default is a static libc, which a shared library cannot have.
            flags.append("-Ctarget-feature=-crt-static")
            # Alpine has no libgcc_s, so the wheel would carry a copy (200 KB) for the few functions
            # that unwind a panic. A linker script in its place takes them from the static library.
            # libgcc_eh needs libgcc, which the compiler adds to its own links but rustc leaves out:
            # for 64-bit Arm, for instance, GCC's unwinder calls the out-of-line atomics such as
            # `__aarch64_cas8_acq_rel`. The linker takes from libgcc only what nothing before it defines.
            libs = os.path.join(build_env["BUILD"], "static-unwinder")
            os.makedirs(libs, exist_ok=True)
            with open(os.path.join(libs, "libgcc_s.so"), "w") as f:
                f.write("INPUT(-lgcc_eh -lgcc)\n")
            link.append("-L" + libs)
        if small_lld(build_env):
            link += rust_lld(build_env)
        if link:
            build_env["BRACED_LINK_ARGS"] = "\n".join(link)
        build_env["RUSTFLAGS"] = " ".join(flags)
        made = rust_build.build(os.path.dirname(out), build_env)
        if not os.path.samefile(made, out):
            raise SystemExit(f"rust/build.py made {made}, not {out}")


sources = glob.glob("csrc/common/*.c") + glob.glob("csrc/loads/*.c")
macros = [tuple((d + "=1").split("=")[:2]) for d in env.get("BRACED_DEFINES", "").split()]
if c_dumps:
    sources += glob.glob("csrc/dumps/*.c")
else:
    macros.append(("BRACED_NO_DUMPS", "1"))

if sys.platform == "win32":  # clang-cl and lld-link, see BuildExt
    cflags = ["/std:c11", "/clang:-O3", "-flto", "/W4", "-Wshadow", "-Wno-unused-parameter",
              "-Wno-visibility",  # in the headers of Python 3.10 and 3.11
              "-fno-strict-aliasing", "/Brepro"]
    ldflags = ["/OPT:LLDLTO=3", "/Brepro"]
    if sanitize:
        raise SystemExit("BRACED_SANITIZE is not supported on Windows")
else:
    cflags = ["-std=c11", "-fvisibility=hidden", "-Wall", "-Wextra", "-Wshadow",
              "-Wno-unused-parameter", "-fno-strict-aliasing"]
    ldflags = rust_build.linux_link() if sys.platform.startswith("linux") else []
    if sanitize:
        san = ["-fsanitize=address,undefined", "-fno-sanitize-recover=undefined",
               "-fno-omit-frame-pointer", "-g", "-O1"]
        cflags += san
        ldflags += san
        macros.append(("BRACED_SANITIZE", "1"))
    else:
        cflags += ["-O3", "-flto", "-g0"]
        ldflags += ["-flto"]
        if sys.platform.startswith("linux"):  # no symbol table
            ldflags += ["-Wl,-s"]
        if sys.platform == "darwin":  # no names of functions that are not exported
            ldflags += ["-Wl,-x"]

modules = [
    Extension(
        PACKAGE + "._braced",
        sources=sorted(sources),
        depends=sorted(glob.glob("csrc/*/*.h")),
        # Not csrc/loads: the C library's <string.h> would find the strings.h in there.
        include_dirs=["csrc/common"],
        define_macros=macros,
        extra_compile_args=cflags,
        extra_link_args=ldflags,
    )
]
if rust:
    modules.append(RustExtension(PACKAGE + "._dumps_rs"))


def description():
    """README.md for PyPI, which has no files that a relative link could lead to: images and links go to
    the tag of this version on GitHub, so that they stay as they were when it was released."""
    with open("pyproject.toml", encoding="utf-8") as f:
        version = re.search(r'^version = "(.+)"$', f.read(), re.M)[1]
    with open("README.md", encoding="utf-8") as f:
        text = f.read()

    def absolute(match):
        before, path = match.groups()
        if path is None:                                    # code
            return match[0]
        if "src" in before or before.startswith("!"):
            return f"{before}https://raw.githubusercontent.com/AAraKKe/braced/v{version}/{path}"
        return f"{before}https://github.com/AAraKKe/braced/{'tree' if path.endswith('/') else 'blob'}/v{version}/{path}"
    # tools/check_wheel.py refuses the forms of links that this does not know.
    code = r"^```.*?^```|`[^`\n]+`"
    return re.sub(code + r'|(!\[[^\]]*\]\(|\]\(|\b(?:src|srcset|href)=")(?![a-z]+:|#)(?:\.?/)?([^)"\s]+)', absolute, text, flags=re.M | re.S)


setup(ext_modules=modules, cmdclass={"build_ext": BuildExt},
      long_description=description(), long_description_content_type="text/markdown")
