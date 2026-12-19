#!/usr/bin/env python3
"""Put the results of a CI run into README.md, docs/benchmarks.md and assets/charts/.

    gh run download RUN -D build/results
    python bench/publish.py build/results

Everything between the `<!-- name:start -->` and `<!-- name:end -->` marks is replaced. Do not edit
it by hand.
"""
import json
import re
import sys
from pathlib import Path

from merge import OPS, markdown, summarize

ROOT = Path(__file__).resolve().parent.parent
PYTHON = "cp315"        # the one in the README
MACHINES = {"macos-arm64": "macOS, Apple Silicon", "manylinux-aarch64": "Linux, Arm",
            "manylinux-x86_64": "Linux, x86-64", "macos-x86_64": "macOS, Intel",
            "windows-x86_64": "Windows, x86-64", "windows-arm64": "Windows, Arm"}
WHEELS = {**MACHINES, "musllinux-aarch64": "Alpine Linux, Arm", "musllinux-x86_64": "Alpine Linux, x86-64"}
# Checked for contrast and colour-blind separation on GitHub's light and dark background.
THEMES = {"": {"loads": "#C2410C", "dumps": "#1b4ed8", "ink": "#1F2933", "dim": "#59636e", "one": "#8b949e"},
          "-dark": {"loads": "#F0652B", "dumps": "#3987e5", "ink": "#F3F4F6", "dim": "#9198a1", "one": "#7d8590"}}


def table(header, rows, numbers):
    mark = ["--:" if i >= len(header) - numbers else "---" for i in range(len(header))]
    return "\n".join("| " + " | ".join(r) + " |" for r in [header, mark, *rows])


def chart(runs, c):
    """Horizontal bars from zero, with a line at the speed of orjson."""
    width, left, right, bar, top = 760, 178, 56, 16, 44
    row = 2 * bar + 24
    high = max(2.0, *(r["ops"][op]["mean"] for r in runs for op in ("loads", "dumps")))
    scale = (width - left - right) / high
    bottom = top + row * len(runs) - 12
    text = "; ".join(f"{MACHINES[r['machine']]}: loads {r['ops']['loads']['mean']:.2f}x, "
                     f"dumps {r['ops']['dumps']['mean']:.2f}x" for r in runs)
    one = left + scale
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {bottom + 26}" role="img" '
         f'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif" font-size="13">'
         f"<title>Speed of braced relative to orjson. {text}</title>"]
    for i, op in enumerate(("loads", "dumps")):
        s.append(f'<rect x="{left + 84 * i}" y="9" width="12" height="12" rx="3" fill="{c[op]}"/>'
                 f'<text x="{left + 84 * i + 18}" y="20" fill="{c["ink"]}">{op}</text>')
    for i, r in enumerate(runs):
        y = top + row * i
        s.append(f'<text x="{left - 14}" y="{y + bar + 5}" text-anchor="end" fill="{c["ink"]}">{MACHINES[r["machine"]]}</text>')
        for k, op in enumerate(("loads", "dumps")):
            v, at = r["ops"][op]["mean"], y + k * (bar + 2)
            w = v * scale
            s.append(f'<path d="M{left},{at}h{w - 4:.1f}q4,0 4,4v{bar - 8}q0,4 -4,4h-{w - 4:.1f}z" fill="{c[op]}"/>'
                     f'<text x="{left + w + 7:.1f}" y="{at + 12.5}" fill="{c["ink"]}" font-weight="600">{v:.2f}×</text>')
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


def ratios(path):
    """Speed for each document, {(document, operation): ratio}."""
    run = json.loads(path.read_text())
    return {(r["fixture"], r["op"]): r["ns"]["orjson"]["min"] / r["ns"]["braced"]["min"] for r in run["results"]}


def main(src):
    files = {f.stem.removeprefix("bench-"): f for f in sorted(Path(src).rglob("bench-*.json"))}
    runs = {name: summarize(f) for name, f in files.items()}
    if any(r["failures"] for r in runs.values()):
        sys.exit("wrong results, see the output of merge.py")
    shown = [dict(runs[f"{m}-{PYTHON}"], machine=m) for m in MACHINES if f"{m}-{PYTHON}" in runs]
    charts = ROOT / "assets" / "charts"
    charts.mkdir(exist_ok=True)
    for suffix, colors in THEMES.items():
        (charts / f"speedup{suffix}.svg").write_text(chart(shown, colors), encoding="utf-8")
    # Runs from before bench.py recorded the processor have "not recorded".
    known = all(r["processor"] != "not recorded" for r in shown)
    replace("README.md", "bench", table(
        ["Machine"] + ["Processor"] * known + ["`loads`", "`dumps`"],
        [[MACHINES[r["machine"]]] + [r["processor"]] * known
         + [f"{r['ops'][op]['mean']:.2f}x" for op in ("loads", "dumps")] for r in shown], 2))

    each = {r["machine"]: ratios(files[f"{r['machine']}-{PYTHON}"]) for r in shown}
    documents = list(dict.fromkeys(d for d, _ in next(iter(each.values()))))
    details = []
    for op, title in OPS.items():
        rows = [[f"`{d}`"] + [f"{each[r['machine']][d, op]:.2f}" for r in shown] for d in documents]
        details.append(f"### Each document: {title}, Python {shown[0]['python']}\n\n"
                       + table(["document"] + [MACHINES[r["machine"]] for r in shown], rows, len(shown)))
    replace("docs/benchmarks.md", "results", markdown(list(runs.values())) + "\n" + "\n\n".join(details))

    sizes = json.loads(next(Path(src).rglob("sizes.json")).read_text())
    rows = []
    for key, label in WHEELS.items():
        system, arch = key.split("-")
        for s in sizes:
            name = s["ours"]["file"]
            if f"-{PYTHON}-" in name and system in name and name.endswith(f"{arch}.whl"):
                rows.append([label] + [f"{s[who][what] / 1000:.0f} KB" for what in ("compressed", "installed")
                                       for who in ("ours", "other")])
    replace("README.md", "sizes", table(
        ["Wheel", "Download", "orjson", "Installed", "orjson"], rows, 4))


if __name__ == "__main__":
    main(*sys.argv[1:])
