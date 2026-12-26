#!/usr/bin/env python
"""Compares JSON libraries, or two builds of braced, on `loads` and `dumps`.

    python bench/bench.py                              # braced against orjson
    python bench/bench.py --base ../main/src           # and against another build of braced
    python bench/bench.py --libs orjson,braced,json --ops loads --filter twitter --json build/run.json

This process prepares the documents and starts the processes that measure, one after the other. The
first of them checks every library against Python's `json` and finds out how many calls a batch
needs. Each of the others measures all cases and gives one value per case; the error bars come from
the differences between these processes. docs/benchmarks.md explains the method, stats.py computes.

Every library runs in a slot of its own, as a copy of its files that is loaded separately. orjson and
braced have a second slot each, the control: a library measured against itself must come out as 1.

Needs the documents that tools/fetch_test_data.py downloads.
"""

from __future__ import annotations

import argparse
import gc
import importlib
import importlib.util
import json
import os
import platform
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")

BASELINE = "orjson"
CANDIDATE = "braced"
OLD = "base"                # the slot of --base
CONTROL = " (control)"
OPS = ("loads", "dumps", "dumps_fresh", "numpy")
# Time of a batch of the fastest library, in ns; the others make the same number of calls. Building
# the objects for `dumps_fresh` takes many times longer than the batch itself.
BATCH_NS = {"loads": 10_000_000, "dumps": 10_000_000, "dumps_fresh": 4_000_000, "numpy": 10_000_000}
PROCESSES = 12
ROUNDS = 5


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
    out["short_rows"] = [[r.randrange(0, 1000) for _ in range(r.randrange(1, 4))] for _ in range(20_000)]
    return out


def load_fixtures():
    fx = {}
    for name in ("twitter.json", "github.json", "citm_catalog.json", "canada.json"):
        raw = _real(name)
        fx[name[:-5]] = (raw, json.loads(raw))
    for name, obj in _synthetic().items():
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        if name.startswith(("str_", "small_dicts", "tiny")):
            fx[name] = (raw, obj)
    r = random.Random(7)
    texts = {}
    for name, sentence in {
            "german": "Die Züge fahren über die Brücke, aber größere Verspätungen sind für heute nicht gemeldet",
            "spanish": "El próximo tren saldrá a las nueve de la mañana desde la estación del norte",
            "turkish": "Bugün hava çok güzel, öğleden sonra şehirde yürüyüş yapacağız",
            "czech": "Příliš žluťoučký kůň úpěl ďábelské ódy",
            "russian": "Сегодня хорошая погода, и мы пойдём гулять в парк после обеда",
            "greek": "Σήμερα ο καιρός είναι καλός και θα πάμε βόλτα στο πάρκο",
            "hebrew": "היום מזג האוויר נעים ונלך לטייל בפארק אחרי הצהריים",
            "vietnamese": "Hôm nay thời tiết đẹp, chúng tôi sẽ đi dạo trong công viên",
            "hindi": "आज मौसम अच्छा है और हम पार्क में घूमने जाएंगे",
            "chinese": "今天天气很好，我们下午去公园散步，然后回家吃饭。",
            "chinese_ascii": "我在 GitHub 上看到了 Python 3.15 的新版本，速度很快",
            "japanese": "今日は天気がいいので、午後は公園へ散歩に行きます。",
            "korean": "오늘은 날씨가 좋아서 오후에 공원으로 산책하러 갑니다",
            "emoji_end": "Heute ist schönes Wetter, wir gehen in den Park 🌳☀️😀",
            "quotes": "She said “we’ll be there at nine” – and then they weren’t"}.items():
        texts[f"s_{name}"] = [sentence + str(i % 10) for i in range(3000)]
    for name, phrase in {"french": "naïve café", "greek": "Ελληνικά κείμενο", "russian": "русский текст", "japanese": "日本語のテキスト",
                         "korean": "한국어 텍스트", "arabic": "العربية", "emoji_mix": "emoji 🚀🔥 mix", "polish": "żółć gęślą jaźń",
                         "ascii_emoji_end": "see you tomorrow at the station 👍", "ascii_one_accent": "The café opens at nine in the morning"}.items():
        for times in (1, 3):
            texts[f"t_{name}_x{times}"] = [phrase * times + str(i % 10) for i in range(5000)]
    for name, letters in {"latin1": "éàüöñçßøåæ", "latin1_ascii": "éabcdefgh", "cyrillic": "абвгдежзик", "cyrillic_words": "абвгде ",
                          "cjk": "日本語漢字中文字符", "cjk_ascii": "日本語漢字中文字符ab", "ascii_cjk": "日abcdefgh ", "emoji": "😀😁😂🤣😃", "emoji_ascii": "😀abcdefgh "}.items():
        for n in (4, 12, 24, 40, 200):
            texts[f"r_{name}_{n}"] = ["".join(r.choice(letters) for _ in range(n)) for _ in range(5000 if n < 200 else 1500)]
    for name, obj in texts.items():
        fx[name] = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), obj)
    return fx


def load_arrays(only):
    """{name: object} of numpy_cases.py, for the operation `numpy`"""
    import numpy_cases
    return {name: obj for name, obj in numpy_cases.load().items() if only in name}


# --------------------------------------------------------------------------
# the machine
# --------------------------------------------------------------------------

# Parts of the instruction set that JSON libraries use or that tell processors apart.
FLAGS = ("sse4_2", "avx", "avx2", "bmi2", "avx512f", "avx512bw", "avx512vl", "avx512_vbmi", "avx512_vbmi2",
         "erms", "fsrm", "asimd", "asimddp", "sve", "sve2", "FEAT_DotProd", "FEAT_SHA3", "FEAT_SVE", "FEAT_SME")
# The numbers of those that Windows tells, from winnt.h (PF_SSE4_2_INSTRUCTIONS_AVAILABLE and so on)
WINDOWS_FLAGS = {"sse4_2": 38, "avx": 39, "avx2": 40, "avx512f": 41, "erms": 42, "asimd": 19, "asimddp": 43, "sve": 46, "sve2": 47}


def _output(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}).stdout
    except OSError:
        return ""


def processor():
    """Its name, because CI runs on whatever machine is free. "" if unknown."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            return ""
    if sys.platform == "darwin":
        return _output("sysctl", "-n", "machdep.cpu.brand_string").strip()
    found = re.search(r"Model name:\s*(.+)", _output("lscpu"))
    return found[1].strip() if found else ""


def processor_flags():
    """Those of FLAGS that this processor has. Windows does not tell all of them."""
    if sys.platform == "win32":
        import ctypes
        have = {f for f, number in WINDOWS_FLAGS.items() if ctypes.windll.kernel32.IsProcessorFeaturePresent(number)}
    elif sys.platform == "darwin":
        # "hw.optional.arm.FEAT_SVE: 1" on Arm, one line with all names in capitals on Intel
        text = _output("sysctl", "hw.optional", "machdep.cpu.features", "machdep.cpu.leaf7_features")
        have = {m.lower() for m in re.findall(r"(\w+): 1$", text, re.M)}
        for line in re.findall(r"machdep\.cpu\.\w+: (.+)", text):
            have |= {w.lower().replace(".", "_").replace("avx1_0", "avx") for w in line.split()}
    else:
        found = re.search(r"Flags:\s*(.+)", _output("lscpu"))
        have = set(found[1].lower().split()) if found else set()
    return [f for f in FLAGS if f.lower() in have]


def machine():
    """What it takes to interpret the results later."""
    env = os.environ
    return {
        "python": platform.python_version(), "machine": platform.machine(), "system": platform.system(),
        "processor": processor(), "flags": processor_flags(), "cores": os.cpu_count(),
        # set on GitHub's machines
        "runner": " ".join(filter(None, (env.get("ImageOS"), env.get("ImageVersion")))), "commit": env.get("GITHUB_SHA", ""),
    }


# --------------------------------------------------------------------------
# libraries
# --------------------------------------------------------------------------

def place(source, package, target):
    """Puts a copy of the package into the directory `target`. `source` is a wheel, a directory that
    contains the package, or None for the one that is installed."""
    if source and os.path.isfile(source):
        with zipfile.ZipFile(source) as wheel:
            wheel.extractall(target)
        return
    if source is None:
        spec = importlib.util.find_spec(package)
        if spec is None:
            raise FileNotFoundError(f"no module named {package}")
        folder = os.path.dirname(spec.origin)
    else:
        folder = os.path.join(source, package)
    shutil.copytree(folder, os.path.join(target, package), ignore=shutil.ignore_patterns("__pycache__"))


def slots(names, base, controls, work):
    """{slot: [package, directory or None]}, in the order of the output."""
    out = {}
    for name in names:
        name, _, source = name.partition("=")
        if name in ("json", "pydantic_core"):
            out[name] = [name, None]
            continue
        package = CANDIDATE if name == "braced_c" else name
        for slot, files in ((name, source or None), (OLD, base)) if name == CANDIDATE and base else ((name, source or None),):
            copies = [slot] + [slot + CONTROL] * (controls and slot in (BASELINE, CANDIDATE))
            for copy in copies:
                target = os.path.join(work, "slot%d" % len(out))
                try:
                    place(files, package, target)
                except FileNotFoundError as e:
                    sys.exit(f"{copy}: {e}")
                out[copy] = [package, target]
    return out


def load(slot, package, folder):
    """(loads, dumps, version, fast objects, OPT_SERIALIZE_NUMPY or None) of one slot.

    Two slots can have the same package, so each is imported without the modules of the others."""
    if package == "json":
        return json.loads, _json_dumps, platform.python_version(), None, None
    if folder is None:
        m = importlib.import_module(package)
        return m.from_json, m.to_json, m.__version__, None, None      # pydantic_core

    def mine():
        return [k for k in sys.modules if k.partition(".")[0] == package]
    others = {k: sys.modules.pop(k) for k in mine()}
    sys.path.insert(0, folder)
    try:
        importlib.invalidate_caches()
        m = importlib.import_module(package)
        if not m.__file__.startswith(folder):
            raise ImportError(f"{slot}: {m.__file__} is not in {folder}")
        core = sys.modules.get(package + "._braced")
    finally:
        sys.path.remove(folder)
        for k in mine():
            _KEEP.append(sys.modules.pop(k))
        sys.modules.update(others)
    if slot == "braced_c":      # only `make build` includes the C dumps
        m = core
    option = None if slot == "braced_c" else getattr(m, "OPT_SERIALIZE_NUMPY", None)
    return m.loads, m.dumps, m.__version__, list(core.fast_objects) if core else None, option


_KEEP = []      # modules of all slots; a module that goes away clears its state


def _json_dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


# --------------------------------------------------------------------------
# measurement, in processes of its own
# --------------------------------------------------------------------------

# Compiled once for each slot: CPython keeps what it learns about a call in the code object, and the
# libraries' functions do not all have the same calling convention.
TIMER = """
def repeat(fn, arg, n):
    calls = range(n)
    start = clock()
    for _ in calls:
        fn(arg)
    return clock() - start

def repeat_with(fn, arg, n, option):
    calls = range(n)
    start = clock()
    for _ in calls:
        fn(arg, option=option)
    return clock() - start

def each(fn, args):
    start = clock()
    for arg in args:
        fn(arg)
    return clock() - start
"""


class Slot:
    def __init__(self, name, package, folder):
        self.name = name
        self.loads, self.dumps, self.version, self.fast_objects, self.numpy = load(name, package, folder)
        scope = {"clock": time.perf_counter_ns}
        exec(compile(TIMER, f"<timer of {name}>", "exec"), scope)
        self.repeat, self.repeat_with, self.each = scope["repeat"], scope["repeat_with"], scope["each"]

    def can(self, op):
        return op != "numpy" or self.numpy is not None

    def prepare(self, op, raw, shared=None):
        """`raw`: the document. `shared`: the objects, if all libraries use the same ones."""
        self.raw = raw
        self.arg = raw if op == "loads" else shared if shared is not None or op != "dumps" else json.loads(raw)

    def batch(self, op, n):
        """Time of n calls, in ns. The collector runs before, and is on during the calls as in a
        normal program."""
        if op == "dumps_fresh":
            gc.disable()        # saves time; the full collection leaves the same state
            args = [json.loads(self.raw) for _ in range(n)]
            gc.enable()
            gc.collect()
            return self.each(self.dumps, args)
        gc.collect()
        if op == "numpy":
            return self.repeat_with(self.dumps, self.arg, n, self.numpy)
        return self.repeat(self.loads if op == "loads" else self.dumps, self.arg, n)


def names(config, op):
    """What the operation is measured with."""
    return config["arrays"] if op == "numpy" else config["documents"]


def calibrate(slot, op, raw, limit):
    """Time of one call, in ns, roughly."""
    n = 1
    while slot.batch(op, n) < BATCH_NS[op] / 4 and n < limit:
        n = min(limit, n * 4)
    return max(1, statistics.median(slot.batch(op, n) for _ in range(3))) / n


def overhead():
    """Time of the loop and of calling a function that does nothing, in ns per call."""
    timer = Slot("overhead", "json", None)
    return min(timer.repeat(callable, None, 100_000) for _ in range(5)) / 100_000


def check(slot, op, raw, array=None, want=None):
    """What is wrong with the results of the library, compared with Python's json, or None. For arrays,
    which Python's json does not know, `want` is the output of the baseline."""
    try:
        if op == "numpy":
            return None if slot.dumps(array, option=slot.numpy) == want else f"result differs from {BASELINE}"
        obj = json.loads(raw)
        if op == "loads":
            return None if slot.loads(raw) == obj else "result differs from json"
        return None if json.loads(slot.dumps(obj)) == obj else "output does not round-trip"
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"


def first_child(config, documents, arrays):
    """Checks the libraries and calibrates."""
    libs = [Slot(name, *where) for name, where in config["slots"].items()]
    failures, calls, sizes = [], {}, {}
    for op in config["ops"]:
        able = [s for s in libs if s.can(op)]
        for doc in names(config, op):
            raw, array, want = documents.get(doc), arrays.get(doc), None
            if op == "numpy":
                baseline = next(s for s in able if s.name == BASELINE)
                want = baseline.dumps(array, option=baseline.numpy)
                sizes[doc] = len(want)
            wrong = {s.name: why for s in able if (why := check(s, op, raw, array, want))}
            failures += [[name, op, doc, why] for name, why in wrong.items()]
            # Fresh objects are all alive at the same time.
            limit = max(1, min(20_000, (48 << 20) // len(raw))) if op == "dumps_fresh" else 1 << 30
            times = []
            for s in able:
                if s.name not in wrong and not s.name.endswith(CONTROL):
                    s.prepare(op, raw, array)
                    times.append(calibrate(s, op, raw, limit))
            if times:
                calls[f"{op}/{doc}"] = max(1, min(limit, round(BATCH_NS[op] / min(times))))
    return {"failures": failures, "calls": calls, "sizes": sizes,
            "libs": {s.name: {"version": s.version, "fast_objects": s.fast_objects} for s in libs}}


def measuring_child(config, documents, arrays, number):
    """{"op/document": {slot: [ns per call, for each round]}}"""
    rng = random.Random(f"{config['seed']}/{number}")
    # Which library comes first, in memory and in time, is random everywhere.
    libs = [Slot(name, *where) for name, where in rng.sample(list(config["slots"].items()), len(config["slots"]))]
    wrong = {tuple(f[:3]) for f in config["failures"]}
    cases = [(op, doc) for op in config["ops"] for doc in names(config, op) if f"{op}/{doc}" in config["calls"]]
    out = {}
    # What an earlier case leaves behind, for example in the caches for keys, differs as well.
    for op, doc in rng.sample(cases, len(cases)):
        n = config["calls"][f"{op}/{doc}"]
        mine = [s for s in libs if s.can(op) and (s.name, op, doc) not in wrong]
        raw = documents.get(doc)
        rng.shuffle(mine)
        # Where objects are in memory matters more than most changes to the code. The first copy fills
        # the gaps that earlier cases left, so that those after it are laid out alike.
        shared, filler = json.loads(raw) if op == "dumps" else arrays.get(doc), None
        if op == "dumps" and (not raw.isascii() or b"\\u" in raw):
            # orjson stores UTF-8 in strings that are not ASCII, and what comes after it must not find that.
            shared, filler = None, shared
        for s in mine:
            s.prepare(op, raw, shared)
        samples = {s.name: [] for s in mine}
        for i in range(-1, config["rounds"]):       # round -1 is for warming up
            rng.shuffle(mine)
            for s in mine:
                t = s.batch(op, n)
                if i >= 0:
                    samples[s.name].append(float(f"{t / n:.5g}"))
        out[f"{op}/{doc}"] = samples
        shared = filler = None
        for s in mine:
            s.arg = s.raw = None
    return {"ns": out, "overhead": round(overhead(), 1)}


def child(config_file, number, out):
    with open(config_file, encoding="utf-8") as f:
        config = json.load(f)
    documents = {}
    for i, doc in enumerate(config["documents"]):
        with open(os.path.join(os.path.dirname(config_file), f"document{i}"), "rb") as f:
            documents[doc] = f.read()
    arrays = load_arrays(config["filter"]) if config["arrays"] else {}
    result = measuring_child(config, documents, arrays, number) if number else first_child(config, documents, arrays)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f)


# --------------------------------------------------------------------------
# the process that starts the others
# --------------------------------------------------------------------------

def run(args, ops, work):
    documents = {k: raw for k, (raw, _) in load_fixtures().items() if args.filter in k}
    arrays = []
    if "numpy" in ops:
        try:
            arrays = list(load_arrays(args.filter))
        except ImportError as e:
            print(f"# without the operation numpy: {e}", file=sys.stderr)
    ops = [op for op in ops if (arrays if op == "numpy" else documents)]
    if not ops:
        sys.exit(f"no document has {args.filter!r} in its name")
    for i, raw in enumerate(documents.values()):
        with open(os.path.join(work, f"document{i}"), "wb") as f:
            f.write(raw)
    config = {"slots": slots(args.libs.split(","), args.base, not args.no_control, work),
              "documents": list(documents), "arrays": arrays, "filter": args.filter, "ops": ops, "rounds": args.rounds,
              # A new one for each run. With the same orders in every job, the jobs would repeat each other's bias.
              "seed": args.seed if args.seed is not None else random.SystemRandom().getrandbits(32)}
    config_file, out = os.path.join(work, "config.json"), os.path.join(work, "out.json")

    def start(number):
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump(config, f)
        # Text is hashed differently in each process, as it is in normal use.
        env = {k: v for k, v in os.environ.items() if k != "PYTHONHASHSEED"}
        subprocess.run([sys.executable, os.path.abspath(__file__), "--child", config_file, str(number), out], env=env, check=True)
        with open(out, encoding="utf-8") as f:
            return json.load(f)

    config.update(start(0))
    parts = []
    for i in range(args.processes):
        print(f"\r# process {i + 1} of {args.processes}", end="", file=sys.stderr, flush=True)
        parts.append(start(i + 1))
    print("\r" + " " * 30 + "\r", end="", file=sys.stderr)
    return {
        **machine(), "processes": args.processes, "rounds": args.rounds, "seed": config["seed"],
        "libs": config["libs"], "failures": config["failures"], "overhead_ns": [p["overhead"] for p in parts],
        "numpy": sys.modules["numpy"].__version__ if arrays else None,
        "bytes": {**{k: len(raw) for k, raw in documents.items()}, **config["sizes"]},
        # One list per process. A slot that failed has none.
        "cases": [{"op": op, "document": doc, "calls": config["calls"][f"{op}/{doc}"],
                   "ns": {s: [p["ns"][f"{op}/{doc}"][s] for p in parts] for s in config["slots"]
                          if s in parts[0]["ns"][f"{op}/{doc}"]}}
                  for op in ops for doc in names(config, op) if f"{op}/{doc}" in config["calls"]],
    }


def main():
    if sys.argv[1:2] == ["--child"]:
        return child(sys.argv[2], int(sys.argv[3]), sys.argv[4])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--libs", default=f"{BASELINE},{CANDIDATE}",
                    help="names of libraries; NAME=PATH takes it from a wheel or a directory instead of the installed one")
    ap.add_argument("--base", metavar="PATH", help="another build of braced to compare with: a wheel, or a directory with the package")
    ap.add_argument("--ops", default="loads")
    ap.add_argument("--filter", default="", help="only documents with this text in their name")
    ap.add_argument("--processes", type=int, default=PROCESSES)
    ap.add_argument("--rounds", type=int, default=ROUNDS, help="batches of each library in one process")
    ap.add_argument("--seed", type=int, help="repeats the random orders of a run; by default each run has its own")
    ap.add_argument("--no-control", action="store_true", help="do not measure the libraries against themselves")
    ap.add_argument("--json", metavar="FILE", help="write all measurements to this file")
    args = ap.parse_args()
    ops = args.ops.split(",")
    if set(ops) - set(OPS):
        ap.error(f"--ops must be some of {','.join(OPS)}")
    names = [n.partition("=")[0] for n in args.libs.split(",")]
    if BASELINE not in names or args.base and CANDIDATE not in names:
        ap.error(f"--libs must contain {BASELINE}, and {CANDIDATE} for --base")
    if args.processes < 2:
        ap.error("an error bar needs at least 2 processes")

    work = tempfile.mkdtemp(prefix="braced-bench-")
    try:
        result = run(args, ops, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, separators=(",", ":"))
    import stats
    print(stats.report(result))
    # A base build may lack what the new documents need.
    return 1 if any(f[0] != OLD for f in result["failures"]) else 0


if __name__ == "__main__":
    sys.exit(main())
