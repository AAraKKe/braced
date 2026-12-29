"""What the fuzzing suites share: child processes, the call interface of a library, comparison of
results, and the summary.

A suite is a script with two roles. The parent hands out ranges of case numbers, and starts itself
again with `--worker` for each range. Only these children import the library under test, so a crash
ends a child and not the run. Every case follows from the seed and its number.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import enum
import importlib
import importlib.util
import json
import math
import mmap
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FINDINGS = PROJECT_ROOT / "build" / "fuzz-findings"
ASAN_LIB = PROJECT_ROOT / "build" / "asan" / "lib"

# Signals that mean a crash. Their numbers differ between systems, and not every system has all.
FATAL = {getattr(signal, name) for name in
         ("SIGILL", "SIGTRAP", "SIGABRT", "SIGEMT", "SIGFPE", "SIGBUS", "SIGSEGV", "SIGSYS") if hasattr(signal, name)}

# The options that the adapter for the standard library understands, with numbers of its own.
JSON_APPEND_NEWLINE, JSON_INDENT_2, JSON_SORT_KEYS = 1, 2, 4


# ---------------------------------------------------------------------------
# Child processes
# ---------------------------------------------------------------------------


def classify_exit(returncode: int, stderr: str, timed_out: bool = False) -> tuple[str, str]:
    """(status, label) of a child; status is 'ok', 'crash', 'hang' or 'error'."""
    if timed_out:
        return "hang", "TIMEOUT"
    if "AddressSanitizer" in stderr:
        return "crash", "ASan"
    if "UndefinedBehaviorSanitizer" in stderr or "runtime error:" in stderr:
        return "crash", "UBSan"
    if returncode >= 0x80000000 or returncode == 0x40000015:  # Windows; the latter from abort()
        return "crash", f"exception {returncode:#x}"
    # A signal handler may have turned the signal into an exit status.
    if returncode < 0 or returncode in FATAL:
        try:
            return "crash", signal.Signals(abs(returncode)).name
        except ValueError:
            return "crash", f"signal {abs(returncode)}"
    if returncode:
        return "error", f"exit status {returncode}"
    return "ok", "OK"


def _sanitizer_runtime() -> dict[str, str]:
    """The variable that loads the sanitizer before Python, which itself is built without one."""
    if sys.platform == "darwin":
        found = subprocess.run(["clang", "-print-file-name=libclang_rt.asan_osx_dynamic.dylib"],
                               stdout=subprocess.PIPE, text=True).stdout.split()
        name, missing = "DYLD_INSERT_LIBRARIES", "clang has no libclang_rt.asan_osx_dynamic.dylib"
    else:
        module = next(iter(sorted((ASAN_LIB / "braced").glob("_braced*.so"))), None)
        linked = subprocess.run(["ldd", str(module)], stdout=subprocess.PIPE, text=True).stdout if module else ""
        found = re.findall(r"/\S*lib(?:a|ub)san\S*", linked)
        name, missing = "LD_PRELOAD", "the module is not linked to libasan; build it with GCC"
    if not found or not os.path.exists(found[0]):
        raise SystemExit(f"--asan: {missing}")
    return {name: " ".join(found)}


def child_env(asan: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    # A fault handler would print to stderr, or replace what a signal does.
    env.pop("PYTHONDEVMODE", None)
    env.pop("PYTHONFAULTHANDLER", None)
    paths = [str(PROJECT_ROOT)]
    if asan:
        if not (ASAN_LIB / "braced").is_dir():
            raise SystemExit(f"--asan: no build in {ASAN_LIB}, run `make asan`")
        paths.insert(0, str(ASAN_LIB))
        env.update(_sanitizer_runtime(), PYTHONMALLOC="malloc", UBSAN_OPTIONS="halt_on_error=1",
                   ASAN_OPTIONS="detect_leaks=0:abort_on_error=0:allocator_may_return_null=1:"
                                "detect_stack_use_after_return=0:full_address_space=1"
                                + ("" if sys.maxsize > 2**32 else ":quarantine_size_mb=64"))  # see Makefile
        env.setdefault("BRACED_DUMPS", "c")  # this build has no Rust module
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    spec = importlib.util.find_spec("braced")  # does not import it
    if not asan and (spec is None or spec.origin is None):
        paths.append(str(PROJECT_ROOT / "src"))  # where `make build` puts it
    env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


def _run(argv: list[str], env: dict[str, str], timeout_s: float) -> tuple[str, str, str, str]:
    """(status, label, end of stdout, end of stderr)"""
    proc = subprocess.Popen([sys.executable, *argv], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                            text=True, errors="replace")
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        out, err = proc.communicate()
    status, label = classify_exit(proc.returncode, err, timed_out)
    return status, label, out[-4000:], err[-1500:]


@dataclass(frozen=True)
class Target:
    """What is tested, and how its children are started."""

    lib: str
    ref: str | None
    env: dict[str, str]
    options: tuple[int, ...]  # the OPT_* values of `lib`
    where: str

    @classmethod
    def find(cls, lib: str, ref: str | None = None, asan: bool = False) -> Target:
        """Ask a child what it imports. Exits if it cannot."""
        env = child_env(asan)
        seen = []
        for name in [lib, ref] if ref else [lib]:
            code = ("import json\nfrom verify._harness import LibAdapter\n"
                    f"lib = LibAdapter({name!r})\n"
                    "print(json.dumps([list(lib.options.values()), f'{lib.name} {lib.version} in {lib.file}']))\n")
            status, label, out, err = _run(["-c", code], env, 60)
            if status != "ok":
                raise SystemExit(f"cannot import {name} ({label}). For braced, run `make build` first.\n{err}")
            seen.append(json.loads(out.splitlines()[-1]))
        return cls(lib, ref, env, tuple(seen[0][0]), ", compared with ".join(s[1] for s in seen))

    def run_code(self, code: str, timeout_s: float = 10.0) -> tuple[str, str, str, str]:
        return _run(["-c", code], self.env, timeout_s)


class CaseTracker:
    """A small shared file in which a child notes the case it is about to run: the case number,
    and a tag of up to 52 bytes. It can be read after the child has crashed."""

    SIZE = 64

    def __init__(self, path: str, create: bool = False) -> None:
        if create:
            Path(path).write_bytes(bytes(self.SIZE))
        with open(path, "r+b") as f:
            self._mm = mmap.mmap(f.fileno(), self.SIZE)
        if create:
            self.mark(-1, "")

    def mark(self, case_id: int, tag: str) -> None:
        raw = tag.encode("utf-8", errors="replace")[:52]
        struct.pack_into("<qI", self._mm, 0, case_id, len(raw))
        self._mm[12 : 12 + len(raw)] = raw

    def read(self) -> tuple[int, str]:
        case_id, length = struct.unpack_from("<qI", self._mm, 0)
        return case_id, self._mm[12 : 12 + min(length, 52)].decode("utf-8", errors="replace")

    def close(self) -> None:
        self._mm.close()


# ---------------------------------------------------------------------------
# The child's side
# ---------------------------------------------------------------------------


class LibAdapter:
    """One interface for the standard library's `json` and for modules with that of orjson.
    Creating it imports the library, so this happens in children only."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.is_stdlib = name == "json"
        self._mod = importlib.import_module(name)
        self.file = os.path.dirname(getattr(self._mod, "__file__", None) or "?")
        self.Fragment: Any = getattr(self._mod, "Fragment", None)
        if self.is_stdlib:
            self.version = sys.version.split()[0]
            self.options = {"OPT_APPEND_NEWLINE": JSON_APPEND_NEWLINE, "OPT_INDENT_2": JSON_INDENT_2,
                            "OPT_SORT_KEYS": JSON_SORT_KEYS}
        else:
            self.version = getattr(self._mod, "__version__", "?")
            self.options = {name: value for name, value in sorted(vars(self._mod).items())
                            if name.startswith("OPT_")}

    def opt(self, name: str) -> int:
        return self.options.get(name, 0)

    def dumps(self, obj: Any, default: Any = None, option: int = 0) -> bytes:
        if not self.is_stdlib:
            return self._mod.dumps(obj, default=default, option=option)
        indent = 2 if option & JSON_INDENT_2 else None
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ": " if indent else ":"), indent=indent,
                          sort_keys=bool(option & JSON_SORT_KEYS), default=default, allow_nan=False)
        return text.encode("utf-8") + (b"\n" if option & JSON_APPEND_NEWLINE else b"")

    def loads(self, data: Any) -> Any:
        return self._mod.loads(data)


class Worker:
    """The range of cases one child runs, and its report to the parent."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.seed = args.seed
        self.lib = LibAdapter(args.lib)
        self.ref = LibAdapter(args.ref) if args.ref else None
        self._range = range(args.start_case, args.start_case + args.batch_size)
        self._deadline = time.monotonic() + args.batch_seconds if args.batch_seconds > 0 else math.inf
        self._tracker = CaseTracker(args.tracker_file) if args.tracker_file else None
        self._report = open(args.report_file, "a", encoding="utf-8") if args.report_file else sys.stdout
        self._case = -1
        self.accepted = 0  # cases in which the library returned a result
        self.compared = 0  # cases in which the reference was asked as well

    def cases(self) -> Iterator[int]:
        done = 0
        for self._case in self._range:
            if time.monotonic() >= self._deadline:
                break
            self.mark("")
            yield self._case
            done += 1
        self._emit(type="summary", done=done, accepted=self.accepted, compared=self.compared)

    def mark(self, tag: str) -> None:
        if self._tracker:
            self._tracker.mark(self._case, tag)

    def report(self, category: str, reason: str, detail: str) -> None:
        self._emit(type="oracle", case_id=self._case, category=category, reason=reason, detail=detail[:1000])

    def _emit(self, **record: Any) -> None:
        self._report.write(json.dumps(record) + "\n")
        self._report.flush()


# ---------------------------------------------------------------------------
# The parent's side
# ---------------------------------------------------------------------------


@dataclass
class Finding:
    suite: str
    kind: str  # 'crash', 'hang', 'error', or 'oracle' for a wrong result
    reason: str
    category: str
    case_id: int
    start_case: int  # where the child that found it began
    seed: int
    elapsed_s: float
    detail: str = ""
    shows: str = "alone"  # see confirm()
    repro_path: str = ""
    summary: str = ""

    @property
    def file_name(self) -> str:
        name = re.sub(r"[^a-zA-Z0-9]+", "_", f"{self.suite}_{self.category[:40]}_{self.reason}").strip("_")
        return f"{name}_c{self.case_id}.py"

    def header(self, lib: str) -> str:
        detail = ascii(self.detail[:200])[1:-1].replace("\\", "\\\\").replace('"', "'")
        return (f'"""{self.suite}, {self.category}: {self.reason}\n\n'
                f"Library: {lib}. Seed {self.seed}, case {self.case_id}.\n{detail}\n\n"
                "Run it in the root of the repository: PYTHONPATH=.:src python THIS_FILE\n"
                '"""\n')


@dataclass
class SuiteResult:
    suite: str
    cases: int = 0
    accepted: int = 0
    compared: int = 0
    elapsed_s: float = 0.0
    findings: list[Finding] = field(default_factory=list)
    unconfirmed: list[Finding] = field(default_factory=list)  # see confirm()

    def count(self, kind: str) -> int:
        return sum(f.kind == kind for f in self.findings)

    @property
    def vacuous(self) -> bool:
        """Nothing was tested, whatever the reason."""
        return self.accepted == 0

    @property
    def failed(self) -> bool:
        return bool(self.findings) or self.vacuous


def _run_batch(script: str, target: Target, seed: int, start: int, size: int, batch_seconds: float,
               timeout_s: float) -> tuple[str, str, int, str, list[dict[str, Any]], dict[str, int], str]:
    """(status, label, last case, its tag, wrong results, summary, stderr)"""
    with tempfile.TemporaryDirectory(prefix="braced-fuzz-") as tmp:
        tracker_file, report_file = os.path.join(tmp, "tracker"), os.path.join(tmp, "report")
        tracker = CaseTracker(tracker_file, create=True)
        argv = [script, "--worker", "--lib", target.lib, "--seed", str(seed), "--start-case", str(start),
                "--batch-size", str(size), "--batch-seconds", f"{batch_seconds:.2f}",
                "--tracker-file", tracker_file, "--report-file", report_file]
        if target.ref:
            argv += ["--ref", target.ref]
        status, label, _, stderr = _run(argv, target.env, timeout_s)
        last_case, tag = tracker.read()
        tracker.close()
        oracles: list[dict[str, Any]] = []
        summary: dict[str, int] = {}
        if os.path.exists(report_file):
            for line in Path(report_file).read_text(encoding="utf-8").splitlines():
                try:
                    record = json.loads(line)
                except ValueError:
                    continue  # cut off by a crash
                if record["type"] == "summary":
                    summary = record
                else:
                    oracles.append(record)
    return status, label, last_case, tag, oracles, summary, stderr


def supervise(suite: str, script: str, target: Target, *, seconds: float, seed: int, workers: int, batch_size: int,
              max_cases: int | None = None) -> SuiteResult:
    """Run cases until the time or the cases are used up. Returns one finding of each sort, without
    those that confirm() turns down."""
    result = SuiteResult(suite)
    started = time.monotonic()
    deadline = started + seconds
    raw: dict[tuple[str, str, str], Finding] = {}

    def note(kind: str, reason: str, category: str, case_id: int, start: int, detail: str) -> None:
        raw.setdefault((kind, reason, category), Finding(suite, kind, reason, category, case_id, start, seed,
                                                         time.monotonic() - started, detail))

    def work(first_batch: int) -> tuple[int, int, int]:
        cases = accepted = compared = 0
        batch = first_batch
        while max_cases is None or batch * batch_size < max_cases:
            start = batch * batch_size
            end = start + batch_size if max_cases is None else min(start + batch_size, max_cases)
            while start < end:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return cases, accepted, compared
                limit = min(remaining, 15.0)
                status, label, last, tag, oracles, summary, stderr = _run_batch(
                    script, target, seed, start, end - start, limit, limit + 30.0)
                for o in oracles:
                    note("oracle", o["reason"], o["category"], o["case_id"], start, o["detail"])
                accepted += summary.get("accepted", 0)
                compared += summary.get("compared", 0)
                if status == "ok":
                    if not summary["done"]:
                        return cases, accepted, compared  # no time left
                    cases += summary["done"]
                    start += summary["done"]
                    continue
                # If the reference library did not finish the case, there is nothing to compare with.
                if not tag.endswith(":ref"):
                    note(status, label, tag.split(":")[0] or "start", max(last, start), start, stderr[-400:])
                if last < start:
                    return cases, accepted, compared  # it did not get to a case, and would not next time
                cases += last - start + 1
                start = last + 1
            batch += workers
        return cases, accepted, compared

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for cases, accepted, compared in pool.map(work, range(workers)):
            result.cases += cases
            result.accepted += accepted
            result.compared += compared

    for finding in sorted(raw.values(), key=lambda f: f.elapsed_s):
        if confirm(script, target, finding):
            result.findings.append(finding)
        else:
            result.unconfirmed.append(finding)
    result.elapsed_s = time.monotonic() - started
    return result


def confirm(script: str, target: Target, f: Finding) -> bool:
    """Whether a finding is one of the library under test. Sets `f.shows`:

    alone     the case is enough
    sequence  the cases of the batch before it are needed as well
    once      it did not show again. Still a finding: a crash that depends on memory contents may hide.

    The reference library runs in the same process, so what does not show without it does not count.
    """
    compares = f.reason.startswith("ref_")
    without = target if compares else dataclasses.replace(target, ref=None)

    def shows(start: int) -> bool:
        status, _, _, _, oracles, _, _ = _run_batch(script, without, f.seed, start, f.case_id - start + 1, 0, 120.0)
        if f.kind == "oracle":
            return any(o["reason"] == f.reason and o["case_id"] == f.case_id for o in oracles)
        return status == f.kind

    if shows(f.case_id):
        f.shows = "alone"
    elif not compares and f.start_case < f.case_id and shows(f.start_case):
        f.shows = "sequence"
    elif target.ref:
        return False
    else:
        f.shows = "once"
    return True


def write_repro(script: str, target: Target, f: Finding, body: str, summary: str, notes: str = "") -> None:
    """Store a program that shows the finding. `body` is only used if the case alone is enough. `notes` becomes a
    comment at its top."""
    if f.shows != "alone":
        argv = [f"verify/{Path(script).name}", "--worker", "--lib", target.lib, "--seed", str(f.seed), "--start-case",
                str(f.start_case), "--batch-size", str(f.case_id - f.start_case + 1)]
        body = f"import runpy\nimport sys\n\nsys.argv = {argv!r}\nrunpy.run_path(sys.argv[0], run_name='__main__')\n"
        summary = f"cases {f.start_case} to {f.case_id} in one process" + (", seen once" if f.shows == "once" else "")
    path = FINDINGS / target.lib / f.file_name
    path.parent.mkdir(parents=True, exist_ok=True)
    comment = "".join(f"# {line}\n" for line in notes.splitlines())
    path.write_text(f.header(target.lib) + comment + body, encoding="utf-8")
    f.repro_path, f.summary = str(path), summary


# ---------------------------------------------------------------------------
# Command line and summary
# ---------------------------------------------------------------------------


def argument_parser(description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--lib", choices=("braced", "json"), default="braced",
                        help="library under test; json checks the harness itself (default: braced)")
    parser.add_argument("--ref", metavar="MODULE",
                        help="also compare the output with this library, which must have orjson's interface")
    parser.add_argument("--seconds", type=float, default=30.0, help="time for the random cases (default: 30)")
    parser.add_argument("--seed", type=int, default=1, help="start of the random sequence (default: 1)")
    parser.add_argument("--workers", type=int, default=2, help="child processes at the same time (default: 2)")
    parser.add_argument("--asan", action="store_true", help="test the sanitizer build in build/asan/lib")
    return parser


def target_from(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Target:
    if args.ref and (args.lib == "json" or args.ref in ("json", args.lib)):
        parser.error("--ref compares braced with a third library; json is always compared with")
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    return Target.find(args.lib, args.ref, args.asan)


def suite_main(description: str, run_suite: Callable[..., SuiteResult], work: Callable[[Worker], None]) -> int:
    """The main program of one suite, in both roles."""
    parser = argument_parser(description)
    for flag, kind, default in [("--start-case", int, 0), ("--batch-size", int, 1), ("--batch-seconds", float, 0.0),
                                ("--tracker-file", str, None), ("--report-file", str, None)]:
        parser.add_argument(flag, type=kind, default=default, help=argparse.SUPPRESS)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        work(Worker(args))
        return 0
    target = target_from(parser, args)
    started = time.monotonic()
    results = [run_suite(target, seconds=args.seconds, seed=args.seed, workers=args.workers)]
    return print_summary(target, results, time.monotonic() - started)


def print_summary(target: Target, results: list[SuiteResult], total_s: float) -> int:
    """Returns the exit status."""
    columns = "{:<11}{:<7}{:>9}{:>10}{:>10}{:>9}{:>7}{:>8}{:>7}{:>9}"
    print(f"\n{target.where}\n")
    print(columns.format("suite", "result", "cases", "accepted", "compared", "crashes", "hangs", "errors", "wrong", "seconds"))
    for r in results:
        print(columns.format(r.suite, "FAIL" if r.failed else "pass", r.cases, r.accepted, r.compared, r.count("crash"),
                             r.count("hang"), r.count("error"), r.count("oracle"), f"{r.elapsed_s:.1f}"))
    print(f"\n{sum(r.cases for r in results)} cases in {total_s:.1f} s")
    for r in results:
        if r.vacuous:
            print(f"{r.suite}: the library returned no result at all, so nothing was tested")
        for f in r.unconfirmed:
            print(f"{r.suite}: left out, because it does not happen without {target.ref} in the process: {f.kind}, {f.category}, "
                  f"{f.reason} (case {f.case_id}, batch from {f.start_case}) {ascii(f.detail[:300])}")
    for f in (f for r in results for f in r.findings):
        print(f"\n[{f.suite}] {f.kind}: {f.category}, {f.reason} (case {f.case_id}, after {f.elapsed_s:.1f} s)")
        print(f"    {f.summary}\n    {f.repro_path}")
        if f.detail:
            print("    " + f.detail.strip()[:400].replace("\n", "\n    "))
    return int(any(r.failed for r in results))


# ---------------------------------------------------------------------------
# Exact comparison of values (without recursion)
# ---------------------------------------------------------------------------


def _float_bits(x: float) -> bytes:
    return struct.pack("!d", x)


class JsonObject(list):  # type: ignore[type-arg]
    """An object as a list of its (key, value) pairs, all of them, in their order: ``object_pairs_hook=JsonObject``."""


@dataclass(frozen=True)
class NarrowFloat:
    """A float32 or float16: the output has to read back as the same float32."""

    value: float


def values_equal_exact(
    a: Any,
    b: Any,
    *,
    allow_bigint_as_float: bool = False,
    check_dict_order: bool = False,
) -> tuple[bool, str]:
    """Compare two decoded documents: the same types, and the same bits in floats.

    With ``allow_bigint_as_float``, an ``int`` in ``b`` that does not fit in 64 bits may be a float
    in ``a``, if it is the nearest one. ``b`` is then the result of ``json``.
    """
    stack: list[tuple[str, Any, Any]] = [("$", a, b)]
    while stack:
        path, va, vb = stack.pop()
        ta = type(va)
        tb = type(vb)
        if tb is NarrowFloat:
            try:
                same = ta is float and struct.pack("<f", va) == struct.pack("<f", vb.value)
            except OverflowError:
                same = False
            if not same:
                return False, f"{path}: {va!r} is not the float32 {vb.value!r}"
            continue
        if ta is not tb:
            if (
                allow_bigint_as_float
                and tb is int
                and ta is float
                and (vb > 0xFFFFFFFFFFFFFFFF or vb < -(1 << 63))
            ):
                try:
                    fb = float(vb)
                except OverflowError:
                    return False, f"{path}: an integer too large for a float became {va!r}"
                if math.isfinite(va) and _float_bits(va) == _float_bits(fb):
                    continue
                return False, f"{path}: {va!r} is not the float nearest to {vb}, {fb!r}"
            return False, f"{path}: type mismatch: {ta.__name__}({va!r}) != {tb.__name__}({vb!r})"

        if ta is float:
            if math.isnan(va) and math.isnan(vb):
                continue
            if _float_bits(va) != _float_bits(vb):
                return False, (f"{path}: float bits mismatch: {va!r} ({_float_bits(va).hex()}) "
                               f"!= {vb!r} ({_float_bits(vb).hex()})")
        elif ta is list:
            if len(va) != len(vb):
                return False, f"{path}: list len mismatch: {len(va)} != {len(vb)}"
            for i in range(len(va) - 1, -1, -1):
                stack.append((f"{path}[{i}]", va[i], vb[i]))
        elif ta is JsonObject:
            if len(va) != len(vb):
                return False, f"{path}: {len(va)} keys instead of {len(vb)}"
            for i, ((ka, val_a), (kb, val_b)) in enumerate(zip(va, vb)):
                if ka != kb:
                    return False, f"{path}: key {i} is {ka!r} instead of {kb!r}"
                stack.append((f"{path}.{ka!r}", val_a, val_b))
        elif ta is dict:
            if len(va) != len(vb):
                return False, f"{path}: dict len mismatch: {len(va)} != {len(vb)}"
            if check_dict_order:
                for (ka, val_a), (kb, val_b) in zip(va.items(), vb.items()):
                    if type(ka) is not type(kb) or ka != kb:
                        return False, f"{path}: dict key/order mismatch: {ka!r} != {kb!r}"
                    stack.append((f"{path}.{ka!r}", val_a, val_b))
            else:
                for k, val_a in va.items():
                    if k not in vb:
                        return False, f"{path}: extra key {k!r} in actual"
                    stack.append((f"{path}.{k!r}", val_a, vb[k]))
        elif va != vb:
            return False, f"{path}: value mismatch: {va!r} != {vb!r}"
    return True, ""


def _isoformat(v: datetime.datetime) -> str:
    """As isoformat(), with the offset rounded to minutes: RFC 3339 has no seconds there. The offset of a time zone with
    `normalize`, which pytz has, is that of the normalized time (docs/compatibility.md)."""
    normalize = getattr(v.tzinfo, "normalize", None)
    offset = normalize(v).utcoffset() if normalize is not None else v.utcoffset()
    if offset is None:
        return v.isoformat()
    seconds = round(offset.total_seconds())
    minutes = min((abs(seconds) + 30) // 60, 23 * 60 + 59)
    sign = "-" if seconds < 0 and minutes else "+"
    return f"{v.replace(tzinfo=None).isoformat()}{sign}{minutes // 60:02}:{minutes % 60:02}"


def expected_roundtrip_value(obj: Any, lib: LibAdapter, option: int = 0,
                             fragments: dict[int, Any] | None = None) -> tuple[bool, Any]:
    """What ``json.loads(lib.dumps(obj, option=option), object_pairs_hook=JsonObject)`` has to be, as
    ``(known, value)``. ``fragments`` has the content of each Fragment in ``obj`` by its ``id``."""
    opt_non_str = bool(option & lib.opt("OPT_NON_STR_KEYS"))
    opt_naive_utc = bool(option & lib.opt("OPT_NAIVE_UTC"))
    opt_utc_z = bool(option & lib.opt("OPT_UTC_Z"))
    opt_omit_us = bool(option & lib.opt("OPT_OMIT_MICROSECONDS"))
    opt_pass_dt = bool(option & lib.opt("OPT_PASSTHROUGH_DATETIME"))
    opt_pass_dc = bool(option & lib.opt("OPT_PASSTHROUGH_DATACLASS"))
    opt_pass_sub = bool(option & lib.opt("OPT_PASSTHROUGH_SUBCLASS"))
    opt_sort = bool(option & lib.opt("OPT_SORT_KEYS"))
    opt_numpy = bool(option & lib.opt("OPT_SERIALIZE_NUMPY"))
    np = sys.modules.get("numpy")
    frag_type = lib.Fragment

    def fmt_dt(v: datetime.datetime) -> str:
        if opt_omit_us:
            v = v.replace(microsecond=0)
        if v.tzinfo is None and opt_naive_utc:
            v = v.replace(tzinfo=datetime.timezone.utc)
        s = _isoformat(v)
        if opt_utc_z and s.endswith("+00:00"):
            s = s[:-6] + "Z"
        return s

    def fmt_time(v: datetime.time) -> str:
        if opt_omit_us:
            v = v.replace(microsecond=0)
        return v.isoformat()

    def conv_key(k: Any) -> tuple[bool, str]:
        tk = type(k)
        if tk is str:
            return True, k
        # Subclasses of str as well; passthrough options do not apply to keys
        if not opt_non_str:
            return False, ""
        if k is None:
            return True, "null"
        if tk is bool:
            return True, "true" if k else "false"
        if isinstance(k, enum.Enum):
            return conv_key(k.value)
        if isinstance(k, str):
            return True, str.__str__(k)
        if isinstance(k, int):
            return True, str(int(k))
        if tk is float:
            # The text of a finite float is not unique, so it is not checked.
            return not math.isfinite(k), "null"
        if tk is uuid.UUID:
            return True, str(k)
        if tk is datetime.datetime:
            return True, fmt_dt(k)
        if tk is datetime.date:
            return True, k.isoformat()
        if tk is datetime.time:
            return True, fmt_time(k)
        return False, ""

    def narrow(v: Any) -> Any:
        """The floats of a float32 array as NarrowFloat, NaN and the infinities as None."""
        if type(v) is list:
            return [narrow(x) for x in v]
        return NarrowFloat(v) if math.isfinite(v) else None

    def conv(v: Any, depth: int = 0) -> tuple[bool, Any]:
        if depth > 300:
            return False, None
        tv = type(v)
        if v is None or tv is bool or tv is int or tv is str:
            return True, v
        if tv is float:
            if not math.isfinite(v):
                return not lib.is_stdlib, None
            return True, v
        if tv is list or tv is tuple:
            out_l = []
            for item in v:
                ok, cv = conv(item, depth + 1)
                if not ok:
                    return False, None
                out_l.append(cv)
            return True, out_l
        if tv is dict:
            pairs = []
            for k, val in v.items():
                ok_k, ck = conv_key(k)
                if not ok_k:
                    return False, None
                ok_v, cv = conv(val, depth + 1)
                if not ok_v:
                    return False, None
                pairs.append((ck, cv))
            if opt_sort:
                try:
                    # by UTF-8 bytes, and keys that are the same text keep their order
                    pairs.sort(key=lambda p: p[0].encode("utf-8"))
                except UnicodeEncodeError:
                    return False, None
            return True, JsonObject(pairs)
        if frag_type is not None and tv is frag_type:
            content = (fragments or {}).get(id(v))
            if not isinstance(content, (bytes, str)):
                return False, None
            try:
                return True, json.loads(content, object_pairs_hook=JsonObject)
            except ValueError:
                return False, None
        if opt_numpy and np is not None and not lib.is_stdlib and isinstance(v, (np.ndarray, np.generic)):
            if tv is np.ndarray and not (v.ndim and v.flags.c_contiguous and v.dtype.isnative):
                return False, None
            if v.dtype.kind in "biu" or v.dtype == np.float64:
                return conv(v.tolist(), depth + 1)
            if v.dtype in (np.float32, np.float16):
                return True, narrow(v.astype(np.float32).tolist())
            if v.dtype.kind == "M" and not opt_pass_dt:
                # Digits after the microseconds are dropped; years 1 to 9999 as datetime.datetime
                try:
                    return conv(v.astype("datetime64[us]").tolist(), depth + 1)
                except (OverflowError, ValueError):
                    return False, None
            return False, None
        if not lib.is_stdlib:
            if tv is datetime.datetime and not opt_pass_dt:
                return True, fmt_dt(v)
            if tv is datetime.date and not opt_pass_dt:
                return True, v.isoformat()
            if tv is datetime.time and not opt_pass_dt:
                return True, fmt_time(v)
            if tv is uuid.UUID:
                return True, str(v)
            if isinstance(v, enum.Enum):
                return conv(v.value, depth + 1)
            if dataclasses.is_dataclass(v) and not isinstance(v, type) and not opt_pass_dc:
                # The __dict__ of the instance if it has one and the class no __slots__, else the fields; in their
                # order, also with OPT_SORT_KEYS
                # (__slots__ of the class itself, not of a base)
                if isinstance(getattr(v, "__dict__", None), dict) and "__slots__" not in vars(type(v)):
                    items = list(vars(v).items())
                else:
                    items = [(f.name, getattr(v, f.name)) for f in dataclasses.fields(v)]
                out_dc = JsonObject()
                for name, value in items:
                    if name.startswith("_"):
                        continue
                    ok_v, cv = conv(value, depth + 1)
                    if not ok_v:
                        return False, None
                    out_dc.append((name, cv))
                return True, out_dc
        if not opt_pass_sub:
            if isinstance(v, str):
                return True, str.__str__(v)
            if isinstance(v, int):
                return True, int(v)
            if isinstance(v, list):
                return conv(list(v), depth + 1)
            if isinstance(v, dict):
                return conv(dict(v), depth + 1)
        return False, None

    try:
        return conv(obj, 0)
    except RecursionError:
        return False, None
