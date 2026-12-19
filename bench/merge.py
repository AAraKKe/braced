#!/usr/bin/env python3
"""Merge bench.py --json results from several machines into one table and one page.

    python bench/merge.py DIR OUT.md OUT.html

Every *.json below DIR is one run; the file name without `bench-` is the name of the machine.
Only ratios between libraries measured in the same run are shown: the absolute times of different
machines are not comparable.
"""
import html
import json
import math
import sys
from pathlib import Path

LIB, BASE = "braced", "orjson"
OPS = {"loads": "loads", "dumps": "dumps", "dumps_fresh": "dumps, fresh objects", "numpy": "dumps, NumPy"}


def summarize(path):
    run = json.loads(path.read_text())
    ops = {}
    for op in OPS:
        ratios = {r["fixture"]: r["ns"][BASE]["min"] / r["ns"][LIB]["min"]
                  for r in run["results"] if r["op"] == op and LIB in r["ns"]}
        if ratios:
            worst = min(ratios, key=ratios.get)
            ops[op] = {"mean": math.exp(sum(map(math.log, ratios.values())) / len(ratios)),
                       "worst": ratios[worst], "fixture": worst, "n": len(ratios)}
    return {"name": path.stem.removeprefix("bench-"), "python": run["python"], "ops": ops,
            "processor": run.get("processor") or "not recorded",
            "fast": run.get("fast_objects"), "version": run["libs"].get(LIB, "?"), "base": run["libs"][BASE],
            "failures": [f for f in run["correctness_failures"] if f[0] == LIB]}


def cells(r):
    """The table row of one run, as text."""
    out = [r["name"], r["processor"], r["python"], "?" if r["fast"] is None else ", ".join(r["fast"]) or "none"]
    for op in OPS:
        o = r["ops"].get(op)
        out += [f"{o['mean']:.2f}", f"{o['worst']:.2f} {o['fixture']}"] if o else ["missing", ""]
    return out


HEADER = ["machine", "processor", "Python", "fast objects"] + [x for op in OPS.values() for x in (op, "worst file")]


def markdown(runs):
    lines = [f"### {LIB} against {BASE}, geometric mean over the files (higher is faster, {BASE} = 1)", "",
             "| " + " | ".join(HEADER) + " |", "|" + "---|" * len(HEADER)]
    lines += ["| " + " | ".join(cells(r)) + " |" for r in runs]
    bad = [f"- {r['name']}: {' '.join(f)}" for r in runs for f in r["failures"]]
    return "\n".join(lines + (["", "**Wrong results:**", ""] + bad if bad else [])) + "\n"


def mark(op, x, y):
    if op == "loads":
        return f'<circle class="{op}" cx="{x:.1f}" cy="{y}" r="5"/>'
    if op == "dumps":
        return f'<rect class="{op}" x="{x - 4.5:.1f}" y="{y - 4.5}" width="9" height="9" rx="1.5"/>'
    if op == "numpy":
        return f'<path class="{op}" d="M{x:.1f},{y - 6}l6,10h-12z"/>'
    return f'<path class="{op}" d="M{x:.1f},{y - 6}l6,6l-6,6l-6,-6z"/>'


def plot(runs):
    width, left, right, row, top = 860, 230, 20, 30, 8
    means = [o["mean"] for r in runs for o in r["ops"].values()]
    lo, hi = min([0.9, *means]) / 1.05, max([2.0, *means]) * 1.05
    x = lambda v: left + (width - left - right) * math.log(v / lo) / math.log(hi / lo)  # noqa: E731
    bottom = top + row * len(runs)
    ticks = [t for t in (0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8) if lo <= t <= hi]
    s = [f'<svg viewBox="0 0 {width} {bottom + 24}" role="img" '
         f'aria-label="Speed of {LIB} relative to {BASE} on {len(runs)} machines">']
    for t in ticks:
        s.append(f'<line class="{"one" if t == 1 else "grid"}" x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{top}" y2="{bottom}"/>'
                 f'<text class="dim" x="{x(t):.1f}" y="{bottom + 17}" text-anchor="middle">{t:g}×{f" ({BASE})" if t == 1 else ""}</text>')
    for i, r in enumerate(runs):
        y = top + row * i + row // 2
        tip = "\n".join([f"{r['name']}, Python {r['python']}"] +
                        [f"{OPS[op]}: {o['mean']:.2f}× (worst {o['worst']:.2f}×, {o['fixture']})" for op, o in r["ops"].items()])
        s.append(f'<g class="row"><title>{html.escape(tip)}</title><rect class="hit" x="0" y="{y - row // 2}" width="{width}" height="{row}"/>'
                 f'<text x="{left - 12}" y="{y + 4}" text-anchor="end">{html.escape(r["name"])}</text>'
                 + "".join(mark(op, x(o["mean"]), y) for op, o in r["ops"].items()) + "</g>")
    return "".join(s) + "</svg>"


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{lib} against {base}</title>
<style>
:root {{ color-scheme: light dark; --bg: #fcfcfb; --ink: #27272a; --dim: #66666e; --grid: #e4e4e7; --one: #85858d;
  --s1: #1b4ed8; --s2: #0d9488; --s3: #d97706; --s4: #be185d; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: #1a1a19; --ink: #ececee; --dim: #a5a5ad; --grid: #37373b; --one: #85858d;
  --s1: #3987e5; --s2: #199e70; --s3: #d95926; --s4: #e0568f; }} }}
body {{ background: var(--bg); color: var(--ink); font: 14px/1.5 system-ui, sans-serif; max-width: 1000px; margin: 32px auto; padding: 0 16px; }}
h1 {{ font-size: 18px; margin: 0; }} p {{ color: var(--dim); margin: 4px 0 16px; }}
svg {{ display: block; width: 100%; max-width: 860px; }} svg.key {{ width: 14px; height: 14px; }}
text {{ fill: var(--ink); font-size: 12px; }} text.dim {{ fill: var(--dim); }}
line.grid {{ stroke: var(--grid); }} line.one {{ stroke: var(--one); }}
.loads {{ fill: var(--s1); }} .dumps {{ fill: var(--s2); }} .dumps_fresh {{ fill: var(--s3); }} .numpy {{ fill: var(--s4); }}
circle, path, rect.dumps {{ stroke: var(--bg); stroke-width: 2; }}
.hit {{ fill: transparent; }} .row:hover .hit {{ fill: var(--grid); }}
.legend {{ display: flex; gap: 18px; flex-wrap: wrap; color: var(--dim); font-size: 12px; margin-bottom: 8px; }}
.legend span {{ display: inline-flex; gap: 6px; align-items: center; }}
.wide {{ overflow-x: auto; margin-top: 24px; }} table {{ border-collapse: collapse; font-size: 12.5px; font-variant-numeric: tabular-nums; }}
th, td {{ text-align: left; padding: 4px 10px 4px 0; border-bottom: 1px solid var(--grid); white-space: nowrap; }} th {{ color: var(--dim); font-weight: 500; }}
</style></head><body>
<h1>{lib} {version} against {base} {base_version}</h1>
<p>Geometric mean of the speed over all benchmark files, one row per machine; right of the line is faster than {base}.
Logarithmic scale. Both libraries were measured in the same run.</p>
<div class="legend">{legend}</div>
{plot}
{bad}
<div class="wide"><table>{table}</table></div>
</body></html>
"""


def page(runs):
    legend = "".join(f'<span><svg class="key" viewBox="0 0 14 14">{mark(op, 7, 7)}</svg>{label}</span>' for op, label in OPS.items())
    table = "".join("<tr>" + "".join(f"<{t}>{html.escape(c)}</{t}>" for c in row) + "</tr>"
                    for t, row in [("th", HEADER)] + [("td", cells(r)) for r in runs])
    bad = "".join(f"<p><strong>Wrong result</strong> on {html.escape(r['name'])}: {html.escape(' '.join(f))}</p>"
                  for r in runs for f in r["failures"])
    return PAGE.format(lib=LIB, base=BASE, version=runs[0]["version"], base_version=runs[0]["base"],
                       legend=legend, plot=plot(runs), bad=bad, table=table)


def main(src, md, page_file):
    files = sorted(Path(src).rglob("*.json"))
    if not files:
        sys.exit(f"no results in {src}")
    runs = [summarize(f) for f in files]
    Path(md).write_text(markdown(runs), encoding="utf-8")
    Path(page_file).write_text(page(runs), encoding="utf-8")
    print(markdown(runs))


if __name__ == "__main__":
    main(*sys.argv[1:])
