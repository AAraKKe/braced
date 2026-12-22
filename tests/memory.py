"""Memory in use by this process, in KiB."""
import sys

if sys.platform == "win32":
    import psutil

    def now():
        return psutil.Process().memory_info().rss // 1024

    def peak():
        return psutil.Process().memory_info().peak_wset // 1024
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
