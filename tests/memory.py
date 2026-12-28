"""Memory in use by this process, in KiB."""
import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):       # PROCESS_MEMORY_COUNTERS
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]

    def _counters():
        c = Counters(cb=ctypes.sizeof(Counters))
        if not _kernel32.K32GetProcessMemoryInfo(_kernel32.GetCurrentProcess(), c, c.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return c

    def now():
        return _counters().WorkingSetSize // 1024

    def peak():
        return _counters().PeakWorkingSetSize // 1024
else:
    import os
    import resource
    import subprocess

    def now():
        if sys.platform == "linux":     # busybox has another ps, small images have none
            with open("/proc/self/statm") as f:
                return int(f.read().split()[1]) * resource.getpagesize() // 1024
        return int(subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True).stdout)

    def peak():
        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return r // 1024 if sys.platform == "darwin" else r


def malloced():
    """What malloc has handed out and not got back: (KiB, number of blocks), or None if it cannot tell: on Windows, and on
    musl unless fuzz/malloc_bytes.c is preloaded. glibc does not know the number, which is None then; a block takes at least
    32 bytes there on 64-bit systems. Unlike `now()` this does not depend on what the allocators and the system do with
    memory that is free."""
    if sys.platform == "win32":
        return None
    import ctypes
    libc = ctypes.CDLL(None)
    if sys.platform == "darwin":
        class Statistics(ctypes.Structure):     # malloc_statistics_t
            _fields_ = [("blocks_in_use", ctypes.c_uint)] + [(n, ctypes.c_size_t) for n in (
                "size_in_use", "max_size_in_use", "size_allocated")]

        statistics = Statistics()
        libc.malloc_zone_statistics(None, ctypes.byref(statistics))
        return statistics.size_in_use // 1024, statistics.blocks_in_use
    if hasattr(libc, "malloc_bytes"):
        libc.malloc_bytes.restype = libc.malloc_blocks.restype = ctypes.c_long
        return libc.malloc_bytes() // 1024, libc.malloc_blocks()
    if not hasattr(libc, "mallinfo"):
        return None

    class Info(ctypes.Structure):       # struct mallinfo. Later versions have mallinfo2, for more than 2 GiB.
        _fields_ = [(n, ctypes.c_int) for n in ("arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks", "fsmblks",
                                                "uordblks", "fordblks", "keepcost")]

    libc.mallinfo.restype = Info
    info = libc.mallinfo()
    return (info.uordblks + info.hblkhd) // 1024, None


def kept(work, limit, rounds=3):
    """The growth of `now()` in KiB over each call of `work`, called until one stays under `limit`, at most `rounds`
    times. Memory that `work` keeps grows in every round. The allocator's own growth, such as a new region or pages
    touched for the first time, is positive as well but does not repeat, so the next round stays under the limit. A
    growth that happens only once is therefore not caught."""
    grown = []
    while len(grown) < rounds and not (grown and grown[-1] < limit):
        before = now()
        work()
        grown.append(now() - before)
    return grown
