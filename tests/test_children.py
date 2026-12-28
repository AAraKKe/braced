"""tests/children.py: a child that does not end makes its test fail, and the message says where it is."""
import os
import warnings

import pytest

import children
import needs

FOREVER = "import threading\ndef forever(): threading.Event().wait()\n"


def test_a_child_that_does_not_end():
    code = FOREVER + "print('before', flush=True)\nthreading.Thread(target=forever, name='other').start()\nthreading.Event().wait()"
    with pytest.raises(children.Stuck) as e:
        children.run(code, dict(os.environ), 1)
    assert e.value.stdout == "before\n"
    assert " in forever\n" in str(e.value) and " in <module>" in str(e.value)       # both threads


def test_the_parent_has_a_limit_too(monkeypatch):
    monkeypatch.setattr(children, "MARGIN", 0)
    with pytest.raises(children.Stuck, match="before"):
        children.run("faulthandler.cancel_dump_traceback_later()\nprint('before', flush=True)\n" + FOREVER + "forever()", dict(os.environ), 1)


def test_other_ends_are_returned():
    p = children.run("import sys\nprint(1)\nsys.exit('no')", dict(os.environ))
    assert (p.returncode, p.stdout, p.stderr) == (1, "1\n", "no\n")


@pytest.mark.parametrize("free_threaded", (True, False))
@pytest.mark.parametrize("wrote, times, passes", (("end ", 1, True), ("end ", 2, False), ("", 1, False), ("end late ", 1, False)))
def test_which_ends_are_allowed(monkeypatch, free_threaded, wrote, times, passes):
    """Only one, before any of our code ran."""
    monkeypatch.setattr(needs, "FREE_THREADED", free_threaded)
    results = [children.Stuck(1, wrote, "")] * times + [None] * 5

    def child():
        result = results.pop()
        if result:
            raise result
        return "end late x"
    results.reverse()
    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter("always")
        if passes and free_threaded:
            children.end_with_threads(child, "x")
            assert not results and len(warned) == 1
        else:
            with pytest.raises(children.Stuck):
                children.end_with_threads(child, "x")


def test_a_wrong_end():
    with pytest.raises(AssertionError):
        children.end_with_threads(lambda: "end late y", "x")
    children.end_with_threads(lambda: "end late x", "x")


def test_a_program_that_stops_in_our_code():
    """Not allowed, although Python is ending."""
    code = "import time\ndef late(sleep=time.sleep): sleep(60)\n" + children.END
    with pytest.raises(children.Stuck) as e:
        children.end_with_threads(lambda: children.run(code, dict(os.environ), 2).stdout, "x")
    assert e.value.stdout == "end late " and " in late\n" in str(e.value)
