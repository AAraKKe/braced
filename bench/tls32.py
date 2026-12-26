"""Lab only, 32-bit x86: the time of single calls into CPython, from a loop in machine code."""
import ctypes
import mmap
import statistics
import sys
import time

code = bytes.fromhex("5356" "8b74240c" "8b5c2410" "83ec04" "ffd3" "4e" "75fb" "83c404" "5e5b" "c3")
m = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
m.write(code)
loop = ctypes.PYFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)(ctypes.addressof(ctypes.c_char.from_buffer(m)))
N = 100_000
for name in ("Py_IsInitialized", "PyThreadState_Get", "Py_GetRecursionLimit"):
    f = ctypes.cast(getattr(ctypes.pythonapi, name), ctypes.c_void_p)
    rows = []
    for _ in range(21):
        t = time.perf_counter_ns()
        loop(N, f)
        rows.append((time.perf_counter_ns() - t) / N)
    print("CALL", sys.version.split()[0], name, f"{statistics.median(rows):.2f} ns", flush=True)
