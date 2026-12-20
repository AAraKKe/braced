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
