"""The benchmark: its statistics, and that it measures what it says.

Speed itself is not tested here."""

import json
import math
import os
import platform
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

import needs
from test_loads_common import child_env

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "bench"
REAL = ("twitter", "github", "citm_catalog", "canada")


def sanitized():
    """For children that start children: otherwise the sanitizer removes itself from their environment."""
    return child_env(ASAN_OPTIONS=os.environ.get("ASAN_OPTIONS", "") + ":strip_env=0")


@pytest.fixture(scope="module", autouse=True)
def bench_path():
    sys.path.insert(0, str(BENCH))
    yield
    sys.path.remove(str(BENCH))


def made_up(job, effect=1.0, control=1.0, processes=10, rounds=7, documents=("twitter", "floats"), arrays=(), base=None, failures=(),
            others=None, absent=(), unable=()):
    """What bench.py writes, for libraries whose speed is known. `effect`: how many times as fast as orjson braced is.
    `others`: the same for more libraries. `unable`: what they cannot do, as [library, operation, document, reason]."""
    r = random.Random(job)
    speed = {"orjson": 1, "orjson (control)": 1, "braced": effect, "braced (control)": effect * control}
    if base:
        speed["base"] = base
    speed |= others or {}

    def able(op, d):
        return [s for s in speed if [s, op, d] not in [u[:3] for u in unable] and (s not in (others or {}) or op in ("loads", "dumps"))]

    def times(slot):
        out = []
        for _ in range(processes):
            level = r.gauss(0, 0.01)        # of the process
            # now and then something interrupts a batch
            out.append([1e5 / speed[slot] * math.exp(level + r.gauss(0, 0.01) + (r.random() < 0.05)) for _ in range(rounds)])
        return out
    return {"python": "3.15.3", "machine": "arm64", "system": "Test", "processor": f"Processor {job}", "flags": [], "cores": 4,
            "runner": "", "commit": "", "seed": job, "processes": processes, "rounds": rounds, "failures": list(failures),
            "absent": list(absent), "unable": list(unable),
            "libs": {s: {"version": "1", "fast_objects": ["list"] if "braced" in s or s == "base" else None} for s in speed},
            "overhead_ns": [20.0] * processes, "bytes": dict.fromkeys(documents, 1000),
            "cases": [{"op": op, "document": d, "calls": {}, "ns": {s: times(s) for s in able(op, d)}}
                      for op in ("loads", "dumps", "dumps_fresh") for d in documents]
                     + [{"op": "numpy", "document": d, "calls": {}, "ns": {s: times(s) for s in speed if s not in (others or {})}} for d in arrays]}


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
    (tmp_path / "bench-good-cp315-1.json").write_text(json.dumps(made_up(1, effect=2.0, documents=REAL, arrays=("np_i64", "np_f64"))))
    (tmp_path / "bench-without-cp315-1.json").write_text(json.dumps(made_up(2, documents=REAL)))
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


def test_merge_with_other_libraries(tmp_path):
    """What a library cannot do, or where it has no wheel, is shown, and no mean leaves out a document."""
    deep = ["jiter", "loads", "deep_nesting", "ValueError: too deep"]
    kw = {"documents": (*REAL, "deep_nesting"), "effect": 2.0, "unable": [deep, ["msgspec", "dumps", "canada", "output does not round-trip"]]}
    for i in (1, 2):
        (tmp_path / f"bench-one-cp315-{i}.json").write_text(json.dumps(made_up(i, others={"ssrjson": 4.0, "msgspec": 1.0, "jiter": 1.0}, **kw)))
        (tmp_path / f"bench-two-cp315-{i}.json").write_text(json.dumps(made_up(i, others={"msgspec": 1.0, "jiter": 1.0}, absent=["ssrjson"], **kw)))
    (tmp_path / "bench-three-cp311-1.json").write_text(json.dumps(made_up(3)))
    subprocess.run([sys.executable, BENCH / "merge.py", tmp_path, tmp_path / "out.md", tmp_path / "out.html"], check=True)
    text = (tmp_path / "out.md").read_text(encoding="utf-8")
    text = text[text.index("### braced against each library"):text.index("### Noise")]
    assert "three-cp311" not in text
    means = [line for line in text.splitlines() if line.startswith(("| ssrJSON", "| msgspec", "| jiter"))]
    assert means[0].startswith("| ssrJSON | ▼ 0.5") and means[0].endswith("| not installed |")
    assert means[1].count("▲ ") == 2 and means[2].count("▲ ") == 2      # loads
    assert means[4] == "| msgspec | missing | missing |" and means[5].count("▲ ") == 2
    assert "- jiter, `loads`, `deep_nesting`: ValueError: too deep\n" in text
    assert "- msgspec, `dumps`, `canada`: output does not round-trip\n" in text
    fastest = [line for line in text.splitlines() if line.startswith("| `deep_nesting`")]
    assert len(fastest) == 2 and all(line.count("ssrJSON") == 1 and line.count("▼") == 1 and line.count("▲") == 1 for line in fastest)
    assert text.count("ssrJSON `deep_nesting` 0.5") == 2 and "| two-cp315 | loads | none | none |" in text


def test_merge_with_another_fastest_library_in_each_job(tmp_path):
    """A library that is faster in one job only is neither hidden by its mean nor by a library that is close in all jobs."""
    for i, speed in ((1, 0.5), (2, 3.0)):
        (tmp_path / f"bench-one-cp315-{i}.json").write_text(json.dumps(made_up(i, documents=REAL, effect=2.0, others={"ssrjson": 1.8, "msgspec": speed})))
    subprocess.run([sys.executable, BENCH / "merge.py", tmp_path, tmp_path / "out.md", tmp_path / "out.html"], check=True)
    text = (tmp_path / "out.md").read_text(encoding="utf-8")
    text = text[text.index("### braced against each library"):text.index("### Noise")]
    rows = [line for line in text.splitlines() if line.startswith("| `canada`")]
    assert len(rows) == 2 and all(row.startswith("| `canada` | = 0.8") and row.endswith(" ssrJSON / msgspec |") for row in rows)
    assert text.count("| one-cp315 | loads | none | msgspec `twitter` ") == 1 and "ssrJSON `" not in text


@pytest.mark.parametrize("bars, verdict, nearest", [
    # faster than one, no measurable difference from the other
    ({"a": [(1.03, 1.01, 1.05)], "b": [(1.04, 0.99, 1.09)]}, "no measurable difference", ["a"]),
    # slower than one, no measurable difference from the one that looks faster
    ({"a": [(0.97, 0.90, 1.05)], "b": [(0.98, 0.97, 0.99)]}, "slower", ["a"]),
    ({"a": [(1.03, 1.01, 1.05)], "b": [(1.04, 1.02, 1.09)]}, "faster", ["a"]),
    # another one is faster in each job
    ({"a": [(0.8, 0.7, 0.9), (2, 1.9, 2.1)], "b": [(2, 1.9, 2.1), (0.8, 0.7, 0.9)]}, "slower", ["a", "b"]),
    ({"a": [(0.8, 0.7, 0.9), (2, 1.9, 2.1)], "b": [(2, 1.9, 2.1), (2, 1.9, 2.1)]}, "no measurable difference", ["a", "a"]),
])
def test_against_all(bars, verdict, nearest):
    """Faster is faster than every library, and one that is faster than braced is not hidden by another one."""
    import stats
    ratio, names = stats.against_all({lib: [stats.Ratio(*r) for r in jobs] for lib, jobs in bars.items()})
    assert (ratio.verdict, names) == (verdict, nearest) and ratio.low <= ratio.value <= ratio.high


def test_mean_of_the_real_documents_needs_all():
    import stats
    whole, part = made_up(1, documents=REAL), made_up(2, documents=REAL)
    for case in part["cases"]:
        if (case["op"], case["document"]) == ("loads", "canada"):
            del case["ns"]["braced"]
    assert ("loads", "real") in stats.compare([whole], "orjson", "braced")
    for runs in ([part], [whole, part], [made_up(3, documents=REAL[:3])]):
        found = stats.compare(runs, "orjson", "braced")
        assert ("loads", "real") not in found and ("loads", "all") in found


def test_no_wheel_agrees_with_the_markers():
    """publish.py and the group `bench` say where a library has no wheel."""
    tomllib = pytest.importorskip("tomllib")
    from packaging.requirements import Requirement
    import publish
    import stats
    group = [Requirement(r) for r in tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["dependency-groups"]["bench"]]
    names = {"python-rapidjson": "rapidjson", "pydantic-core": "pydantic_core"}
    system = {"macos": "darwin", "manylinux": "linux", "windows": "win32"}
    for name in publish.MACHINES.keys() - set(publish.ORJSON_ONLY):
        kind, _, arch = name.partition("-")
        arch = {"windows-arm64": "ARM64", "windows-x86_64": "AMD64"}.get(name, arch)
        env = {"python_version": f"3.{publish.PYTHON[3:]}", "sys_platform": system[kind], "platform_machine": arch}
        found = {names.get(r.name, r.name) for r in group if r.marker is None or r.marker.evaluate(env)}
        assert stats.OTHERS.keys() - found - {"json"} == set(publish.NO_WHEEL.get(name, ())), name


@pytest.mark.parametrize("op, result, message", [
    ("loads", {"a": [1, True, 0.5]}, None),
    ("loads", {"a": [1, 1, 0.5]}, "differs"),
    ("loads", {"a": [1.0, True, 0.5]}, "differs"),
    ("dumps", b'{"a":[1,true,0.5]}', None),
    ("dumps", '{"a":[1,true,0.5]}', "round-trip"),
    ("dumps", b'{"a":[1,1,0.5]}', "round-trip"),
    ("dumps", b'{"a":[1,true,0.5]', "JSONDecodeError"),
])
def test_check(op, result, message):
    """A value of another type is another result, also if Python calls it equal."""
    import bench
    wrong = bench.check(SimpleNamespace(loads=lambda raw: result, dumps=lambda obj: result), op, b'{"a": [1, true, 0.5]}')
    assert wrong is None if message is None else message in wrong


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


def forget(run, lib, op, document=None):
    """As if this library had not been measured."""
    for case in run["cases"]:
        if case["op"] == op and document in (None, case["document"]):
            del case["ns"][lib]


MACHINES = ("macos-arm64", "macos-x86_64", "manylinux-aarch64", "manylinux-i686", "manylinux-x86_64", "windows-arm64", "windows-x86_64")


def results(folder, machines=MACHINES, jobs=3, sizes=10, last=lambda r: r, every=lambda r: r, without=None, **kw):
    """The files of a whole CI run."""
    kw = {"documents": DOCUMENTS, "arrays": ARRAYS, "processes": 3, "rounds": 2, **kw}
    names = [f"{m}-{python}" for m in machines for python in ("cp311", "cp315")]
    for k, name in enumerate(names):
        for i in range(jobs):
            import publish
            import stats
            missing = without if without is not None else ["ssrjson"] if name in ("windows-arm64-cp315", "macos-x86_64-cp315") else []
            others = {lib: 1 + k / 8 for k, lib in enumerate(stats.OTHERS) if lib not in missing}       # none like another
            measured = "cp315" in name and not name.startswith(publish.ORJSON_ONLY)
            run = made_up(100 * k + i, **kw | ({"arrays": ()} if "i686" in name else {}), **{"others": others, "absent": missing} if measured else {})
            if measured:
                every(run)
            if (k, i) == (len(names) - 1, jobs - 1):
                last(run)
            (folder / f"bench-{name}-{i + 1}.json").write_text(json.dumps(run))
    wheels = ["win_arm64", "win_amd64", "macosx_11_0_arm64", "macosx_11_0_x86_64", "manylinux_2_28_aarch64", "manylinux_2_28_x86_64",
              "manylinux_2_28_i686", "manylinux_2_31_armv7l", "musllinux_1_2_aarch64", "musllinux_1_2_x86_64"][:sizes]
    one = {"compressed": 1000, "installed": 2000}
    other = {"compressed": 7000, "installed": 8000}      # those for free-threaded Python are not shown
    (folder / "sizes.json").write_text(json.dumps([{"ours": {"file": f"braced-1-cp315-{abi}-{w}.whl", **size}, "other": None}
                                                   for w in wheels for abi, size in (("cp315t", other), ("cp315", one))]))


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
    ({"without": ["ssrjson"]}, "without \\['ssrjson'\\]"),
    ({"without": []}, "windows-arm64-cp315|macos-x86_64-cp315"),
    ({"every": lambda r: forget(r, "msgspec", "dumps")}, "no result of msgspec for dumps, canada"),
    ({"every": lambda r: forget(r, "json", "loads", "canada")}, "no result of json for loads, canada"),
    ({"every": lambda r: (forget(r, "jiter", "dumps"), r["unable"].extend(["jiter", "dumps", d, "no"] for d in DOCUMENTS))}, "jiter for dumps, any document"),
])
def test_publish_refuses(tmp_path, monkeypatch, change, message):
    """A run that is wrong, in doubt or incomplete is not published."""
    import publish
    monkeypatch.setattr(publish, "ROOT", tmp_path / "nothing may be written")
    results(tmp_path, **change)
    with pytest.raises(SystemExit, match=message):
        publish.main(tmp_path)


def test_publish(tmp_path, monkeypatch):
    import merge
    import publish
    import stats
    monkeypatch.setattr(publish, "ROOT", tmp_path / "root")
    for folder in ("assets", "docs"):
        (tmp_path / "root" / folder).mkdir(parents=True)
    readme, page, building = (tmp_path / "root" / name for name in ("README.md", "docs/benchmarks.md", "docs/building.md"))
    readme.write_text("Text.\n<!-- bench:start -->\nold\n<!-- bench:end -->\nMore.\n")
    building.write_text("<!-- sizes:start -->\nold\n<!-- sizes:end -->\n")
    page.write_text("<!-- libraries:start -->\nold\n<!-- libraries:end -->\n<!-- results:start -->\nold\n<!-- results:end -->\n")
    results(tmp_path, effect=2.0, processes=10, every=lambda r: (forget(r, "jiter", "loads", "made_up_3"), r["unable"].append(["jiter", "loads", "made_up_3", "too deep"])))
    publish.main(tmp_path)
    text = readme.read_text(encoding="utf-8")
    assert "old" not in text and text.startswith("Text.\n") and text.endswith("More.\n") and "missing" not in text and " KB" not in text
    assert "| Alpine Linux, Arm | 1 KB | 2 KB |" in building.read_text(encoding="utf-8")
    rows = [line.strip("| ").split(" | ") for line in text.splitlines() if line.startswith("| ")]
    assert [row[0] for row in rows] == [cell for jiter in ("jiter&nbsp;¹", "jiter") for cell in ("Library", "---", *(f"{name}<br><sub>1</sub>" for name in (
        "ssrJSON", "orjson", "msgspec", jiter, "pydantic-core", "ujson", "python-rapidjson", "simplejson")), "Python's `json`")]      # it lacks a document of `loads`
    assert rows[0][1:] == ["macOS<br>Apple Silicon", "Linux<br>Arm", "Linux<br>x86-64", "macOS<br>Intel", "Windows<br>x86-64", "Windows<br>Arm"]
    machines = {m.name: m for m in merge.read(tmp_path)}
    for op, table in (("loads", rows[2:11]), ("dumps", rows[13:])):
        for lib, row in zip(stats.TITLES, table, strict=True):
            for name, cell in zip([n for n in publish.MACHINES if n not in publish.ORJSON_ONLY], row[1:], strict=True):
                m = machines[f"{name}-cp315"]
                expected = "no wheel" if lib in m.absent else m.libraries[lib][op, "real"][0].marked()
                assert re.sub("<br>|&nbsp;", " ", re.sub("</?sub>", "", cell)) == expected
    assert sum(row.count("no wheel") for row in rows) == 2 * 2
    assert "3 jobs for each machine" in text and "jiter with `made_up_3`. None of the four is among them." in text and publish.NO_MEAN not in text
    libraries = page.read_text(encoding="utf-8").partition("<!-- libraries:end -->")[0]
    assert "| ssrJSON | ▲ " in libraries and libraries.count("no wheel |") == 2 * 2 and "missing" not in libraries and "old" not in libraries
    assert "32-bit" not in libraries        # only orjson is measured there
    assert "`made_up_14`" in page.read_text(encoding="utf-8") and "`np_25`" in page.read_text(encoding="utf-8")
    light, dark = ((tmp_path / "root" / "assets" / "charts" / name).read_text(encoding="utf-8") for name in ("speedup.svg", "speedup-dark.svg"))
    assert light != dark and re.sub('"#[0-9A-Fa-f]{6}"', "", light) == re.sub('"#[0-9A-Fa-f]{6}"', "", dark)       # only the colours differ
    title = ElementTree.fromstring(light)[0].text
    assert "with error bars" in title and "Linux x86-64" in title
    speeds = []
    for op in ("loads", "dumps"):
        shown = title.partition(f"{op}: ")[2]
        for lib, name in publish.NAMES.items():
            r = machines[f"{publish.CHART}-cp315"].libraries[lib][op, "real"][0]
            value, low, high = map(float, re.match(r"(?:.*?, )??" + re.escape(name) + r" ([\d.]+) % \(([\d.]+)–([\d.]+)\)", shown[shown.index(name):]).groups())
            assert (value, low, high) == pytest.approx((100 / r.value, 100 / r.high, 100 / r.low), abs=0.51)
            speeds.append(value)
    widths = [float(w) + 3 for w in re.findall(r'v8q0,3 -3.0,3h-([\d.]+)z" fill="' + publish.THEMES[""]["other"], light)]
    assert len(set(speeds[:9])) == 9 and [w / widths[0] for w in widths] == pytest.approx([v / speeds[0] for v in speeds], rel=0.03)


@pytest.mark.parametrize("ratio", [0.05, 0.99985, 1.0002, 30, 200, 5000])
def test_chart_of_extreme_speeds(ratio):
    """Every bar is a valid path and every number is in the picture, also of a library that is much slower or faster, or nearly equal."""
    import publish
    import stats
    r = stats.Ratio(ratio, ratio * 0.9999, ratio * 1.0001)
    m = SimpleNamespace(machine=publish.CHART, python="3.15.3", absent=[], libraries={lib: {(op, "real"): (r, [r]) for op in ("loads", "dumps")} for lib in publish.NAMES})
    svg = publish.chart(m, publish.THEMES[""])
    root = ElementTree.fromstring(svg)
    for path in root.iter("{http://www.w3.org/2000/svg}path"):
        assert re.fullmatch(r"([MhqvVHz]|-?\d+(\.\d+)?|[ ,])+", path.get("d")) and "--" not in path.get("d")
    for text in root.iter("{http://www.w3.org/2000/svg}text"):
        if text.text.endswith(" %"):
            assert float(text.get("x")) + 7.5 * len(text.text) <= 760, text.text
    assert "e+" not in svg and "(100–" not in svg and "–100)" not in svg


def test_publish_what_a_library_cannot_do(tmp_path):
    """Without one of the real documents there is no mean, which the table and the chart say. A library that is faster is shown like the others."""
    import merge
    import publish
    kw = {"documents": REAL, "effect": 2.0, "others": {"ssrjson": 4.0, "msgspec": 1.0}, "unable": [["msgspec", "loads", "canada", "another result"]],
          "absent": [lib for lib in publish.OTHERS if lib not in ("ssrjson", "msgspec")]}
    m, more = (merge.Machine("x", [made_up(i, **kw) for i in range(jobs)]) for jobs in (2, 4))
    m.machine = more.machine = publish.CHART
    assert ", 2 to 4 jobs for each machine" in publish.overview([m, more])
    text = publish.overview([m])
    assert ", 2 jobs for each machine" in text
    rows = [line.split(" | ")[1].rstrip(" |") for line in text.splitlines() if line.startswith("| ")]
    assert rows[2].startswith("▼&nbsp;0.5") and rows[4] == publish.NO_MEAN and rows[15].startswith("▲&nbsp;2.0") and rows[5] == "no wheel"
    assert "msgspec with `canada`. “no mean”: one of the four is among them." in text
    svg = publish.chart(m, publish.THEMES[""])
    title = ElementTree.fromstring(svg)[0].text
    assert re.search(r"loads: ssrJSON (199|20\d) % .*msgspec no mean, jiter no wheel", title) and svg.count(">no mean<") == 1


@pytest.mark.parametrize("ratio, text", [
    ((2, 1.6, 2.5), ["50", "40", "62"]), ((0.5, 0.4, 0.8), ["200", "125", "250"]), ((16, 12.5, 20), ["6.2", "5.0", "8.0"]),
    ((0.08, 0.07, 0.09), ["1250", "1111", "1429"]), ((1.001, 0.99, 1.01), ["100", "99", "101"]), ((1, 1, 1), ["100", "100", "100"]),
    ((1.002, 1.001, 1.003), ["99.8", "99.7", "99.9"]), ((0.998, 0.997, 0.9998), ["100.20", "100.02", "100.30"]),
])
def test_percent(ratio, text):
    """Nothing that is measurably faster or slower than braced has its 100 %."""
    import publish
    import stats
    value, low, high, texts = publish.percent(stats.Ratio(*ratio))
    assert texts == text and (value, low, high) == pytest.approx((100 / ratio[0], 100 / ratio[2], 100 / ratio[1]))


@pytest.mark.skipif(sys.platform == "win32", reason="the program that stands in for Python is a shell script")
def test_wheel_to_measure(tmp_path):
    """tools/ci/install_to_measure.sh installs the wheel for the Python that runs, whatever else the pattern matched."""
    script = ROOT / "tools" / "ci" / "install_to_measure.sh"
    if not script.is_file():
        pytest.skip("the source distribution has no tools")
    log = tmp_path / "log"
    (tmp_path / "python").write_text(f"""#!/bin/sh
if [ "$1" = -m ]; then echo "$@" >> '{log}'; else exec '{sys.executable}' "$@"; fi
""")
    (tmp_path / "python").chmod(0o755)
    tag = f"cp3{sys.version_info[1]}"
    mine, other = (f"wheels/braced-1-{tag}-{tag}{t}-win_amd64.whl" for t in (("t", "") if needs.FREE_THREADED else ("", "t")))
    env = {k: v for k, v in child_env().items() if k != "CONTAINER"} | {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}

    def install(*wheels):
        log.unlink(missing_ok=True)
        p = subprocess.run(["sh", script, *wheels], cwd=ROOT, env=env, capture_output=True, text=True)
        return p.returncode, [line for line in log.read_text().splitlines() if "--no-index" in line], p.stderr

    for wheels in ([mine], [mine, other], [other, mine]):
        assert install(*wheels)[:2] == (0, [f"-m pip install --no-index {mine}"])
    for wheels in ([], [other], [mine, "more/" + mine]):
        code, installed, error = install(*wheels)
        assert code != 0 and not installed and "expected one wheel for " + mine.split("-")[-2] in error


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


@pytest.mark.parametrize("name", ["ssrjson", "msgspec", "jiter", "pydantic_core", "ujson", "rapidjson", "simplejson", "json"])
def test_other_libraries(name):
    """All of them return the same objects and write the same bytes, or they would not do the same work."""
    code = """
import sys
sys.path.insert(0, sys.argv[1])
import libraries, stats
assert libraries.MODULES.keys() == stats.OTHERS.keys()
if not libraries.installed(sys.argv[2]):
    sys.exit(77)
loads, dumps, version = libraries.load(sys.argv[2])
assert version and loads(libraries.COMPACT) == libraries.SAMPLE and dumps(libraries.SAMPLE) == libraries.COMPACT
assert repr(loads(b'{"a":[1,1.0,true,null,0.1,-0.0,"\\\\u00e9"]}')) == repr({"a": [1, 1.0, True, None, 0.1, -0.0, "\\u00e9"]})
"""
    p = subprocess.run([sys.executable, "-c", code, BENCH, name], capture_output=True, text=True, env=sanitized())
    if p.returncode == 77:
        import publish
        system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "manylinux")
        machine = f"{system}-{platform.machine().lower().replace('amd64', 'x86_64')}"
        if sys.maxsize > 2**32 and f"cp3{sys.version_info[1]}" == publish.PYTHON and name not in publish.NO_WHEEL.get(machine, ()):     # CI installs them for this one
            needs.missing(f"{name} (pip install --group bench)")
        pytest.skip(f"{name} is not installed")
    assert p.returncode == 0, p.stderr


def test_measurement_with_other_libraries(tmp_path):
    """With `all`, those that are not installed are named. What a library cannot do is no failure of the run."""
    needs.module("orjson")
    needs.data()
    import stats
    code = """
import sys
folder = sys.argv[1]
sys.path.insert(0, folder)
import bench, libraries
real = libraries.load, libraries.installed
def deep(obj):
    raise RecursionError("too deep")
libraries.installed = lambda name: name in ("json", "simplejson")
done = []
def instant(raw):
    if not done:
        done.append(real[0]("json")[0](raw))
    return done[0]
libraries.load = lambda name: (instant, deep, "1") if name == "simplejson" else real[0](name)
if "--child" not in sys.argv:       # the children have to see the same libraries
    import subprocess
    start = subprocess.run
    bench.subprocess.run = lambda command, **kw: start([command[0], "-c", sys.orig_argv[2], folder, *command[2:]] if "--child" in command else command, **kw)
sys.argv = ["bench.py", *sys.argv[2:]]
sys.exit(bench.main())
"""
    out = tmp_path / "bench-x-1.json"
    p = subprocess.run([sys.executable, "-c", code, BENCH, "--libs", "all", "--filter", "tiny_doc", "--processes", "2", "--rounds", "2",
                        "--no-control", "--json", out], capture_output=True, text=True, env=sanitized())
    assert p.returncode == 0, p.stderr
    run = json.loads(out.read_text())
    assert run["absent"] == [lib for lib in stats.OTHERS if lib not in ("json", "simplejson")]
    assert run["unable"] == [["simplejson", "dumps", "tiny_doc", "RecursionError: too deep"]] and not run["failures"]
    cases = {c["op"]: c for c in run["cases"]}
    assert cases["loads"]["ns"].keys() == {"orjson", "braced", "json", "simplejson"}
    assert cases["dumps"]["ns"].keys() == {"orjson", "braced", "json"} and cases["dumps_fresh"]["ns"].keys() == {"orjson", "braced"}
    calls = cases["dumps"]["calls"]
    assert calls["orjson"] == calls["braced"] > calls["json"] > 0      # batches of about the same length
    calls = cases["loads"]["calls"]
    assert calls["orjson"] == calls["braced"] > calls["json"] > 0
    assert calls["simplejson"] > calls["json"]      # hardly takes time, but a busy machine makes its few long calls look slow
    assert "braced: how many times as fast as json\n" in p.stdout and "not measured: simplejson dumps tiny_doc" in p.stdout and "ssrjson is not installed" in p.stdout


@pytest.mark.parametrize("libs, message", [("orjson,json", "json: how many times as fast as orjson"), ("orjson,json=.", "only orjson and braced")])
def test_other_library_by_name(libs, message):
    needs.module("orjson")
    needs.data()
    p = subprocess.run([sys.executable, BENCH / "bench.py", "--libs", libs, "--filter", "tiny_doc", "--ops", "loads", "--processes", "2",
                        "--rounds", "1", "--no-control"], capture_output=True, text=True, env=sanitized())
    assert message in p.stdout + p.stderr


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
    everything = {(m["name"], m["python"]) for m in matrix("benchmarks", "all") if m["libs"] == "all"}
    assert everything == {(name, publish.PYTHON[2:]) for name in publish.MACHINES.keys() - set(publish.ORJSON_ONLY)}
    assert {m["name"] for m in matrix("wheels", "all")} == publish.WHEELS.keys()
    for pythons in ("311,315", "311,312", "311"):
        built = {(m["name"], p[:5]) for m in matrix("builds", "all", "--pythons", pythons) for p in m["build"].split()}
        measured = [(m["name"], "cp" + m["python"]) for m in matrix("benchmarks", "all", "--pythons", pythons)]
        assert sorted(built) == sorted(measured)


@pytest.mark.parametrize("arguments", [["--pythons", "3.15"], ["--pythons", ""], ["--jobs", "0"]])
def test_matrix_refuses(arguments):
    p = subprocess.run([sys.executable, ROOT / "tools" / "ci" / "matrix.py", "benchmarks", "linux", *arguments], capture_output=True, text=True)
    assert p.returncode == 2 and not p.stdout
