"""Hosts that embed Python can finalize it and start it again in the same process. Everything
the extension keeps in static variables must be released then, and start clean afterwards."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import needs
from test_loads_common import SANITIZER, child_env

import braced

ROOT = Path(__file__).resolve().parent.parent
LIB = str(Path(braced.__file__).resolve().parent.parent)


@pytest.fixture(scope="module")
def host():
    cc, embed = needs.compiler(), needs.libpython()
    worker = os.environ.get("PYTEST_XDIST_WORKER", "")
    out = ROOT / "build" / ("reinit-%d.%d.%d%s%s" % (*sys.version_info[:3], "-asan" if SANITIZER else "", worker and "-" + worker))
    out.parent.mkdir(exist_ok=True)
    flags = ["-fsanitize=address,undefined", "-g"] if SANITIZER else []
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "LD_PRELOAD"))}
    subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Wno-unused-parameter", *flags,
                    str(ROOT / "tests" / "embed" / "reinit.c"), "-o", str(out), *embed], check=True, env=env)
    return str(out)


def run(host, cycles, mode, **env):
    p = subprocess.run([host, str(cycles), mode], capture_output=True, text=True, timeout=900, cwd=ROOT,
                       env=child_env(PYTHONHOME=sys.base_prefix, PYTHONPATH=LIB, **env))
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr[-4000:])
    return [tuple(map(int, line.split())) for line in re.findall(r"^-?\d+ -?\d+$", p.stdout, re.M)]


ENVS = {"default": {}, "debug": {"PYTHONMALLOC": "debug"}, "safe": {"BRACED_SAFE_OBJECTS": "1"},
        "safe-debug": {"BRACED_SAFE_OBJECTS": "1", "PYTHONMALLOC": "debug"}}


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("mode", ("plain", "sub"))
def test_finalize_and_initialize_again(host, mode, env):
    """Caches filled, interpreter gone, caches used and evicted in the next one; loads() called
    during finalization, before and after the caches are released. "sub": a subinterpreter asks
    for the module first, and again later, and is refused."""
    assert len(run(host, 4, mode + ",full", **ENVS[env])) == 4


@pytest.mark.slow
@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("mode", ("plain", "sub"))
def test_nothing_is_left_after_finalization(host, mode, env):
    """In memory blocks, compared with the same cycles without braced."""
    blocks = run(host, 4, mode + ",full", **ENVS[env])
    without = run(host, 4, mode + ",without", **ENVS[env])
    assert len(blocks) == len(without) == 4
    for (before, after), (before0, after0) in list(zip(blocks, without))[1:]:
        assert before - before0 > 3000      # the caches were full ...
        assert after - after0 < 300         # ... and nothing of them is left
