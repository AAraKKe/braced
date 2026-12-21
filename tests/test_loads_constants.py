"""Rows of true, false and null in lists, which loads reads in a loop of their own."""

import json
import random
import sys

import pytest

import braced

SEED = 20261220
CONSTANTS = [True, False, None]


def check(row):
    for separators in ((",", ":"), (", ", ": "), (" , ", ":"), (",  ", ":"), (",\n", ":")):
        text = json.dumps(row, separators=separators)
        for doc in (text, text + " " * 200, '{"a":%s,"b":[%s]}' % (text, text)):  # also where the copy of the end begins
            assert repr(braced.loads(doc)) == repr(json.loads(doc)), doc


def test_rows():
    r = random.Random(SEED)
    others = [0, 7, 1000, -1, 1.5, "a", "", "true", [], [True, None], {}, {"a": None}]
    for a in CONSTANTS:
        for b in CONSTANTS:
            for c in CONSTANTS:
                check([a, b, c])
                check([a, b, c] * 30)
    for n in (*range(1, 12), 40, 130, 600):
        for x in others:
            for i in {0, 1, 2, n // 2, n - 2, n - 1} & set(range(n)):
                row = r.choices(CONSTANTS, k=n)
                row[i] = x
                check(row)
    for _ in range(300):
        check([r.choice(CONSTANTS if r.random() < 0.8 else others) for _ in range(r.randrange(60))])


def test_room_for_references():
    """It grows at 512 references and each time that it is full."""
    for n in (510, 511, 512, 513, 514, 1023, 1024, 1025, 2049, 5000):
        check([None] * n)
        check(["a", *[True] * n, "b"])
        check(["a"] * n + [False, *[True, None] * 350])  # the first item of the row takes the last place
    # many short rows first, after which the parser no longer looks for longer ones
    check([[True, False]] * 100 + [CONSTANTS * 30] * 3)
    check([True, 1, None, 2] * 100 + CONSTANTS * 30)


def test_end_of_input():
    """In a buffer without a byte behind it."""
    for word, value in (("true", True), ("false", False), ("null", None)):
        for n in range(1, 60):
            doc = "[%s]" % ",".join([word] * n)
            assert braced.loads(bytearray(doc.encode())) == [value] * n
            for cut in range(1, 8):
                with pytest.raises(braced.JSONDecodeError):
                    braced.loads(bytearray(doc[:-cut].encode()))


def test_errors():
    """The errors and their places are those that the general loop reports for the same text."""
    bad = ["", "t", "tru", "truf", "True", "fals", "falsy", "alse", "aalse", "ffalse", "falsetrue", "nul", "nulL", "Null", "ull", "rue", "nan",
           "NaN", "v", "vtrue", "valse", "truee", "nulll", "falsee", "true:", "null}", "false\x00", "\x00\x00\x00\x00", "\x10\x00\x00\x00",
           "d\x00\x00\x00", "\x00true", "\x0bnull", "\xa0true", "drue", "~ull", "gfalse", "fnull", "ftrue", ",", "]x"]
    # one bit wrong at every place of every word
    for word in ("true", "false", "null"):
        for i in range(len(word)):
            bad += [word[:i] + chr(ord(word[i]) ^ 1 << bit) + word[i + 1:] for bit in range(7)]
    for end in (*bad, *(b + "," for b in bad), *(b + ",null,true]" for b in bad), "null", "true,", "false ", " ]x"):
        for n in (3, 4, 10, 520):
            for pad in ("", " " * 200):
                errors = []
                for item in ("null,", "{},", "null, ", "{}, "):
                    with pytest.raises(braced.JSONDecodeError) as e:
                        braced.loads("[" + item * n + end + pad)
                    errors.append((e.value.msg, e.value.pos - len(item) * n))
                assert errors[0] == errors[1] and errors[2] == errors[3], (end, n)


def test_every_first_byte():
    """Three bits of it select the word to compare with. Nothing but the three words may be accepted."""
    for byte in range(256):
        for rest in (b"rue", b"alse", b"ull", b"\x00\x00\x00"):
            word = bytes([byte]) + rest
            for form in (b"[null,%s,true]", b"[null, %s, true]"):
                for pad in (b"", b" " * 200):
                    doc = form % word + pad
                    if word in (b"true", b"false", b"null"):
                        assert braced.loads(doc) == json.loads(doc)
                    else:
                        with pytest.raises(braced.JSONDecodeError):
                            braced.loads(doc)


def test_other_text_in_place_of_a_space():
    for n in (2, 5, 40):
        for c in "xtfn0,[ \x00\t\n\"-":
            text = "[" + "true, " * n + "null," + c + "false,true, null]"
            try:
                want = json.loads(text)
            except ValueError:
                with pytest.raises(braced.JSONDecodeError):
                    braced.loads(text)
            else:
                assert braced.loads(text) == want


def test_references():
    """Each place in a list owns one reference, also if an error follows."""
    doc = "[%s]" % ",".join(["true", "false", "null"] * 4000)
    for text in (doc, doc[:-1] + ",x]"):
        before = [sys.getrefcount(v) for v in CONSTANTS]
        for _ in range(5):
            try:
                got = braced.loads(text)
            except braced.JSONDecodeError:
                got = None
            if got is not None and before[2] < 1 << 29:  # from Python 3.12 on they are immortal
                assert all(abs(sys.getrefcount(v) - n - 4000) < 100 for v, n in zip(CONSTANTS, before))
            got = None
        assert all(abs(sys.getrefcount(v) - n) < 100 for v, n in zip(CONSTANTS, before))
