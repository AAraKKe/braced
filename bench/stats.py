"""Turns the measurements of bench.py into ratios with error bars. docs/benchmarks.md gives the reasons.

A ratio is `time of one library / time of the other`, so above 1 the second one is faster. Everything
is computed with logarithms of ratios, in which twice as fast and half as fast are equally far from 1.

    process    the median over its rounds of the ratio of two batches of the same round
    job        the mean over the processes, with a 95 % confidence interval from how they differ
    several    the mean over the jobs; the bar reaches from the lowest to the highest end of the jobs' intervals
"""
import math
import statistics
from typing import NamedTuple

BASELINE, CANDIDATE, OLD, CONTROL = "orjson", "braced", "base", " (control)"
# The others in libraries.py, in the order of the tables, with the names that the tables show
OTHERS = {"ssrjson": "ssrJSON", "msgspec": "msgspec", "jiter": "jiter", "pydantic_core": "pydantic-core", "ujson": "ujson",
          "rapidjson": "python-rapidjson", "simplejson": "simplejson", "json": "Python's `json`"}
TITLES = {BASELINE: BASELINE, **OTHERS}
OPS = {"loads": "loads", "dumps": "dumps", "dumps_fresh": "dumps, fresh objects", "numpy": "dumps, NumPy"}
REAL = ("twitter", "github", "citm_catalog", "canada")
MEANS = {"all": "all documents", "real": "the real documents"}      # geometric means
FASTER, SLOWER, SAME = "faster", "slower", "no measurable difference"
MARK = {FASTER: "▲", SLOWER: "▼", SAME: "="}
LEGEND = "▲ faster, ▼ slower, = no measurable difference (the interval contains 1)"

# Student's t for a two-sided 95 % and 99.9 % interval, with 1 to 30 degrees of freedom
T95 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
       2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)
T999 = (636.62, 31.599, 12.924, 8.610, 6.869, 5.959, 5.408, 5.041, 4.781, 4.587, 4.437, 4.318, 4.221, 4.140, 4.073,
        4.015, 3.965, 3.922, 3.883, 3.850, 3.819, 3.792, 3.768, 3.745, 3.725, 3.707, 3.690, 3.674, 3.659, 3.646)


class Ratio(NamedTuple):
    value: float
    low: float
    high: float

    @property
    def verdict(self):
        """The only three things that may be said about a ratio."""
        return FASTER if self.low > 1 else SLOWER if self.high < 1 else SAME

    def __str__(self):
        # An end that would be rounded to 1 gets more digits, so that the text agrees with the verdict.
        digits = next((d for d in range(2, 9) if all(v == 1 or round(v, d) != 1 for v in self[1:])), 9)
        return f"{self.value:.{digits}f} ({self.low:.{digits}f}–{self.high:.{digits}f})"

    def marked(self):
        return f"{MARK[self.verdict]} {self}"


def interval(logs, t=T95):
    """Mean of the logarithms of independent processes, with its confidence interval."""
    mean = statistics.fmean(logs)
    half = t[min(len(logs) - 1, len(t)) - 1] * statistics.stdev(logs) / math.sqrt(len(logs))
    try:
        high = math.exp(mean + half)
    except OverflowError:       # two processes that differ a lot say nothing about the upper end
        high = math.inf
    return Ratio(math.exp(mean), math.exp(mean - half), high)


def span(ratios):
    """Of several jobs."""
    return Ratio(math.exp(statistics.fmean(math.log(r.value) for r in ratios)),
                 min(r.low for r in ratios), max(r.high for r in ratios))


def rounds(case, over, slot):
    """Logarithm of the ratio for each round, one list per process."""
    return [[math.log(a / b) for a, b in zip(x, y)] for x, y in zip(case["ns"][over], case["ns"][slot])]


def logs(run, over, slot):
    """{(operation, document or kind of mean): [one value per process]}"""
    out = {}
    for case in run["cases"]:
        if over in case["ns"] and slot in case["ns"]:
            out[case["op"], case["document"]] = [statistics.median(r) for r in rounds(case, over, slot)]
    for op in dict.fromkeys(op for op, _ in out):
        mine = {doc: v for (o, doc), v in out.items() if o == op}
        for kind, docs in (("all", mine), ("real", [d for d in REAL if d in mine])):
            if docs:
                out[op, kind] = [statistics.fmean(v) for v in zip(*(mine[d] for d in docs))]
    return out


def compare(runs, over, slot):
    """{(operation, document or kind of mean): (ratio over all jobs, [ratio of each job])}"""
    jobs = [{k: interval(v) for k, v in logs(run, over, slot).items()} for run in runs]
    common = [k for k in jobs[0] if all(k in j for j in jobs)]
    return {k: (span([j[k] for j in jobs]), [j[k] for j in jobs]) for k in common}


def against(runs, lib):
    """braced against another library: `compare` without the means of a library that cannot do all of the documents."""
    documents = {(case["op"], case["document"]) for case in runs[0]["cases"]}
    lacking = {op for op, doc in documents if any((case["op"], case["document"]) == (op, doc) and lib not in case["ns"]
                                                  for run in runs for case in run["cases"] if doc in REAL)}
    return {(op, k): v for (op, k), v in compare(runs, lib, CANDIDATE).items() if k not in MEANS or k == "real" and op not in lacking}


def measured(results, kind="all"):
    """The operations to list. That with NumPy objects has documents of its own, none of the real ones,
    and is left out of a run without NumPy."""
    return [op for op in OPS if op != "numpy" or any((op, kind) in r for r in results)]


def documents(results):
    """Without the geometric means."""
    return {k: v for k, v in results.items() if k[1] not in MEANS}


# --------------------------------------------------------------------------
# can the numbers be trusted?
# --------------------------------------------------------------------------

DAGGER = " †"
NO_CONTROL = "no control"
HARNESS = ("† The case is so short that the loop of the benchmark and the call itself are a noticeable part of it: more than 5 % "
           "of the time, or more than the difference between the libraries. Both are in the times of both libraries, so "
           "the real ratio is further from 1.")


def harness_matters(run, over, slot, op, doc, ratio):
    """Whether an empty loop takes more than 5 % of the faster one's time, or longer than the
    difference that `ratio` reports."""
    empty = statistics.median(run["overhead_ns"])
    for case in run["cases"]:
        if (case["op"], case["document"]) == (op, doc) and {over, slot} <= case["ns"].keys():
            a, b = (statistics.median(t for p in case["ns"][s] for t in p) for s in (over, slot))
            return empty > 0.05 * min(a, b) or ratio.verdict != SAME and empty > abs(a - b)
    return False


def controls(run):
    """{library: {case: [one value per process]}} of each library against itself"""
    return {lib: logs(run, lib, lib + CONTROL) for lib in (BASELINE, CANDIDATE) if lib + CONTROL in run["libs"]}


def problems(runs):
    """Reasons not to believe these jobs. A library that is faster than itself over a whole operation means that
    something else was measured. Several jobs have to agree on that, as on every other result. For a single one the
    level is 99.9 %, because it has six of these means."""
    out = []
    for lib in (BASELINE, CANDIDATE):
        for op in OPS:
            measured = [run for run in runs if any(case["op"] == op and lib in case["ns"] for case in run["cases"])]
            each = [controls(run).get(lib, {}).get((op, "all")) for run in measured]
            if None in each:
                out.append(f"{NO_CONTROL} for {lib}, {OPS[op]}")
            elif each:
                r = span([interval(v, T95 if len(each) > 1 else T999) for v in each])
                if r.verdict != SAME:
                    out.append(f"{lib} against itself, {OPS[op]}, {MEANS['all']}: {r}")
    return out


def noise(runs):
    """The controls of all jobs, and the variation of the ratio at each level as a standard deviation."""
    singles = [interval(v) for run in runs for cases in controls(run).values() for (_, doc), v in cases.items() if doc not in MEANS]
    half = [(r.high / r.low) ** 0.5 - 1 for r in singles]
    ratios = [logs(run, BASELINE, CANDIDATE) for run in runs]
    keys = [k for k in ratios[0] if k[1] not in MEANS and all(k in r for r in ratios)]

    def typical(values):
        return statistics.median(values) if values else None
    return {
        "means": {lib: [span([interval(controls(run)[lib][op, "all"]) for run in runs]) for op in OPS
                        if all((op, "all") in controls(run).get(lib, ()) for run in runs)] for lib in (BASELINE, CANDIDATE)},
        "typical": typical(half) or 0, "largest": max(half, default=0),
        "outside": sum(r.verdict != SAME for r in singles), "controls": len(singles),
        "rounds": typical([statistics.stdev(p) for run in runs for case in run["cases"] if {BASELINE, CANDIDATE} <= case["ns"].keys()
                           for p in rounds(case, BASELINE, CANDIDATE) if len(p) > 1]),
        "processes": typical([statistics.stdev(v) for r in ratios for k, v in r.items() if k in keys]),
        "jobs": typical([statistics.stdev(statistics.fmean(r[k]) for r in ratios) for k in keys]) if len(runs) > 1 else None,
    }


def others(run):
    """For the output of bench.py: braced against all the others in one table for each operation."""
    libs = [lib for lib in TITLES if lib in run["libs"]]
    if CANDIDATE not in run["libs"] or not set(libs) & OTHERS.keys():
        return []
    results = {lib: against([run], lib) for lib in libs}
    lines = [f"# {lib} is not installed" for lib in run["absent"]]
    lines += [f"# not measured: {' '.join(f)}" for f in run["unable"]]
    for op in dict.fromkeys(op for lib, r in results.items() if lib in OTHERS for op, _ in r):
        lines += ["", f"braced: how many times as fast as each library, {OPS[op]}", f"{'':<20}" + "".join(f"{lib:>15}" for lib in libs)]
        for doc in dict.fromkeys(doc for r in results.values() for o, doc in r if o == op):
            cells = [results[lib].get((op, doc)) for lib in libs]
            lines.append(f"{MEANS.get(doc, doc):<20}" + "".join(f"{f'{MARK[c[0].verdict]} {c[0].value:.2f}' if c else 'missing':>15}" for c in cells))
    return lines + ["", LEGEND]


def report(run):
    """The output of bench.py."""
    lines = [f"# CPython {run['python']}, {run['system']} {run['machine']}, {run['processor'] or 'processor unknown'}",
             "# " + ", ".join(f"{slot} {v['version']}" for slot, v in run["libs"].items() if CONTROL not in slot),
             f"# {run['processes']} processes, {run['rounds']} rounds in each; in brackets: 95 % confidence interval"]
    lines += [f"!! WRONG RESULT {' '.join(f)}" for f in run["failures"]]
    lines += [f"!! DO NOT USE THIS RUN: {p}" for p in problems([run]) if not p.startswith(NO_CONTROL)]
    pairs = [(OLD, CANDIDATE)] * (OLD in run["libs"])
    pairs += [(BASELINE, slot) for slot in run["libs"] if slot != BASELINE and CONTROL not in slot
              and (slot not in OTHERS or CANDIDATE not in run["libs"])]      # `others` compares them with braced
    pairs += [(lib, lib + CONTROL) for lib in controls(run)]
    times = {(c["op"], c["document"]): {slot: statistics.median(t for p in v for t in p) for slot, v in c["ns"].items()}
             for c in run["cases"]}
    for over, slot in pairs:
        results = {k: r for k, (r, _) in compare([run], over, slot).items()}
        lines += ["", f"{slot}: how many times as fast as {over}",
                  f"{'':<12}{'document':<30}{over + ' us':>14}{'us':>12}   ratio"]
        for op in OPS:
            for (_, doc), r in ((k, r) for k, r in results.items() if k[0] == op):
                t = times.get((op, doc))
                lines.append(f"{op:<12}{MEANS.get(doc, doc):<30}" + (f"{t[over] / 1e3:>14.2f}{t[slot] / 1e3:>12.2f}" if t else " " * 26)
                             + f"   {r}  {r.verdict}" + DAGGER * harness_matters(run, over, slot, op, doc, r))
        single = documents(results)
        names = {v: [f"{op} {doc}" for (op, doc), r in single.items() if r.verdict == v] for v in (FASTER, SLOWER, SAME)}
        lines.append("; ".join(f"{v}: {len(n)}" + (f" ({', '.join(n)})" if n and v == SLOWER else "") for v, n in names.items())
                     + f". By chance alone, about {len(single) * 0.05:.1f} of {len(single)} equal cases would get a verdict.")
    lines += others(run)
    if any(DAGGER in line for line in lines):
        lines += ["", HARNESS]
    return "\n".join(lines)
