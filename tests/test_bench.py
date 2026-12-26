"""The benchmark: its statistics, and that it measures what it says.

Speed itself is not tested here."""

import json
import math
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import needs
from test_loads_common import child_env

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "bench"


def sanitized():
    """For children that start children: otherwise the sanitizer removes itself from their environment."""
    return child_env(ASAN_OPTIONS=os.environ.get("ASAN_OPTIONS", "") + ":strip_env=0")


@pytest.fixture(scope="module", autouse=True)
def bench_path():
    sys.path.insert(0, str(BENCH))
    yield
    sys.path.remove(str(BENCH))


def made_up(job, effect=1.0, control=1.0, processes=10, rounds=7, documents=("twitter", "floats"), arrays=(), base=None, failures=()):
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
            "runner": "", "commit": "", "seed": job, "processes": processes, "rounds": rounds, "failures": list(failures),
            "libs": {s: {"version": "1", "fast_objects": ["list"] if "braced" in s or s == "base" else None} for s in speed},
            "overhead_ns": [20.0] * processes, "bytes": dict.fromkeys(documents, 1000),
            "cases": [{"op": op, "document": d, "calls": 10, "ns": {s: times(s) for s in speed}}
                      for op in ("loads", "dumps", "dumps_fresh") for d in documents]
                     + [{"op": "numpy", "document": d, "calls": 10, "ns": {s: times(s) for s in speed}} for d in arrays]}


def test_interval_matches_the_textbook():
    import stats
    logs = [0.10, 0.12, 0.08, 0.11, 0.09]
    mean, half = 0.10, 2.776 * math.sqrt(0.001 / 4) / math.sqrt(5)
    r = stats.interval(logs)
    assert r == pytest.approx((math.exp(mean), math.exp(mean - half), math.exp(mean + half)), rel=1e-9)


def test_interval_without_an_upper_end():
    """Two processes of which one was interrupted: the bar is too long for a float, and the answer is that there is none."""
    import stats
    r = stats.interval([0.0, 5.0], stats.T999)
    assert r.low == 0 and r.high == math.inf and r.verdict == stats.SAME
    assert "inf" in str(r)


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
    assert "1.00001" in str(stats.Ratio(1.005, 1.00001, 1.01)) and "0.99999" in str(stats.Ratio(0.99, 0.98, 0.99999))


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


@pytest.mark.parametrize("which", [0, 1])
def test_every_library_needs_its_control(which):
    import stats
    runs = [made_up(1), made_up(2)]
    for case in runs[which]["cases"]:
        if case["op"] == "dumps":
            del case["ns"]["braced (control)"]
    assert stats.problems(runs) == ["no control for braced, dumps"]


def test_harness_matters():
    """Batches take 100,000 ns for each call here. The two libraries that are compared count, whatever their names."""
    import stats
    run = made_up(1, effect=1.0, base=2.0)
    faster = stats.Ratio(2, 1.9, 2.1)
    assert not stats.harness_matters(run, "orjson", "base", "loads", "floats", faster)
    assert stats.harness_matters(dict(run, overhead_ns=[6000.0]), "orjson", "base", "loads", "floats", faster)
    assert stats.harness_matters(dict(run, overhead_ns=[4000.0]), "orjson", "braced", "loads", "floats", faster)
    assert not stats.harness_matters(dict(run, overhead_ns=[4000.0]), "orjson", "braced", "loads", "floats", stats.Ratio(1, 0.9, 1.1))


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
    assert "NumPy" not in text
    assert "<svg" in (tmp_path / "out.html").read_text(encoding="utf-8")


def test_merge_with_arrays(tmp_path):
    """Arrays have a column of their own, but not next to the real documents, of which none is an array."""
    (tmp_path / "bench-good-cp315-1.json").write_text(json.dumps(made_up(1, effect=2.0, arrays=("np_i64", "np_f64"))))
    (tmp_path / "bench-without-cp315-1.json").write_text(json.dumps(made_up(2)))
    subprocess.run([sys.executable, BENCH / "merge.py", tmp_path, tmp_path / "out.md", tmp_path / "out.html"], check=True)
    every, real = (tmp_path / "out.md").read_text(encoding="utf-8").split("Geometric mean of the four real documents:")
    real, rest = real.split("Single documents:")
    assert "dumps, NumPy" in every and "missing" in every
    assert "NumPy" not in real and "missing" not in real
    assert "| good-cp315 | dumps, NumPy | 2 | 0 | 0 |" in rest and "`np_i64`" in rest
    assert 'class="numpy"' in (tmp_path / "out.html").read_text(encoding="utf-8")


def test_merge_says_what_is_missing(tmp_path):
    """Jobs that gave no result, and what the base build could not do, do not just disappear."""
    for i in range(1, 12):
        run = made_up(i, base=1.0, failures=[["base", "loads", "floats", "ValueError: no"]])
        for case in run["cases"]:
            if (case["op"], case["document"]) == ("loads", "floats"):
                del case["ns"]["base"]
        (tmp_path / f"bench-good-cp315-{i}.json").write_text(json.dumps(run))
    matrix = {"include": [{"name": name, "python": "315", "job": i + 1} for name in ("good", "lost") for i in range(12)]}
    subprocess.run([sys.executable, BENCH / "merge.py", tmp_path, tmp_path / "out.md", tmp_path / "out.html", json.dumps(matrix)], check=True)
    text = (tmp_path / "out.md").read_text(encoding="utf-8")
    assert "good-cp315: 1 of 12 jobs" in text and "lost-cp315: 12 of 12 jobs" in text
    assert "good-cp315: loads floats ValueError: no" in text
    assert "Wrong results" not in text and "in doubt" not in text


@pytest.mark.parametrize("change, message", [
    (lambda r: r.update(commit="other"), "different commits"),
    (lambda r: r["libs"]["orjson"].update(version="2"), "different libraries"),
    (lambda r: r["cases"].pop(), "different things"),
    (lambda r: r.update(seed=2), "same job twice"),
])
def test_jobs_must_belong_together(change, message):
    import merge
    runs = [made_up(1), made_up(2)]
    assert merge.mixed(runs) == []
    change(runs[0])
    assert message in merge.Machine("x", runs).problems[0]


DOCUMENTS = ("twitter", "github", "citm_catalog", "canada", *(f"made_up_{i}" for i in range(15)))
ARRAYS = tuple(f"np_{i}" for i in range(26))


MACHINES = ("macos-arm64", "macos-x86_64", "manylinux-aarch64", "manylinux-i686", "manylinux-x86_64", "windows-arm64", "windows-x86_64")


def results(folder, machines=MACHINES, jobs=3, sizes=10, last=lambda r: r, **kw):
    """The files of a whole CI run."""
    kw = {"documents": DOCUMENTS, "arrays": ARRAYS, "processes": 3, "rounds": 2, **kw}
    names = [f"{m}-{python}" for m in machines for python in ("cp311", "cp315")]
    for k, name in enumerate(names):
        for i in range(jobs):
            run = made_up(100 * k + i, **kw | ({"arrays": ()} if "i686" in name else {}))
            if (k, i) == (len(names) - 1, jobs - 1):
                last(run)
            (folder / f"bench-{name}-{i + 1}.json").write_text(json.dumps(run))
    wheels = ["win_arm64", "win_amd64", "macosx_11_0_arm64", "macosx_11_0_x86_64", "manylinux_2_28_aarch64", "manylinux_2_28_x86_64",
              "manylinux_2_28_i686", "manylinux_2_31_armv7l", "musllinux_1_2_aarch64", "musllinux_1_2_x86_64"][:sizes]
    one = {"compressed": 1000, "installed": 2000}
    (folder / "sizes.json").write_text(json.dumps([{"ours": {"file": f"braced-1-cp315-cp315-{w}.whl", **one}, "other": None} for w in wheels]))


@pytest.mark.parametrize("change, message", [
    ({"control": 1.1}, "itself"),
    ({"failures": [["braced", "loads", "canada", "wrong"]]}, "wrong"),
    ({"jobs": 2}, "2 jobs"),
    ({"machines": [m for m in MACHINES if m != "macos-x86_64"]}, "macos-x86_64-cp311"),
    ({"machines": [m for m in MACHINES if m != "windows-arm64"]}, "windows-arm64-cp311"),
    ({"documents": DOCUMENTS[:-1]}, "18 documents"),
    ({"arrays": ARRAYS[:-1]}, "25 documents"),
    ({"arrays": ()}, "0 documents for numpy"),
    ({"sizes": 9}, "musllinux-x86_64"),
    ({"last": lambda r: r.update(commit="other")}, "different commits"),
])
def test_publish_refuses(tmp_path, monkeypatch, change, message):
    """A run that is wrong, in doubt or incomplete is not published."""
    import publish
    monkeypatch.setattr(publish, "ROOT", tmp_path / "nothing may be written")
    results(tmp_path, **change)
    with pytest.raises(SystemExit, match=message):
        publish.main(tmp_path)


def test_publish(tmp_path, monkeypatch):
    import publish
    monkeypatch.setattr(publish, "ROOT", tmp_path / "root")
    for folder in ("assets", "docs"):
        (tmp_path / "root" / folder).mkdir(parents=True)
    readme, page = tmp_path / "root" / "README.md", tmp_path / "root" / "docs" / "benchmarks.md"
    readme.write_text("Text.\n<!-- bench:start -->\nold\n<!-- bench:end -->\n<!-- sizes:start -->\nold\n<!-- sizes:end -->\nMore.\n")
    page.write_text("<!-- results:start -->\nold\n<!-- results:end -->\n")
    results(tmp_path, effect=2.0)
    publish.main(tmp_path)
    text = readme.read_text(encoding="utf-8")
    assert "old" not in text and text.startswith("Text.\n") and text.endswith("More.\n")
    assert "| Alpine Linux, Arm | 1 KB | 2 KB |" in text
    assert text.count("| macOS, Intel |") == text.count("| Windows, Arm |") == 3 and "missing" not in text
    assert text.count("–") == 2 * len(MACHINES) * 3       # an error bar for each mean, machine and operation
    assert "`made_up_14`" in page.read_text(encoding="utf-8") and "`np_25`" in page.read_text(encoding="utf-8")
    assert "with error bars" in (tmp_path / "root" / "assets" / "charts" / "speedup.svg").read_text(encoding="utf-8")


def test_measurement(tmp_path):
    """A whole run, small: two builds of braced next to each other, each in a module of its own."""
    needs.module("orjson")
    needs.data()
    import braced
    package = Path(braced.__file__).parent
    out = tmp_path / "bench-x-1.json"
    p = subprocess.run([sys.executable, BENCH / "bench.py", "--base", package.parent, "--filter", "tiny_doc", "--processes", "2",
                        "--rounds", "2", "--json", out], capture_output=True, text=True, env=sanitized())
    assert p.returncode == 0, p.stderr
    run = json.loads(out.read_text())
    slots = {"orjson", "orjson (control)", "braced", "braced (control)", "base"}
    assert run["libs"].keys() == slots and not run["failures"]
    assert [(c["op"], c["document"]) for c in run["cases"]] == [(op, "tiny_doc") for op in ("loads", "dumps", "dumps_fresh")]
    for case in run["cases"]:
        assert case["ns"].keys() == slots
        assert all(len(v) == 2 and all(len(p) == 2 and min(p) > 0 for p in v) for v in case["ns"].values())
    assert "braced: how many times as fast as base" in p.stdout


def test_measurement_with_arrays(tmp_path):
    """Only of libraries that can write them."""
    needs.module("orjson")
    needs.numpy()
    needs.data()
    import braced
    if braced.dumps.__module__ != "braced._dumps_rs":
        pytest.skip("Rust dumps not in use")
    import numpy_cases
    import publish
    assert len(numpy_cases.load()) == publish.NUMPY
    out = tmp_path / "bench-x-1.json"
    p = subprocess.run([sys.executable, BENCH / "bench.py", "--libs", "orjson,braced,json", "--filter", "np_i64_3", "--processes", "2",
                        "--rounds", "2", "--json", out], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    run = json.loads(out.read_text())
    assert not run["failures"] and run["bytes"] == {"np_i64_3": 7} and run["numpy"]
    (case,) = run["cases"]
    assert (case["op"], case["document"]) == ("numpy", "np_i64_3")
    assert case["ns"].keys() == {"orjson", "orjson (control)", "braced", "braced (control)"}


def test_orders_differ_between_runs(tmp_path):
    """Or several jobs would agree because they share a bias."""
    needs.module("orjson")
    needs.data()
    seeds = set()
    for i in range(2):
        out = tmp_path / f"{i}.json"
        subprocess.run([sys.executable, BENCH / "bench.py", "--filter", "tiny_doc", "--ops", "loads", "--processes", "2", "--rounds", "1",
                        "--no-control", "--json", out], capture_output=True, check=True, env=sanitized())
        seeds.add(json.loads(out.read_text())["seed"])
    assert len(seeds) == 2


@pytest.mark.parametrize("wheel", [False, True])
def test_builds_are_separate(tmp_path, wheel):
    """Two slots never share a module, or a build would be compared with itself."""
    needs.module("orjson")
    base = tmp_path / "old"
    (base / "braced").mkdir(parents=True)
    (base / "braced" / "__init__.py").write_text("import json\nloads = json.loads\ndumps = lambda v: b'from the base build'\n__version__ = 'old'\n")
    if wheel:
        base = shutil.make_archive(tmp_path / "old", "zip", base)
    code = """
import sys
sys.path.insert(0, sys.argv[1])
import bench
made = bench.slots(["orjson", "braced"], sys.argv[3], True, sys.argv[2])
libs = {name: bench.load(name, *where) for name, where in made.items()}
assert len({id(v[0]) for v in libs.values()}) == len({id(v[1]) for v in libs.values()}) == len(libs) == 5
assert libs["base"][1]([]) == b"from the base build" and libs["base"][2] == "old"
assert libs["braced"][2] == libs["braced (control)"][2] != "old"
for name, (loads, dumps, *_) in libs.items():
    assert name == "base" or dumps(loads('[1,"\\u00e9"]')) == '[1,"\\u00e9"]'.encode()
assert "braced" not in sys.modules and "orjson" not in sys.modules
"""
    p = subprocess.run([sys.executable, "-c", code, BENCH, tmp_path / "work", base], capture_output=True, text=True, env=sanitized())
    assert p.returncode == 0, p.stderr


def matrix(*arguments):
    out = subprocess.run([sys.executable, ROOT / "tools" / "ci" / "matrix.py", *arguments], capture_output=True, text=True, check=True).stdout
    return json.loads(out.removeprefix("matrix="))["include"]


def test_machines_agree(tmp_path):
    """What CI measures is what publish.py asks for, and compare.yml builds a wheel for each job that measures."""
    import publish
    results(tmp_path)
    expected = {p.stem.removeprefix("bench-").rpartition("-")[0] for p in tmp_path.glob("bench-*.json")}
    assert {f"{m['name']}-cp{m['python']}" for m in matrix("benchmarks", "all")} == expected
    assert {m["name"] for m in matrix("wheels", "all")} == publish.WHEELS.keys()
    for pythons in ("311,315", "311,312", "311"):
        built = {(m["name"], p[:5]) for m in matrix("builds", "all", "--pythons", pythons) for p in m["build"].split()}
        measured = [(m["name"], "cp" + m["python"]) for m in matrix("benchmarks", "all", "--pythons", pythons)]
        assert sorted(built) == sorted(measured)


@pytest.mark.parametrize("arguments", [["--pythons", "3.15"], ["--pythons", ""], ["--jobs", "0"]])
def test_matrix_refuses(arguments):
    p = subprocess.run([sys.executable, ROOT / "tools" / "ci" / "matrix.py", "benchmarks", "linux", *arguments], capture_output=True, text=True)
    assert p.returncode == 2 and not p.stdout
