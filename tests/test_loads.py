"""loads: conformance, API behaviour, error reporting."""

import ctypes
import json

import pytest

import needs
from test_loads_common import (ERR, FIXTURE_NAMES, FIXTURES, ORJSON_DATA, check_same, exact, outcome,
                               std_loads, variants)

import braced


# ---- conformance -----------------------------------------------------------

def _suite(prefix):
    d = ORJSON_DATA / "parsing"
    return sorted(p.name for p in d.glob(prefix + "*")) if d.is_dir() else []


@pytest.mark.parametrize("name", _suite("y_"))
def test_jsontestsuite_accept(name):
    raw = (ORJSON_DATA / "parsing" / name).read_bytes()
    want = exact(std_loads(raw))
    for kind, v in variants(raw):
        assert exact(braced.loads(v)) == want, kind


@pytest.mark.parametrize("name", _suite("n_"))
def test_jsontestsuite_reject(name):
    raw = (ORJSON_DATA / "parsing" / name).read_bytes()
    for _, v in variants(raw):
        with pytest.raises(braced.JSONDecodeError):
            braced.loads(v)


@pytest.mark.parametrize("name", _suite("i_"))
def test_jsontestsuite_implementation_defined(name):
    orjson = needs.module("orjson")
    check_same(orjson, (ORJSON_DATA / "parsing" / name).read_bytes())


def test_suites_are_complete():
    needs.data()
    assert len(_suite("y_")) >= 90 and len(_suite("n_")) >= 180 and len(_suite("i_")) >= 30


@pytest.mark.parametrize("sub", ["jsonchecker", "roundtrip", "transform"])
def test_other_upstream_data(sub):
    needs.data()
    orjson = needs.module("orjson")
    files = [p for p in sorted((ORJSON_DATA / sub).iterdir()) if p.is_file()]
    assert files
    for p in files:
        check_same(orjson, p.read_bytes())


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixtures(name):
    needs.data()
    raw = (FIXTURES / f"{name}.json").read_bytes()
    want = exact(std_loads(raw))
    for kind, v in variants(raw):
        assert exact(braced.loads(v)) == want, kind
    for indent in (None, 1, 2, 4, "\t", 17, 33):
        again = json.dumps(json.loads(raw), indent=indent).encode()
        assert exact(braced.loads(again)) == want


# ---- values ----------------------------------------------------------------

@pytest.mark.parametrize("doc,want", [
    ("null", None), ("true", True), ("false", False), ("0", 0), ('""', ""), ("[]", []), ("{}", {}),
    (" \t\r\n[ ] \n", []), ("[ [ ] , { } ]", [[], {}]), ('{"a":1,"a":2}', {"a": 2}),
    ('{"":{"":[""]}}', {"": {"": [""]}}), ("[1,2]", [1, 2]), ("[1 , 2]", [1, 2]), ("[1, 2,3]", [1, 2, 3]),
    ("[1.5,-2]", [1.5, -2]), ("[1,[2,3]]", [1, [2, 3]]), ("[1]", [1]), ('[1,"a"]', [1, "a"]),
    (r'"\"\\\/\b\f\n\r\t\u00e9\ud83d' + r'\ude80"', "\"\\/\b\f\n\r\té🚀"), (r'"\u0000"', "\0"),
])
def test_values(doc, want):
    for _, v in variants(doc.encode()):
        assert exact(braced.loads(v)) == exact(want)


def test_duplicate_keys_last_wins_first_position():
    assert list(braced.loads('{"a":1,"b":2,"a":3,"c":4,"b":5}').items()) == [("a", 3), ("b", 5), ("c", 4)]
    many = "{" + ",".join('"k%d":%d' % (i % 7, i) for i in range(1000)) + "}"
    assert braced.loads(many) == json.loads(many)


def test_containers_of_every_size():
    """Covers stack growth, dict presizing classes and early-created parents."""
    for n in list(range(0, 100)) + [511, 512, 513, 1023, 1025, 5000]:
        for child in (1, "s", [], {}, [1], {"k": 1}):
            a = [child] * n
            d = {"k%d" % i: child for i in range(n)}
            mixed = [1] * n + [child] + [2]
            for obj in (a, d, mixed, {"x": d, "y": a}, [a, d]):
                got = braced.loads(json.dumps(obj))
                assert exact(got) == exact(obj)


def test_results_are_fresh_and_mutable():
    doc = b'{"a":[],"b":{},"c":[[]]}'
    x, y = braced.loads(doc), braced.loads(doc)
    x["a"].append(1)
    x["b"]["z"] = 1
    x["c"][0].append(1)
    x["new"] = 1
    assert y == braced.loads(doc) == {"a": [], "b": {}, "c": [[]]}


def test_dicts_stay_usable_after_parsing():
    d = braced.loads(json.dumps({"k%d" % i: {"v": [i]} for i in range(50)}))
    for i in range(50, 500):
        d["k%d" % i] = i
    for i in range(0, 500, 2):
        del d["k%d" % i]
    assert sorted(d) == sorted("k%d" % i for i in range(1, 500, 2))


# ---- input types -----------------------------------------------------------

def test_wrong_types():
    class S(str):
        pass

    for v in (None, 1, 1.5, [], {}, (), object(), S("[1]"), type):
        with pytest.raises(braced.JSONDecodeError, match="Input must be bytes, bytearray, memoryview, or str"):
            braced.loads(v)


def test_signature():
    with pytest.raises(TypeError):
        braced.loads()
    with pytest.raises(TypeError):
        braced.loads("1", "2")
    with pytest.raises(TypeError):
        braced.loads(obj="1")


def test_surrogates_in_str_are_rejected():
    for s in ('"\ud800"', '"\ud83d' + '\ude80"', '"\udcff"', "\udcff", '["a", "\ud800"]'):
        with pytest.raises(braced.JSONDecodeError) as e:
            braced.loads(s)
        assert e.value.__cause__ is None and e.value.__context__ is None


# ---- errors ----------------------------------------------------------------

ERRORS = [
    ("", "Input is a zero-length, empty document", 0),
    (" \n ", "input data is empty", 0),
    ("[", "unexpected end of data", 1),
    ("[1,]", "trailing comma is not allowed", 2),
    ("[1 ,\n ]", "trailing comma is not allowed", 3),
    ('{"a":1,}', "trailing comma is not allowed", 6),
    ("[,]", "unexpected character, expected a JSON value", 1),
    ("{,}", "unexpected character, expected a string key", 1),
    ("[1 2]", "unexpected character, expected ',' or ']'", 3),
    ('{"a" 1}', "unexpected character, expected ':' after key", 5),
    ('{"a":1]', "unexpected character, expected ',' or '}'", 6),
    ("[]]", "unexpected content after document", 2),
    ("tru", "unexpected end of data", 3),
    ("trux", "invalid literal, expected 'true'", 0),
    ("[01]", "number with leading zero is not allowed", 1),
    ("[-]", "no digit after sign", 2),
    ("[1.]", "no digit after decimal point", 3),
    ("[1e]", "no digit after exponent sign", 3),
    ("[1e999]", "number is infinity when parsed as double", 1),
    ('"\t"', "unexpected control character in string", 1),
    (r'"é\x"', "invalid escaped sequence in string", 2),
    (r'"\ud800"', "no low surrogate in string", 1),
    (r'"\ud800' + r'\u0041"', "invalid low surrogate in string", 1),
    (r'"\udc00"', "invalid high surrogate in string", 1),
    (chr(0xfeff) + "[]", "UTF-8 byte order mark (BOM) is not supported", 0),
    ('["日本","🚀", x]', "unexpected character, expected a JSON value", 11),
]


@pytest.mark.parametrize("doc,msg,pos", ERRORS)
def test_error_message_and_position(doc, msg, pos):
    for _, v in variants(doc.encode()):
        with pytest.raises(braced.JSONDecodeError) as e:
            braced.loads(v)
        assert (e.value.msg, e.value.pos) == (msg, pos)
        assert isinstance(e.value, json.JSONDecodeError) and isinstance(e.value, ValueError)
        assert e.value.doc == (doc if doc else "")
    # The same error deep inside a long document, i.e. not in the tail buffer.
    if doc.strip() and pos and not doc.startswith('"') and doc != "[]]":
        long = '["%s",' % ("é" * 300) + doc
        with pytest.raises(braced.JSONDecodeError) as e:
            braced.loads(long + " " * 300 if msg != "unexpected end of data" else long)
        assert (e.value.msg, e.value.pos) == (msg, pos + 304)


def test_errors_match_orjson():
    orjson = needs.module("orjson")
    for doc, _, _ in ERRORS:
        check_same(orjson, doc.encode())


def test_line_and_column():
    with pytest.raises(braced.JSONDecodeError) as e:
        braced.loads('{\n  "a": "é",\n  "b": x\n}')
    assert (e.value.lineno, e.value.colno, e.value.pos) == (3, 8, 21)


def test_outcome_helper_distinguishes_types():
    assert exact(1) != exact(1.0) != exact(True) and exact(0.0) != exact(-0.0)
    assert outcome(braced.loads, "x")[0] is ERR


def _like_json(doc):
    try:
        want = std_loads(doc)
        json.dumps(want, ensure_ascii=False).encode()  # `json` takes surrogates without a partner
    except ValueError:
        want = ERR
    for _, v in variants(doc):
        got = outcome(braced.loads, v)[0]
        assert got is ERR if want is ERR else got == exact(want), doc
    if want is ERR and b'"' in doc:
        # With this in front, the string is read by the general code. The error must be the same one.
        at = doc.index(b'"') + 1
        with pytest.raises(braced.JSONDecodeError) as e:
            braced.loads(doc)
        with pytest.raises(braced.JSONDecodeError) as general:
            braced.loads(doc[:at] + rb"\u0041" + doc[at:])
        assert (e.value.msg, e.value.pos) == (general.value.msg, general.value.pos - 6 * (general.value.pos > at)), doc


def test_escapes_at_every_place_of_a_block():
    """64 bytes from the first escape on are looked at together, and runs of backslashes by their position there."""
    for before in (0, 1, 15, 16, 17, 40):
        for at in (*range(0, 8), *range(26, 36), *range(56, 72)):
            for run in (1, 2, 3, 4, 5, 8, 31, 32, 33, 62, 63, 64, 65):
                # an odd run escapes the quote, which is then not the end
                text = "a" * before + r"\n" + "b" * at + "\\" * run
                for end in ('"', 'n"', 'nc\\"d"', '"d"', 'x"', ""):
                    _like_json(('"' + text + end).encode())
                _like_json(('["' + text + 'n",1,"' + text + 't\\\\"]').encode())


def test_lengths_of_the_pieces_between_escapes():
    """Pieces of up to 16 bytes are copied with 16 bytes at once, but only where the str has room for them."""
    lengths = (0, 1, 3, 4, 7, 8, 9, 13, 14, 15, 16, 17, 18, 31, 32, 33)
    # From 64 bytes after the first escape on, another function copies the pieces.
    as_utf8 = ctypes.pythonapi.PyUnicode_AsUTF8AndSize      # of ASCII: the characters in the str itself
    as_utf8.argtypes = [ctypes.py_object, ctypes.POINTER(ctypes.c_ssize_t)]
    as_utf8.restype = ctypes.POINTER(ctypes.c_ubyte)
    size = ctypes.c_ssize_t()
    for first in (0, 1, 5, 15, 16, 17, 33, 70):
        for middle in (*lengths, 60, 70):
            for last in (*lengths, 60, 70):
                pieces = "a" * first, "b" * middle, "c" * last
                got = braced.loads(r'["%s\n%s\"%s",1]' % pieces + " " * 90)
                assert got == ['%s\n%s"%s' % pieces, 1]
                assert as_utf8(got[0], size)[size.value] == 0, pieces    # nothing was written behind the characters
                assert braced.loads(r'["%s\\%s\u00e9%s",1]' % pieces + " " * 90) == ["%s\\%s\xe9%s" % pieces, 1]
                for wrong in (r"\x", r"\u00g0", r"\0", r"\ "):
                    _like_json((r'["%s\t%s' % pieces[:2] + wrong + r'%s\n",1]' % pieces[2] + " " * 90).encode())


def test_special_bytes_around_the_end_of_a_short_string():
    """What is after the end must not matter, and what is before it always must."""
    for length in (*range(0, 20), *range(45, 70)):
        for special in (b"\x01", b"\x1f", b"\x7f", b"\x80", b"\xff", "é".encode(), b"\\u0041", b"\\ud800", b"\\x", b"\\/", b"\n"):
            for doc in (b'["\\t%s%s%s"]', b'["\\t%s%s%s\\\\"]'):
                for at in {0, length // 2, length}:
                    _like_json(doc % (b"a" * at, special, b"b" * (length - at)))
            _like_json(b'["\\t' + b"a" * length + b'",' + special + b"]")
            _like_json(b'["\\t' + b"a" * length + b'","' + special + b'"]')
            _like_json(b'["\\t' + b"a" * length + special + b",1]")  # valid if this were the end


def test_runs_of_backslashes_from_the_first_escape_on():
    for first in (1, 2, 3, 4, 5, 6, 31, 32, 33, 61, 62, 63, 64, 65, 66, 127, 128):
        for second in (0, 1, 2, 3, 4, 5):
            for end in ('"', 'n"', 'n\\""', '"d"', "\x01\"", '\x80"', 'é"', "", 'u0041"', 'x"'):
                text = '"' + "\\" * first + ("a" + "\\" * second) * (second > 0) + end
                for doc in (text, '{%s:1,"k":[%s]}' % (text, text)):
                    _like_json(doc.encode())


@pytest.mark.parametrize("length", [0, 5, 14, 15, 16, 17, 40, 47, 48, 60, 61, 62, 63])
def test_escapes_at_every_distance_from_the_end_of_the_input(length):
    """The block that is searched must fit into what is left."""
    for before in (0, 80, 130):
        for middle in (b"", rb"\t", rb"\\"):
            text = b'["' + b"a" * before + rb"\n" + b"b" * (length - length // 3) + middle + b"c" * (length // 3) + b'"'
            for pad in range(0, 150):
                doc = bytearray(text + b" " * pad + b"]")
                assert exact(braced.loads(doc)) == exact(std_loads(doc)), doc


def test_repeated_import_is_harmless():
    import importlib
    import braced._braced as core
    importlib.reload(core)
    assert braced.loads('{"a":[1,"xy"]}') == {"a": [1, "xy"]}


@pytest.mark.parametrize("after", [0, 1, 70, 300])
@pytest.mark.parametrize("form", ["[%s]", '{"key": %s}', "{%s: 1}", "%s"])
def test_every_length_of_a_string(form, after):
    """The end, an escape, other characters and errors after every number of plain characters, with and without more
    input behind them, against `json`. What lies behind the end of a memoryview must not matter; a bytearray is parsed
    from a copy of exactly its size, which the sanitizers watch."""
    text = "The quick brown fox jumps over the lazy dog, 0123456789. " * 8
    for n in range(340):
        for end in ('"', '\\n"', '\\\\"', 'é"', '日本語"', '\x7f"', "\n", "\x1f", "\\x", ""):
            doc = form % f'"{text[:n]}{end}' + " " * after
            raw = doc.encode()
            forms = [doc, raw, bytearray(raw), memoryview(raw + b'plain"]}: 1}')[:len(raw)]]
            try:
                want = json.loads(doc)
            except json.JSONDecodeError as e:
                for data in forms:
                    with pytest.raises(json.JSONDecodeError) as got:
                        braced.loads(data)
                    assert got.value.pos == (e.pos if end else len(doc)), (type(data), doc)
            else:
                for data in forms:
                    assert braced.loads(data) == want, (type(data), doc)
