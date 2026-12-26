"""Lab only, Linux: where branches are mispredicted while `dumps` writes a nested document. Samples the address after
every PERIOD-th mispredicted branch of this process and prints a histogram of offsets in braced's module."""
import collections, ctypes, mmap, os, platform, shutil, struct, subprocess, sys
import perf_lab as P

PERIOD, PAGES = 997, 256


def sample(fn, doc, config, type_=4):
    attr = bytearray(128)
    # sample_type IP; disabled, no kernel, no hypervisor
    struct.pack_into("=IIQQQQQ", attr, 0, type_, 128, config, PERIOD, 1, 0, 1 << 0 | 1 << 5 | 1 << 6)
    buf = ctypes.create_string_buffer(bytes(attr), 128)
    fd = P.libc.syscall(ctypes.c_long(P.NR), buf, ctypes.c_long(0), ctypes.c_long(-1), ctypes.c_long(-1), ctypes.c_long(0))
    if fd < 0:
        print("not available", ctypes.get_errno()); return collections.Counter()
    page = mmap.PAGESIZE
    ring = mmap.mmap(fd, page * (1 + PAGES))
    hits = collections.Counter(); tail = 0
    fn(doc)
    for _ in range(400):
        P.ioctl(fd, P.ENABLE); fn(doc); P.ioctl(fd, P.DISABLE)
        head = struct.unpack_from("=Q", ring, 1024)[0]
        size = page * PAGES; at = lambda i, n: bytes(ring[page + (i + k) % size] for k in range(n))
        while tail < head:
            kind, _, length = struct.unpack("=IHH", at(tail, 8))
            if kind == 9:
                hits[struct.unpack("=Q", at(tail + 8, 8))[0]] += 1
            tail += length
        struct.pack_into("=Q", ring, 1032, tail)
    os.close(fd)
    return hits


def main():
    label = sys.argv[1]
    if len(sys.argv) > 2:
        sys.path.insert(0, sys.argv[2])
    if shutil.which("sudo"):
        subprocess.call(["sudo", "-n", "sysctl", "-w", "kernel.perf_event_paranoid=1"])
    import braced
    maps = []
    for line in open("/proc/self/maps"):
        f = line.split()
        if len(f) > 5 and "x" in f[1]:
            a, b = (int(x, 16) for x in f[0].split("-")); maps.append((a, b, int(f[2], 16), f[5]))
    part = [l.split(":")[1].strip() for l in open("/proc/cpuinfo") if l.startswith("CPU part")][:1]
    for depth in (100,):
        doc, containers = P.nested(depth)
        for name, config in (("mispredicted", 0x22), ("cycles", 0x11)):
            hits = sample(braced.dumps, doc, config)
            total = sum(hits.values())
            print(f"WHERE {label} {part} {name} depth{depth} samples {total} per container {total * PERIOD / 400 / containers:.3f}")
            for ip, n in hits.most_common(30):
                m = next((m for m in maps if m[0] <= ip < m[1]), None)
                where = f"{os.path.basename(m[3])}+{ip - m[0] + m[2]:#x}" if m else hex(ip)
                print(f"WHERE {label} {name} {n / max(total, 1):.3f} {where}")


if __name__ == "__main__":
    main()
