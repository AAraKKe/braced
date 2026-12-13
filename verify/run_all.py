#!/usr/bin/env python3
"""Run the fuzzing suites and print a summary. The exit status is 1 if something was found.

    python verify/run_all.py [--lib braced] [--ref orjson] [--seconds N] [--seed S] [--asan]

See README.md.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from verify import fuzz_dumps, fuzz_dumps_hostile, fuzz_loads, test_key_cache
from verify._harness import FINDINGS, PROJECT_ROOT, argument_parser, print_summary, target_from

# The share of the time that each gets. The last one has a fixed number of cases.
SUITES = {"dumps": (fuzz_dumps, 0.42), "hostile": (fuzz_dumps_hostile, 0.18), "loads": (fuzz_loads, 0.40),
          "key_cache": (test_key_cache, 0.0)}


def main() -> int:
    parser = argument_parser("Run the fuzzing suites of braced")
    parser.add_argument("--suites", default=",".join(SUITES), help="some of %(default)s")
    parser.add_argument("--keep-old-findings", action="store_true", help="do not empty the folder of findings first")
    args = parser.parse_args()
    wanted = [s.strip() for s in args.suites.split(",") if s.strip()]
    if not wanted or set(wanted) - set(SUITES):
        parser.error(f"--suites must be some of {','.join(SUITES)}")
    target = target_from(parser, args)

    if not (PROJECT_ROOT / "reference" / "orjson-git" / "data").is_dir():
        print("The documents of orjson's test suite are missing, see tools/fetch_test_data.py", flush=True)
        if os.environ.get("BRACED_REQUIRE_ALL", "") not in ("", "0"):
            return 1
    if not args.keep_old_findings:
        shutil.rmtree(FINDINGS / args.lib, ignore_errors=True)

    shares = sum(SUITES[name][1] for name in wanted) or 1.0
    started = time.monotonic()
    results = []
    for name in wanted:
        module, share = SUITES[name]
        seconds = args.seconds * share / shares
        print(f"{name}: {seconds:.0f} s, seed {args.seed}" if share else f"{name}: all cases", flush=True)
        results.append(module.run_suite(target, seconds=seconds, seed=args.seed, workers=args.workers))
    return print_summary(target, results, time.monotonic() - started)


if __name__ == "__main__":
    raise SystemExit(main())
