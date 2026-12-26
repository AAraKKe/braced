"""Builds braced._dumps_rs for the Python that runs this and copies it into the directory DEST:

    python3 rust/build.py src/braced

One build per Python version. setup.py uses this, too. docs/building.md lists the variables it reads.

STD=private rebuilds the Rust standard library, see small.toml, for a file that is 150 KB smaller.
That needs the component rust-src and unstable flags. The default, STD=prebuilt, takes the one that
comes with Rust. The code of braced is the same in both.
"""
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"


def toolchain_env(env):
    """`env`, with the Rust toolchain in .rust/ if there is one, like tools/rustenv.sh."""
    local = ROOT / ".rust"
    if not (local / "cargo").is_dir():
        return dict(env)
    return dict(env, RUSTUP_HOME=str(local / "rustup"), CARGO_HOME=str(local / "cargo"),
                PATH=str(local / "cargo" / "bin") + os.pathsep + env.get("PATH", ""))


# Every function at a multiple of 64 bytes. An internal option of LLVM, so another version may not have it.
ALIGN_FUNCTIONS = "-Cllvm-args=-align-all-functions=6"


def ask_rustc(env, *args, stderr=None):
    rustc = shutil.which("rustc", path=env.get("PATH"))
    if rustc is None or shutil.which("cargo", path=env.get("PATH")) is None:
        raise SystemExit("building braced._dumps_rs needs a Rust toolchain (1.89 or newer): https://rustup.rs")
    return subprocess.run([rustc, *args], env=env, stdout=subprocess.PIPE, stderr=stderr, text=True, check=True).stdout


def accepted(env, option):
    """`option` in a list, or nothing if this rustc refuses it: for options that only affect speed and that another
    version of LLVM may not have."""
    try:
        ask_rustc(env, option, "--print", "cfg", stderr=subprocess.PIPE)        # its message would look like a failed build
    except subprocess.CalledProcessError:
        print(f"rust/build.py: this rustc does not accept {option}, so the module is built without it", file=sys.stderr)
        return []
    return [option]


def target(env):
    """The target triple: that of rustc, and on Windows the one of this Python, because an Arm64
    machine also runs x86-64 programs."""
    if WINDOWS:
        known = {"win-amd64": "x86_64-pc-windows-msvc", "win-arm64": "aarch64-pc-windows-msvc"}
        name = sysconfig.get_platform()
        if name not in known:
            raise SystemExit(f"braced does not support {name}")
        return known[name]
    host = next(line[6:] for line in ask_rustc(env, "-vV").splitlines() if line.startswith("host: "))
    if sys.maxsize < 2**32:     # a 32-bit Python, perhaps on a 64-bit system with the toolchain for that
        arch, rest = host.split("-", 1)
        if arch == "aarch64" and rest == "unknown-linux-gnu":
            return "armv7-unknown-linux-gnueabihf"
        return ("i686" if arch == "x86_64" else arch) + "-" + rest
    return host


def processor_flags(triple):
    """What csrc/common/module.c checks at import. SSE4.2 is as old as x86-64-v2 says; on 32-bit systems, where
    old processors are more common, the module asks for no more than its vector code needs."""
    if triple.startswith("x86_64-"):
        return ["-Ctarget-cpu=x86-64-v2"]
    if triple.startswith("i686-"):
        return ["-Ctarget-feature=+sse3,+ssse3,+sse4.1"]
    return []


def clang_cl(env=os.environ):
    """Path of clang-cl, the C compiler for Windows. lld-link is in the same directory."""
    if env.get("CC"):
        found = [shutil.which(env["CC"])]
        if found[0] is None or not Path(found[0]).stem.lower().startswith("clang-cl"):
            raise SystemExit(f"CC={env['CC']}: braced needs clang-cl on Windows")
    else:
        found = [shutil.which("clang-cl")]
        vswhere = Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Microsoft Visual Studio/Installer/vswhere.exe")
        if vswhere.exists():
            studios = subprocess.run([vswhere, "-products", "*", "-latest", "-property", "installationPath", "-utf8"],
                                     stdout=subprocess.PIPE, encoding="utf-8").stdout.splitlines()
            folders = ["ARM64", "x64"] if platform.machine().upper() == "ARM64" else ["x64"]
            found += [Path(s, "VC/Tools/Llvm", folder, "bin/clang-cl.exe") for s in studios for folder in folders]
        found.append(Path(env.get("ProgramFiles", r"C:\Program Files"), "LLVM/bin/clang-cl.exe"))
    for path in found:
        if path and Path(path).exists() and Path(path).with_name("lld-link.exe").exists():
            return str(path)
    raise SystemExit("building braced on Windows needs clang-cl and lld-link: install LLVM (https://llvm.org) or, in the "
                     "Visual Studio Installer, the component \"C++ Clang tools for Windows\"")


def linux_link(triple=""):
    """Linker options for both modules on Linux: code on pages of its own, and RELRO ending on a page boundary,
    for the largest pages of the processor (docs/building.md, "How the modules are laid out on Linux").
    tools/check_wheel.py checks the result. Other processors keep the page size of their linker. The processor
    is that of `triple`, or of this machine."""
    machine = (triple.split("-")[0] if triple else platform.machine()).lower()
    page = {"aarch64": 65536, "aarch64_be": 65536, "arm64": 65536, "x86_64": 4096, "amd64": 4096}.get(machine)
    if page is None and re.fullmatch(r"i[3-6]86", machine):
        page = 4096
    if page is None and re.fullmatch(r"arm\w*|thumb\w*", machine):     # can run under a kernel for 64-bit Arm
        page = 65536
    pages = [f"-Wl,-z,max-page-size={page},-z,common-page-size={page}"] if page else []
    return ["-Wl,-z,relro,-z,now,-z,separate-code", *pages]


def build(dest, env=os.environ):
    """Returns the path of the module in `dest`."""
    env = toolchain_env(env)
    env["BRACED_PYTHON_INCLUDE"] = sysconfig.get_config_var("INCLUDEPY")
    env["BRACED_PYTHON_GIL_DISABLED"] = str(int(bool(sysconfig.get_config_var("Py_GIL_DISABLED"))))
    if sys.platform.startswith("linux"):
        env["BRACED_LINK_ARGS"] = "\n".join([*env.get("BRACED_LINK_ARGS", "").splitlines(),
                                             *linux_link(env.get("TRIPLE") or "")])
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    profile = env.get("PROFILE") or "release"
    triple = env.get("TRIPLE") or ""
    if WINDOWS:
        triple = triple or target(env)
        env["CC"] = clang_cl(env)
        env["BRACED_PYTHON_LIBS"] = os.path.join(sys.base_exec_prefix, "libs")
    flags = env.get("RUSTFLAGS", "").split()
    made_for = triple or target(env)
    flags += processor_flags(made_for)
    # Many Intel Macs have a processor that decodes a jump again each time if it crosses or ends at a multiple of 32 bytes
    # (docs/building.md, "Why functions begin at multiples of 64 on Intel Macs"). With every function at the start of a
    # cache line, only the function's own code decides about that.
    if made_for == "x86_64-apple-darwin":
        flags += accepted(env, ALIGN_FUNCTIONS)
    # Cargo names the files of the crates relative to rust/; SystemError names them relative to the repository.
    crates = ("braced-core", "braced-py", "braced-simd", "braced-tables")
    flags += [f"--remap-path-prefix={crate}=rust/{crate}" for crate in crates]
    # Files of the standard library, without the path of this machine's toolchain.
    sysroot = ask_rustc(env, "--print", "sysroot").strip()
    if " " not in sysroot:
        flags.append(f"--remap-path-prefix={sysroot}=/rust")
    # One target directory per ABI, or cargo would rebuild braced-py for every switch. The wheels set
    # BRACED_RUST_TARGET instead: they build each ABI once, and then share the standard library.
    tag = suffix.strip(".").rsplit(".", 1)[0]
    target_dir = Path(env.get("BRACED_RUST_TARGET") or Path(env.get("BUILD") or ROOT / "build", "rust", tag)).absolute()
    args = env.get("CARGO_ARGS", "").split()
    if env.get("STD") == "private" and profile == "release":
        library = Path(ask_rustc(env, "--print", "sysroot").strip(), "lib/rustlib/src/rust/library")
        if not library.is_dir():
            raise SystemExit("rust/build.py: the source of the standard library is missing.\n"
                             "Install it with: rustup component add rust-src, or use STD=prebuilt.")
        triple = triple or target(env)
        env["RUSTC_BOOTSTRAP"] = "1"
        # File and line of a panic but not its column, which SystemError reports; no derived Debug output
        # in panic messages; and unwind tables that are right at calls only, where panics come from.
        flags += ["-Zlocation-detail=file,line", "-Zfmt-debug=none", "-Zuse-sync-unwind=yes"]
        args = ["--config", str(ROOT / "rust" / "small.toml"), "--target", triple, *args]
    elif triple and "--target" not in args:
        args += ["--target", triple]
    env["RUSTFLAGS"] = " ".join(flags)
    cargo = shutil.which("cargo", path=env["PATH"])
    if cargo is None:
        raise SystemExit("rust/build.py: cargo is not on the PATH")
    subprocess.run([cargo, "build", "--manifest-path", str(ROOT / "rust" / "Cargo.toml"), "--target-dir", str(target_dir),
                    "--profile", profile, "-p", "braced-py", *args], env=env, check=True)
    name = {"win32": "dumps_rs.dll", "darwin": "libdumps_rs.dylib"}.get(sys.platform, "libdumps_rs.so")
    made = target_dir / triple / profile / name
    out = Path(dest, "_dumps_rs" + suffix)
    out.parent.mkdir(parents=True, exist_ok=True)
    # A new file, not new contents: a running Python may have the old one mapped.
    new = out.with_name(out.name + ".new")
    shutil.copy(made, new)
    os.replace(new, out)
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} DEST")
    try:
        build(sys.argv[1])
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode)
