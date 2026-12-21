import json
import re
import subprocess
import sys

import pytest

import needs

import braced


def test_version_is_that_of_pyproject():
    text = (needs.ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert braced.__version__ == re.search(r'^version = "(.+)"$', text, re.M)[1]


def test_generated_tables_are_up_to_date():
    subprocess.run([sys.executable, str(needs.ROOT / "csrc" / "generate_tables.py"), "--check"], check=True)


def test_surface():
    assert issubclass(braced.JSONEncodeError, TypeError)
    assert issubclass(braced.JSONDecodeError, json.JSONDecodeError)
    assert issubclass(braced.JSONDecodeError, ValueError)
    for name in braced.__all__:
        assert hasattr(braced, name), name


def test_option_values_match_orjson():
    orjson = needs.module("orjson")
    for name in braced.__all__:
        if name.startswith("OPT_") and name != "OPT_CACHE_UTF8":    # braced only
            assert getattr(braced, name) == getattr(orjson, name), name


def test_own_option_is_not_one_of_orjson():
    orjson = needs.module("orjson")
    theirs = [getattr(orjson, name) for name in dir(orjson) if name.startswith("OPT_")]
    assert braced.OPT_CACHE_UTF8 == 1 << 24 > 2 * max(theirs)


def test_fragment():
    f = braced.Fragment(b"{}")
    assert f.contents == b"{}"
    assert not isinstance(f, tuple)


def test_fragment_takes_one_positional_argument():
    for args, kwargs in [((), {}), ((b"1", b"2"), {}), ((), {"contents": b"1"}), ((b"1",), {"contents": b"1"})]:
        with pytest.raises(TypeError, match=r"^Fragment.__new__\(\) takes exactly 1 positional argument$"):
            braced.Fragment(*args, **kwargs)
    with pytest.raises(TypeError, match="is not an acceptable base type"):
        type("F", (braced.Fragment,), {})
