"""markdown_links.py, which makes the links work in the description on PyPI and in the release notes."""
import importlib.util
import re

import needs
import pytest

spec = importlib.util.spec_from_file_location("markdown_links", needs.ROOT / "markdown_links.py")
markdown_links = importlib.util.module_from_spec(spec)
spec.loader.exec_module(markdown_links)

PAGE, RAW = "https://github.com/AAraKKe/braced", "https://raw.githubusercontent.com/AAraKKe/braced/v1.2.3"

# What stays as it is, and is no problem either.
CODE = [
    "`x[0](y)`",
    "``a ` [b](c.md)``",
    "```python\nhandlers[kind](value)\n```",
    "- An entry.\n\n  ```python\n  x[0](y)\n  ```",  # as towncrier indents it
    "1. ```\n   x[0](y)\n   ```",
    "> ```\n> x[0](y)\n>\n> x[1](y)\n> ```",
    "10. ```\n    x[0](y)\n\n    x[1](y)\n    ```",
    "~~~\nx[0](y)\n```\nx[1](y)\n~~~",
    "````\n```\nx[0](y)\n```\nx[1](y)\n````",
    "```\nx[0](y)\n`````",                          # the end may be longer
    "```\nx = '`'\n```",
    "```\n```",
]
WORKS = [
    "[a](#b)", "[a](https://example.org/a)", "[a](HTTPS://example.org/a)", "[a](//example.org/a)", "[a](<https://example.org/a>)",
    "[a](mailto:a@example.org)", '<a href="HTTPS://example.org">', '<img src="//example.org/a.png">', "[a]\n\n[a]: https://example.org/a",
    "- a\n    [b](https://example.org)", "[^1]: Text", "A[^1] and ![a](https://example.org/a.png) `x[0]`", "`a\\` b", "`![a[0]](b)` c",
    '<p>\n    <img src="https://example.org/a.png">\n</p>', "- a\n  - b\n    - [c](https://example.org)\n> [a](https://example.org)",
]
CHANGED = [
    ("[a](docs/a.md#b)", f"[a]({PAGE}/blob/v1.2.3/docs/a.md#b)"),
    ('[a](./a.md "Title")', f'[a]({PAGE}/blob/v1.2.3/a.md "Title")'),
    ("[a](/a.md)", f"[a]({PAGE}/blob/v1.2.3/a.md)"),
    ("[`a`](a.md)", f"[`a`]({PAGE}/blob/v1.2.3/a.md)"),
    ("[a](docs/)", f"[a]({PAGE}/tree/v1.2.3/docs/)"),
    ("[a](docs/#b)", f"[a]({PAGE}/tree/v1.2.3/docs/#b)"),
    ("[a](a.md#b/)", f"[a]({PAGE}/blob/v1.2.3/a.md#b/)"),
    ("![a](/a.svg)", f"![a]({RAW}/a.svg)"),
    ("[![a](a.png)](./b/)", f"[![a]({RAW}/a.png)]({PAGE}/tree/v1.2.3/b/)"),
    ('<a href="LICENSE"><img src="a.svg"></a>', f'<a href="{PAGE}/blob/v1.2.3/LICENSE"><img src="{RAW}/a.svg"></a>'),
    ('<source srcset="a.svg 2x">', f'<source srcset="{RAW}/a.svg 2x">'),
    ("[a](.github/..a/...)", f"[a]({PAGE}/blob/v1.2.3/.github/..a/...)"),
    ("  - [a](a.md)", f"  - [a]({PAGE}/blob/v1.2.3/a.md)"),
]
# `absolute` leaves them alone, so `problems` has to find them.
UNKNOWN = [
    "[a]( a.md)", "[a](\na.md)", "[a](<a b.md>)", "[a](../a.md)", "[a](ftp://example.org/)", "[a]()", "[a]\n\n[a]: docs/a.md", "> [a]: a.md",
    "<img src='a.svg'>", "<img src=a.svg>", '<img SRC="a.svg">', '<a href = "a.md">', '<source srcset="https://example.org/a.svg, b.svg 2x">',
    "```\nx[0]", "~~~\nx[0]", "```\nx[0]\n``", "a ` b", "`` a `", r"a \` b", "`[a](https://example.org)\nb`",
    # Out of the repository, or to nothing in it.
    "[a](./../a.md)", "[a](/../a.md)", "[a](docs/../../a.md)", "[a](docs/..)", "[a](docs/..#b)", "[a](docs/%2e%2E/a.md)", "[a](docs/.%2e/a.md)",
    r"[a](docs\..\a.md)", "[a](b(c)/../../d.md)", "[a](/)", "[a](./)", "[a](.)", "[a](./.)", "[a](..)", "[a](?b)", "[a](docs//a.md)", "[a](.//a.md)",
    "[a](///a.md)", '<a href="./../a.md">', '<img src="/">',
    # Blocks of code that may be none, or end somewhere else.
    "    ```\n\n[a](https://example.org)\n\n    ```", "\t```\nx\n\t```", "> ```\n> x\n\n[a](https://example.org)\n\n> ```",
    "- ```\n  x\n\n[a](https://example.org)\n\n  ```", "  ```\n  x\n```", "```\nx\n  ```",
]
# `absolute` does change them, and wrongly.
MISTAKEN = [
    "![`x[0]`](a.svg)", "![a [b]](a.svg)", "![a [b] c](a.svg)", r"![a \] b](a.svg)", r"\![a](a.md)", r"\[a](a.md)",
    "a\n\n    b\n    x[0](y)", "a\n\n\tx[0](y)", "    x[0](y)", "\tb\n  \tx[0](y)",
    'a\n\n    <a href="b">', 'a\n\n    <img src="b">', 'a\n\n    <source srcset="b">', '<p>\n\n    <img src="b">',
    "a\n\n>     x[0](y)", "a\n>     x[0](y)", "> a\n>\n>     b\n>     x[0](y)", ">\tx[0](y)", "> a\n>\n    x[0](y)",
    "-     x[0](y)", "-     b\n      x[0](y)", "1.     x[0](y)", "> -     x[0](y)",
    "# a\n    x[0](y)", "a\n===\n    x[0](y)", "a\n\n* * *\n    x[0](y)", "|a|\n|-|\n|b|\n    x[0](y)", "<!-- a -->\n    x[0](y)",
    "```\na\n```\n    x[0](y)",
    "```\n    ```\nx[0](y)\n```", "```\n    ```\nx[0](y)\n```\n\n```\n    ```\nx[0](y)\n```", r"\\`x[0](y)`", r"\\`x[0](y)` and `b`",
]


@pytest.mark.parametrize("text", CODE + WORKS)
def test_what_stays(text):
    text = f"Before.\n\n{text}\n\nAfter."
    assert markdown_links.absolute(text, "1.2.3") == text
    assert list(markdown_links.problems(text)) == []


@pytest.mark.parametrize("text, expected", CHANGED)
def test_what_changes(text, expected):
    assert len(list(markdown_links.problems(text))) == text.count("](") + len(re.findall(r'="', text))
    assert markdown_links.absolute(text, "1.2.3") == expected
    assert list(markdown_links.problems(expected)) == []


@pytest.mark.parametrize("code", CODE)
def test_code_does_not_hide_what_is_around_it(code):
    before, after = "[a](a.md)", f"[a]({PAGE}/blob/v1.2.3/a.md)"
    assert markdown_links.absolute(f"{before}\n\n{code}\n\n{before}", "1.2.3") == f"{after}\n\n{code}\n\n{after}"


@pytest.mark.parametrize("text", UNKNOWN)
def test_what_is_not_understood_is_found(text):
    assert markdown_links.absolute(text, "1.2.3") == text
    assert list(markdown_links.problems(text)) != []


@pytest.mark.parametrize("text", MISTAKEN)
def test_what_is_misunderstood_is_found_in_the_result(text):
    changed = markdown_links.absolute(text, "1.2.3")
    assert changed != text and list(markdown_links.problems(changed)) != []
