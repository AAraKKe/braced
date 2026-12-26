"""The links in README.md and CHANGELOG.md, for places that do not have the files next to them: setup.py uses this
for the description on PyPI and tools/release.py for the release notes. tools/check_wheel.py checks the result.

This is not a parser of Markdown. `absolute` changes the usual forms of links only. `problems` looks at the result
for what is left: links that lead nowhere, and everything that `absolute` may have misunderstood.
"""
import re

REPOSITORY = "AAraKKe/braced"

# A block between fences, also in a list or a quotation, or code between backticks in one line.
CODE = r"""
    ^(?P<indent>[ \t>]*(?:(?:[-*+]|\d+[.)])[ \t]+)?)
    (?P<fence>(?P<mark>[`~])(?P=mark){2,})(?!(?P=mark))(?:(?<=`)[^`\n]*|(?<=~)[^\n]*)\n
    (?:.*\n)*?[ \t>]*(?P=fence)(?P=mark)*[ \t]*$
  | (?<![`\\])(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`)
"""
# An address that works everywhere: with a scheme, of another host, or in the same text.
ELSEWHERE = r"(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//|\#)"
LINK = re.compile(rf"""
    {CODE}
  | (?P<before>!\[[^\]]*\]\(|\]\(|\b(?:src|srcset|href)=")(?!{ELSEWHERE}|<)(?P<path>[^)"\s]+)
""", re.M | re.X)
# A link in a block that is indented by four spaces or a tab, so it may be code. Such a block cannot follow text directly.
# It is at the start, after a line that is empty, a heading, a rule, a comment or part of a table, or after `>` or `-`.
INDENTED = re.compile(r"""
    (?: (?:\A|^[ \t>]*(?:[-=*_ \t]*|[#|].*|.*-->[ \t]*)\n) (?:(?:[ ]{4}|[ ]{0,3}\t).*\n)*? (?:[ ]{4}|[ ]{0,3}\t)
      | ^(?:[ \t]*(?:>|[-*+]|\d+[.)]))+[ ]?(?:[ ]{4}|[ ]{0,3}\t) (?:.*\n(?:(?:[ ]{4}|[ ]{0,3}\t).*\n)*?(?:[ ]{4}|[ ]{0,3}\t))?
    ) .*(?:\]\(|\b(?:src|srcset|href)=").*
""", re.M | re.X)


def inside(path):
    """The path without `./` or `/` before it, or None if it may lead out of the repository or to nothing in it."""
    path = re.sub(r"^\.?/", "", path)
    *folders, last = re.split("[?#]", path)[0].split("/")
    names = [*folders, last] if last else folders
    if names and not any(re.fullmatch(r"(?:\.|%2e){0,2}|.*[\\(].*", name, re.I) for name in names):
        return path


def absolute(text, version):
    """The text with links to the tag of this version on GitHub, so that they stay as they were when it was released."""
    def replace(match):
        before, path = match["before"], match["path"] and inside(match["path"])
        if not path:                                        # code, or a link that `problems` reports
            return match[0]
        if "src" in before or before.startswith("!"):
            return f"{before}https://raw.githubusercontent.com/{REPOSITORY}/v{version}/{path}"
        kind = "tree" if re.split("[?#]", path)[0].endswith("/") else "blob"
        return f"{before}https://github.com/{REPOSITORY}/{kind}/v{version}/{path}"
    return LINK.sub(replace, text)


def problems(text):
    """What would not work without the files of the repository, or cannot be told."""
    unclear = []

    def take_out(match):
        if match["fence"]:
            # Whether it is a block, and where it ends, is certain if all lines are indented alike, by less than four spaces.
            indent = re.sub(r"[^\s>]", " ", match["indent"])
            first, *lines = match[0].split("\n")
            alike = all(line.startswith(indent) or line.rstrip() == indent.rstrip() for line in lines)
            if not alike or lines[-1][len(indent)] != match["mark"] or re.search(r"\t| {4}", match["indent"]):
                unclear.append(f"a block of code that is not indented evenly: {first}")
            return "code\n"                                     # like an empty line, it ends the text before it
        return "code[ ]code" if "]" in match[0] else "code"     # for the text of an image, see below
    text = re.sub(CODE, take_out, text, flags=re.M | re.X)
    yield from unclear
    works = r"(?:(?:https?:)?//[^/]|mailto:|#)"
    for link in re.findall(rf'(?:\]\(\s*<?|\b(?:src|srcset|href)="|^[ \t>]*\[(?!\^)[^\]]+\]:\s*<?)(?=[^\s<])(?!{works})([^)>"\s]*)', text, flags=re.M | re.I):
        yield f"the relative link {link}"
    for link in re.findall(r'<[^>]*\b((?:src|srcset|href)\s*=(?!")[^>]*|srcset="[^",]*,[^"]*)', text, flags=re.I):
        yield f"a link in a form that markdown_links.py does not know: {link}"
    for line in re.findall(r"^.*`.*$|^[ \t>]*~~~.*$", text, flags=re.M):
        yield f"code without an end, or a backtick that is not for code: {line}"
    # `absolute` changes these three as if they were links, links to a page, and brackets without a backslash.
    for block in INDENTED.findall(text):
        yield f"a link in a block that is indented, which may be code: {block}"
    for image in re.findall(r"!\[[^\[\]]*\[.*", text):
        yield f"an image with brackets in its text: {image}"
    for line in re.findall(r"^.*\\[\[\]!].*$", text, flags=re.M):
        yield f"a backslash before a bracket: {line}"
