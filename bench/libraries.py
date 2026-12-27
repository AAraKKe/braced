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


# What `dumps` has to write, so that all libraries do the same work. The characters need 1 to 4 bytes in UTF-8.
SAMPLE = {"a/b": ["a\u00e9\u0436\u8a9e\U0001f600\n", 1, 0.5, None, True]}
COMPACT = '{"a/b":["a\u00e9\u0436\u8a9e\U0001f600\\n",1,0.5,null,true]}'.encode()


def installed(name):
    return importlib.util.find_spec(MODULES[name][0]) is not None


def functions(name):
    """`loads` and `dumps` of a library. Where it has a class whose objects keep the settings, and one that is made
    once is faster than the function of the module, that is what is measured."""
    m = importlib.import_module(MODULES[name][0])
    if name == "ssrjson":
        return m.loads, m.dumps_to_bytes
    if name == "msgspec":       # without a type, so it returns dicts and lists like the others
        m = importlib.import_module("msgspec.json")
        return m.Decoder().decode, m.Encoder().encode
    if name == "jiter":
        return m.from_json, m.to_json
    if name == "pydantic_core":
        return m.from_json, m.SchemaSerializer(m.core_schema.any_schema()).to_json
    loads = m.loads
    if name == "ujson":
        dumps = m.dumps
        return loads, lambda obj: dumps(obj, ensure_ascii=False, escape_forward_slashes=False).encode()
    if name == "rapidjson":   # NM_NATIVE is faster; in `loads` it would change the last digit of some floats
        encode = m.Encoder(ensure_ascii=False, number_mode=m.NM_NATIVE)
    else:
        if name == "simplejson":
            importlib.import_module("simplejson._speedups")     # without it, it would be another library
            loads = m.JSONDecoder().decode
        encode = m.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
    return loads, lambda obj: encode(obj).encode()


def load(name):
    """(loads, dumps, version)"""
    loads, dumps = functions(name)
    if dumps(SAMPLE) != COMPACT or loads(COMPACT) != SAMPLE:
        raise ValueError(f"{name} does not read and write compact UTF-8: {dumps(SAMPLE)!r}, {loads(COMPACT)!r}")
    package = MODULES[name][1]
    return loads, dumps, importlib.metadata.version(package) if package else platform.python_version()
