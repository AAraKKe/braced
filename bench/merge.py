#!/usr/bin/env python3
"""Merge bench.py --json results of several machines into tables and a page.

    python bench/merge.py DIR OUT.md OUT.html [MATRIX]

Every bench-NAME-N.json below DIR is one job; jobs with the same NAME are repetitions on the same type
of machine. Only ratios between libraries of the same job are shown: the absolute times of different
machines are not comparable. stats.py computes them and decides what is faster. MATRIX is the job matrix
of the workflow, to say which jobs gave no result.
"""
import html
import json
import math
import re
import sys
from pathlib import Path

import stats
from stats import BASELINE, CANDIDATE, CONTROL, FASTER, LEGEND, MARK, MEANS, OLD, OPS, OTHERS, SAME, SLOWER, TITLES

# The two comparisons, as attributes of Machine
OVER = {"changes": OLD, "ratios": BASELINE}


def read(src):
    """The machines, each with its jobs and everything that is computed from them."""
    jobs = {}
    for path in sorted(Path(src).rglob("bench-*.json")):
        name = re.sub(r"-\d+$", "", path.stem.removeprefix("bench-"))
        jobs.setdefault(name, []).append(json.loads(path.read_text(encoding="utf-8")))
    return [Machine(name, runs) for name, runs in jobs.items()]


def joined(values):
    return " / ".join(dict.fromkeys(values))


def mixed(runs):
    """Why these files are not repetitions of one measurement."""
    def differs(what):
        return len({json.dumps(what(r)) for r in runs}) > 1
    out = []
    if differs(lambda r: r["commit"]):
        out.append("jobs of different commits")
    if differs(lambda r: {lib: v["version"] for lib, v in r["libs"].items()}):
        out.append("jobs with different libraries")
    if differs(lambda r: [(c["op"], c["document"], sorted(c["ns"])) for c in r["cases"]]):
        out.append("jobs that measured different things, so their means cannot be compared")
    if len({r["seed"] for r in runs}) < len(runs):
        out.append("the same job twice")
    return out


class Machine:
    def __init__(self, name, runs):
        self.name, self.runs = name, runs
        self.python = joined(r["python"] for r in runs)
        self.processor = joined(r["processor"] or "not recorded" for r in runs)
        self.fast = joined(", ".join(r["libs"][CANDIDATE]["fast_objects"] or ["none"]) for r in runs)     # of loads
        self.versions = {lib: joined(r["libs"][lib]["version"] for r in runs) for lib in (BASELINE, CANDIDATE)}
        self.failures = [f for r in runs for f in r["failures"] if f[0] != OLD]
        # The base build may lack what a new document needs. That is no error, but has to be said.
        self.unmeasured = [f[1:] for f in dict.fromkeys(tuple(f) for r in runs for f in r["failures"]) if f[0] == OLD]
        self.problems = mixed(runs) + stats.problems(runs)
        self.ratios = stats.compare(runs, BASELINE, CANDIDATE)
        self.changes = stats.compare(runs, OLD, CANDIDATE) if all(OLD in r["libs"] for r in runs) else {}
        # braced against every library, for what others than orjson were measured for
        self.absent = runs[0].get("absent", [])
        self.unable = [tuple(f) for f in dict.fromkeys(tuple(f) for r in runs for f in r.get("unable", ()))]
        found = {lib: stats.against(runs, lib) for lib in TITLES if all(lib in r["libs"] for r in runs)}
        self.library_ops = [op for op in OPS if any(op == o for lib in found if lib in OTHERS for o, _ in found[lib])]
        self.libraries = {lib: {k: v for k, v in r.items() if k[0] in self.library_ops} for lib, r in found.items()} if self.library_ops else {}


def table(header, rows, numbers=0):
    mark = ["--:" if i >= len(header) - numbers else "---" for i in range(len(header))]
    return "\n".join("| " + " | ".join(r) + " |" for r in [header, mark, *rows])


def means(machines, results, kind):
    ops = stats.measured([getattr(m, results) for m in machines], kind)
    header = ["machine", "processor", "Python", "fast objects", "jobs", *(OPS[op] for op in ops)]
    return table(header, [[m.name, m.processor, m.python, m.fast, str(len(m.runs))]
                          + [getattr(m, results)[op, kind][0].marked() if (op, kind) in getattr(m, results) else "missing" for op in ops]
                          for m in machines], len(ops))


def verdicts(machines, results):
    """For each machine and operation, how many documents are faster, the same and slower, and which ones are slower."""
    rows = []
    for m in machines:
        for op in stats.measured([getattr(m, results)]):
            found = {doc: r for (o, doc), (r, _) in stats.documents(getattr(m, results)).items() if o == op}
            names = {v: [f"`{d}` {r}" for d, r in found.items() if r.verdict == v] for v in (FASTER, SAME, SLOWER)}
            listed = names[SLOWER] if results == "ratios" else [f"{MARK[v]} {n}" for v in (SLOWER, FASTER) for n in names[v]]
            rows.append([m.name, OPS[op], *(str(len(names[v])) for v in names), ", ".join(listed) or "none"])
    return table(["machine", "operation", FASTER, SAME, SLOWER, "slower" if results == "ratios" else "which"], rows)


def disagreements(machines, results):
    """Cases in which two jobs differ by more than their own error bars, as they can on different processors."""
    return [f"- {m.name}, {OPS[op]}, `{doc}`: " + "; ".join(f"{r} on {run['processor']}" for r, run in zip(jobs, m.runs))
            for m in machines for (op, doc), (_, jobs) in stats.documents(getattr(m, results)).items()
            if max(r.low for r in jobs) > min(r.high for r in jobs)]


def noise(machines):
    """Each library against itself, and where the variation comes from."""
    rows = []
    for m in machines:
        n = stats.noise(m.runs)
        rows.append([m.name, *(" ".join(str(r) for r in n["means"][lib]) for lib in n["means"]),
                     f"±{n['typical']:.1%}", f"±{n['largest']:.1%}", f"{n['outside']} of {n['controls']}",
                     *(f"{n[k]:.1%}" if n[k] is not None else "-" for k in ("rounds", "processes", "jobs"))])
    return table(["machine", f"{BASELINE} / {BASELINE}", f"{CANDIDATE} / {CANDIDATE}", "typical bar", "largest bar",
                  "bars without 1", "between rounds", "between processes", "between jobs"], rows, 6)


def each(machines, results, op, names=None):
    """One row for each document, one column for each machine."""
    def cell(m, doc):
        if (op, doc) not in getattr(m, results):
            return "missing"
        ratio = getattr(m, results)[op, doc][0]
        return ratio.marked() + stats.DAGGER * any(stats.harness_matters(r, OVER[results], CANDIDATE, op, doc, ratio) for r in m.runs)
    docs = dict.fromkeys(doc for m in machines for o, doc in stats.documents(getattr(m, results)) if o == op)
    return table(["document"] + (names or [m.name for m in machines]),
                 [[f"`{d}`"] + [cell(m, d) for m in machines] for d in docs], len(machines))


# What the libraries are made for, by their own documentation
PURPOSE = ("This covers plain Python objects only. msgspec and pydantic-core are made for more than that: reading into predefined types, "
           "validation, and serializing models. jiter is the JSON parser of pydantic-core as a package of its own.")


def by_library(machines, op, names, absent):
    """One row for each library: how many times as fast braced is with the real documents."""
    def cell(m, lib):
        if lib in m.absent:
            return absent
        ratio = m.libraries.get(lib, {}).get((op, "real"))
        return ratio[0].marked() if ratio else "missing"
    return table(["library", *names], [[TITLES[lib]] + [cell(m, lib) for m in machines] for lib in TITLES], len(machines))


def against_fastest(machines, op, names):
    """One row for each document: braced against all the others at once, and which of them was the fastest in each job."""
    def cell(m, doc):
        libs = {lib: r[op, doc][1] for lib, r in m.libraries.items() if (op, doc) in r}
        if not libs:
            return "missing"
        ratio, nearest = stats.against_all(libs)
        return (f"{ratio.marked()} {joined(TITLES[lib] for lib in nearest)}"
                + stats.DAGGER * any(stats.harness_matters(run, lib, CANDIDATE, op, doc, ratio) for run, lib in zip(m.runs, nearest)))
    docs = dict.fromkeys(doc for m in machines for r in m.libraries.values() for o, doc in stats.documents(r) if o == op)
    return table(["document", *names], [[f"`{d}`"] + [cell(m, d) for m in machines] for d in docs], len(machines))


def faster_than_braced(machines, names):
    rows = []
    for m, name in zip(machines, names):
        for op in m.library_ops:
            always, sometimes = [], []
            for lib, r in m.libraries.items():
                for (o, doc), (ratio, jobs) in stats.documents(r).items():
                    if o == op and ratio.verdict == SLOWER:
                        always.append(f"{TITLES[lib]} `{doc}` {ratio}")
                    elif o == op and any(j.verdict == SLOWER for j in jobs):
                        sometimes.append(f"{TITLES[lib]} `{doc}` {ratio}")
            rows.append([name, OPS[op], ", ".join(always) or "none", ", ".join(sometimes) or "none"])
    return table(["machine", "operation", "faster than braced in every job", "only in some of the jobs"], rows)


def versions(machines):
    """Of each library that was measured on one of them."""
    found = {lib: joined(m.runs[0]["libs"][lib]["version"] for m in machines if lib in m.runs[0]["libs"]) for lib in TITLES}
    return {lib: v for lib, v in found.items() if v}


def other_libraries(machines, names=None, absent="not installed"):
    """`absent`: why a library was not measured."""
    names = names or [m.name for m in machines]
    ops = list(dict.fromkeys(op for m in machines for op in m.library_ops))
    parts = ["### braced against each library (the library = 1, higher is faster)", LEGEND + ". In brackets: the error bar.",
             f"Python {joined(m.python for m in machines)}. Versions: " + ", ".join(f"{TITLES[lib]} {v}" for lib, v in versions(machines).items()) + "."]
    parts.append("Processors: " + "; ".join(f"{name}: {m.processor}" for m, name in zip(machines, names)) + ".")
    if any(m.absent for m in machines):
        parts.append(f"“{absent}”: the library is not measured there.")
    for op in ops:
        parts += [f"Geometric mean of the four real documents, `{OPS[op]}`:", by_library(machines, op, names, absent)]
    parts.append(PURPOSE)
    if "dumps" in ops:
        parts.append("`dumps` writes the same objects again and again. Libraries that store the UTF-8 form of strings in the objects profit from "
                     "that with text that is not ASCII, which three of the four real documents contain; braced does it only on request.")
    refused = {}
    for m, name in zip(machines, names):
        for lib, op, doc, why in m.unable:
            refused.setdefault((lib, op, doc, why), []).append(name)
    if refused:
        parts += ["Documents that a library cannot handle, or for which its result is another one, so that it is not measured with them:",
                  "\n".join(f"- {TITLES[lib]}, `{op}`, `{doc}`: {why}" + (f" ({', '.join(where)})" if len(where) < len(machines) else "")
                            for (lib, op, doc, why), where in refused.items())]
    for op in ops:
        parts += [f"Each document, `{OPS[op]}`: braced against all of these libraries, with the name of the fastest one (“A / B”: not the same one in every job):", against_fastest(machines, op, names)]
    return parts + ["Where another library is faster:", faster_than_braced(machines, names)]


def section(machines, results, title):
    parts = [f"### {title}", LEGEND + ". In brackets: the error bar.",
             "Geometric mean of all documents:", means(machines, results, "all"),
             "Geometric mean of the four real documents:", means(machines, results, "real"),
             "Single documents:", verdicts(machines, results)]
    apart = disagreements(machines, results)
    if apart:
        parts += ["Jobs on the same type of machine that differ by more than their error bars:", "\n".join(apart)]
    return parts


def missing(machines, matrix):
    """The jobs of the matrix without a result."""
    found = {m.name: len(m.runs) for m in machines}
    planned = {}
    for job in matrix["include"]:
        planned.setdefault(f"{job['name']}-cp{job['python']}", []).append(job)
    return [f"{name}: {len(jobs) - found.get(name, 0)} of {len(jobs)} jobs" for name, jobs in planned.items()
            if found.get(name, 0) < len(jobs)]


def markdown(machines, absent=()):
    parts = []
    if absent:
        parts += ["**No result:**", "\n".join(f"- {a}" for a in absent)]
    if any(m.failures for m in machines):
        parts += ["**Wrong results:**", "\n".join(f"- {m.name}: {' '.join(f)}" for m in machines for f in m.failures)]
    if any(m.problems for m in machines):
        parts += ["**The measurement itself is in doubt:**", "\n".join(f"- {m.name}, {p}" for m in machines for p in m.problems)]
    if any(m.unmeasured for m in machines):
        parts += ["**Not compared, because the base build has no correct result:**",
                  "\n".join(f"- {m.name}: {' '.join(f)}" for m in machines for f in m.unmeasured)]
    changed = [m for m in machines if m.changes]
    if changed:
        parts += section(changed, "changes", f"This build of {CANDIDATE} against the base build (base = 1, higher is faster)")
    parts += section(machines, "ratios", f"{CANDIDATE} against {BASELINE} ({BASELINE} = 1, higher is faster)")
    if others := [m for m in machines if m.libraries]:
        parts += other_libraries(others)
    fewest = min(len(m.runs) for m in machines)
    if fewest == 1:
        parts.append("**One job for a machine is provisional:** about 1 in 20 documents that are equally fast gets a verdict by chance.")
    parts += ["### Noise: each library against itself", "The same method, with a second copy of the same library. The ratio has to be 1; "
              "the bar shows which differences this run could see.", noise(machines)]
    for results, title in (("changes", "Change"), ("ratios", "Against orjson")):
        shown = [m for m in machines if getattr(m, results)]
        for op in stats.measured([getattr(m, results) for m in shown]) if shown else ():
            parts.append(f"<details><summary>{title}, each document: {OPS[op]}</summary>\n\n{each(shown, results, op)}\n\n</details>")
    if stats.DAGGER in "".join(parts):
        parts.append(stats.HARNESS)
    return "\n\n".join(parts) + "\n"


def mark(op, x, y):
    if op == "loads":
        return f'<circle class="{op}" cx="{x:.1f}" cy="{y}" r="5"/>'
    if op == "dumps":
        return f'<rect class="{op}" x="{x - 4.5:.1f}" y="{y - 4.5}" width="9" height="9" rx="1.5"/>'
    if op == "numpy":
        return f'<path class="{op}" d="M{x:.1f},{y - 6}l6,10h-12z"/>'
    return f'<path class="{op}" d="M{x:.1f},{y - 6}l6,6l-6,6l-6,-6z"/>'


def plot(machines, results, one):
    width, left, right, row, top = 860, 230, 20, 68, 8
    found = [getattr(m, results)[op, "all"][0] for m in machines for op in OPS if (op, "all") in getattr(m, results)]
    lo, hi = min([0.9, *(r.low for r in found)]) / 1.05, max([1.2, *(r.high for r in found)]) * 1.05
    x = lambda v: left + (width - left - right) * math.log(v / lo) / math.log(hi / lo)  # noqa: E731
    bottom = top + row * len(machines)
    ticks = [t for t in (0.25, 0.5, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 2, 3, 4, 6, 8) if lo <= t <= hi]
    s = [f'<svg viewBox="0 0 {width} {bottom + 24}" role="img" '
         f'aria-label="Speed of {CANDIDATE} relative to {one} on {len(machines)} machines, with error bars">']
    for t in ticks:
        s.append(f'<line class="{"one" if t == 1 else "grid"}" x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{top}" y2="{bottom}"/>'
                 f'<text class="dim" x="{x(t):.1f}" y="{bottom + 17}" text-anchor="middle">{t:g}×{f" ({one})" if t == 1 else ""}</text>')
    for i, m in enumerate(machines):
        y = top + row * i + row // 2
        mine = {op: getattr(m, results)[op, "all"][0] for op in OPS if (op, "all") in getattr(m, results)}
        tip = "\n".join([f"{m.name}, Python {m.python}, {m.processor}"] + [f"{OPS[op]}: {r}, {r.verdict}" for op, r in mine.items()])
        s.append(f'<g class="row"><title>{html.escape(tip)}</title><rect class="hit" x="0" y="{y - row // 2}" width="{width}" height="{row}"/>'
                 f'<text x="{left - 12}" y="{y + 4}" text-anchor="end">{html.escape(m.name)}</text>')
        for k, (op, r) in enumerate(mine.items()):
            at = y + 7 * (2 * k + 1 - len(mine))
            s.append(f'<line class="bar" x1="{x(r.low):.1f}" x2="{x(r.high):.1f}" y1="{at}" y2="{at}"/>' + mark(op, x(r.value), at))
        s.append("</g>")
    return "".join(s) + "</svg>"


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; --bg: #fcfcfb; --ink: #27272a; --dim: #66666e; --grid: #e4e4e7; --one: #85858d;
  --s1: #1b4ed8; --s2: #0d9488; --s3: #d97706; --s4: #be185d; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: #1a1a19; --ink: #ececee; --dim: #a5a5ad; --grid: #37373b; --one: #85858d;
  --s1: #3987e5; --s2: #199e70; --s3: #d95926; --s4: #e0568f; }} }}
body {{ background: var(--bg); color: var(--ink); font: 14px/1.5 system-ui, sans-serif; max-width: 1100px; margin: 32px auto; padding: 0 16px; }}
h1 {{ font-size: 18px; margin: 0; }} h2 {{ font-size: 15px; margin: 28px 0 4px; }} p {{ color: var(--dim); margin: 4px 0 16px; }}
svg {{ display: block; width: 100%; max-width: 860px; }} svg.key {{ width: 14px; height: 14px; }}
text {{ fill: var(--ink); font-size: 12px; }} text.dim {{ fill: var(--dim); }}
line.grid {{ stroke: var(--grid); }} line.one {{ stroke: var(--one); }} line.bar {{ stroke: var(--ink); stroke-width: 1.5; }}
.loads {{ fill: var(--s1); }} .dumps {{ fill: var(--s2); }} .dumps_fresh {{ fill: var(--s3); }} .numpy {{ fill: var(--s4); }}
circle, path, rect.dumps {{ stroke: var(--bg); stroke-width: 2; }}
.hit {{ fill: transparent; }} .row:hover .hit {{ fill: var(--grid); }}
.legend {{ display: flex; gap: 18px; flex-wrap: wrap; color: var(--dim); font-size: 12px; margin-bottom: 8px; }}
.legend span {{ display: inline-flex; gap: 6px; align-items: center; }}
.wide {{ overflow-x: auto; }} table {{ border-collapse: collapse; font-size: 12.5px; font-variant-numeric: tabular-nums; }}
th, td {{ text-align: left; padding: 4px 10px 4px 0; border-bottom: 1px solid var(--grid); white-space: nowrap; }} th {{ color: var(--dim); font-weight: 500; }}
</style></head><body>
<h1>{title}</h1>
<p>Geometric mean of the speed over all documents, with error bars; right of the line is faster. Logarithmic scale.</p>
<div class="legend">{legend}</div>
{body}
</body></html>
"""


def as_html(text):
    """A Markdown table."""
    rows = [[c.strip() for c in line.strip("|").split(" | ")] for line in text.splitlines()]
    return '<div class="wide"><table>' + "".join(
        "<tr>" + "".join(f"<{t}>{html.escape(c).replace('`', '')}</{t}>" for c in row) + "</tr>"
        for t, row in [("th", rows[0])] + [("td", r) for r in rows[2:]]) + "</table></div>"


def page(machines):
    legend = "".join(f'<span><svg class="key" viewBox="0 0 14 14">{mark(op, 7, 7)}</svg>{label}</span>' for op, label in OPS.items())
    body = [f"<p><strong>{html.escape(m.name)}:</strong> {html.escape(p)}</p>" for m in machines
            for p in [*("wrong result: " + " ".join(f) for f in m.failures), *m.problems]]
    for results, one in (("changes", "base build"), ("ratios", BASELINE)):
        shown = [m for m in machines if getattr(m, results)]
        if shown:
            body += [f"<h2>Against the {one}</h2>" if results == "changes" else f"<h2>Against {one}</h2>", plot(shown, results, one)]
            body += [f"<h2>{html.escape(OPS[op])}</h2>" + as_html(each(shown, results, op))
                     for op in stats.measured([getattr(m, results) for m in shown])]
    body += ["<h2>Noise: each library against itself</h2>", as_html(noise(machines))]
    m = machines[0]
    return PAGE.format(title=f"{CANDIDATE} {m.versions[CANDIDATE]} against {BASELINE} {m.versions[BASELINE]}", legend=legend, body="\n".join(body))


def main(src, md, page_file, matrix=None):
    machines = read(src)
    if not machines:
        sys.exit(f"no results in {src}")
    Path(md).write_text(markdown(machines, missing(machines, json.loads(matrix)) if matrix else ()), encoding="utf-8")
    Path(page_file).write_text(page(machines), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
