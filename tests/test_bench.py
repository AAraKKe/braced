"""The benchmark: its statistics, and that it measures what it says.

Speed itself is not tested here."""

import json
import math
import random
import subprocess
import sys
from pathlib import Path

import pytest

import needs

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "bench"


@pytest.fixture(scope="module", autouse=True)
def bench_path():
    sys.path.insert(0, str(BENCH))
    yield
    sys.path.remove(str(BENCH))


def made_up(job, effect=1.0, control=1.0, processes=10, rounds=7, documents=("twitter", "floats"), base=None, failures=()):
    """What bench.py writes, for libraries whose speed is known. `effect`: how many times as fast as orjson braced is."""
    r = random.Random(job)
    speed = {"orjson": 1, "orjson (control)": 1, "braced": effect, "braced (control)": effect * control}
    if base:
        speed["base"] = base

    def times(slot):
        out = []
        for _ in range(processes):
            level = r.gauss(0, 0.01)        # of the process
            # now and then something interrupts a batch
            out.append([1e5 / speed[slot] * math.exp(level + r.gauss(0, 0.01) + (r.random() < 0.05)) for _ in range(rounds)])
        return out
    return {"python": "3.15.3", "machine": "arm64", "system": "Test", "processor": f"Processor {job}", "flags": [], "cores": 4,
            "runner": "", "commit": "", "processes": processes, "rounds": rounds, "failures": list(failures),
            "libs": {s: {"version": "1", "fast_objects": ["list"] if "braced" in s or s == "base" else None} for s in speed},
            "overhead_ns": [20.0] * processes, "bytes": dict.fromkeys(documents, 1000),
            "cases": [{"op": op, "document": d, "calls": 10, "ns": {s: times(s) for s in speed}}
                      for op in ("loads", "dumps", "dumps_fresh") for d in documents]}


def test_interval_matches_the_textbook():
    import stats
    logs = [0.10, 0.12, 0.08, 0.11, 0.09]
    mean, half = 0.10, 2.776 * math.sqrt(0.001 / 4) / math.sqrt(5)
    r = stats.interval(logs)
    assert r == pytest.approx((math.exp(mean), math.exp(mean - half), math.exp(mean + half)), rel=1e-9)


def test_interval_covers_what_it_claims():
    """95 % of the intervals contain the true value, for few processes too."""
    import stats
    r = random.Random(1)
    for processes in (3, 10):
        hits = sum(_covers(stats, r, processes) for _ in range(4000))
        assert 0.94 < hits / 4000 < 0.96


def _covers(stats, r, processes):
    i = stats.interval([r.gauss(0.2, 0.05) for _ in range(processes)])
    return i.low <= math.exp(0.2) <= i.high


@pytest.mark.parametrize("ratio, verdict", [
    ((1.1, 1.01, 1.2), "faster"), ((0.9, 0.8, 0.99), "slower"), ((1.1, 0.99, 1.2), "no measurable difference"),
    ((1.1, 1.0, 1.2), "no measurable difference"), ((0.9, 0.8, 1.0), "no measurable difference"),
])
def test_verdict(ratio, verdict):
    import stats
    assert stats.Ratio(*ratio).verdict == verdict


def test_text_does_not_contradict_the_verdict():
    import stats
    assert str(stats.Ratio(1.5, 1.4, 1.6)) == "1.50 (1.40–1.60)"
    assert str(stats.Ratio(1.004, 1.002, 1.006)) == "1.004 (1.002–1.006)"


def test_jobs_must_agree():
    """The bar of several jobs contains those of all jobs."""
    import stats
    runs = [made_up(1, effect=1.5), made_up(2, effect=1.1), made_up(3, effect=0.9)]
    overall, jobs = stats.compare(runs, "orjson", "braced")["loads", "floats"]
    assert [j.verdict for j in jobs] == ["faster", "faster", "slower"]
    assert overall.verdict == stats.SAME
    assert overall.low == min(j.low for j in jobs) and overall.high == max(j.high for j in jobs)


def test_interruptions_do_not_shift_the_ratio():
    import stats
    overall, _ = stats.compare([made_up(5, effect=1.2, processes=30)], "orjson", "braced")["dumps", "floats"]
    assert overall.value == pytest.approx(1.2, rel=0.01)


def test_control():
    import stats
    good, bad = made_up(1, effect=2), made_up(1, effect=2, control=1.05)
    assert stats.problems([good]) == []
    assert "itself" in stats.problems([bad])[0]
    assert "itself" in stats.problems([bad, made_up(2, control=1.05)])[0]
    assert stats.problems([bad, good, good]) == []      # jobs have to agree, here as elsewhere


def test_merge(tmp_path):
    """The tables show the change, the wrong results and the failed control."""
    for i in (1, 2, 3):
        (tmp_path / f"bench-good-cp315-{i}.json").write_text(json.dumps(made_up(i, effect=1.5, base=1.0)))
    bad = made_up(1, control=1.1, failures=[["braced", "loads", "floats", "result differs from json"]])
    (tmp_path / "bench-bad-cp315-1.json").write_text(json.dumps(bad))
    subprocess.run([sys.executable, BENCH / "merge.py", tmp_path, tmp_path / "out.md", tmp_path / "out.html"], check=True)
    text = (tmp_path / "out.md").read_text(encoding="utf-8")
    assert "bad-cp315: braced loads floats result differs from json" in text
    assert "braced against itself, loads" in text
    assert "Processor 1 / Processor 2 / Processor 3" in text
    assert "| good-cp315 | loads | 2 | 0 | 0 |" in text
    assert "<svg" in (tmp_path / "out.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("change", [{"control": 1.1}, {"failures": [["braced", "loads", "floats", "wrong"]]}, {"jobs": 2}])
def test_publish_refuses(tmp_path, change):
    """A run with a wrong result, with a failed control or with too few jobs is not published."""
    jobs = change.pop("jobs", 3)
    for i in range(jobs):
        (tmp_path / f"bench-macos-arm64-cp315-{i + 1}.json").write_text(json.dumps(made_up(i, **change)))
    p = subprocess.run([sys.executable, BENCH / "publish.py", tmp_path], capture_output=True, text=True)
    assert p.returncode == 1 and "macos-arm64-cp315" in p.stderr


def test_measurement(tmp_path):
    """A whole run, small: two builds of braced next to each other, each in a module of its own."""
    needs.module("orjson")
    needs.data()
    import braced
    package = Path(braced.__file__).parent
    out = tmp_path / "bench-x-1.json"
    p = subprocess.run([sys.executable, BENCH / "bench.py", "--base", package.parent, "--filter", "tiny_doc", "--processes", "2",
                        "--rounds", "2", "--json", out], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    run = json.loads(out.read_text())
    slots = {"orjson", "orjson (control)", "braced", "braced (control)", "base"}
    assert run["libs"].keys() == slots and not run["failures"]
    assert [(c["op"], c["document"]) for c in run["cases"]] == [(op, "tiny_doc") for op in ("loads", "dumps", "dumps_fresh")]
    for case in run["cases"]:
        assert case["ns"].keys() == slots
        assert all(len(v) == 2 and all(len(p) == 2 and min(p) > 0 for p in v) for v in case["ns"].values())
    assert "braced: how many times as fast as base" in p.stdout


def test_orders_differ_between_runs(tmp_path):
    """Or several jobs would agree because they share a bias."""
    needs.module("orjson")
    needs.data()
    seeds = set()
    for i in range(2):
        out = tmp_path / f"{i}.json"
        subprocess.run([sys.executable, BENCH / "bench.py", "--filter", "tiny_doc", "--ops", "loads", "--processes", "2", "--rounds", "1",
                        "--no-control", "--json", out], capture_output=True, check=True)
        seeds.add(json.loads(out.read_text())["seed"])
    assert len(seeds) == 2


def test_builds_are_separate(tmp_path):
    """Two slots never share a module, or a build would be compared with itself."""
    needs.module("orjson")
    code = """
import sys
sys.path.insert(0, sys.argv[1])
import bench
made = bench.slots(["orjson", "braced"], None, True, sys.argv[2])
libs = {name: bench.load(name, *where) for name, where in made.items()}
assert len({id(v[0]) for v in libs.values()}) == len({id(v[1]) for v in libs.values()}) == len(libs) == 4
for loads, dumps, *_ in libs.values():
    assert dumps(loads('[1,"\\u00e9"]')) == '[1,"\\u00e9"]'.encode()
assert "braced" not in sys.modules and "orjson" not in sys.modules
"""
    p = subprocess.run([sys.executable, "-c", code, BENCH, tmp_path], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
