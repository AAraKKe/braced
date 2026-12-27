"""Sets the floating-point mode of the processor, as other code in the process may have done, such as a
library that was compiled with -ffast-math.

Not with C's `fesetround`, which has no name for the modes that treat subnormal numbers as zero, and
which on x86-64 and Linux also sets a unit that nothing here uses. The exception is 32-bit x86, where what
`fegetenv` stores has no room for the SSE register, but `fesetround` sets it together with the x87 unit; the
modes that treat subnormal numbers as zero are not tested there. For child processes of tests only: on 32-bit
x86 a function of three instructions reads the SSE register.
"""

import contextlib
import ctypes
import math
import mmap
import os
import platform
import subprocess
import sys
from fractions import Fraction

MACHINE = platform.machine().lower()  # of the kernel: a 32-bit Python on a 64-bit one finds x86_64 or aarch64
WIDE = sys.maxsize > 2**32
ARM = MACHINE in ("arm64", "aarch64", "armv7l", "armv8l")  # FPCR, or on 32-bit Arm the FPSCR with the same bits
X87 = sys.platform == "linux" and not WIDE and MACHINE in ("x86_64", "i386", "i486", "i586", "i686")
KNOWN = X87 or sys.platform in ("darwin", "linux", "win32") and (ARM or MACHINE in ("x86_64", "amd64"))

if sys.platform == "win32":
    # _controlfp_s has the same constants for all processors: _RC_UP and so on, and _DN_FLUSH
    UP, DOWN, TOWARD_ZERO, FLUSH, ALL = 0x200, 0x100, 0x300, 0x1000000, 0x3000300
elif X87:  # the arguments of fesetround, which also sets the rounding of the MXCSR
    UP, DOWN, TOWARD_ZERO, FLUSH, ALL = 0x800, 0x400, 0xC00, 0, 0xC00
elif ARM:  # FPCR or FPSCR
    UP, DOWN, TOWARD_ZERO, FLUSH, ALL = 0x400000, 0x800000, 0xC00000, 0x1000000, 0x1C00000
else:  # MXCSR
    UP, DOWN, TOWARD_ZERO, FLUSH, ALL = 0x4000, 0x2000, 0x6000, 0x8040, 0xE040

MODES = {"up": UP, "down": DOWN, "toward zero": TOWARD_ZERO, "flush": FLUSH, "up, flush": UP | FLUSH, "down, flush": DOWN | FLUSH}
if not FLUSH:
    MODES = {name: bits for name, bits in MODES.items() if "flush" not in name}

if sys.platform == "win32":
    _control = ctypes.CDLL("ucrtbase")._controlfp_s

    def get():
        now = ctypes.c_uint()
        assert _control(ctypes.byref(now), 0, 0) == 0
        return now.value & ALL

    def put(bits):
        assert _control(ctypes.byref(ctypes.c_uint()), bits, ALL) == 0
elif X87:
    _lib = ctypes.CDLL(None)
    # fegetround reads the x87 unit, which Python's own arithmetic may use, too; braced computes with SSE.
    # mov eax, [esp + 4]; stmxcsr [eax]; ret
    _code = mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
    _code.write(bytes.fromhex("8b442404 0fae18 c3"))
    _stmxcsr = ctypes.CFUNCTYPE(None, ctypes.c_void_p)(ctypes.addressof(ctypes.c_char.from_buffer(_code)))

    def get():
        """The rounding of the x87 unit, if the SSE register has the same."""
        mxcsr = ctypes.c_uint32()
        _stmxcsr(ctypes.byref(mxcsr))
        x87 = _lib.fegetround() & ALL
        sse = {0: 0, 0x2000: DOWN, 0x4000: UP, 0x6000: TOWARD_ZERO}[mxcsr.value & 0x6000]
        assert sse == x87, f"MXCSR {mxcsr.value:#x}, x87 rounding {x87:#x}"
        return x87

    def put(bits):
        assert _lib.fesetround(bits) == 0
elif KNOWN:
    _lib = ctypes.CDLL(None)
    # where the register is in what fegetenv stores
    _AT = {("darwin", True): 8, ("darwin", False): 4, ("linux", True): 0, ("linux", False): 28}[sys.platform, ARM]

    def _read():
        env = ctypes.create_string_buffer(64)
        assert _lib.fegetenv(env) == 0
        return env, ctypes.c_uint32.from_buffer(env, _AT)

    def get():
        return _read()[1].value & ALL

    def put(bits):
        env, register = _read()
        register.value = register.value & ~ALL | bits
        assert _lib.fesetenv(env) == 0


SMALL, LARGE = 5e-324, 1.5 * 2.0**1022  # names, because Python computes with literals when it compiles
QUOTIENTS = (1.0, 3.0), (-1.0, 3.0), (1.0, 10.0), (-1.0, 10.0)  # rounded to nearest: toward zero, away from it


def results():
    """Of quotients that are rounded; of one that is subnormal; of a product with a subnormal operand."""
    return [x / y for x, y in QUOTIENTS], (1 / LARGE == 0, SMALL * 4.0 == 0)


def rounded(name):
    """The quotients as the mode should round them, computed in the usual mode."""
    out = []
    for x, y in QUOTIENTS:
        exact = Fraction(x) / Fraction(y)
        below = x / y if Fraction(x / y) < exact else math.nextafter(x / y, -math.inf)
        above = math.nextafter(below, math.inf)
        up = "up" in name or (name == "toward zero" and exact < 0)
        out.append(above if up else below if "down" in name or name == "toward zero" else x / y)
    return out


@contextlib.contextmanager
def mode(name):
    """Fails if the mode has no effect, because then the test tests nothing, and if the code inside changes it."""
    bits = MODES[name]
    put(0)  # whatever a library may have set
    usual, want = results(), rounded(name)
    assert usual[1] == (False, False) and (want != usual[0]) == (bits & ~FLUSH != 0)
    put(bits)
    assert get() == bits, name
    try:
        now = results()
        yield
        after = get()
    finally:
        put(0)
    assert now[0] == want and now[1] == (bits & FLUSH != 0,) * 2, (name, now, want)
    assert after == bits, name


def run(code):
    """Runs a test in a child process, which can import this module."""
    from test_loads_common import child_env
    path = [*filter(None, [os.environ.get("PYTHONPATH")]), os.path.dirname(os.path.abspath(__file__))]
    subprocess.run([sys.executable, "-c", code], check=True, env=child_env(PYTHONPATH=os.pathsep.join(path)))
