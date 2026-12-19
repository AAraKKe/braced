#!/usr/bin/env python
"""braced benchmark harness.

Compares JSON libraries on `loads` and `dumps` over real-world fixtures and
synthetic shapes. The baseline is orjson; ratios are reported as
`baseline_time / library_time`, so 1.30 means "30% more throughput than orjson".

Method:
  * every (fixture, operation) is calibrated so one batch takes ~TARGET_BATCH_S
  * libraries are measured round-robin, ROUNDS times, to spread thermal/drift
  * the reported time is the minimum batch (least-noise estimator); the median
    is recorded too so noisy runs are visible
  * before timing, outputs are cross-checked against the stdlib `json` module
  * `dumps` gives every library its own private copy of the object graph, and
    `dumps_fresh` serializes objects that have never been serialized before.
    This matters for non-ASCII text: orjson stores a UTF-8 copy inside each str
    it serializes, so with a shared object every library measured after orjson
    would be handed pre-encoded strings, and repeated calls on one object
    understate the cost of the first call, which is the common real-world case.
  * `numpy` is `dumps` of the objects in numpy_cases.py with OPT_SERIALIZE_NUMPY. Their
    output is cross-checked with orjson's. Left out if NumPy is not installed.

Usage:
  python bench/bench.py                       # braced and orjson
  python bench/bench.py --libs orjson,braced,json --ops loads --filter twitter
  python bench/bench.py --json build/run.json

Needs the documents that tools/fetch_test_data.py downloads.
"""

from __future__ import annotations

import argparse
import functools
import gc
import importlib
import json
import math
import os
import platform
import random
import re
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")

BASELINE = "orjson"
OPS = ("loads", "dumps", "dumps_fresh", "numpy")
TARGET_BATCH_S = 0.02
ROUNDS = 25


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------

def _real(name):
    try:
        with open(os.path.join(DATA, name), "rb") as f:
            return f.read()
    except FileNotFoundError as e:
        sys.exit(f"{e.filename} is missing: run tools/fetch_test_data.py")


def _synthetic():
    r = random.Random(0x5EED)
    words = [
        "alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf",
        "hotel", "india", "juliet", "kilo", "lima", "mike", "november",
    ]
    nonascii = [
        "naïve café", "Ελληνικά κείμενο", "русский текст", "日本語のテキスト",
        "한국어 텍스트", "العربية", "emoji 🚀🔥 mix", "żółć gęślą jaźń",
    ]

    def small_dict(i):
        return {
            "id": i,
            "name": r.choice(words) + str(i),
            "active": bool(i & 1),
            "score": r.random() * 100,
            "tags": [r.choice(words) for _ in range(3)],
            "owner": None,
            "count": r.randrange(0, 1_000_000),
        }

    out = {}
    out["small_dicts"] = [small_dict(i) for i in range(5000)]
    out["tiny_doc"] = {"id": 12345, "ok": True, "name": "braced", "v": [1, 2, 3]}
    out["ints_small"] = [r.randrange(0, 1000) for _ in range(50_000)]
    out["ints_large"] = [r.randrange(-(2**62), 2**62) for _ in range(50_000)]
    out["floats"] = [r.uniform(-1e6, 1e6) for _ in range(50_000)]
    out["floats_short"] = [round(r.uniform(-1000, 1000), 2) for _ in range(50_000)]
    out["bools_nulls"] = [r.choice([True, False, None]) for _ in range(50_000)]
    out["str_ascii_short"] = [r.choice(words) * r.randrange(1, 4) for _ in range(30_000)]
    out["str_ascii_long"] = ["".join(r.choice(words) for _ in range(200)) for _ in range(500)]
    out["str_nonascii"] = [r.choice(nonascii) * r.randrange(1, 6) for _ in range(20_000)]
    out["str_escapes"] = [
        'line "%d"\n\tpath\\to\\file %s' % (i, r.choice(words)) for i in range(20_000)
    ]
    deep = cur = []
    for _ in range(100):  # 200 container levels: under orjson's 254 limit
        nxt = []
        cur.append({"k": nxt, "n": 1})
        cur = nxt
    out["deep_nesting"] = [deep] * 100
    out["nested_num_lists"] = [[r.randrange(0, 255) for _ in range(8)] for _ in range(8000)]
    out["wide_dict"] = {"key_%05d" % i: i for i in range(20_000)}
    return out


def load_fixtures():
    fx = {}
    for name in ("twitter.json", "github.json", "citm_catalog.json", "canada.json"):
        raw = _real(name)
        fx[name[:-5]] = (raw, json.loads(raw))
    for name, obj in _synthetic().items():
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        fx[name] = (raw, obj)
    return fx


def numpy_cases(libs, only):
    """{name: (size of the output, {lib: (dumps, object)})}, and errors as from verify()."""
    try:
        from numpy_cases import load
    except ImportError as e:
        print(f"# skipping the numpy cases: {e}", file=sys.stderr)
        return {}, []
    fns = {}
    for lib in libs:
        if lib in (BASELINE, "braced"):
            m = importlib.import_module(lib)
            fns[lib] = functools.partial(m.dumps, option=m.OPT_SERIALIZE_NUMPY)
    cases, bad = {}, []
    for name, obj in load().items():
        if only not in name:
            continue
        want = fns[BASELINE](obj)
        cases[name] = (len(want), {})
        for lib, fn in fns.items():
            try:
                why = "" if fn(obj) == want else f"result differs from {BASELINE}"
            except Exception as e:  # noqa: BLE001
                why = f"{type(e).__name__}: {e}"
            if why:
                bad.append((lib, name, "numpy", why))
            else:
                cases[name][1][lib] = (fn, obj)
    return cases, bad


# --------------------------------------------------------------------------
# libraries
# --------------------------------------------------------------------------

def processor():
    """Its name, because CI runs on whatever machine is free. "" if unknown."""
    if sys.platform == "darwin":
        command, pattern = ["sysctl", "-n", "machdep.cpu.brand_string"], r"(.+)"
    else:
        command, pattern = ["lscpu"], r"Model name:\s*(.+)"
    try:
        out = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}).stdout
    except OSError:
        return ""
    found = re.search(pattern, out)
    return found[1].strip() if found else ""


def load_libs(names):
    libs = {}
    for n in names:
        if n == "json":
            libs[n] = (
                json.loads,
                lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":")).encode(),
                platform.python_version(),
            )
            continue
        if n == "pydantic_core":
            try:
                import pydantic_core as pc
            except ImportError as e:
                print(f"# skipping {n}: {e}", file=sys.stderr)
                continue
            libs[n] = (pc.from_json, pc.to_json, pc.__version__)
            continue
        if n == "braced_c":  # braced with the C dumps, whatever `braced.dumps` points at
            try:
                m = importlib.import_module("braced._braced")
                libs[n] = (m.loads, m.dumps, m.__version__)
            except (ImportError, AttributeError) as e:  # only `make build` includes the C dumps
                print(f"# skipping {n}: {e}", file=sys.stderr)
            continue
        try:
            m = importlib.import_module(n)
        except ImportError as e:
            print(f"# skipping {n}: {e}", file=sys.stderr)
            continue
        libs[n] = (m.loads, m.dumps, getattr(m, "__version__", "?"))
    return libs


# --------------------------------------------------------------------------
# measurement
# --------------------------------------------------------------------------

def _batch(fn, arg, n):
    rng = range(n)
    t0 = time.perf_counter_ns()
    for _ in rng:
        fn(arg)
    return time.perf_counter_ns() - t0


def _calibrate(fn, arg):
    n = 1
    while True:
        t = _batch(fn, arg, n)
        if t >= TARGET_BATCH_S * 1e9 / 4:
            per = t / n
            return max(1, int(TARGET_BATCH_S * 1e9 / per))
        n *= 4


def measure(cases, rounds):
    """cases: {lib: (fn, arg)} -> {lib: (min_ns, median_ns)}."""
    counts = {lib: _calibrate(fn, arg) for lib, (fn, arg) in cases.items()}
    samples = {lib: [] for lib in cases}
    order = list(cases)
    for i in range(rounds):
        # rotate start position so no library always runs first/last
        for lib in order[i % len(order):] + order[: i % len(order)]:
            fn, arg = cases[lib]
            gc.collect()
            samples[lib].append(_batch(fn, arg, counts[lib]) / counts[lib])
    return {lib: (min(s), statistics.median(s)) for lib, s in samples.items()}


def measure_fresh(cases, rounds):
    """Like measure(), for dumps of never-serialized objects.

    cases: {lib: (dumps, raw_json)}. Each batch builds `k` new object graphs
    with the stdlib parser outside the timed region and serializes each once.
    """
    counts = {}
    for lib, (fn, raw) in cases.items():
        cap = max(1, min(20_000, (48 << 20) // max(1, len(raw))))
        counts[lib] = min(_calibrate(fn, json.loads(raw)), cap)
    samples = {lib: [] for lib in cases}
    order = list(cases)
    for i in range(rounds):
        for lib in order[i % len(order):] + order[: i % len(order)]:
            fn, raw = cases[lib]
            objs = [json.loads(raw) for _ in range(counts[lib])]
            gc.collect()
            t0 = time.perf_counter_ns()
            for o in objs:
                fn(o)
            samples[lib].append((time.perf_counter_ns() - t0) / len(objs))
            del objs
    return {lib: (min(v), statistics.median(v)) for lib, v in samples.items()}


def verify(libs, fixtures, ops):
    """Cross-check every library against stdlib json before timing anything.

    Returns [(lib, fixture, op, reason)], for the operations being measured.
    """
    bad = []
    for name, (raw, obj) in fixtures.items():
        for lib, (loads, dumps, _) in libs.items():
            if "loads" in ops:
                try:
                    if loads(raw) != obj:
                        bad.append((lib, name, "loads", "result differs from stdlib json"))
                except Exception as e:  # noqa: BLE001
                    bad.append((lib, name, "loads", f"{type(e).__name__}: {e}"))
            if "dumps" in ops or "dumps_fresh" in ops:
                try:
                    if json.loads(dumps(obj)) != obj:
                        bad.append((lib, name, "dumps", "output does not round-trip"))
                except Exception as e:  # noqa: BLE001
                    bad.append((lib, name, "dumps", f"{type(e).__name__}: {e}"))
    return bad


def geomean(xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs)) if xs else float("nan")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--libs", default="orjson,braced")
    ap.add_argument("--ops", default=",".join(OPS))
    ap.add_argument("--filter", default="")
    ap.add_argument("--rounds", type=int, default=ROUNDS)
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    ops = args.ops.split(",")
    if set(ops) - set(OPS):
        ap.error(f"--ops must be some of {','.join(OPS)}")

    libs = load_libs(args.libs.split(","))
    if BASELINE not in libs:
        sys.exit(f"baseline {BASELINE} is not importable")
    fixtures = {k: v for k, v in load_fixtures().items() if args.filter in k} if ops != ["numpy"] else {}
    arrays, wrong = numpy_cases(libs, args.filter) if "numpy" in ops else ({}, [])
    if not fixtures and not arrays:
        sys.exit(f"no document has {args.filter!r} in its name")

    bad = verify(libs, fixtures, ops) + wrong
    for lib, name, op, why in bad:
        print(f"!! CORRECTNESS {lib} {op} {name}: {why}", file=sys.stderr)
    broken = {(lib, name, op) for lib, name, op, _ in bad}

    print(f"# {platform.python_implementation()} {platform.python_version()} "
          f"{platform.machine()} {platform.system()}")
    print("# " + ", ".join(f"{n} {v[2]}" for n, v in libs.items()))
    print(f"# ratio = {BASELINE} time / library time (higher is faster)\n")

    others = [n for n in libs if n != BASELINE]
    results = []
    ratios = {(op, lib): [] for op in ops for lib in others}
    for op in ops:
        if not (arrays if op == "numpy" else fixtures):
            continue
        hdr = f"{op:<12}{'fixture':<18}{'KB':>8}{BASELINE + ' us':>12}"
        for lib in others:
            hdr += f"{lib + ' us':>15}{'ratio':>7}"
        print(hdr)
        for name in arrays if op == "numpy" else fixtures:
            if op == "numpy":
                size, cases = arrays[name]
            else:
                raw, size, cases = fixtures[name][0], len(fixtures[name][0]), {}
            for lib, (loads, dumps, _) in libs.items() if op != "numpy" else ():
                if (lib, name, "loads" if op == "loads" else "dumps") in broken:
                    continue
                if op == "loads":
                    cases[lib] = (loads, raw)
                elif op == "dumps":
                    cases[lib] = (dumps, json.loads(raw))  # private copy per library
                else:
                    cases[lib] = (dumps, raw)
            if BASELINE not in cases:
                continue
            res = measure_fresh(cases, args.rounds) if op == "dumps_fresh" else measure(cases, args.rounds)
            base = res[BASELINE][0]
            line = f"{op:<12}{name:<18}{size / 1024:>8.1f}{base / 1e3:>12.2f}"
            for lib in others:
                if lib in res:
                    ratio = base / res[lib][0]
                    ratios[(op, lib)].append(ratio)
                    line += f"{res[lib][0] / 1e3:>15.2f}{ratio:>7.2f}"
                else:
                    line += f"{'FAIL':>15}{'-':>7}"
            print(line, flush=True)
            results.append({
                "op": op, "fixture": name, "bytes": size,
                "ns": {lib: {"min": v[0], "median": v[1]} for lib, v in res.items()},
            })
        foot = f"{op:<12}{'GEOMEAN':<18}{'':>8}{'':>12}"
        for lib in others:
            foot += f"{'':>15}{geomean(ratios[(op, lib)]):>7.2f}"
        print(foot + "\n")

    summary = {f"{op}:{lib}": geomean(v) for (op, lib), v in ratios.items() if v}
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w") as f:
            core = sys.modules.get("braced._braced")
            json.dump({
                "python": platform.python_version(), "machine": platform.machine(),
                "system": platform.system(), "processor": processor(),
                "libs": {n: v[2] for n, v in libs.items()},
                "numpy": sys.modules["numpy"].__version__ if arrays else None,
                "geomean_ratio_vs_orjson": summary,
                "fast_objects": list(core.fast_objects) if core else None,
                "correctness_failures": [list(b) for b in bad],
                "results": results,
            }, f, indent=1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
