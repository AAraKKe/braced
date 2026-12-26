"""The other JSON libraries: how each one is called. bench.py measures them next to orjson and braced.

Every library reads the same bytes into the same objects, and writes them as compact UTF-8 in bytes: without spaces,
without a backslash before what does not need one. Where that is not the default, the settings are here. A library
that returns a str is measured with the `encode()` that a program needs to store or send the result. Nothing else is
set: what a library does by default, such as keeping the UTF-8 form of strings, is what its users get.
"""
import importlib
import importlib.metadata
import importlib.util
import platform

# name: (module, name on PyPI)
MODULES = {
    "ssrjson": ("ssrjson", "ssrjson"),
    "msgspec": ("msgspec", "msgspec"),
    "jiter": ("jiter", "jiter"),
    "pydantic_core": ("pydantic_core", "pydantic-core"),
    "ujson": ("ujson", "ujson"),
    "rapidjson": ("rapidjson", "python-rapidjson"),
    "simplejson": ("simplejson", "simplejson"),
    "json": ("json", None),
}


# What `dumps` has to write, so that all libraries do the same work
SAMPLE = {"a/b": ["é\n", 1, 0.5, None, True]}
COMPACT = '{"a/b":["é\\n",1,0.5,null,true]}'.encode()


def installed(name):
    return importlib.util.find_spec(MODULES[name][0]) is not None


def load(name):
    """(loads, dumps, version)"""
    module, package = MODULES[name]
    m = importlib.import_module(module)
    if name == "ssrjson":
        m.write_utf8_cache(False)
        loads, dumps = m.loads, m.dumps_to_bytes
    elif name == "msgspec":     # without a type, so it returns dicts and lists like the others
        m = importlib.import_module("msgspec.json")
        loads, dumps = m.decode, m.encode
    elif name in ("jiter", "pydantic_core"):
        loads, dumps = m.from_json, m.to_json
    elif name == "ujson":
        def dumps(obj):
            return m.dumps(obj, ensure_ascii=False, escape_forward_slashes=False).encode()
        loads = m.loads
    elif name == "rapidjson":   # NM_NATIVE is faster; `loads` would change the last digit of some floats with it
        def dumps(obj):
            return m.dumps(obj, ensure_ascii=False, number_mode=m.NM_NATIVE).encode()
        loads = m.loads
    else:
        if name == "simplejson":        # there is also a wheel without the compiled part, which is much slower
            importlib.import_module("simplejson._speedups")

        def dumps(obj):
            return m.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        loads = m.loads
    if dumps(SAMPLE) != COMPACT:
        raise ValueError(f"{name} does not write compact UTF-8: {dumps(SAMPLE)!r}")
    return loads, dumps, importlib.metadata.version(package) if package else platform.python_version()
