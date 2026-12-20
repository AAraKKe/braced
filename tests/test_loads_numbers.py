"""Number parsing: bit-exact against float() / int().

Quick by default; `BRACED_NUM_N=10000000 pytest tests/test_loads_numbers.py` goes long.
"""

import json
import os
import random
import struct
import sys

import pytest

import needs
from test_loads_common import check_same, exact

import braced

N = int(os.environ.get("BRACED_NUM_N", "100000"))
SEED = int(os.environ.get("BRACED_FUZZ_SEED", "20261211"))
MAX = sys.float_info.max


def check_batch(texts):
    """Parse many literals in one document; each must equal float(text) bit for bit."""
    texts = [t for t in texts if abs(float(t)) <= MAX]
    got = braced.loads("[" + ",".join(texts) + "]")
    want = list(map(float, texts))
    if not all(type(g) is float for g in got) or struct.pack("%dd" % len(got), *got) != struct.pack(
            "%dd" % len(want), *want):
        for t, g, w in zip(texts, got, want):
            assert type(g) is float and struct.pack("d", g) == struct.pack("d", w), (t, g, w)


def rand_double(r):
    while True:
        d = struct.unpack("d", struct.pack("Q", r.getrandbits(64)))[0]
        if d == d and abs(d) <= MAX:
            return d


def forms(r, d):
    """Spellings of d, or of something close to it, that must all parse like float()."""
    k = r.randrange(8)
    if k <= 1:
        return repr(d) if "e" in repr(d) or "." in repr(d) else repr(d) + ".0"
    if k == 2:
        return "%.*e" % (r.randrange(0, 40), d)
    if k == 3:
        return "%.*E" % (r.randrange(14, 25), d)
    if k == 4:  # extra random digits after the shortest form
        m, _, e = ("%.17e" % d).partition("e")
        return m + str(r.getrandbits(r.choice((8, 64, 200)))) + "e" + e
    if k == 5:  # plain decimals around typical magnitudes
        return "%.*f" % (r.randrange(1, 25), r.uniform(-1, 1) * 10 ** r.randrange(0, 19))
    if k == 6:  # exact halfway point between two neighbours, possibly nudged
        return halfway(r, d)
    return "%d.%de%s%d" % (r.choice((1, -1)) * r.getrandbits(r.randrange(1, 70)), r.getrandbits(60),
                           r.choice(("", "+", "-")), r.randrange(0, 320))


def halfway(r, d):
    import math
    from fractions import Fraction
    # keep the exact expansion short enough to be quick; subnormals are covered below
    d = math.ldexp(1 + r.getrandbits(52) / 2**52, r.randrange(-80, 80))
    h = (Fraction(d) + Fraction(math.nextafter(d, math.inf))) / 2
    e = h.denominator.bit_length() - 1
    digits = str(h.numerator * 5**e)
    tail = r.choice(("", "0", "0" * 30 + "1", "1"))
    return "%s%se-%d" % (digits, tail, e + len(tail)) if r.random() < 0.9 else digits + "e-%d" % e


def test_random_doubles():
    r = random.Random(SEED)
    left = N
    while left > 0:
        check_batch([forms(r, rand_double(r)) for _ in range(1000)])
        left -= 1000


def test_uniform_and_short_decimals():
    r = random.Random(SEED + 1)
    for _ in range(max(1, N // 5000)):
        check_batch([repr(r.uniform(-1e6, 1e6)) for _ in range(1000)])
        check_batch(["%.*f" % (r.randrange(1, 18), r.uniform(-200, 200)) for _ in range(1000)])


HARD = [
    "0.0", "-0.0", "0e0", "-0e0", "0.0e999999999999999999999", "0e-99999999999999999999",
    "5e-324", "4.9406564584124654e-324", "2.4703282292062327e-324", "2.4703282292062328e-324",
    "2.4703282292062327208e-324", "2.47032822920623272088284396434110686182e-324",
    "2.47032822920623272088284396434110686183e-324", "1e-400", "1e-99999999999999999999",
    "2.2250738585072014e-308", "2.2250738585072011e-308", "2.2250738585072012e-308",
    "2.225073858507201136057409796709131975934819546351645648023426109724822222021076945516529523908135087914149158913039621106870086438694594645527657207407820621743379988141063267329253552286881372149012981122451451889849057222307285255133155755015914397476397983411801999323962548289017107081850690630666655994938275772572015763062690663332647565300009245888316433037779791869612049497390377829704905051080609940730262937128958950003583799967207254304360284078895771796150945516748243471030702609144621572289880258182545180325707018860872113128079512233426288368622321503775666622503982534335974568884423900265498198385487948292206894721689831099698365846814022854243330660339850886445804001034933970427567186443383770486037861622771738545623065874679014086723327636718751234567890123456789012345678901e-308",
    "1.7976931348623157e308", "1.7976931348623158e308", "179769313486231570" + "0" * 291,
    "17976931348623158079372897140530341507993413271003782693617377898044496829276475094664901797758720709633028641669288791094655554785194040263065748867150582068190890200070838367627385484581771153176447573027006985557136695962284291481986083493647529271907416844436551070434271155969950809304288017790417449779.0",
    "9007199254740993.0", "9007199254740992.5", "9007199254740993.00000000000000000000000000001",
    "9007199254740991.5", "4503599627370496.5", "4503599627370497.5", "1.00000000000000011102230246251565",
    "1.00000000000000011102230246251565404236316680908203125",
    "1.00000000000000011102230246251565404236316680908203124",
    "1.00000000000000011102230246251565404236316680908203126",
    "6.631236846766476e-316", "3.237883913302901289588352412501532174863037669423108059901297049552301970670676565786835742587799557860615776559838283435514391084153169252689190564396459577394618038928365305143463955100356696665629202017331344031730044369360205258345803431471660032699580731300954848363975548690010751530018881758184174569652173110473696022749934638425380623369774736560008997404060967498028389191878963968575439222206416981462690113342524002724385941651051293552601421155333430225237291523843322331326138431477823591142408800030775170625915670728657003151953664260769822494937951845801530895238439819708403389937873241463484205608000027270531106827387907791444918534771598750162812548862768493201518991668028251730299953143924168545708663913273994694463908672332763671875e-319",
    "0.1", "0.2", "0.3", "1e22", "1e23", "8.5e22", "123456789012345678901234567890.0", "1" + "0" * 22 + ".0",
    "0." + "0" * 400 + "1", "0." + "0" * 300 + "123456789", "1" + "0" * 400 + "e-400", "0." + "0" * 399 + "1e400",
    "7.2057594037927933e16", "100000000000000016777215.0", "100000000000000016777216.0",
]


def test_hard_cases():
    check_batch(HARD)
    for t in HARD:
        for text in (t, "-" + t) if not t.startswith("-") else (t,):
            if abs(float(text)) <= MAX:
                for pad in ("", " " * 200):
                    assert exact(braced.loads(text + pad)) == exact(float(text)), text


def test_every_power_of_ten_and_two():
    check_batch(["%de%d" % (m, e) for e in range(-345, 309) for m in (1, 2, 3, 5, 7, 9, 12345678901234567)
                 if abs(float("%de%d" % (m, e))) <= MAX])
    import math
    check_batch([repr(x) if "." in repr(x) or "e" in repr(x) else repr(x) + ".0" for e in range(-1074, 1024)
                 for x in (math.ldexp(1.0, e), math.nextafter(math.ldexp(1.0, e), 0.0),
                           math.nextafter(math.ldexp(1.0, e), math.inf))])


def test_digit_count_boundaries():
    """Around every length at which the parser switches strategy."""
    r = random.Random(SEED + 2)
    texts = []
    for ni in range(1, 24):
        for nf in range(1, 36):
            for _ in range(4):
                i = str(r.randrange(1, 10)) + "".join(r.choices("0123456789", k=ni - 1))
                f = "".join(r.choices("0123456789", k=nf))
                texts += [i + "." + f, "-0." + f, "0." + "0" * (nf // 2) + f, i + "." + f + "e-%d" % r.randrange(300)]
    check_batch(texts)
    check_batch([t.rstrip("0123456789") + "9" * 19 for t in texts if "e" not in t])


def test_overflow_is_an_error():
    for t in ("1e309", "-1e309", "1.7976931348623159e308", "1" * 310, "-" + "9" * 400, "1e99999999999999999999",
              "179769313486231580793728971405303415079934132710037826936173778980444968292764750946649017977587207096330286416692887910946555547851940402630657488671505820681908902000708383676273854845817711531764475730270069855571366959622842914819860834936475292719074168444365510704342711559699508093042880177904174497792.0"):
        with pytest.raises(braced.JSONDecodeError, match="infinity"):
            braced.loads(t)


def test_integers():
    r = random.Random(SEED + 3)
    vals = [0, 1, 9, 10, 99, 100, 999, 1000, 1023, 1024, 9999, 10000, 2**31, 2**53, 2**63 - 1, 2**63, 2**64 - 1]
    vals += [10**k + d for k in range(20) for d in (-1, 0, 1)]
    vals += [r.getrandbits(b) for b in range(1, 65) for _ in range(50)]
    for v in vals:
        for x in (v, -v):
            if -2**63 <= x < 2**64:
                got = braced.loads(str(x))
                assert type(got) is int and got == x
                assert braced.loads("[%d,%d]" % (x, x)) == [x, x]
                assert braced.loads('{"k":%d}' % x) == {"k": x}


def test_quotients_are_rounded_once():
    """Each of these is wrong in the last bit if it is rounded to 64 bits before it is rounded to a double, which is
    what the x87 unit of 32-bit x86 does."""
    texts = ["88606.6524954212", "47650.8846913415", "2318528.70462022", "909302808.122428", "8398203.18957463",
             "3.59955724288501", "6.82222625490015", "704.263217730289", "1.10613012290071", "9.67559497125779"]
    check_batch(texts + ["-" + t for t in texts])


def test_rows_of_small_integers():
    """In a list, integers from 0 to 999 that follow one another are read by a loop of their own."""
    r = random.Random(SEED + 6)
    small = [*range(12), 99, 100, 101, 998, 999]
    others = [1000, 1023, 1024, 10**6, -1, -0.5, 1.5, 12.25, 1e5, "a", "", None, True, [], [1, 2, 3, 4, 5], {}, {"1": 2}]

    def check(row):
        for separators in ((",", ":"), (", ", ": "), (" , ", ":"), (",  ", ":"), (",\n", ":")):
            text = json.dumps(row, separators=separators)
            for doc in (text, text + " " * 200, '{"a":%s,"b":[%s]}' % (text, text)):  # also where the copy of the end begins
                assert repr(braced.loads(doc)) == repr(json.loads(doc)), doc

    check(list(range(1100)))
    for n in (*range(1, 12), 40, 130, 600):
        for x in others:
            for i in {0, 1, 2, 3, n // 2, n - 2, n - 1} & set(range(n)):
                row = r.choices(small, k=n)
                row[i] = x
                check(row)
    for _ in range(300):
        check([r.choice(small if r.random() < 0.8 else others) for _ in range(r.randrange(60))])
    # the room for references grows at 512 and each time that it is full
    for n in (510, 511, 512, 513, 514, 1023, 1024, 1025, 2049, 5000):
        check([7] * n)
        check(["a", *[7] * n, "b"])
        check(["a"] * n + [7, *range(700)])  # the first item of the row takes the last place
    for item in ("1e5", "1E2", "-0", "0.5", "-1", "0"):  # as short as the integers
        for doc in ("[1,2,3,%s,4,5]" % item, "[1, 2, 3, %s, 4, 5]" % item, "[1,2,3,%s]" % item, '["a",1,%s,%s,2]' % (item, item)):
            assert repr(braced.loads(doc)) == repr(json.loads(doc)), doc
    # the end of the input in a buffer without a byte behind it
    for n in range(1, 140):
        doc = "[%s]" % ",".join(["123"] * n)
        assert braced.loads(bytearray(doc.encode())) == [123] * n
        with pytest.raises(braced.JSONDecodeError):
            braced.loads(bytearray(doc[:-1].encode()))
        with pytest.raises(braced.JSONDecodeError):
            braced.loads(bytearray(doc[:-1].encode() + b","))
    # many short rows first, after which the parser no longer looks for longer ones
    check([[1, 2, 3, 4]] * 100 + [list(range(100))] * 3)


def test_errors_in_rows_of_small_integers():
    """The errors and their places are those that the general loop reports for the same text."""
    bad = ["", "00", "01", "007", "1.", "1..2", "1e", "1-", "12 3", "1:2", "1}", "-", "-01", "+1", "x", "1x", "12\x00", "\u0661", "999x", ",", "]x",
           "\x005", "\x0b5", "\x0c5", "\x1f5", "\xa05"]
    for end in (*bad, *(b + "," for b in bad), *(b + ",5,6]" for b in bad), "5", "5,", "5 ", "]", " ]"):
        for n in (3, 4, 10, 130, 520):
            for pad in ("", " " * 200):
                errors = []
                for item in ("7,", "{},", "7, ", "{}, "):
                    with pytest.raises(braced.JSONDecodeError) as e:
                        braced.loads("[" + item * n + end + pad + ("]]" if pad and end in ("5", "5 ") else ""))
                    errors.append((e.value.msg, e.value.pos - len(item) * n))
                assert errors[0] == errors[1] and errors[2] == errors[3], (end, n)


def test_references_to_small_integers():
    """Each place in a list owns one reference, also if an error follows."""
    values = [300, 301, 999]
    held = braced.loads("[300, 301, 999, 1]")
    before = [sys.getrefcount(v) for v in held[:3]]
    counted = before[0] < 1 << 29       # not so on Python 3.15, where these integers are immortal
    doc = json.dumps(values * 400)
    got = braced.loads(doc)
    assert got[0] is held[0]
    assert [sys.getrefcount(v) for v in held[:3]] == [n + 400 * counted for n in before]
    del got
    with pytest.raises(braced.JSONDecodeError):
        braced.loads(doc[:-1] + ", x]")
    assert [sys.getrefcount(v) for v in held[:3]] == before


def test_every_byte_after_every_number_of_digits():
    """The end of a number is searched in blocks of digits, so any byte may be next to any digit."""
    r = random.Random(SEED + 5)
    numbers = [str(r.randrange(1, 10)) + "".join(r.choices("0123456789", k=n - 1)) for n in range(1, 23)]
    for digits in (*numbers, *map(str, (2**63 - 1, 2**63, 2**63 + 1, 10**19 - 1, 10**19, 2**64 - 1, 2**64))):
        for sign in ("", "-"):
            for byte in range(256):
                doc = b"[%s%c1 ]" % ((sign + digits).encode(), byte)
                try:
                    want = [x if type(x) is not int or -2**63 <= x < 2**64 else float(x) for x in json.loads(doc)]
                except ValueError:
                    want = None
                try:
                    got = braced.loads(doc)
                except braced.JSONDecodeError:
                    got = None
                assert repr(got) == repr(want), doc
                # The same in the middle of a long input; the first run was in a copy of the last bytes.
                try:
                    far = braced.loads(doc + b" " * 200)
                except braced.JSONDecodeError as e:
                    far = None
                    with pytest.raises(braced.JSONDecodeError) as near:
                        braced.loads(doc)
                    assert (e.msg, e.pos) == (near.value.msg, near.value.pos), doc
                assert repr(far) == repr(want), doc


def test_integers_beyond_64_bits_are_floats():
    for x in (2**64, 2**64 + 1, -2**63 - 1, 10**19 * 5, 10**20, 10**25 + 1, 10**300, -10**308, 3**640):
        got = braced.loads(str(x))
        assert exact(got) == exact(float(x))


def test_matches_orjson_on_odd_spellings():
    orjson = needs.module("orjson")
    r = random.Random(SEED + 4)
    odd = ["-", "-0", "-0.0", "00", "-00", "01", "-01", "0.", "0.e1", ".1", "+1", "1e", "1e+", "1e-", "1E5", "1e+05",
           "0x1", "1_0", "1.2.3", "1-2", "--1", "1e5.5", "-a", "- 1", "0e", "0e+", "1.e5", "0" * 20, "-" + "0" * 20,
           "1" * 19, "1" * 20, "1" * 21, "18446744073709551615", "18446744073709551616", "9" * 400, "1e-5000"]
    for t in odd + ["".join(r.choices("0123456789-+.eE", k=r.randrange(1, 12))) for _ in range(min(N, 50000))]:
        for doc in (t, "[" + t + "]", "[" + t + "," + t + "]", t + " " * 150):
            check_same(orjson, doc.encode())
