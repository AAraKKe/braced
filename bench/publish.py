#!/usr/bin/env python3
"""Put the results of a CI run into README.md, docs/benchmarks.md and assets/charts/.

    gh workflow run packages.yml        # or take the run of this week: several jobs for each machine
    gh run download RUN -D build/results
    python bench/publish.py build/results

Everything between the `<!-- name:start -->` and `<!-- name:end -->` marks is replaced. Do not edit
it by hand.
"""
import json
import re
import sys
from pathlib import Path

import merge
from stats import LEGEND, OPS, HARNESS, DAGGER, OTHERS, REAL, documents

ROOT = Path(__file__).resolve().parent.parent
PYTHON = "cp315"        # the one in the README
OLDEST = "cp311"        # as in tools/ci/matrix.py
DOCUMENTS = 19
NUMPY = 26              # the cases of numpy_cases.py
NO_NUMPY = ("manylinux-i686",)     # there are no wheels of it
JOBS = 3                # for each machine, or the error bars do not show how much runs differ
MACHINES = {"macos-arm64": "macOS, Apple Silicon", "manylinux-aarch64": "Linux, Arm",
            "manylinux-x86_64": "Linux, x86-64", "macos-x86_64": "macOS, Intel",
            "windows-x86_64": "Windows, x86-64", "windows-arm64": "Windows, Arm",
            "manylinux-i686": "Linux, 32-bit x86"}
WHEELS = {**MACHINES, "manylinux-armv7l": "Linux, 32-bit Arm", "musllinux-aarch64": "Alpine Linux, Arm", "musllinux-x86_64": "Alpine Linux, x86-64"}
# The other libraries without a wheel, for PYTHON. If one is missing elsewhere, it was not installed by mistake.
NO_WHEEL = {"windows-arm64": ["ssrjson"], "macos-x86_64": ["ssrjson"]}
ORJSON_ONLY = ("manylinux-i686",)      # most of the others have no wheel there; as in tools/ci/matrix.py
# Checked for contrast and colour-blind separation on GitHub's light and dark background.
THEMES = {"": {"loads": "#C2410C", "dumps": "#1b4ed8", "ink": "#1F2933", "dim": "#59636e", "one": "#8b949e"},
          "-dark": {"loads": "#F0652B", "dumps": "#3987e5", "ink": "#F3F4F6", "dim": "#9198a1", "one": "#7d8590"}}


def chart(shown, c):
    """Horizontal bars from zero with their error bars, and a line at the speed of orjson."""
    width, left, right, bar, top = 760, 178, 56, 16, 44
    row = 2 * bar + 24
    speeds = [[m.ratios[op, "all"][0] for op in ("loads", "dumps")] for m in shown]
    high = max(2.0, *(r.high for pair in speeds for r in pair))
    scale = (width - left - right) / high
    bottom = top + row * len(shown) - 12
    text = "; ".join(f"{MACHINES[m.machine]}: loads {a}, dumps {b}" for m, (a, b) in zip(shown, speeds))
    one = left + scale
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {bottom + 26}" role="img" '
         f'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif" font-size="13">'
         f"<title>Speed of braced relative to orjson, with error bars. {text}</title>"]
    for i, op in enumerate(("loads", "dumps")):
        s.append(f'<rect x="{left + 84 * i}" y="9" width="12" height="12" rx="3" fill="{c[op]}"/>'
                 f'<text x="{left + 84 * i + 18}" y="20" fill="{c["ink"]}">{op}</text>')
    for i, (m, pair) in enumerate(zip(shown, speeds)):
        y = top + row * i
        s.append(f'<text x="{left - 14}" y="{y + bar + 5}" text-anchor="end" fill="{c["ink"]}">{MACHINES[m.machine]}</text>')
        for k, (op, r) in enumerate(zip(("loads", "dumps"), pair)):
            at = y + k * (bar + 2)
            w, low, end, mid = r.value * scale, left + r.low * scale, left + r.high * scale, at + bar / 2
            s.append(f'<path d="M{left},{at}h{w - 4:.1f}q4,0 4,4v{bar - 8}q0,4 -4,4h-{w - 4:.1f}z" fill="{c[op]}"/>'
                     f'<path d="M{low:.1f},{mid}H{end:.1f}M{low:.1f},{mid - 4}v8M{end:.1f},{mid - 4}v8" stroke="{c["ink"]}" stroke-width="1.5" fill="none"/>'
                     f'<text x="{max(end, left + w) + 7:.1f}" y="{at + 12.5}" fill="{c["ink"]}" font-weight="600">{r.value:.2f}×</text>')
    s.append(f'<line x1="{one:.1f}" x2="{one:.1f}" y1="{top - 8}" y2="{bottom + 4}" stroke="{c["one"]}" '
             f'stroke-width="1.5" stroke-dasharray="4 3"/>'
             f'<text x="{one:.1f}" y="{bottom + 19}" text-anchor="middle" fill="{c["dim"]}">orjson = 1×</text></svg>\n')
    return "".join(s)


def replace(file, name, text):
    path = ROOT / file
    old = path.read_text(encoding="utf-8")
    new, n = re.subn(rf"(<!-- {name}:start -->\n).*?(<!-- {name}:end -->)",
                     lambda m: m[1] + text.strip() + "\n" + m[2], old, flags=re.S)
    if n != 1:
        sys.exit(f"{file}: {n} places for {name}")
    path.write_text(new, encoding="utf-8")


def check_others(m, no_wheel):
    """Every library with a wheel has a result for every document, or a reason why not."""
    if set(m.absent) != no_wheel:
        sys.exit(f"{m.name}: without {sorted(m.absent)}, not {sorted(no_wheel)}")
    for lib in OTHERS.keys() - no_wheel:
        for op in ("loads", "dumps"):
            unable = {doc for name, o, doc, _ in m.unable if (name, o) == (lib, op)}
            for run in m.runs:
                found = {c["document"]: lib in c["ns"] for c in run["cases"] if c["op"] == op}
                lacking = {doc for doc, measured in found.items() if not measured}
                if lacking - unable or not any(found.values()):
                    sys.exit(f"{m.name}: no result of {lib} for {op}, {', '.join(sorted(lacking - unable)) or 'any document'}")


def check(machines, sizes):
    """Only a complete run is published, or what is missing would silently disappear from the tables."""
    for m in machines:
        if m.failures or m.problems:
            sys.exit(f"{m.name}: {m.failures or m.problems}")
        if len(m.runs) < JOBS:
            sys.exit(f"{m.name}: {len(m.runs)} jobs, not {JOBS}. Start packages.yml with more: see the top of this file")
        for op in OPS:
            measured = {doc for o, doc in documents(m.ratios) if o == op}
            expected = DOCUMENTS if op != "numpy" else 0 if m.name.startswith(NO_NUMPY) else NUMPY
            if len(measured) != expected or op != "numpy" and not measured.issuperset(REAL):
                sys.exit(f"{m.name}: {len(measured)} documents for {op}, not {expected}")
        machine, _, python = m.name.rpartition("-")
        if python == PYTHON and machine not in ORJSON_ONLY:
            check_others(m, set(NO_WHEEL.get(machine, ())))
    expected = {f"{name}-{python}" for name in MACHINES for python in (OLDEST, PYTHON)}
    if {m.name for m in machines} != expected:
        sys.exit(f"machines without a result, or unknown ones: {sorted({m.name for m in machines} ^ expected)}")
    if len({r["commit"] for m in machines for r in m.runs}) > 1:
        sys.exit("the machines measured different commits")
    if absent := [key for key in WHEELS if not wheel_size(sizes, key)]:
        sys.exit(f"sizes.json has no wheel for {absent}")


def wheel_size(sizes, key):
    system, arch = key.replace("windows-x86_64", "windows-amd64").replace("windows", "win").split("-")
    return next((s for s in sizes if f"-{PYTHON}-{PYTHON}-" in (name := s["ours"]["file"]) and system in name and name.endswith(f"{arch}.whl")), None)


def main(src):
    machines = merge.read(src)
    sizes = json.loads(next((p.read_text() for p in Path(src).rglob("sizes.json")), "[]"))
    check(machines, sizes)
    for m in machines:
        m.machine = m.name.rpartition("-")[0]
    shown = [m for name in MACHINES for m in machines if m.name == f"{name}-{PYTHON}"]
    charts = ROOT / "assets" / "charts"
    charts.mkdir(exist_ok=True)
    for suffix, colors in THEMES.items():
        (charts / f"speedup{suffix}.svg").write_text(chart(shown, colors), encoding="utf-8")

    def summary(kind):
        return merge.table(["Machine", "Processor", "`loads`", "`dumps`", "`dumps`, new objects"],
                           [[MACHINES[m.machine], m.processor] + [m.ratios[op, kind][0].marked() for op in ("loads", "dumps", "dumps_fresh")] for m in shown], 3)
    replace("README.md", "bench", "\n\n".join([
        f"All {DOCUMENTS} documents:", summary("all"), "The four real documents among them:", summary("real"), f"{LEGEND}. In brackets: the error bar."]))

    others = [m for m in shown if m.machine not in ORJSON_ONLY]
    text = "\n\n".join(merge.other_libraries(others, [MACHINES[m.machine] for m in others], "no wheel"))
    replace("docs/benchmarks.md", "libraries", text + f"\n\n{HARNESS}" * (DAGGER in text))

    details = []
    for op, title in OPS.items():
        text = merge.each(shown, "ratios", op, [MACHINES[m.machine] for m in shown])
        details.append(f"### Each document: {title}, Python {merge.joined(m.python for m in shown)}\n\n" + text
                       + f"\n\n{HARNESS}" * (DAGGER in text))
    replace("docs/benchmarks.md", "results", "\n\n".join(
        [*merge.section(machines, "ratios", "braced against orjson (orjson = 1, higher is faster)"),
         "### Noise: each library against itself", merge.noise(machines), *details]))

    rows = []
    for key, label in WHEELS.items():
        s = wheel_size(sizes, key)
        rows.append([label] + [f"{s['ours'][what] / 1000:.0f} KB" for what in ("compressed", "installed")])
    replace("README.md", "sizes", merge.table(
        ["Wheel", "Download", "Installed"], rows, 2))


if __name__ == "__main__":
    main(*sys.argv[1:])
