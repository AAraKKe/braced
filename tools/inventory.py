"""Write the tables of docs/inventory.md: all `unsafe` code in Rust with what it relies on, and every use of
what CPython does not guarantee. They are read from the source, so they cannot be incomplete unnoticed.

    python tools/inventory.py           writes the tables
    python tools/inventory.py --check   exit status 1 if they are not up to date; tests/test_inventory.py does this

Besides, it is an error if
  - an `unsafe` block or `unsafe impl` has no comment of its own that begins with SAFETY,
  - a function that takes the `Gil` by `&mut` uses `unsafe` without a call of `settle` before, and is not in NO_SETTLE,
  - the C code uses a member of a private structure or a private name that is not described below.
"""
import bisect
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCUMENT = ROOT / "docs" / "inventory.md"
CRATES = ("braced-core", "braced-tables", "braced-simd", "braced-py")
TEST_FILES = ("fake_sys.rs", "fake_dict310.rs", "tests.rs")
MACROS = {"neon.rs": "neon", "sse.rs": "sse", "sys.rs": "stopping"}      # each has a macro of this name with one block

# Methods of `Gil`, and functions that get one by `&mut`, that use `unsafe` without `settle` in front of it.
NO_SETTLE = {
    "settle_all": "is the part of `settle` that takes the references",
    "Once::set": "writes to a place of its own; nothing is dropped",
    "give_back": "gives back a reference that is not the last one; `settle` comes before the one that may be",
    "enter_recursive": "`settle` only before 3.12, where the failure can start the garbage collector, and only if the counter does not show that the call cannot fail; later it runs no Python code",
    "leave_recursive": "changes a counter",
    "self_check": "runs at import, when nothing is owed; frees its objects through `Gil`",
    "register": "`Gil::at_exit`, the only call, does",
    "set_known": "runs at import; only takes back memory of its own",
    "Types::matches": "only reads the fields of the object that it made; all calls go through methods of `Gil`",
}

ATTRIBUTES = {
    "link_section": "Puts a constant table into a section for constants",
    "no_mangle": "Gives the function the name by which CPython looks for it",
}

# Members that fastobj.c uses: structure, CPython's header, feature, members, what for.
STRUCTURES = (
    ("PyListObject", "cpython/listobject.h", "`list`", "ob_item allocated", "to give a new list its items"),
    ("PyDictObject", "cpython/dictobject.h", "`dict`", "ma_keys ma_values ma_used", "to give a new dict its keys and values"),
    ("PyDictKeysObject", "internal/pycore_dict.h", "`dict`",
     "dk_refcnt dk_version dk_kind dk_log2_size dk_log2_index_bytes dk_nentries dk_usable",
     "to copy the key table that CPython made for a sequence of keys, and share or copy it again for each dict"),
    ("PyDictUnicodeEntry", "internal/pycore_dict.h", "`dict`", "me_key me_value", "the entries of these tables"),
    ("PyDictValues", "internal/pycore_dict.h", "`dict`, 3.13 and later", "capacity size embedded valid values",
     "the values of a dict that shares its key table, and the order of insertion behind them"),
    ("PyInterpreterState", "internal/pycore_interp.h; from 3.14 pycore_interp_structs.h", "`gc`", "gc", "to find the state of the collector"),
    ("struct _gc_runtime_state", "internal/pycore_gc.h; from 3.14 pycore_interp_structs.h", "`gc`", "generations enabled collecting",
     "whether a collection is due and may run"),
    ("struct gc_generation", "internal/pycore_gc.h; from 3.14 pycore_interp_structs.h", "`gc`", "head threshold count", "the same, and the lists of containers"),
    ("PyGC_Head", "internal/pycore_gc.h; from 3.14 pycore_interp_structs.h", "`gc`", "", "its size: it is in front of every container"),
    ("PyTypeObject", "cpython/object.h", "`list`, `dict`", "tp_basicsize", "self-test: the size of the structures"),
)
OWN_MEMBERS = {"keys", "n", "name", "why", "first", "last"}      # of structures that fastobj.c or fastobj.h defines
C_FILES = ("csrc/common/*.[ch]", "csrc/loads/*.[ch]")
# Names with a leading underscore or from internal headers that the C code uses: kind, versions, what for.
PRIVATE_NAME = r"\b(?:_Py\w+|DK_\w+|DICT_KEYS_\w+|SHARED_KEYS_\w+|get_insertion_order_array)"
PRIVATE_C = {
    "_PyDict_NewPresized": ("exported function", "3.10 to 3.15", "a dict with room for its items"),
    "_PyDict_SetItem_Take2": ("exported function", "3.14, 3.15", "`PyDict_SetItem` that takes over both references"),
    "_Py_IsFinalizing": ("exported function", "3.10 to 3.12", "`Py_IsFinalizing`, which is public since 3.13"),
    "_PyGCHead_NEXT": ("inline function or macro", "as the feature `gc`", "the lists of the garbage collector"),
    "_PyGCHead_PREV": ("inline function or macro", "as the feature `gc`", "the same"),
    "_PyGCHead_SET_NEXT": ("inline function or macro", "as the feature `gc`", "the same"),
    "_PyGCHead_SET_PREV": ("inline function or macro", "as the feature `gc`", "the same"),
    "DK_UNICODE_ENTRIES": ("inline function or macro", "as the feature `dict`", "the entries of a key table"),
    "DICT_KEYS_UNICODE": ("constant", "as the feature `dict`", "a key table with only `str` as keys"),
    "DICT_KEYS_SPLIT": ("constant", "as the feature `dict`", "a key table that dicts share"),
    "SHARED_KEYS_MAX_SIZE": ("constant", "3.13 and later, as the feature `dict`", "the most keys that such a table can have"),
}
# The same for `dumps`, from sys.rs.
PRIVATE_RUST = {
    "_Py_NoneStruct": ("exported object", "all", "`None`; `Py_None` is a macro for its address"),
    "_Py_TrueStruct": ("exported object", "all", "`True`; `Py_True` is a macro for its address"),
    "_Py_FalseStruct": ("exported object", "all", "`False`; `Py_False` is a macro for its address"),
    "_PyObject_LookupAttr": ("exported function", "3.10 to 3.12", "an attribute that may be missing; later versions have `PyObject_GetOptionalAttr`"),
    "_Py_IsFinalizing": ("exported function", "3.10 to 3.12", "`Py_IsFinalizing`, which is public since 3.13"),
    "_PyDict_Next": ("exported function", "3.10", "the test at import: `PyDict_Next` that also returns the hash"),
    "_PyDict_SizeOf": ("exported function", "3.10", "the test at import: the size of a dict with its table"),
    "_PyDict_NewPresized": ("exported function", "3.10", "the test at import: a table of a certain size with few entries"),
    "_PyBytes_Resize": ("exported function, documented", "all", "cuts the `bytes` object of the output to its final size"),
}

# And from build.rs.
PRIVATE_BUILD = {
    "_PyLong_NON_SIZE_BITS": ("constant", "3.12 and later", "compared with the one that `dumps` uses, see below"),
    "_PyLong_SIGN_MASK": ("constant", "3.12 and later", "the same"),
    "_Py_IMMORTAL_REFCNT_LOCAL": ("constant", "3.14 and later without the GIL", "the same"),
    "_Py_STATICALLY_ALLOCATED_FLAG": ("constant", "3.14 and later without the GIL", "the same"),
    "_Py_REF_SHARED_SHIFT": ("constant", "3.14 and later without the GIL", "the same"),
    "DICT_KEYS_UNICODE": ("constant", "3.11 and later", "the same"),
    "DICT_KEYS_SPLIT": ("constant", "3.13 and later", "the same"),
    "get_insertion_order_array": ("inline function", "3.13 and later", "to compare where `dumps` looks for the order of a dict that shares its keys"),
}


class Problem(Exception):
    pass


def read(path):
    return path.read_text(encoding="utf-8")


def source_files():
    for crate in CRATES:
        for path in sorted((ROOT / "rust" / crate / "src").rglob("*.rs")):
            if path.name not in TEST_FILES:
                yield path


def blank(text):
    """`text` with comments and the contents of literals replaced by spaces, all else in place."""
    literal = (r"//[^\n]*|/\*.*?\*/|\b[bc]?r(#*)\".*?\"\1|\b[bc]?\"(?:\\.|[^\"\\])*\"|\"(?:\\.|[^\"\\])*\""
               r"|\bb'(?:\\.[^']*|[^\\'])'|'(?:\\.[^']*|[^\\'])'")
    return re.sub(literal, lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.S)


def without_tests(code):
    """Blanks modules and blocks of declarations that are only compiled for tests."""
    only = r"#\[cfg\((?:test|all\([^()]*\btest\))\)\]\s*(?:#\[[^\]]*\]\s*)*(?:(?:pub )?mod \w+|unsafe extern\s+(?:\"[^\"]*\"|\s)*) *\{"
    for m in reversed(list(re.finditer(only, code))):
        end = closing(code, m.end() - 1)
        code = code[:m.start()] + re.sub(r"[^\n]", " ", code[m.start():end]) + code[end:]
    return code


def closing(code, at):
    """Position behind the bracket that closes the one at `at`."""
    pairs = {"{": "}", "(": ")", "[": "]"}
    depth, opening, close = 0, code[at], pairs[code[at]]
    for i in range(at, len(code)):
        depth += (code[i] == opening) - (code[i] == close)
        if depth == 0:
            return i + 1
    raise Problem("a bracket without its counterpart")


def scopes(code):
    """[(start, end, kind, name)] of every function, `impl` and macro with a body."""
    out = []
    for m in re.finditer(r"\bfn (\w+)|^(?:unsafe )?impl\b([^{;]*)|\bmacro_rules! (\w+)", code, re.M):
        kind, name = ("fn", m[1]) if m[1] else ("impl", m[2]) if m[2] is not None else ("macro", m[3])
        depth = 0
        for i in range(m.end(), len(code)):
            c = code[i]
            depth += (c in "([") - (c in ")]")
            if depth == 0 and c == ";":
                break       # a declaration
            if depth == 0 and c == "{":
                out.append((m.start(), closing(code, i), kind, name))
                break
    return out


def subject(header):
    """The type that an `impl` is about, without its parameters."""
    header = re.sub(r"\bwhere\b.*", "", header, flags=re.S)
    header = header.split(" for ")[-1] if " for " in header else re.sub(r"^\s*<(?:[^<>]|<[^<>]*>)*>", "", header)
    return re.sub(r"<.*", lambda m: "" if "Any" not in m[0] and "host::" not in m[0] and "Int" not in m[0] else m[0], header, flags=re.S).strip()


def place(all_scopes, at):
    """`Type::function` around a position."""
    around = [s for s in all_scopes if s[0] <= at < s[1]]
    names = [s[3] for s in around if s[2] == "fn"]
    types = [subject(s[3]) for s in around if s[2] == "impl"]
    macros = [s[3] + "!" for s in around if s[2] == "macro"]
    if not names:
        return macros[-1] if macros else "(module)"
    return (types[-1] + "::" if types else "") + " in ".join(reversed(names))


def comment(text, start, end, word):
    """The last comment in this part that has `word`, from there on, as one line."""
    lines = text[start:end].split("\n")
    first = next((i for i in reversed(range(len(lines))) if re.match(rf"\s*//[/!]?\s*(# )?{word}\b", lines[i])), None)
    if first is None:
        return None
    out = []
    for line in lines[first:]:
        m = re.match(r"\s*//[/!]?\s?(.*)", line)
        if not m:
            break
        out.append(m[1].strip())
    said = re.sub(rf"^(# )?{word}:?\s*", "", " ".join(out)).strip()
    return said[:1].upper() + said[1:]


def unsafe_code(path):
    """{"block": [...], "fn": [...], "impl": [...], "extern": [...], "attribute": [...]}, with places and what they rely on."""
    text = read(path)
    code = without_tests(blank(text))
    all_scopes = scopes(code)
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    out = {"block": [], "fn": [], "impl": [], "extern": [], "attribute": []}
    last = 0
    for m in re.finditer(r"\bunsafe\b\s*(\{|\(|impl\b|extern\s+(?:\"C\"|\"system\"|\s)*\s*(fn\s+\w+|fn\b|\{)|fn\s+\$?\w+|fn\b)?", code):
        what, at = m[1] or "", m.start()
        line = bisect.bisect_right(starts, at)
        where = f"{path.relative_to(ROOT)}:{line}"
        if what == "{" or what == "impl":
            kind = "block" if what == "{" else "impl"
            said = comment(text, last, at, "SAFETY")
            if not said:
                raise Problem(f"{where}: `unsafe` without a SAFETY comment of its own")
            if kind == "impl":
                said = (code[at:code.index("{", at)].strip(), said)
                out[kind].append(said)
            else:
                out[kind].append((place(all_scopes, at), said))
            last = at
        elif what == "(":
            out["attribute"].append(text[at:closing(code, m.end() - 1)])
            last = at       # its comment is not that of the next block
        elif re.search(r"\bfn\s+\$?\w+$", what):
            name = re.search(r"\w+$", what)[0]
            # the documentation is right in front of the function and its attributes
            before = text[:starts[line - 1]].rstrip().split("\n")
            n = 0
            while n < len(before) and re.match(r"\s*(///|#\[)", before[-1 - n]):
                n += 1
            doc = "\n".join(l for l in before[len(before) - n:] if "///" in l)
            # inside of its own body it would be named twice
            around = place(all_scopes, at) if not any(s[0] - 25 <= at < s[0] for s in all_scopes if s[3] == name) else None
            owner = [subject(s[3]) for s in all_scopes if s[2] == "impl" and s[0] <= at < s[1]]
            full = (owner[-1] + "::" if owner else "") + name
            if around and around != "(module)" and not around.endswith("::" + name) and around != name:
                full = f"{name} in {around}"
            out["fn"].append((full, comment(doc, 0, len(doc), "Safety")))
        elif what.endswith("{"):
            body = code[m.end():closing(code, m.end() - 1)]
            out["extern"].append((place(all_scopes, at), re.findall(r"\bfn (\$?\w+)|\bstatic (?:mut )?(\w+)", body)))
        elif "fn" not in what or not re.match(r"\s*\(", code[m.end():]):
            raise Problem(f"{where}: an `unsafe` that tools/inventory.py does not know")
        # else: the type of a function pointer
    return out


def check_settle(path):
    """Rule 3 of AGENTS.md, the part that the compiler does not check."""
    code = without_tests(blank(read(path)))
    exempt, all_scopes = set(), scopes(code)
    for start, end, kind, _ in all_scopes:
        if kind != "fn":
            continue
        body = code[start:end]
        name, head = place(all_scopes, start), body.split("{", 1)[0]
        own = name.startswith("Gil::") and "&mut self" in head
        gil = "self" if own else "gil" if re.search(r"\b_?gil: &mut Gil\b", head) else None
        unsafe = re.search(r"\bunsafe\s*\{", body)
        if not gil or not unsafe:
            continue
        settled = body.find(gil + ".settle()")
        # a call inside of a condition does not count
        top = settled >= 0 and body[:settled].count("{") - body[:settled].count("}") == 1
        if not top or settled > unsafe.start():
            exempt.add(name.removeprefix("Gil::"))
    return exempt


def count_uses(text, macro):
    return len(re.findall(rf"\b{macro}!\s*[(\[{{]", blank(text)))


def cell(s):
    return s.replace("|", "\\|") if s else ""


def table(head, rows, right=()):
    line = ["--:" if i in right else "---" for i in range(len(head))]
    return "\n".join("| " + " | ".join(r) + " |" for r in (head, line, *rows))


def link(path):
    name = path.relative_to(ROOT / "rust").as_posix().replace("/src/", "/")
    return f"[`{name}`](../{path.relative_to(ROOT).as_posix()})"


def rust_section():
    found = {path: unsafe_code(path) for path in source_files()}
    exempt = set()
    for path in found:
        if "braced-py" in path.parts:
            exempt |= check_settle(path)
    if exempt != set(NO_SETTLE):
        raise Problem(f"functions with the `Gil` by `&mut` and without `settle`: {sorted(exempt)}, described: {sorted(NO_SETTLE)}")

    rows, none, sums = [], [], [0] * 4
    for path, u in found.items():
        blocks = len(u["block"])
        if path.name in MACROS:
            blocks += count_uses(read(path), MACROS[path.name]) - 1      # not the one in the definition
        numbers = [blocks, len(u["fn"]), len(u["impl"]), len(u["attribute"])]
        if not any(numbers) and not u["extern"]:
            none.append(path)
            continue
        sums = [a + b for a, b in zip(sums, numbers)]
        rows.append([link(path), *map(str, numbers)])
    rows.append(["Total", *map(str, sums)])
    parts = [table(["File", "Blocks", "`unsafe fn`", "`unsafe impl`", "Attributes"], rows, (1, 2, 3, 4)),
             "Files without any: " + ", ".join(link(p) for p in none) + "."]
    for path, u in found.items():
        items = []
        for where, said in u["block"]:
            if where.endswith("!") and where != MACROS.get(path.name, "") + "!":
                raise Problem(f"{path.relative_to(ROOT)}: the uses of the macro {where} are not counted")
            if where.endswith("!"):
                uses = count_uses(read(path), where[:-1])
                where = f"{where}` (the macro, {uses} use{'s' * (uses != 1)})"
            else:
                where += "`"
            items.append([f"`{where}", "block", cell(said)])
        items += [[f"`{cell(what)}`", "`impl`", cell(said)] for what, said in u["impl"]]
        items += [[f"`{name}`", "`fn`", cell(said or "Not stated: only CPython calls it")] for name, said in u["fn"]]
        items += [[f"`{what}`", "attribute", ATTRIBUTES[what[7:].split(" ")[0].rstrip(")")]] for what in u["attribute"]]
        for where, names in u["extern"]:
            if path.name == "sys.rs" and ("", "PyUnicode_Type") in names:
                said = f"Declares {len(names)} functions and objects of CPython; `build.rs` has the C compiler compare them with `Python.h`"
            else:
                said = "Declares " + (", ".join(f"`{a or b}`" for a, b in names) or "nothing, and links a library")
            items.append([f"`{where}`", "`extern`", said])
        if items:
            parts.append(f"#### {link(path)}\n\n" + table(["Where", "What", "Relies on"], items))
    parts.append("#### Functions that take the `Gil` by `&mut` and do not call `settle` first\n\n"
                 + table(["Function", "Why"], [[f"`{k}`", v] for k, v in NO_SETTLE.items()]))
    return "\n\n".join(parts)


def c_code(path):
    """Without comments and literals, but with the names in #include."""
    return re.sub(r"/\*.*?\*/|//[^\n]*|(?<!include )\"(?:\\.|[^\"\\\n])*\"", " ", read(path), flags=re.S)


def cpython_section():
    files = [p for pattern in C_FILES for p in sorted(ROOT.glob(pattern))]
    fastobj = ROOT / "csrc/loads/fastobj.c"
    # Private names: where are they used?
    used = {}
    for path in files:
        code = c_code(path)
        for name in re.findall(PRIVATE_NAME, code):
            used.setdefault(name, set()).add(path)
        if path != fastobj and re.search(r"internal/pycore_\w+\.h\"\s*$|Py_BUILD_CORE", re.sub(r"__has_include\([^)]*\)", "", code), re.M):
            raise Problem(f"{path.relative_to(ROOT)} uses CPython's internal headers")
        if path != fastobj and (m := re.search(r"\b(dk_|me_|ma_)\w+", code)):
            raise Problem(f"{path.relative_to(ROOT)} uses {m[0]}")
    if set(used) != set(PRIVATE_C):
        raise Problem(f"private names in the C code: {sorted(used)}, described: {sorted(PRIVATE_C)}")
    code = c_code(fastobj)
    members = set(re.findall(r"(?:->|[\w\])]\.)([a-z_]\w*)", re.sub(r"#\s*include.*", "", code))) - OWN_MEMBERS
    known = {m for row in STRUCTURES for m in row[3].split()} - OWN_MEMBERS
    if members != known:
        raise Problem(f"members in fastobj.c: not described {sorted(members - known)}, not used {sorted(known - members)}")
    sys_rs = blank(read(ROOT / "rust/braced-py/src/sys.rs"))
    private = {a or b for a, b in re.findall(r"\bfn (_Py\w+)|\bstatic mut (_Py\w+)", sys_rs)}
    if private != set(PRIVATE_RUST):
        raise Problem(f"private names in sys.rs: {sorted(private)}, described: {sorted(PRIVATE_RUST)}")

    def where(name):
        return ", ".join(f"[`{p.name}`](../{p.relative_to(ROOT).as_posix()})" for p in sorted(used[name]))
    names = [[f"`{k}`", kind, versions, f"`loads`, {where(k)}", what] for k, (kind, versions, what) in PRIVATE_C.items()]
    sys_link = "[`sys.rs`](../rust/braced-py/src/sys.rs)"
    names += [[f"`{k}`", kind, versions, f"`dumps`, {sys_link}", what] for k, (kind, versions, what) in PRIVATE_RUST.items()]
    build_link = "[`build.rs`](../rust/braced-py/build.rs)"
    names += [[f"`{k}`", kind, versions, f"the build of `dumps`, {build_link}", what] for k, (kind, versions, what) in PRIVATE_BUILD.items()]

    # What build.rs compares with the headers: {structure: [members]}, other constants
    build = read(ROOT / "rust/braced-py/build.rs")
    constants = re.findall(r'^    \("(\w+)", "(.+)"\),$', build, re.M)
    # and those in private headers, with the value that it expects
    pattern = r'^    \(\s*"\w+",\s*"((?:[^"\\]|\\.)+)",\s*\w+,?\s*\),$'
    only_310 = re.search(r"^const DICT_310_CONSTANTS.*?^\];", build, re.M | re.S)[0]
    private_constants = [re.findall(pattern, text, re.M | re.S) for text in (build.replace(only_310, ""), only_310)]
    # Shorthands that build.rs defines: what they stand for in the newer versions, where they are not 0.
    short = {a: b[1:-1] if b[0] + b[-1] == "()" else b
             for a, b in reversed(re.findall(r"^#define (\w+_VALUE) (.+)$", build, re.M))}
    structures, other = {}, []
    for _, c in constants:
        c = short.get(c, c)
        if m := re.fullmatch(r"offsetof\((?:struct )?(\w+), ([\w.]+)\)", c):
            structures.setdefault(m[1], []).append(m[2])
        elif m := re.fullmatch(r"sizeof\((Py\w+)\)", c):
            structures.setdefault(m[1], []).append("")
        elif m := re.fullmatch(r"BITS\((\w+)\)", c):
            structures.setdefault("PyASCIIObject", []).append("state." + m[1])
        else:
            other.append(c)
    real = {"LONG_DIGIT_FIELD": "ob_digit", "LONG_TAG_FIELD": "lv_tag"}
    private = set(re.findall(PRIVATE_NAME, build))
    if private != set(PRIVATE_BUILD):
        raise Problem(f"private names in build.rs: {sorted(private)}, described: {sorted(PRIVATE_BUILD)}")
    layout = []
    for name, fields in structures.items():
        size = "yes" if "" in fields else ""
        layout.append([f"`{name}`", ", ".join(f"`{real.get(f, f)}`" for f in fields if f), size])
    hidden, hidden_310 = [[re.sub(r"\\\n\s*", "", c) for c in found] for found in private_constants]
    if len(hidden) + len(hidden_310) != len(re.findall(r"^    \(", build, re.M)) - len(constants):
        raise Problem("constants in build.rs that tools/inventory.py cannot read")
    releases = re.findall(r"\{0x[0-9A-F]+, 0x[0-9A-F]+\},\s*/\* (.+?) \*/", read(ROOT / "csrc/loads/fastobj.h"))
    installers, everywhere = [r for r in releases if " to " not in r and "," not in r], [r for r in releases if " to " in r or "," in r]
    written = [[f"`{name}`", re.sub(r"[\w/]+\.h", r"`\g<0>`", header), feature,
                ", ".join(f"`{m}`" for m in members.split()) or "none", what] for name, header, feature, members, what in STRUCTURES]
    return {
        "structures": table(["Structure", "Header", "Feature", "Members", "For"], written),
        "names": table(["Name", "Kind", "CPython", "Used by", "For"], names),
        "releases": f"- on all systems: {'; '.join(everywhere)}\n- on Windows and macOS also: {'; '.join(installers)}",
        "layouts": table(["Structure", "Places compared", "Size compared"], layout)
        + "\n\nBesides structures, these values are compared: " + ", ".join(f"`{cell(c)}`" for c in other) + ".",
        "dicts": "\n".join(f"- `{c}`" for c in hidden),
        "dicts310": "\n".join(f"- `{c}`" for c in hidden_310),
    }


def render(old):
    sections = {"unsafe": rust_section(), **cpython_section()}
    for name, text in sections.items():
        old, n = re.subn(rf"(<!-- {name}:start -->\n).*?(<!-- {name}:end -->)", lambda m: m[1] + text + "\n" + m[2], old, flags=re.S)
        if n != 1:
            raise Problem(f"{DOCUMENT.name}: {n} places for {name}")
    return old


def main():
    if sys.argv[1:] not in ([], ["--check"]):
        sys.exit(__doc__)
    old = read(DOCUMENT)
    try:
        new = render(old)
    except Problem as e:
        sys.exit(f"tools/inventory.py: {e}")
    if sys.argv[1:]:
        if new != old:
            sys.exit("docs/inventory.md does not match the source: run python tools/inventory.py")
    else:
        DOCUMENT.write_text(new, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
