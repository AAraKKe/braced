# Fuzzing harness

braced's own fuzzer. It makes objects for `dumps` and documents for `loads`, runs them in child processes, and
compares every result with Python's `json`. Cases follow from a seed, so a run can be repeated.

```sh
make build                                        # or install braced
python tools/fetch_test_data.py                   # documents to start from
python verify/run_all.py --seconds 300 --seed 1
```

It needs Python 3.10 or newer on Linux, macOS or Windows, and the packages of the dependency group `test`. It tests the braced
that this Python imports: the one on `PYTHONPATH`, else the installed one, else the one that `make build` leaves in
`src/`. The first lines of the summary say which.

| Option | Meaning |
|---|---|
| `--seconds N` | time for all suites together, 30 by default |
| `--seed S` | start of the random sequence, 1 by default. Use another one for each long run |
| `--workers N` | child processes at the same time, 2 by default |
| `--suites` | some of `dumps,hostile,loads,key_cache` |
| `--ref MODULE` | also compare the output with this library, which must have orjson's interface |
| `--asan` | test the sanitizer build, see below |
| `--lib json` | test the standard library instead of braced: a check of the harness, which must find nothing |
| `--keep-old-findings` | do not empty the folder of findings first |

CI runs the harness for every change and, for longer, every week, always without `--ref`. The harness's comparison with
orjson is run locally, not in CI, because orjson is outside this project's control:

```sh
python verify/run_all.py --ref orjson --seconds 300 --seed 1
```

## Suites

| Suite | Contents |
|---|---|
| [`dumps`](fuzz_dumps.py) | trees of all supported types, strings in every width, numbers at their limits, deep nesting, long runs of numbers after strings, enums of every base type, dataclasses with `__dict__`, `__slots__` or both, Fragments at any depth, keys of every type with and without sorting, time zones of zoneinfo, pytz and dateutil, NumPy arrays and scalars of every supported data type if NumPy is installed, all options. The output must be valid and give the object back, with its keys in the right order |
| [`hostile`](fuzz_dumps_hostile.py) | `default` callbacks, properties, enums, time zones and subclasses that change the containers being serialized, raise, or call `dumps` again. Any result or exception is fine, a crash is not |
| [`loads`](fuzz_loads.py) | invalid UTF-8, escapes, numbers, truncation, nesting, large documents, random changes to real documents, random valid documents (which must be accepted), and every type of input. The value must be the one `json` gives, to the last bit of a float |
| [`key_cache`](test_key_cache.py) | series of documents whose keys a careless cache would mix up |

Each can be started on its own, with the same options: `python verify/fuzz_loads.py --seconds 60`.

braced and `json` are known to differ in these points, which are not findings:

- `json` accepts `NaN`, `Infinity`, a byte order mark, UTF-16 and UTF-32, lone surrogates and numbers beyond the range
  of a float. braced does not.
- Integers of more than 64 bits become the nearest float in braced.
- `dumps` writes `null` for `NaN` and the infinities, and rounds time zone offsets to minutes.

With `--ref`, sorted keys that are the same text are not compared, since braced defines their order (see
[docs/compatibility.md](../docs/compatibility.md)), and NumPy objects are not made with `OPT_STRICT_INTEGER`, which braced
applies to them and orjson does not.

## Findings

The exit status is 1 if there is a finding: a crash, a hang, a wrong result, or a suite in which the library did not
return a single result. A program that shows the finding again is written to `build/fuzz-findings/`, with a smaller
input where possible.

Each finding is tried again in a new process. With `--ref`, both libraries share a process, so what does not show
again without the other library is left out, and the summary lists it. Run the harness without `--ref` as well.

**A crash or a wrong result may be a security problem: see [SECURITY.md](../SECURITY.md) before you report it in public.**

## With sanitizers

```sh
make asan
python verify/run_all.py --seconds 300 --asan
```

This tests the C code, including the C `dumps`. The build has no Rust module. On Linux it needs GCC. On macOS it needs a
Python that is not a framework build, because the launcher of a framework build drops the variable that loads the
sanitizer.
