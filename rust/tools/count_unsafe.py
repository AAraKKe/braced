"""Counts the unsafe code in the crates, per file and without the tests. Needs ast-grep.

    python rust/tools/count_unsafe.py
"""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CRATES = ("braced-simd", "braced-tables", "braced-core", "braced-py")
TESTS = ("fake_sys.rs", "tests.rs")
MACROS = ("neon", "sse")  # files with a macro of the same name that contains an unsafe block
COLUMNS = ("code lines", "blocks", "lines in them", "unsafe impl", "unsafe fn")


def unsafe_blocks(path):
    """(first line, last line) of every `unsafe { }`."""
    rule = "id: x\nlanguage: rust\nrule: {kind: unsafe_block}"
    out = subprocess.run(["ast-grep", "scan", "--inline-rules", rule, "--json=compact", str(path)],
                         stdout=subprocess.PIPE, text=True, check=False).stdout
    return [(b["range"]["start"]["line"], b["range"]["end"]["line"]) for b in json.loads(out)]


def macro_uses(text, name):
    """Line count of every `name!(...)`, where the macro contains the unsafe block."""
    sizes = []
    for match in re.finditer(name + r"!\(", text):
        end, depth = match.end(), 1
        while depth:
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            end += 1
        sizes.append(text.count("\n", match.start(), end) + 1)
    return sizes


def count(path):
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    code = {i for i, line in enumerate(lines) if line.strip() and not line.strip().startswith("//")}
    ranges = unsafe_blocks(path)  # not the definition of a macro
    blocks, inside = len(ranges), len(code & {i for a, b in ranges for i in range(a, b + 1)})
    if path.stem in MACROS:
        sizes = macro_uses(text, path.stem)
        blocks, inside = blocks + len(sizes), inside + sum(sizes)
    source = "\n".join(lines[i] for i in sorted(code))
    functions = re.findall(r'unsafe (?:extern "C" )?fn \w', source)
    return [len(code), blocks, inside, source.count("unsafe impl"), len(functions)]


def show(name, row):
    print(f"{name:30}" + "".join(f"{value:>15}" for value in row))


def main():
    show("", COLUMNS)
    totals = {}
    for crate in CRATES:
        rows = []
        for path in sorted((ROOT / crate / "src").rglob("*.rs")):
            if path.name not in TESTS:
                rows.append(count(path))
                show(str(path.relative_to(ROOT)), rows[-1])
        totals[crate] = [sum(column) for column in zip(*rows)]
    print()
    for crate, row in totals.items():
        show(crate, row)
    show("total", [sum(column) for column in zip(*totals.values())])


if __name__ == "__main__":
    main()
