"""Lab only: hardware counters for `dumps` of nested documents, braced against orjson, on Linux.

    python bench/perf_lab.py [--path DIR --label NAME] [--only braced]

Reads the counters with perf_event_open for the calls alone (user space). Prints one line per library,
document and counter: the median of 7 repetitions, per call and per container.
"""
import argparse
import ctypes
import errno
import os
import platform
import shutil
import statistics
import struct
import subprocess
import sys
import time

BITS32 = sys.maxsize < 2**32
NR = 336 if BITS32 else {"x86_64": 298, "aarch64": 241}.get(platform.machine())
libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long

# (name, type, config), in groups that fit into the counters of a virtual machine. Type 0 is a generic hardware event,
# 3 a cache event: id | op << 8 | result << 16, 4 a raw one.
GROUPS = [
    [("cycles", 0, 0), ("instructions", 0, 1), ("branch-misses", 0, 5)],
    [("cycles", 0, 0), ("L1D-misses", 3, 0 | 0 << 8 | 1 << 16), ("branches", 0, 4)],
]
if platform.machine() == "aarch64":
    # stalls in the front end and back end; refills of the L1 data cache; returns
    GROUPS += [[("stall-front", 4, 0x23), ("stall-back", 4, 0x24), ("L1D-refill", 4, 0x03)],
               [("ret-retired", 4, 0x0E), ("ret-spec", 4, 0x79), ("mem-access", 4, 0x13)],
               [("slot-front", 4, 0x3E), ("slot-back", 4, 0x3D), ("stall-back-mem", 4, 0x4005)]]
elif "GenuineIntel" in open("/proc/cpuinfo").read():
    # returns mispredicted; loads that wait for a store; loads that miss L1; returns
    GROUPS += [[("ret-misses", 4, 0x08C5), ("store-forward", 4, 0x8203), ("L1-miss-loads", 4, 0x08D1)],
               [("rets", 4, 0x08C4), ("ind-misses", 4, 0x80C5), ("cond-misses", 4, 0x11C5)],
               [("slots-bad-spec", 4, 0x0073), ("machine-clears", 4, 0x01C3), ("uops-ret", 4, 0x02C2)]]
ENABLE, DISABLE, RESET = 0x2400, 0x2401, 0x2403


def open_event(type_, config):
    attr = bytearray(128)
    # type, size, config, sample_period, sample_type, read_format (enabled and running time), flags
    struct.pack_into("=IIQQQQQ", attr, 0, type_, 128, config, 0, 0, 1 | 2, 1 << 0 | 1 << 5 | 1 << 6)
    buf = ctypes.create_string_buffer(bytes(attr), 128)
    fd = libc.syscall(ctypes.c_long(NR), buf, ctypes.c_long(0), ctypes.c_long(-1), ctypes.c_long(-1), ctypes.c_long(0))
    if fd < 0:
        return None, ctypes.get_errno()
    return fd, 0


def ioctl(fd, req):
    libc.ioctl(ctypes.c_int(fd), ctypes.c_ulong(req), ctypes.c_ulong(0))


def read(fd):
    value, enabled, running = struct.unpack("=QQQ", os.read(fd, 24))
    return value * enabled / running if running else float("nan")


def nested(depth, total=20_000):
    """[{"k": [{"k": [...], "n": 1}], "n": 1}] with `depth` dicts, repeated so that there are about `total` containers."""
    deep = cur = []
    for _ in range(depth):
        nxt = []
        cur.append({"k": nxt, "n": 1})
        cur = nxt
    return [deep] * max(1, total // (2 * depth)), max(1, total // (2 * depth)) * 2 * depth


def documents():
    out = {}
    for d in (1, 2, 4, 8, 12, 16, 24, 32, 50, 75, 100, 120):
        out[f"depth{d}"] = nested(d)
    flat = [{"k": [], "n": 1} for _ in range(10_000)]
    out["flat_dicts"] = (flat, 20_000)
    out["flat_lists"] = ([[1] for _ in range(10_000)], 10_000)
    return out


def measure(fn, doc, fds, calls):
    for _ in range(3):
        fn(doc)
    rows = []
    for _ in range(7):
        for fd in fds.values():
            ioctl(fd, RESET)
        for fd in fds.values():
            ioctl(fd, ENABLE)
        for _ in range(calls):
            fn(doc)
        for fd in fds.values():
            ioctl(fd, DISABLE)
        rows.append({name: read(fd) / calls for name, fd in fds.items()})
    return {name: statistics.median(r[name] for r in rows) for name in fds}


def run(label, libs):
    try:
        os.sched_setaffinity(0, {sorted(os.sched_getaffinity(0))[-1]})
    except (AttributeError, OSError):
        pass
    docs = documents()
    for group in GROUPS:
        fds, missing = {}, []
        for name, t, c in group:
            fd, err = open_event(t, c)
            if fd is None:
                missing.append(f"{name}: {errno.errorcode.get(err, err)}")
            else:
                fds[name] = fd
        if missing:
            print(f"[{label}] not available: {', '.join(missing)}", flush=True)
        if not fds:
            continue
        for doc_name, (doc, containers) in docs.items():
            for lib_name, fn in libs:
                r = measure(fn, doc, fds, 10)
                print(f"PERF {label} {lib_name} {doc_name} " + " ".join(f"{k}={v / containers:.3f}" for k, v in r.items()), flush=True)
        for fd in fds.values():
            os.close(fd)
    # time, for the machines without counters; the libraries take turns
    for doc_name, (doc, containers) in docs.items():
        rows = {n: [] for n, _ in libs}
        for _ in range(41):
            for n, fn in libs:
                t = time.perf_counter_ns()
                fn(doc); fn(doc); fn(doc)
                rows[n].append((time.perf_counter_ns() - t) / 3 / containers)
        for n, v in rows.items():
            print(f"TIME {label} {n} {doc_name} ns={statistics.median(v):.3f}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--path")
    ap.add_argument("--label", default="head")
    ap.add_argument("--only")
    a = ap.parse_args()
    if a.path:
        sys.path.insert(0, a.path)
    with open("/proc/sys/kernel/perf_event_paranoid") as f:
        paranoid = int(f.read())
    if paranoid > 1 and shutil.which("sudo"):
        subprocess.call(["sudo", "-n", "sysctl", "-w", "kernel.perf_event_paranoid=1"])
    import braced
    libs = [("braced", braced.dumps)]
    if a.only != "braced":
        import orjson
        libs.insert(0, ("orjson", orjson.dumps))
    print(f"[{a.label}] {platform.platform()} {braced.__file__}", flush=True)
    info = open("/proc/cpuinfo").read()
    parts = sorted({line.split(":")[1].strip() for line in info.splitlines() if line.startswith(("model name", "CPU part"))})
    print(f"[{a.label}] cpu {parts}", flush=True)
    run(a.label, libs)


if __name__ == "__main__":
    main()
