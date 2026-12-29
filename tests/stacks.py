"""Threads with a small stack, for tests of what happens at its end."""
import sys
import threading


# CPython 3.14.0 to 3.14.2 start a thread whose stack is too small for any Python code, and then wait for ever for its first
# step. Later ones refuse such a size, with this limit: https://github.com/python/cpython/issues/143191
MINIMUM = 52 << 10 if (3, 14) <= sys.version_info < (3, 14, 3) else 0


def run(size, target, *args):
    """Calls target in a new thread with a stack of `size` bytes, 0 for the default, waits for its
    end, and raises what it raised. ValueError if this Python does not allow such a size."""
    if 0 < size < MINIMUM:
        raise ValueError(f"size must be at least {MINIMUM} bytes")
    raised = []

    def work():
        try:
            target(*args)
        except BaseException as e:
            raised.append(e)

    old = threading.stack_size(size)
    try:
        if size and sys.platform == "win32":
            _run_windows(size, work)
        else:
            t = threading.Thread(target=work)
            t.start()
            t.join()
    finally:
        threading.stack_size(old)
    if raised:
        raise raised[0]


def _run_windows(size, work):
    """There, the module threading can only make stacks larger than that of the main thread."""
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    start_type = ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)
    kernel32.CreateThread.argtypes = [ctypes.c_void_p, ctypes.c_size_t, start_type, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    kernel32.CreateThread.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    @start_type
    def start(_):
        work()
        return 0

    reservation = 0x10000   # STACK_SIZE_PARAM_IS_A_RESERVATION: size is not only what is committed at first
    thread = kernel32.CreateThread(None, size, start, None, reservation, None)
    if not thread:
        raise ctypes.WinError(ctypes.get_last_error())
    kernel32.WaitForSingleObject(thread, 0xFFFFFFFF)
    kernel32.CloseHandle(thread)
