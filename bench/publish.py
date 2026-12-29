#!/usr/bin/env python3
"""Put the results of a CI run into README.md, docs/benchmarks.md, docs/building.md and assets/charts/.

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
from stats import CANDIDATE, DAGGER, HARNESS, LEGEND, OPS, OTHERS, REAL, TITLES, documents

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
NO_MEAN = "no mean"     # of a library that cannot do one of the real documents
CHART = "manylinux-x86_64"      # every library has a wheel there
NAMES = {**TITLES, "json": "Python's json"}
# Checked for contrast on GitHub's light and dark background, and to differ in lightness, not only in hue.
THEMES = {"": {"braced": "#C2410C", "other": "#818b98", "ink": "#1F2933", "dim": "#59636e"},
          "-dark": {"braced": "#F0652B", "other": "#6e7681", "ink": "#F3F4F6", "dim": "#9198a1"}}


def percent(ratio):
    """The speed of a library, with braced = 100 %, from how many times as fast braced is: (value, low, high, their texts).
    As in stats.Ratio, an end that would be rounded to 100 gets more digits, so that the text agrees with the verdict."""
    speed = 100 / ratio.value, 100 / ratio.high, 100 / ratio.low
    digits = next((d for d in range(speed[0] < 10, 9) if all(v == 100 or round(v, d) != 100 for v in speed[1:])), 9)
    return *speed, [f"{v:.{digits}f}" for v in speed]


def chart(m, c):
    """One bar for each library, from zero, with its error bar, and a line at the speed of braced: `loads` and `dumps` side by side."""
    width, left, panel, gap, top, row, bar = 760, 126, 240, 77, 74, 25, 14     # `gap` is the room for a number, on both sides
    speeds = {op: {lib: percent(m.libraries[lib][op, "real"][0]) for lib in NAMES if (op, "real") in m.libraries.get(lib, {})}
              for op in ("loads", "dumps")}
    scale = panel / max([100, *(high for of in speeds.values() for _, _, high, _ in of.values())])
    bottom = top + row * (len(NAMES) + 1)

    def why(lib):
        return "no wheel" if lib in m.absent else NO_MEAN
    text = ". ".join(f"{op}: " + ", ".join(f"{NAMES[lib]} " + ("{} % ({}–{})".format(*of[lib][3]) if lib in of else why(lib))
                                             for lib in NAMES) for op, of in speeds.items())
    what = f"{MACHINES[m.machine].replace(',', '')}, CPython {m.python}, mean of the four real documents"
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {bottom + 10}" role="img" '
         f'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif" font-size="13">'
         f"<title>Speed of JSON libraries with error bars, braced = 100 %, higher is faster. {what}. {text}.</title>"
         f'<text x="{left}" y="18" fill="{c["ink"]}">Speed, braced = 100 %. Longer is faster.</text>'
         f'<text x="{left}" y="36" fill="{c["dim"]}" font-size="12">{what}</text>']
    for i, lib in enumerate((CANDIDATE, *NAMES)):
        weight = ' font-weight="600"' if lib == CANDIDATE else ""
        s.append(f'<text x="{left - 12}" y="{top + row * i + bar - 2.5}" text-anchor="end" fill="{c["ink"]}"{weight}>{NAMES.get(lib, lib)}</text>')
    for k, (op, of) in enumerate(speeds.items()):
        x = left + k * (panel + gap)
        one = x + 100 * scale
        line = f"M{one:.1f},{top - 6}"
        s.append(f'<text x="{x}" y="{top - 13}" fill="{c["ink"]}" font-weight="600">{op}</text>')
        for i, lib in enumerate((CANDIDATE, *NAMES)):
            y = top + row * i
            if lib not in of and lib != CANDIDATE:
                s.append(f'<text x="{x + 6}" y="{y + bar - 2.5}" fill="{c["dim"]}">{why(lib)}</text>')
                continue
            value, low, high, (label, *_) = of.get(lib, (100, 100, 100, ["100"]))
            w, mid = value * scale, y + bar / 2
            r = min(3, w)       # of the corners
            s.append(f'<path d="M{x},{y}h{w - r:.1f}q{r:.1f},0 {r:.1f},3v{bar - 6}q0,3 -{r:.1f},3h-{w - r:.1f}z" fill="{c["braced" if lib == CANDIDATE else "other"]}"/>')
            if lib != CANDIDATE:
                a, b = x + low * scale, x + high * scale
                s.append(f'<path d="M{a:.1f},{mid}H{b:.1f}M{a:.1f},{mid - 4}v8M{b:.1f},{mid - 4}v8" stroke="{c["ink"]}" stroke-width="1.5" fill="none"/>')
            at = x + max(value, high) * scale + 7
            s.append(f'<text x="{at:.1f}" y="{y + bar - 2.5}" fill="{c["ink"]}">{label} %</text>')
            if at < one + 3 and at + 8 * len(label) + 16 > one - 3:      # the line at 100 % would cross the number
                line += f"V{y - 4}M{one:.1f},{y + bar + 4}"
        s.append(f'<path d="{line}V{bottom}" stroke="{c["dim"]}" stroke-width="1.5" stroke-dasharray="6 4" fill="none"/>')
    return "".join(s) + "</svg>\n"


def compact(shown, op):
    """One row for each library, one column for each machine, narrow enough for GitHub and PyPI: the error bar is below the number."""
    def cell(m, lib):
        if lib in m.absent:
            return "no wheel"
        if (op, "real") not in m.libraries[lib]:
            return NO_MEAN
        value, _, bar = m.libraries[lib][op, "real"][0].marked().partition(" (")
        return f"{value.replace(' ', '&nbsp;')}<br><sub>({bar}</sub>"
    partly = {lib for m in shown for lib, o, *_ in m.unable if o == op}
    found = merge.versions(shown)
    names = {lib: title + "&nbsp;¹" * (lib in partly) + (f"<br><sub>{found[lib]}</sub>" if lib in found and lib != "json" else "") for lib, title in TITLES.items()}
    return merge.table(["Library", *(MACHINES[m.machine].replace(", ", "<br>") for m in shown)],
                       [[names[lib]] + [cell(m, lib) for m in shown] for lib in TITLES], len(shown))


def overview(shown):
    """For the README. Only of the real documents, because every mean has to be of the same ones, and not every library can do all others."""
    counts = [len(m.runs) for m in shown]
    jobs = " to ".join(str(n) for n in sorted({min(counts), max(counts)}))
    notes = [f"{LEGEND}. In brackets: the error bar. Geometric mean of the four real documents, "
             f"CPython {merge.joined(p for m in shown for p in m.python.split(' / '))}, {jobs} jobs for each machine."]
    if any(m.absent for m in shown):
        notes.append("“no wheel”: the library has none for that machine.")
    partly = {}         # {documents: libraries}
    for lib in TITLES:
        if docs := tuple(dict.fromkeys(doc for m in shown for name, _, doc, _ in m.unable if name == lib)):
            partly.setdefault(docs, []).append(TITLES[lib])
    if partly:
        notes.append("¹ Not measured with every document of the benchmark, because the library refuses it or gives another result: "
                     + "; ".join(f"{' and '.join(libs)} with {', '.join(f'`{d}`' for d in docs)}" for docs, libs in partly.items()) + "."
                     + (f" “{NO_MEAN}”: one of the four is among them." if any(set(docs) & set(REAL) for docs in partly) else " None of the four is among them."))
    return "\n\n".join([x for op in ("loads", "dumps") for x in (f"`{op}`, braced against each library (2 = braced is twice as fast):", compact(shown, op))] + [" ".join(notes)])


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
    others = [m for m in shown if m.machine not in ORJSON_ONLY]
    charts = ROOT / "assets" / "charts"
    charts.mkdir(exist_ok=True)
    for suffix, colors in THEMES.items():
        (charts / f"speedup{suffix}.svg").write_text(chart(next(m for m in others if m.machine == CHART), colors), encoding="utf-8")
    replace("README.md", "bench", overview(others))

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
    replace("docs/building.md", "sizes", merge.table(["Wheel", "Download", "Installed"], rows, 2))


if __name__ == "__main__":
    main(*sys.argv[1:])
