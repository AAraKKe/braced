"""Lab only: two copies of the installed orjson, as the packages oj_same and oj_masked in a directory.

In both, each CPUID instruction is replaced by UD2, which has as many bytes, and a handler of SIGILL does what
CPUID does. For oj_masked it says that the processor has no AVX-512 and no AVX10; for oj_same it changes nothing.
So the two differ only in what the library believes about the processor."""
import importlib.util
import os
import re
import shutil
import struct
import subprocess
import sys

SOURCE = r"""
#define _GNU_SOURCE
#include <cpuid.h>
#include <dlfcn.h>
#include <signal.h>
#include <string.h>
#include <ucontext.h>
static void on_ill(int sig, siginfo_t *info, void *context) {
    greg_t *r = ((ucontext_t *)context)->uc_mcontext.gregs;
    const unsigned char *at = (const unsigned char *)r[REG_RIP];
    Dl_info where;
    if (at[0] != 0x0f || at[1] != 0x0b || !dladdr(at, &where) || !strstr(where.dli_fname, "/oj_")) { signal(sig, SIG_DFL); return; }
    unsigned a = (unsigned)r[REG_RAX], leaf = a, sub = (unsigned)r[REG_RCX], b, c, d;
    __cpuid_count(leaf, sub, a, b, c, d);
    if (strstr(where.dli_fname, "/oj_masked/")) {
        if (leaf == 7 && sub == 0) {
            b &= ~(1u << 16 | 1u << 17 | 1u << 21 | 1u << 26 | 1u << 27 | 1u << 28 | 1u << 30 | 1u << 31);
            c &= ~(1u << 1 | 1u << 6 | 1u << 11 | 1u << 12 | 1u << 14);
            d &= ~(1u << 2 | 1u << 3 | 1u << 8 | 1u << 23);
        }
        if (leaf == 7 && sub == 1) { a &= ~(1u << 5); d &= ~(1u << 19); }
    }
    r[REG_RAX] = a; r[REG_RBX] = b; r[REG_RCX] = c; r[REG_RDX] = d; r[REG_RIP] += 2;
}
int install(void) {
    struct sigaction s; memset(&s, 0, sizeof s); s.sa_sigaction = on_ill; s.sa_flags = SA_SIGINFO;
    return sigaction(SIGILL, &s, 0);
}
"""


def offset(data, address):
    """Where `address` is in the ELF file `data`."""
    first, size, n = struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)
    for i in range(n):
        kind, _, off, virtual, _, length = struct.unpack_from("<IIQQQQ", data, first + i * size)
        if kind == 1 and virtual <= address < virtual + length:
            return address - virtual + off
    raise SystemExit("no such address")


def main():
    out = os.path.abspath(sys.argv[1])
    os.makedirs(out)
    with open(os.path.join(out, "cpu.c"), "w") as f:
        f.write(SOURCE)
    subprocess.check_call(["gcc", "-O2", "-shared", "-fPIC", "-o", os.path.join(out, "cpu.so"), os.path.join(out, "cpu.c"), "-ldl"])
    package = os.path.dirname(importlib.util.find_spec("orjson").origin)
    for name in ("oj_same", "oj_masked"):
        target = os.path.join(out, name)
        shutil.copytree(package, target)
        shutil.copy(os.path.join(out, "cpu.so"), target)
        module = next(os.path.join(target, f) for f in os.listdir(target) if f.startswith("orjson.") and f.endswith(".so"))
        listing = subprocess.run(["objdump", "-d", "--no-show-raw-insn", module], stdout=subprocess.PIPE, text=True, check=True).stdout
        with open(module, "rb") as f:
            data = bytearray(f.read())
        found = re.findall(r"^\s*([0-9a-f]+):\s+cpuid", listing, re.M)
        for address in found:
            at = offset(data, int(address, 16))
            assert data[at:at + 2] == b"\x0f\xa2"
            data[at:at + 2] = b"\x0f\x0b"
        os.unlink(module)
        with open(module, "wb") as f:
            f.write(data)
        init = os.path.join(target, "__init__.py")
        with open(init) as f:
            text = f.read()
        with open(init, "w") as f:
            f.write("import ctypes, os\nassert ctypes.CDLL(os.path.join(os.path.dirname(__file__), 'cpu.so')).install() == 0\n" + text)
        print(f"{name}: {len(found)} CPUID instructions replaced")


if __name__ == "__main__":
    main()
