#!/usr/bin/env python3
"""Fuzzer for ``loads``.

Documents:
  - the benchmark documents, and the files of orjson's test suite (JSONTestSuite and others)
  - invalid UTF-8 of every kind and ``\\u`` escapes, at positions around the borders of SIMD blocks
  - numbers at the limits of their types, and malformed ones
  - a document cut off at every position; nesting up to 5000 levels; large documents
  - random changes to all of these
  - random valid documents, with spaces, escapes and numbers written in every way
  - as ``bytes``, ``bytearray``, ``str`` in every width, and ``memoryview``: whole, sliced, with steps,
    two-dimensional, and released

A finding is
  - a crash, a report of a sanitizer, or no end
  - a result that is not exactly that of ``json``, types and bits of floats included, for a document
    that both accept. An integer of more than 64 bits has to be the nearest float.
  - a valid document that is rejected, or a released or non-contiguous ``memoryview`` that is accepted
  - with ``--ref``: a document that only one of the two libraries accepts, or different results
"""

from __future__ import annotations

import gc
import json
import random
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from verify._harness import (
    PROJECT_ROOT,
    Finding,
    SuiteResult,
    Target,
    Worker,
    suite_main,
    supervise,
    values_equal_exact,
    write_repro,
)


# ---------------------------------------------------------------------------
# Corpus
# ---------------------------------------------------------------------------

_CORPUS_CACHE: list[tuple[str, bytes]] | None = None


def load_corpus() -> list[tuple[str, bytes]]:
    global _CORPUS_CACHE
    if _CORPUS_CACHE is not None:
        return _CORPUS_CACHE

    seeds: list[tuple[str, bytes]] = []
    dirs = [
        ("bench", PROJECT_ROOT / "bench" / "data"),
        ("parsing", PROJECT_ROOT / "reference" / "orjson-git" / "data" / "parsing"),
        ("jsonchecker", PROJECT_ROOT / "reference" / "orjson-git" / "data" / "jsonchecker"),
        ("roundtrip", PROJECT_ROOT / "reference" / "orjson-git" / "data" / "roundtrip"),
    ]
    for prefix, d in dirs:
        seeds += [(f"{prefix}/{p.name}", p.read_bytes()) for p in sorted(d.glob("*.json"))]

    # Built-in synthetic seeds
    builtin: list[tuple[str, bytes]] = [
        ("syn/empty_obj", b"{}"),
        ("syn/empty_arr", b"[]"),
        ("syn/empty_str", b'""'),
        ("syn/primitives", b'[null,true,false,0,-0,1,-1,0.0,-0.0,1.5,-1e-10,"abc"]'),
        ("syn/escapes", rb'{"a":"\b\f\n\r\t\"\\\/\u0000\u001f\u00e9\ud83d\ude80"}'),
        ("syn/utf8", '{"é":"€","中":"🚀"}'.encode("utf-8")),
        ("syn/nested", b'{"a":[{"b":[1,2,{"c":true}]}]}'),
    ]
    seeds.extend(builtin)
    _CORPUS_CACHE = seeds
    return seeds


# ---------------------------------------------------------------------------
# Fixed cases, which come first
# ---------------------------------------------------------------------------

INVALID_UTF8_SEQS: list[tuple[str, bytes]] = [
    ("overlong_2b_slash", b"\xc0\xaf"),
    ("overlong_2b_nul", b"\xc0\x80"),
    ("overlong_2b_max", b"\xc1\xbf"),
    ("overlong_3b", b"\xe0\x80\xaf"),
    ("overlong_4b", b"\xf0\x80\x80\xaf"),
    ("trunc_2b", b"\xc2"),
    ("trunc_3b_1", b"\xe2"),
    ("trunc_3b_2", b"\xe2\x82"),
    ("trunc_4b_1", b"\xf0"),
    ("trunc_4b_2", b"\xf0\x9f"),
    ("trunc_4b_3", b"\xf0\x9f\x98"),
    ("lone_cont_80", b"\x80"),
    ("lone_cont_bf", b"\xbf"),
    ("bad_start_f5", b"\xf5\x80\x80\x80"),
    ("bad_start_fe", b"\xfe"),
    ("bad_start_ff", b"\xff"),
    ("surrogate_d800", b"\xed\xa0\x80"),
    ("surrogate_dfff", b"\xed\xbf\xbf"),
    ("surrogate_pair_utf8", b"\xed\xa0\xbd\xed\xb8\x80"),
    ("above_10ffff", b"\xf4\x90\x80\x80"),
]

ESCAPE_CASES: list[bytes] = [
    rb'"\u0000"',
    rb'"\u001f"',
    rb'"\u007f"',
    rb'"\u0080"',
    rb'"\u07ff"',
    rb'"\u0800"',
    rb'"\uffff"',
    rb'"\uD83D\uDE80"',
    rb'"\uD800\uDC00"',
    rb'"\uDBFF\uDFFF"',
    rb'"\uD800"',
    rb'"\uD800a"',
    rb'"\uD800\n"',
    rb'"\uDC00"',
    rb'"\uDC00\uD800"',
    rb'"\uD800\uD800\uDC00"',
    rb'"\u"',
    rb'"\u1"',
    rb'"\u12"',
    rb'"\u123"',
    rb'"\u123G"',
    rb'"\u-123"',
    rb'"\x41"',
    rb'"\a"',
    rb'"\\"',
    rb'"\\\""',
    rb'{"\uD83D\uDE80":"\u0000"}',
    rb'{"\uD800":1}',
    rb'{"a\u0000b":1,"a\u0000c":2}',
]

NUMERIC_CASES: list[bytes] = [
    b"0",
    b"-0",
    b"0.0",
    b"-0.0",
    b"00",
    b"01",
    b"-01",
    b"+1",
    b"1.",
    b".5",
    b"-",
    b"-.",
    b"1e",
    b"1e+",
    b"1e-",
    b"1e+0",
    b"1e-0",
    b"1E10",
    b"9007199254740991",
    b"9007199254740992",
    b"9007199254740993",
    b"-9007199254740992",
    b"9223372036854775807",
    b"9223372036854775808",
    b"18446744073709551615",
    b"18446744073709551616",
    b"-9223372036854775808",
    b"-9223372036854775809",
    b"9" * 50,
    b"-" + b"9" * 50,
    b"1" + b"0" * 400,
    b"5e-324",
    b"2.5e-324",
    b"1e-324",
    b"-5e-324",
    b"2.225073858507201e-308",
    b"2.2250738585072014e-308",
    b"1.7976931348623157e+308",
    b"-1.7976931348623157e+308",
    b"1.7976931348623159e+308",
    b"1e309",
    b"-1e309",
    b"1e-400",
    b"-1e-400",
    b"1e999999999",
    b"1e-999999999",
    b"1." + b"0" * 400 + b"1",
    b"0." + b"0" * 400 + b"1e400",
    b"NaN",
    b"Infinity",
    b"-Infinity",
    b"nan",
    b"inf",
]

DEEP_DEPTHS = [31, 32, 33, 64, 128, 254, 255, 512, 1023, 1024, 1025, 2048, 5000]


def _build_structured_cases() -> list[tuple[str, str, Any]]:
    """Build deterministic structured cases: (category, input_mode, payload_spec)."""
    cases: list[tuple[str, str, Any]] = []

    # 1. The corpus as it is
    for _, data in load_corpus():
        cases.append(("corpus", "bytes", data))

    # 2. Types of input, released and non-contiguous views among them
    sample_docs = [
        b'{"a":1,"b":[true,false,null,"hi"]}',
        b'{"k":"' + (b"x" * 128) + b'"}',
        b"[1,2,3]",
        b'""',
    ]
    for doc in sample_docs:
        cases.append(("input_bytearray", "bytearray", doc))
        cases.append(("input_str", "str", doc.decode("utf-8")))
        cases.append(("input_mv_full", "mv_full", doc))
        cases.append(("input_mv_ba", "mv_ba", doc))
        cases.append(("input_mv_slice", "mv_slice", b"XXXX" + doc + b"YYYY"))
        cases.append(("input_mv_strided", "mv_strided", doc))
        cases.append(("input_mv_reversed", "mv_reversed", doc))
        cases.append(("input_mv_cast_2d", "mv_cast_2d", doc))
        cases.append(("input_mv_released_bytes", "mv_released_bytes", doc))
        cases.append(("input_mv_released_ba", "mv_released_ba", doc))
        cases.append(("input_mv_released_ba_cleared", "mv_released_ba_cleared", doc))
    cases.append(("input_mv_released_large_ba", "mv_released_large_ba", b'{"a":1}'))

    # str with lone surrogates / non-ASCII kinds
    cases.append(("input_str_surrogate", "str", '"\ud800"'))
    cases.append(("input_str_ucs1", "str", '{"é":"üÿ"}'))
    cases.append(("input_str_ucs2", "str", '{"€":"中文"}'))
    cases.append(("input_str_ucs4", "str", '{"🚀":"𝄞😀"}'))

    # 3. Invalid UTF-8 across SIMD alignment offsets
    for name, seq in INVALID_UTF8_SEQS:
        for pad in (0, 1, 15, 16, 17, 31, 32, 33, 63, 64):
            cases.append((f"utf8_{name}", "bytes", b'"' + (b"a" * pad) + seq + b'"'))
        cases.append((f"utf8_bare_{name}", "bytes", seq))

    # 4. \u escapes & surrogates at SIMD offsets
    for esc in ESCAPE_CASES:
        cases.append(("escape", "bytes", esc))
        if esc.startswith(b'"') and esc.endswith(b'"'):
            inner = esc[1:-1]
            for pad in (15, 16, 32):
                cases.append(("escape_pad", "bytes", b'"' + (b"x" * pad) + inner + b'"'))

    # 5. Numeric edge forms
    for num in NUMERIC_CASES:
        cases.append(("numeric", "bytes", num))
        cases.append(("numeric_arr", "bytes", b"[" + num + b"]"))

    # 6. Truncation at every offset of representative JSON docs
    trunc_targets = [
        b'{"key":"value\\n\\u00e9\\ud83d\\ude80","num":-123.45e-6,"b":[true,false,null]}',
        '{"é":"🚀","arr":[1,2,3]}'.encode("utf-8"),
    ]
    for doc in trunc_targets:
        for off in range(len(doc)):
            cases.append(("truncate", "bytes", doc[:off]))

    # 7. Deep nesting (arrays, objects, alternating)
    for d in DEEP_DEPTHS:
        cases.append(("deep_arr", "bytes", (b"[" * d) + (b"]" * d)))
        cases.append(("deep_obj", "bytes", (b'{"a":' * d) + b"1" + (b"}" * d)))
        half = d // 2
        cases.append(("deep_alt", "bytes", (b'[{"a":' * half) + b"0" + (b"}]" * half)))

    # 8. Large documents
    cases.append(("large_str", "bytes", b'"' + (b"a" * 1_000_000) + b'"'))
    cases.append(("large_ws", "bytes", (b" " * 500_000) + b"[1]" + (b"\n" * 500_000)))
    cases.append(("large_arr", "bytes", b"[" + b",".join(b"1" for _ in range(50_000)) + b"]"))

    return cases


_STRUCTURED_CACHE: list[tuple[str, str, Any]] | None = None


def get_structured_cases() -> list[tuple[str, str, Any]]:
    global _STRUCTURED_CACHE
    if _STRUCTURED_CACHE is None:
        _STRUCTURED_CACHE = _build_structured_cases()
    return _STRUCTURED_CACHE


# ---------------------------------------------------------------------------
# Random changes to the corpus, after them
# ---------------------------------------------------------------------------


def mutate_bytes(rng: random.Random, seed_data: bytes) -> bytes:
    buf = bytearray(seed_data[:4096])  # cap mutation seed size for speed
    if not buf:
        buf = bytearray(b"{}")
    n_ops = rng.randint(1, 5)
    for _ in range(n_ops):
        op = rng.choice(
            [
                "bitflip",
                "byteflip",
                "insert_byte",
                "delete_slice",
                "dup_slice",
                "truncate",
                "inject_utf8",
                "inject_escape",
                "inject_token",
                "splice",
            ]
        )
        if not buf:
            buf.extend(b"null")
        pos = rng.randint(0, len(buf) - 1)
        if op == "bitflip":
            buf[pos] ^= 1 << rng.randint(0, 7)
        elif op == "byteflip":
            buf[pos] = rng.choice([0x00, 0x0A, 0x20, 0x22, 0x5C, 0x7F, 0x80, 0xC0, 0xED, 0xFF, rng.randint(0, 255)])
        elif op == "insert_byte":
            buf.insert(pos, rng.randint(0, 255))
        elif op == "delete_slice":
            end = min(len(buf), pos + rng.randint(1, max(1, len(buf) // 4)))
            del buf[pos:end]
        elif op == "dup_slice":
            end = min(len(buf), pos + rng.randint(1, 32))
            chunk = bytes(buf[pos:end])
            buf[pos:pos] = chunk * rng.randint(1, 4)
        elif op == "truncate":
            del buf[pos:]
        elif op == "inject_utf8":
            _, seq = rng.choice(INVALID_UTF8_SEQS)
            buf[pos:pos] = seq
        elif op == "inject_escape":
            esc = rng.choice([rb"\uD800", rb"\uDC00", rb"\u0000", rb"\u12", rb"\\", rb'\"', rb"\n"])
            buf[pos:pos] = esc
        elif op == "inject_token":
            tok = rng.choice([b"[", b"]", b"{", b"}", b":", b",", b'"', b"null", b"true", b"false", b"-0", b"1e309"])
            buf[pos:pos] = tok
        else:  # splice
            corpus = load_corpus()
            _, other = rng.choice(corpus)
            other_slice = other[:256]
            if other_slice:
                a = rng.randint(0, len(other_slice) - 1)
                b = min(len(other_slice), a + rng.randint(1, 64))
                buf[pos:pos] = other_slice[a:b]
        if len(buf) > 16384:
            del buf[16384:]
    return bytes(buf)


def _spaces(rng: random.Random) -> str:
    return "".join(rng.choices(" \n\r\t", k=rng.choice([1, 2, 17]))) if rng.random() < 0.15 else ""


def _valid_string(rng: random.Random) -> str:
    out = []
    for _ in range(rng.choice([0, 1, 3, 7, 8, 15, 16, 17, 31, 33, 70])):
        kind = rng.random()
        if kind < 0.8:
            out.append(rng.choice("abcXYZ 0189_-/{}[]:,"))
        elif kind < 0.88:
            out.append(rng.choice(["\\n", "\\t", "\\r", "\\b", "\\f", "\\/", "\\\\", '\\"']))
        elif kind < 0.94:
            out.append(rng.choice("\x7f\x80éÿĀ߿ࠀ中\uffff\U00010000🚀\U0010ffff"))
        else:
            code = rng.choice([rng.randrange(0xD800), rng.randrange(0xE000, 0x110000)])
            units = [code] if code < 0x10000 else [0xD800 + ((code - 0x10000) >> 10), 0xDC00 + (code & 0x3FF)]
            out += [f"\\u{u:04x}" if rng.random() < 0.5 else f"\\u{u:04X}" for u in units]
    return '"' + "".join(out) + '"'


def _valid_number(rng: random.Random) -> str:
    text = rng.choice(["", "-"]) + str(rng.getrandbits(rng.choice([1, 4, 16, 32, 53, 63, 64, 65, 100])))
    if rng.random() < 0.5:
        if rng.random() < 0.7:
            text += "." + "".join(rng.choices("0123456789", k=rng.choice([1, 2, 5, 17, 25])))
        if rng.random() < 0.4:
            text += rng.choice("eE") + rng.choice(["", "+", "-"]) + str(rng.randrange(270))
    return text


def valid_document(rng: random.Random, depth: int = 0) -> str:
    """A document that every parser has to accept. Its numbers fit into a float."""
    kind = rng.random() * (1.0 if depth < 6 else 0.6)
    if depth == 0:
        kind = max(kind, 0.3)  # fewer documents of one word
    if kind < 0.1:
        text = rng.choice(["null", "true", "false"])
    elif kind < 0.35:
        text = _valid_number(rng)
    elif kind < 0.6:
        text = _valid_string(rng)
    else:
        count = rng.choice([0, 1, 2, 3, 5, 9])
        items = [valid_document(rng, depth + 1) for _ in range(count)]
        if kind < 0.8:
            text = "[" + (",".join(items) or _spaces(rng)) + "]"
        else:
            members = [_spaces(rng) + _valid_string(rng) + _spaces(rng) + ":" + item for item in items]
            text = "{" + (",".join(members) or _spaces(rng)) + "}"
    return _spaces(rng) + text + _spaces(rng)


def generate_loads_case(seed: int, case_id: int) -> tuple[str, str, Any]:
    """Return (category, input_mode, payload) for (seed, case_id)."""
    structured = get_structured_cases()
    if case_id < len(structured):
        return structured[case_id]

    rng = random.Random(((seed & 0xFFFFFFFF) << 32) ^ case_id ^ 0x9E3779B97F4A7C15)
    if rng.random() < 0.3:
        text = valid_document(rng)
        mode = rng.choice(["bytes", "bytes", "bytearray", "str", "mv_full", "mv_ba"])
        return "valid", mode, text if mode == "str" else text.encode("utf-8")
    corpus = load_corpus()
    # Small/medium seeds preferred for fast high-throughput fuzzing
    small_seeds = [d for _, d in corpus if len(d) <= 65536] or [d for _, d in corpus]
    base = rng.choice(small_seeds)
    mutated = mutate_bytes(rng, base)

    mode = rng.choices(
        [
            "bytes",
            "bytearray",
            "str_if_utf8",
            "mv_full",
            "mv_slice",
            "mv_ba",
            "mv_strided",
            "mv_released_bytes",
            "mv_released_ba_cleared",
        ],
        weights=[55, 10, 12, 6, 5, 4, 3, 3, 2],
        k=1,
    )[0]
    if mode == "str_if_utf8":
        try:
            return "mut_str", "str", mutated.decode("utf-8")
        except UnicodeDecodeError:
            return "mut_bytes", "bytes", mutated
    if mode == "mv_slice":
        return "mut_mv_slice", "mv_slice", b"XXXX" + mutated + b"YYYY"
    return f"mut_{mode}", mode, mutated


def materialize_input(mode: str, payload: Any) -> tuple[Any, bytes | str | None, bool]:
    """Build the actual input object for ``lib.loads``.

    Returns ``(input_obj, stdlib_equivalent_or_None, must_reject)``.
    ``must_reject`` is True for released or non-contiguous memoryviews.
    """
    if mode == "bytes":
        return payload, payload, False
    if mode == "bytearray":
        ba = bytearray(payload)
        return ba, bytes(payload), False
    if mode == "str":
        return payload, payload, False
    if mode == "mv_full":
        mv = memoryview(payload)
        return mv, payload, False
    if mode == "mv_ba":
        ba = bytearray(payload)
        mv = memoryview(ba)
        return mv, bytes(payload), False
    if mode == "mv_slice":
        mv = memoryview(payload)[4:-4]
        return mv, payload[4:-4], False
    if mode == "mv_strided":
        # Non-contiguous slice (step=2)
        raw = payload if len(payload) >= 4 else b"a1b2c3d4"
        mv = memoryview(raw)[::2]
        return mv, None, True
    if mode == "mv_reversed":
        raw = payload if len(payload) >= 4 else b"1234"
        mv = memoryview(raw)[::-1]
        return mv, None, True
    if mode == "mv_cast_2d":
        raw = payload
        if len(raw) < 4:
            raw = b"{}  "
        even = raw[: (len(raw) // 2) * 2]
        mv = memoryview(even).cast("B", shape=(2, len(even) // 2))
        return mv, bytes(even), False
    if mode == "mv_released_bytes":
        mv = memoryview(payload)
        mv.release()
        return mv, None, True
    if mode == "mv_released_ba":
        ba = bytearray(payload)
        mv = memoryview(ba)
        mv.release()
        return mv, None, True
    if mode == "mv_released_ba_cleared":
        ba = bytearray(payload + (b" " * 256))
        mv = memoryview(ba)
        mv.release()
        ba.clear()
        del ba
        gc.collect()
        return mv, None, True
    if mode == "mv_released_large_ba":
        ba = bytearray(payload + (b" " * (256 * 1024)))
        mv = memoryview(ba)
        mv.release()
        ba.clear()
        del ba
        gc.collect()
        return mv, None, True
    return payload, payload, False


# ---------------------------------------------------------------------------
# Running them
# ---------------------------------------------------------------------------


def work(w: Worker) -> None:
    for cid in w.cases():
        cat, mode, payload = generate_loads_case(w.seed, cid)
        inp, same, must_reject = materialize_input(mode, payload)
        w.mark(f"{cat}:lib")
        value: Any = None
        error: Exception | None = None
        try:
            value = w.lib.loads(inp)
            w.accepted += 1
        except Exception as exc:
            error = exc

        if must_reject:  # whatever another library does
            if error is None:
                w.report(cat, "accepted_invalid_memoryview", f"{mode} returned {value!r}")
            continue

        if error is not None and cat == "valid" and not (w.lib.is_stdlib and mode.startswith("mv_")):  # json takes no views
            w.report(cat, "rejected_valid", f"{mode}: {error!r}")
            continue

        if error is None and not w.lib.is_stdlib:
            try:
                expected = json.loads(same)
            except Exception:
                pass
            else:
                ok, diff = values_equal_exact(value, expected, allow_bigint_as_float=True, check_dict_order=True)
                if not ok:
                    w.report(cat, "differs_from_json", diff)
                    continue

        if w.ref is None:
            continue
        ref_inp, _, _ = materialize_input(mode, payload)
        ref_value: Any = None
        ref_error: Exception | None = None
        w.mark(f"{cat}:ref")
        try:
            ref_value = w.ref.loads(ref_inp)
        except Exception as exc:
            ref_error = exc
        w.compared += 1
        if (error is None) != (ref_error is None):
            w.report(cat, "ref_accepts_other_input", f"{mode}: {error!r}, reference: {ref_error!r}")
        elif error is None:
            ok, diff = values_equal_exact(value, ref_value, check_dict_order=True)
            if not ok:
                w.report(cat, "ref_result_differs", diff)


def _code(lib_name: str, mode: str, payload: Any) -> str:
    return (f"import {lib_name} as lib\nfrom verify.fuzz_loads import materialize_input\n\n"
            f"document, _, _ = materialize_input({mode!r}, {payload!r})\n"
            "print(repr(lib.loads(document))[:1000])\n")


def _minimize(target: Target, mode: str, payload: Any, f: Finding) -> Any:
    """A shorter document with the same effect."""

    def triggers(cand: Any) -> bool:
        return target.run_code(_code(target.lib, mode, cand))[0] == f.kind

    chunk, steps = len(payload) // 2, 0
    while chunk and steps < 40:
        i, changed = 0, False
        while i < len(payload) and steps < 40:
            cand = payload[:i] + payload[i + chunk :]
            steps += 1
            if triggers(cand):
                payload, changed = cand, True
            else:
                i += chunk
        if not changed:
            chunk //= 2
    return payload


def run_suite(target: Target, *, seconds: float = 15.0, seed: int = 1, workers: int = 2) -> SuiteResult:
    result = supervise("loads", __file__, target, seconds=seconds, seed=seed, workers=workers, batch_size=400)
    for f in result.findings:
        _, mode, payload = generate_loads_case(seed, f.case_id)
        # A command line has a limited length.
        if f.shows == "alone" and f.kind in ("crash", "hang") and len(payload) < 30_000:
            payload = _minimize(target, mode, payload, f)
        write_repro(__file__, target, f, _code(target.lib, mode, payload), f"{mode} {repr(payload)[:100]}")
    return result


if __name__ == "__main__":
    raise SystemExit(suite_main("Documents for loads", run_suite, work))
