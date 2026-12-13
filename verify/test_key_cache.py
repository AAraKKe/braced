#!/usr/bin/env python3
"""The key cache of ``loads``: documents whose keys a careless cache would mix up.

Each case is a series of documents that one process reads in order:
  - two keys with the same 64-bit hash, from the publication of CVE-2026-111182, as ``bytes``,
    ``str``, ``bytearray`` and ``memoryview``, in both orders, in one document, and with an escape
  - keys of the same length that differ only at the start or the end
  - more keys than the cache has room for
  - keys over 64 bytes with 64 equal bytes at the start or the end
  - keys with escapes and with NUL characters
  - the same key as ``str``, ``bytes``, ``bytearray`` and ``memoryview``, in all widths of text

Every result has to be exactly that of ``json``.
"""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from verify._harness import SuiteResult, Target, Worker, suite_main, supervise, values_equal_exact, write_repro

Step = tuple  # (type of the input, document, the same document for json)


def build_cases(seed: int) -> list[tuple[str, list[Step]]]:
    rng = random.Random(seed ^ 0x4B45594341434845)
    cases: list[tuple[str, list[Step]]] = []

    # 1. Two keys with the same hash in orjson, printed in the publication that CVE-2026-111182 refers to:
    # https://blog.trailofbits.com/2026/12/10/unpatched-critical-vulnerabilities-in-orjson/
    k1 = b'{"admin":false}'
    k2 = b'{"group:tkim2bobgfja6gmln7n":true}'
    cases.append(("published_collision_bytes", [("bytes", k1, k1), ("bytes", k2, k2)]))
    cases.append(("published_collision_reversed", [("bytes", k2, k2), ("bytes", k1, k1)]))
    both = b'[{"admin":false},{"group:tkim2bobgfja6gmln7n":true}]'
    cases.append(("published_collision_same_doc", [("bytes", both, both)]))
    cases.append(
        (
            "published_collision_str",
            [("str", k1.decode(), k1.decode()), ("str", k2.decode(), k2.decode())],
        )
    )
    cases.append(
        (
            "published_collision_mixed_types",
            [
                ("bytes", k1, k1),
                ("str", k2.decode(), k2.decode()),
                ("bytearray", k1, k1),
                ("memoryview", k2, k2),
            ],
        )
    )
    k1_esc = rb'{"\u0061dmin":false}'
    cases.append(
        ("published_collision_escaped", [("bytes", k1_esc, k1_esc), ("bytes", k2, k2)])
    )

    # 2. Embedded NUL byte keys (a comparison as C strings would stop there)
    nul_docs = [
        rb'{"a\u0000b":1}',
        rb'{"a\u0000c":2}',
        rb'{"a":3}',
        rb'{"\u0000a":4}',
        rb'{"\u0000b":5}',
        rb'{"a\u0000b":6,"a\u0000c":7,"a":8}',
    ]
    cases.append(("embedded_nul_keys", [("bytes", d, d) for d in nul_docs]))

    # 3. Keys > 64 bytes sharing identical 64-byte prefix or suffix
    long_docs: list[Step] = []
    for length in (64, 65, 66, 80, 128, 256, 1024):
        p64 = "p" * 64
        for tag in ("a", "b", "c", "1", "2"):
            key = (p64 + tag + ("x" * max(0, length - 65)))[:length]
            d = json.dumps({key: tag}).encode("utf-8")
            long_docs.append(("bytes", d, d))
        s64 = "s" * 64
        for tag in ("a", "b", "c"):
            key = (tag + ("y" * max(0, length - 65)) + s64)[-length:]
            d = json.dumps({key: tag}).encode("utf-8")
            long_docs.append(("bytes", d, d))
    cases.append(("long_keys_over_64b", long_docs))

    # 4. Keys with escapes (raw vs \uXXXX, surrogate pairs, quotes, backslashes)
    esc_docs = [
        b'{"hello":1}',
        rb'{"\u0068ello":2}',
        rb'{"h\u0065llo":3}',
        '{"é":4}'.encode("utf-8"),
        rb'{"\u00e9":5}',
        '{"€":6}'.encode("utf-8"),
        rb'{"\u20ac":7}',
        '{"🚀":8}'.encode("utf-8"),
        rb'{"\ud83d\ude80":9}',
        rb'{"a\"b":10}',
        rb'{"a\\b":11}',
        rb'{"a\nb":12}',
        rb'{"a\tb":13}',
        rb'{"a\/b":14}',
        b'{"a/b":15}',
    ]
    cases.append(("escaped_keys", [("bytes", d, d) for d in esc_docs]))

    # 5. Same key text across str vs bytes vs bytearray vs memoryview (ASCII + UCS1/2/4)
    interleave_keys = ["k", "admin_key", "é_ucs1", "€_中_ucs2", "🚀_𝄞_ucs4", "a\\b\"c\n"]
    interleave_seq: list[Step] = []
    for idx, key in enumerate(interleave_keys):
        s_doc = json.dumps({key: idx}, ensure_ascii=False)
        b_doc = s_doc.encode("utf-8")
        interleave_seq.append(("str", s_doc, s_doc))
        interleave_seq.append(("bytes", b_doc, b_doc))
        interleave_seq.append(("bytearray", b_doc, b_doc))
        interleave_seq.append(("memoryview", b_doc, b_doc))
    cases.append(("str_vs_bytes_interleave", interleave_seq))

    # 6. Generic equal-length shared-prefix & shared-suffix stress across many documents
    prefix_docs: list[Step] = []
    for key_len in (5, 8, 15, 16, 17, 31, 32, 33, 63, 64, 65):
        pad_len = max(0, key_len - 4)
        prefix = "k" * pad_len
        suffix = "z" * pad_len
        # 60 distinct keys per length sharing prefix, then 60 sharing suffix
        for i in range(60):
            kp = f"{prefix}{i:04d}"[:key_len]
            dp = f'{{"{kp}":{i}}}'.encode("utf-8")
            prefix_docs.append(("bytes", dp, dp))
            ks = f"{i:04d}{suffix}"[:key_len]
            ds = f'{{"{ks}":{i}}}'.encode("utf-8")
            prefix_docs.append(("bytes", ds, ds))
    cases.append(("shared_prefix_suffix_stress", prefix_docs))

    # 7. 4600 different keys, more than the cache holds, then the first ones again
    churn_docs: list[Step] = []
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789_-"
    for d_idx in range(460):
        obj: dict[str, int] = {}
        for j in range(10):
            klen = rng.choice([1, 4, 8, 12, 16, 24, 32, 48, 63, 64, 65, 80])
            rand_part = "".join(rng.choices(alphabet, k=max(1, klen - 6)))
            key = f"c{d_idx:03d}{j}{rand_part}"[:klen]
            obj[key] = d_idx * 10 + j
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        churn_docs.append(("bytes", raw, raw))
    churn_docs.extend(churn_docs[:50])
    cases.append(("cache_eviction_churn_4600", churn_docs))

    return cases


def materialize(kind: str, doc: Any) -> Any:
    return {"bytearray": bytearray, "memoryview": memoryview}.get(kind, lambda d: d)(doc)


def work(w: Worker) -> None:
    cases = build_cases(w.seed)
    for cid in w.cases():
        name, steps = cases[cid]
        w.mark(name)
        for i, (kind, doc, same) in enumerate(steps):
            if w.lib.is_stdlib and kind == "memoryview":
                continue  # json does not take it
            try:
                got = w.lib.loads(materialize(kind, doc))
            except Exception as exc:
                w.report(name, "unexpected_exception", f"step {i}, {kind}: {type(exc).__name__}: {exc}")
                break
            ok, diff = values_equal_exact(got, json.loads(same), check_dict_order=True)
            if not ok:
                w.report(name, "wrong_result", f"step {i}, {kind}: {diff}")
                break
        else:
            w.accepted += 1


def run_suite(target: Target, *, seed: int = 1, workers: int = 2, seconds: float = 0) -> SuiteResult:
    """All cases, each in a process of its own, so that the cache is empty at first. `seconds` is not used."""
    del seconds
    cases = build_cases(seed)
    result = supervise("key_cache", __file__, target, seconds=math.inf, seed=seed, workers=workers, batch_size=1,
                       max_cases=len(cases))
    for f in result.findings:
        body = (f"from verify.test_key_cache import build_cases, materialize\nimport json\nimport {target.lib} as lib\n\n"
                f"name, steps = build_cases({seed})[{f.case_id}]\n"
                "for i, (kind, doc, same) in enumerate(steps):\n"
                "    got = lib.loads(materialize(kind, doc))\n"
                "    assert got == json.loads(same), f'step {i}: {doc!r} gave {got!r}'\n"
                "print('all steps passed')\n")
        write_repro(__file__, target, f, body, f"{f.category}: {f.detail[:140]}")
    return result


if __name__ == "__main__":
    raise SystemExit(suite_main("Key cache of loads", run_suite, work))
