#!/usr/bin/env python3
"""Fuzzer for ``dumps`` with objects and callbacks that work against it.

Scenarios:
  - ``default`` empties, shrinks, extends, replaces or reorders the container being serialized or one
    around it, frees its argument, calls ``dumps`` again, raises, or returns itself or a cycle
  - dataclasses whose attributes are properties that do the same, or that have a strange ``__dict__``
  - enums with a ``value`` that raises, returns a new object or the enum itself, or changes the container
  - ``tzinfo.utcoffset`` that empties the container, raises, returns something else, or calls ``dumps``
  - UUIDs with a wrong ``int``; subclasses of ``str``, ``int``, ``list`` and ``dict`` that override their
    methods; ``__del__`` that changes the container
  - fragments with wrong contents

A result and any exception are fine. A crash, a report of a sanitizer, or no end is a finding.
"""

from __future__ import annotations

import dataclasses
import datetime
import enum
import gc
import random
import sys
import uuid
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from verify._harness import Finding, LibAdapter, SuiteResult, Target, Worker, suite_main, supervise, write_repro


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


DEFAULT_CONTAINERS = [
    "list",
    "dict",
    "list_in_list",
    "dict_in_list",
    "list_in_dict",
    "dict_in_dict",
    "tuple_in_list",
]

DEFAULT_MUTATIONS = [
    "clear",
    "shrink_slice",
    "pop_many",
    "grow_extend",
    "replace_all_gc",
    "reorder",
    "free_arg_gc",
    "reenter_dumps",
    "reenter_same",
    "raise_exc",
    "return_self",
    "return_cycle",
]

DATACLASS_MODES = [
    "slots_prop_ref1",
    "slots_prop_raises",
    "slots_prop_mutates_parent_list",
    "slots_prop_mutates_parent_dict",
    "slots_prop_reenter",
    "dict_mutates_self_clear",
    "dict_mutates_self_grow",
    "custom_dict_non_dict",
    "custom_dict_raises",
]

ENUM_MODES = [
    "value_ref1",
    "value_raises",
    "value_mutates_parent_list",
    "value_mutates_parent_dict",
    "value_returns_self",
    "value_reenter",
    "nonstr_key_raises",
    "nonstr_key_mutates_dict",
]

DATETIME_MODES = [
    "utcoffset_frees_dt_list",
    "utcoffset_frees_dt_dict",
    "utcoffset_raises",
    "utcoffset_bad_type",
    "utcoffset_reenter",
]

UUID_MODES = [
    "int_raises",
    "int_returns_str",
    "int_returns_none",
    "int_returns_huge",
    "int_mutates_parent_list",
    "nonstr_key_raises",
]

SUBCLASS_MODES = [
    "str_override",
    "int_override",
    "list_override",
    "dict_override",
    "str_passthrough_mutate",
    "list_passthrough_mutate",
    "dict_passthrough_mutate",
    "del_mutates_parent",
]

FRAGMENT_MODES = [
    "bad_type_int",
    "bad_type_bytearray",
    "bad_type_memoryview",
    "lone_surrogate",
    "in_mutated_list",
]


def generate_spec(seed: int, case_id: int) -> dict[str, Any]:
    """The scenario of one case."""
    rng = random.Random(((seed & 0xFFFFFFFF) << 32) ^ case_id ^ 0xA5A55A5AF00DFACE)

    # The first cases go through every mode once; after them, everything is random.
    systematic: list[dict[str, Any]] = []
    for c in ("list", "dict", "list_in_dict", "dict_in_list"):
        for m in DEFAULT_MUTATIONS:
            systematic.append(
                {
                    "family": "default_mutate",
                    "container": c,
                    "mutation": m,
                    "size": rng.choice([20, 100, 400, 1000]),
                    "pos": rng.choice(["first", "middle"]),
                    "opt_name": rng.choice(["none", "OPT_INDENT_2", "OPT_SORT_KEYS"]),
                }
            )
    for m in DATACLASS_MODES:
        systematic.append({"family": "hostile_dataclass", "mode": m, "size": rng.choice([5, 50, 200]), "opt_name": "none"})
    for m in ENUM_MODES:
        systematic.append({"family": "hostile_enum", "mode": m, "size": rng.choice([5, 50, 200]), "opt_name": "OPT_NON_STR_KEYS" if "nonstr" in m else "none"})
    for m in DATETIME_MODES:
        systematic.append({"family": "hostile_datetime", "mode": m, "size": rng.choice([5, 50, 200]), "opt_name": "none"})
    for m in UUID_MODES:
        systematic.append({"family": "hostile_uuid", "mode": m, "size": rng.choice([5, 50, 200]), "opt_name": "OPT_NON_STR_KEYS" if "nonstr" in m else "none"})
    for m in SUBCLASS_MODES:
        systematic.append({"family": "hostile_subclass", "mode": m, "size": rng.choice([5, 50, 200]), "opt_name": "OPT_PASSTHROUGH_SUBCLASS" if "passthrough" in m else "none"})
    for m in FRAGMENT_MODES:
        systematic.append({"family": "hostile_fragment", "mode": m, "size": rng.choice([5, 50]), "opt_name": "none"})

    if case_id < len(systematic):
        return systematic[case_id]

    fam = rng.choices(
        [
            "default_mutate",
            "hostile_dataclass",
            "hostile_enum",
            "hostile_datetime",
            "hostile_uuid",
            "hostile_subclass",
            "hostile_fragment",
        ],
        weights=[40, 15, 12, 10, 8, 10, 5],
        k=1,
    )[0]
    size = rng.choice([2, 5, 16, 64, 200, 500, 1000])
    opt_name = rng.choice(
        ["none", "none", "OPT_INDENT_2", "OPT_SORT_KEYS", "OPT_NON_STR_KEYS", "OPT_PASSTHROUGH_SUBCLASS"]
    )
    if fam == "default_mutate":
        return {
            "family": fam,
            "container": rng.choice(DEFAULT_CONTAINERS),
            "mutation": rng.choice(DEFAULT_MUTATIONS),
            "size": size,
            "pos": rng.choice(["first", "middle", "last"]),
            "opt_name": opt_name,
        }
    if fam == "hostile_dataclass":
        return {"family": fam, "mode": rng.choice(DATACLASS_MODES), "size": size, "opt_name": opt_name}
    if fam == "hostile_enum":
        return {"family": fam, "mode": rng.choice(ENUM_MODES), "size": size, "opt_name": opt_name}
    if fam == "hostile_datetime":
        return {"family": fam, "mode": rng.choice(DATETIME_MODES), "size": size, "opt_name": opt_name}
    if fam == "hostile_uuid":
        return {"family": fam, "mode": rng.choice(UUID_MODES), "size": size, "opt_name": opt_name}
    if fam == "hostile_subclass":
        return {"family": fam, "mode": rng.choice(SUBCLASS_MODES), "size": size, "opt_name": opt_name}
    return {"family": fam, "mode": rng.choice(FRAGMENT_MODES), "size": size, "opt_name": opt_name}


def spec_category(spec: dict[str, Any]) -> str:
    fam = spec["family"]
    if fam == "default_mutate":
        return f"default_{spec['container']}_{spec['mutation']}"
    return f"{fam}_{spec['mode']}"


def _heap_spray() -> list[str]:
    return [f"SPRAY_{i}_" + ("Z" * 64) for i in range(64)]


def execute_spec(lib: LibAdapter, spec: dict[str, Any]) -> None:
    """Execute one hostile scenario against ``lib``. May return normally or raise."""
    fam = spec["family"]
    size = int(spec.get("size", 50))
    opt_name = spec.get("opt_name", "none")
    opt = lib.opt(opt_name, 0) if opt_name != "none" else 0

    if fam == "default_mutate":
        _exec_default_mutate(lib, spec["container"], spec["mutation"], size, spec.get("pos", "first"), opt)
    elif fam == "hostile_dataclass":
        _exec_hostile_dataclass(lib, spec["mode"], size, opt)
    elif fam == "hostile_enum":
        _exec_hostile_enum(lib, spec["mode"], size, opt)
    elif fam == "hostile_datetime":
        _exec_hostile_datetime(lib, spec["mode"], size, opt)
    elif fam == "hostile_uuid":
        _exec_hostile_uuid(lib, spec["mode"], size, opt)
    elif fam == "hostile_subclass":
        _exec_hostile_subclass(lib, spec["mode"], size, opt)
    elif fam == "hostile_fragment":
        _exec_hostile_fragment(lib, spec["mode"], size, opt)


def _exec_default_mutate(
    lib: LibAdapter,
    container: str,
    mutation: str,
    size: int,
    pos: str,
    opt: int,
) -> None:
    class Trigger:
        pass

    trig = Trigger()
    target_list: list[Any] | None = None
    target_dict: dict[str, Any] | None = None

    def make_list(elem: Any) -> list[Any]:
        items: list[Any] = [f"v{i}_" + ("x" * 32) for i in range(size)]
        idx = 0 if pos == "first" else (len(items) // 2 if pos == "middle" else len(items))
        items.insert(idx, elem)
        return items

    def make_dict(elem: Any) -> dict[str, Any]:
        d: dict[str, Any] = {}
        mid = size // 2
        if pos == "first":
            d["trigger_key"] = elem
        for i in range(size):
            if pos == "middle" and i == mid:
                d["trigger_key"] = elem
            d[f"key_{i}_" + ("k" * 16)] = f"val_{i}_" + ("v" * 24)
        if pos == "last":
            d["trigger_key"] = elem
        return d

    if container == "list":
        target_list = make_list(trig)
        root: Any = target_list
    elif container == "dict":
        target_dict = make_dict(trig)
        root = target_dict
    elif container == "list_in_list":
        inner = make_list(trig)
        target_list = make_list(inner)
        root = target_list
    elif container == "dict_in_list":
        inner_d = make_dict(trig)
        target_list = make_list(inner_d)
        root = target_list
    elif container == "list_in_dict":
        inner_l = make_list(trig)
        target_dict = make_dict(inner_l)
        root = target_dict
    elif container == "dict_in_dict":
        inner_d = make_dict(trig)
        target_dict = make_dict(inner_d)
        root = target_dict
    else:  # tuple_in_list
        target_list = make_list((trig, 1, 2, 3))
        root = target_list

    # Drop local ref to trig so container holds the only reference
    del trig
    called = [0]

    def default(o: Any) -> Any:
        called[0] += 1
        if called[0] > 5:
            return None
        if mutation == "clear":
            if target_list is not None:
                target_list.clear()
            if target_dict is not None:
                target_dict.clear()
            _heap_spray()
            return None
        if mutation == "shrink_slice":
            if target_list is not None:
                del target_list[1:]
            if target_dict is not None:
                for k in list(target_dict.keys())[1:]:
                    del target_dict[k]
            _heap_spray()
            return None
        if mutation == "pop_many":
            if target_list is not None:
                while len(target_list) > 0:
                    target_list.pop()
            if target_dict is not None:
                while len(target_dict) > 0:
                    target_dict.popitem()
            return None
        if mutation == "grow_extend":
            if target_list is not None:
                target_list.extend(list(range(size * 4 + 64)))
            if target_dict is not None:
                for j in range(size * 4 + 64):
                    target_dict[f"new_k_{j}"] = j
            return None
        if mutation == "replace_all_gc":
            if target_list is not None:
                for j in range(len(target_list)):
                    target_list[j] = j
            if target_dict is not None:
                for k in list(target_dict.keys()):
                    target_dict[k] = 0
            gc.collect()
            _heap_spray()
            return None
        if mutation == "reorder":
            if target_list is not None:
                target_list.reverse()
            if target_dict is not None:
                items = list(target_dict.items())
                target_dict.clear()
                for k, v in reversed(items):
                    target_dict[k] = v
            return None
        if mutation == "free_arg_gc":
            if target_list is not None:
                target_list.clear()
            if target_dict is not None:
                target_dict.clear()
            gc.collect()
            _heap_spray()
            return [1, 2, 3]
        if mutation == "reenter_dumps":
            return lib.dumps({"re": [1, 2, 3]}, option=opt).decode("utf-8")
        if mutation == "reenter_same":
            if called[0] == 1:
                try:
                    lib.dumps(root, default=lambda _: None, option=opt)
                except Exception:
                    pass
            return None
        if mutation == "raise_exc":
            raise RuntimeError("hostile default exception")
        if mutation == "return_self":
            return o
        # return_cycle
        cyc: list[Any] = []
        cyc.append(cyc)
        return cyc

    lib.dumps(root, default=default, option=opt)


def _exec_hostile_dataclass(lib: LibAdapter, mode: str, size: int, opt: int) -> None:
    parent_list: list[Any] = []
    parent_dict: dict[str, Any] = {}

    if mode == "slots_prop_ref1":
        @dataclasses.dataclass(slots=True)
        class DC:
            a: int = 1
            @property
            def b(self) -> Any:
                return ["fresh_" + ("Q" * 40), 123]

        # Ensure 'b' is in __dataclass_fields__
        DC.__dataclass_fields__["b"] = dataclasses.field()  # type: ignore[index]
        # Proper Field object with _field_type = _FIELD
        @dataclasses.dataclass(slots=True)
        class DC2:
            a: int = 1
            b: Any = 2

        DC2.b = property(lambda self: ["fresh_" + ("Q" * 60), {"k": "v" * 40}])  # type: ignore[assignment]
        lib.dumps(DC2(), option=opt)
        return

    if mode == "slots_prop_raises":
        @dataclasses.dataclass(slots=True)
        class DC:
            a: int = 1
            b: Any = 2

        def boom(self: Any) -> Any:
            raise RuntimeError("dataclass property boom")

        DC.b = property(boom)  # type: ignore[assignment]
        lib.dumps(DC(), option=opt)
        return

    if mode == "slots_prop_mutates_parent_list":
        @dataclasses.dataclass(slots=True)
        class DC:
            a: int = 1
            b: Any = 2

        def mutate(self: Any) -> Any:
            parent_list.clear()
            gc.collect()
            _heap_spray()
            return "ok"

        DC.b = property(mutate)  # type: ignore[assignment]
        parent_list.extend([DC()] + [f"item_{i}" * 10 for i in range(size)])
        lib.dumps(parent_list, option=opt)
        return

    if mode == "slots_prop_mutates_parent_dict":
        @dataclasses.dataclass(slots=True)
        class DC:
            a: int = 1
            b: Any = 2

        def mutate(self: Any) -> Any:
            parent_dict.clear()
            gc.collect()
            _heap_spray()
            return "ok"

        DC.b = property(mutate)  # type: ignore[assignment]
        parent_dict["first"] = DC()
        for i in range(size):
            parent_dict[f"k_{i}" * 5] = f"v_{i}" * 10
        lib.dumps(parent_dict, option=opt)
        return

    if mode == "slots_prop_reenter":
        @dataclasses.dataclass(slots=True)
        class DC:
            a: int = 1
            b: Any = 2

        DC.b = property(lambda self: lib.dumps([1, 2, 3]).decode("utf-8"))  # type: ignore[assignment]
        lib.dumps(DC(), option=opt)
        return

    if mode in ("dict_mutates_self_clear", "dict_mutates_self_grow"):
        class Trig:
            pass

        @dataclasses.dataclass
        class DC:
            a: Any = None
            b: str = "x" * 40
            c: str = "y" * 40

        dc = DC(a=Trig())
        for i in range(size):
            setattr(dc, f"extra_{i}", f"val_{i}" * 10)

        def default(o: Any) -> Any:
            if mode == "dict_mutates_self_clear":
                dc.__dict__.clear()
                _heap_spray()
            else:
                for j in range(size * 3 + 32):
                    dc.__dict__[f"added_{j}"] = j
            return None

        lib.dumps(dc, default=default, option=opt)
        return

    if mode == "custom_dict_non_dict":
        @dataclasses.dataclass
        class DC:
            a: int = 1

            @property
            def __dict__(self) -> Any:  # type: ignore[override]
                return [1, 2, 3]

        lib.dumps(DC(), option=opt)
        return

    # custom_dict_raises
    @dataclasses.dataclass
    class DC:
        a: int = 1

        @property
        def __dict__(self) -> Any:  # type: ignore[override]
            raise RuntimeError("custom __dict__ boom")

    lib.dumps(DC(), option=opt)


def _exec_hostile_enum(lib: LibAdapter, mode: str, size: int, opt: int) -> None:
    parent_list: list[Any] = []
    parent_dict: dict[str, Any] = {}

    if mode == "value_ref1":
        class E(enum.Enum):
            X = 1
            @property
            def value(self) -> Any:
                return ["fresh_" + ("E" * 60), 99]

        lib.dumps([E.X, 1, 2], option=opt)
        return

    if mode == "value_raises":
        class E(enum.Enum):
            X = 1
            @property
            def value(self) -> Any:
                raise RuntimeError("enum value boom")

        lib.dumps(E.X, option=opt)
        return

    if mode == "value_mutates_parent_list":
        class E(enum.Enum):
            X = 1
            @property
            def value(self) -> Any:
                parent_list.clear()
                gc.collect()
                _heap_spray()
                return 42

        parent_list.extend([E.X] + [f"e_{i}" * 10 for i in range(size)])
        lib.dumps(parent_list, option=opt)
        return

    if mode == "value_mutates_parent_dict":
        class E(enum.Enum):
            X = 1
            @property
            def value(self) -> Any:
                parent_dict.clear()
                gc.collect()
                _heap_spray()
                return 42

        parent_dict["first"] = E.X
        for i in range(size):
            parent_dict[f"k_{i}" * 5] = f"v_{i}" * 10
        lib.dumps(parent_dict, option=opt)
        return

    if mode == "value_returns_self":
        class E(enum.Enum):
            X = 1
            @property
            def value(self) -> Any:
                return self

        lib.dumps(E.X, option=opt)
        return

    if mode == "value_reenter":
        class E(enum.Enum):
            X = 1
            @property
            def value(self) -> Any:
                return lib.dumps({"nested": 1}).decode("utf-8")

        lib.dumps(E.X, option=opt)
        return

    if mode == "nonstr_key_raises":
        class E(enum.Enum):
            X = 1
            @property
            def value(self) -> Any:
                raise RuntimeError("enum key value boom")

        lib.dumps({E.X: 1}, option=opt | lib.opt("OPT_NON_STR_KEYS"))
        return

    # nonstr_key_mutates_dict
    class E(enum.Enum):
        X = 1
        @property
        def value(self) -> Any:
            parent_dict.clear()
            _heap_spray()
            return "k"

    parent_dict[E.X] = 1  # type: ignore[index]
    for i in range(size):
        parent_dict[f"k_{i}" * 5] = f"v_{i}" * 10
    lib.dumps(parent_dict, option=opt | lib.opt("OPT_NON_STR_KEYS"))


def _exec_hostile_datetime(lib: LibAdapter, mode: str, size: int, opt: int) -> None:
    parent_list: list[Any] = []
    parent_dict: dict[str, Any] = {}

    if mode == "utcoffset_frees_dt_list":
        class EvilTZ(datetime.tzinfo):
            def utcoffset(self, dt: Any) -> Any:
                parent_list.clear()
                gc.collect()
                _heap_spray()
                return datetime.timedelta(hours=1)

            def dst(self, dt: Any) -> Any:
                return datetime.timedelta(0)

            def tzname(self, dt: Any) -> Any:
                return "EVIL"

        parent_list.extend(
            [datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=EvilTZ())]
            + [f"dt_{i}" * 10 for i in range(size)]
        )
        lib.dumps(parent_list, option=opt)
        return

    if mode == "utcoffset_frees_dt_dict":
        class EvilTZ(datetime.tzinfo):
            def utcoffset(self, dt: Any) -> Any:
                parent_dict.clear()
                gc.collect()
                _heap_spray()
                return datetime.timedelta(hours=1)

            def dst(self, dt: Any) -> Any:
                return datetime.timedelta(0)

            def tzname(self, dt: Any) -> Any:
                return "EVIL"

        parent_dict["first"] = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=EvilTZ())
        for i in range(size):
            parent_dict[f"k_{i}" * 5] = f"v_{i}" * 10
        lib.dumps(parent_dict, option=opt)
        return

    if mode == "utcoffset_raises":
        class BoomTZ(datetime.tzinfo):
            def utcoffset(self, dt: Any) -> Any:
                raise RuntimeError("utcoffset boom")

            def dst(self, dt: Any) -> Any:
                return datetime.timedelta(0)

        lib.dumps(datetime.datetime(2026, 1, 1, tzinfo=BoomTZ()), option=opt)
        return

    if mode == "utcoffset_bad_type":
        class BadTZ(datetime.tzinfo):
            def utcoffset(self, dt: Any) -> Any:
                return "not_a_timedelta"  # type: ignore[return-value]

            def dst(self, dt: Any) -> Any:
                return datetime.timedelta(0)

        lib.dumps(datetime.datetime(2026, 1, 1, tzinfo=BadTZ()), option=opt)
        return

    # utcoffset_reenter
    class ReenterTZ(datetime.tzinfo):
        def utcoffset(self, dt: Any) -> Any:
            lib.dumps([1, 2, 3])
            return datetime.timedelta(0)

        def dst(self, dt: Any) -> Any:
            return datetime.timedelta(0)

    lib.dumps(datetime.datetime(2026, 1, 1, tzinfo=ReenterTZ()), option=opt)


def _exec_hostile_uuid(lib: LibAdapter, mode: str, size: int, opt: int) -> None:
    parent_list: list[Any] = []

    if mode == "int_raises":
        class BadUUID(uuid.UUID):
            @property
            def int(self) -> int:
                raise RuntimeError("uuid.int boom")

        u = BadUUID(int=123)
        lib.dumps(u, option=opt)
        return

    if mode == "int_returns_str":
        class BadUUID(uuid.UUID):
            @property
            def int(self) -> Any:  # type: ignore[override]
                return "not_an_int"

        lib.dumps(BadUUID(int=123), option=opt)
        return

    if mode == "int_returns_none":
        class BadUUID(uuid.UUID):
            @property
            def int(self) -> Any:  # type: ignore[override]
                return None

        lib.dumps(BadUUID(int=123), option=opt)
        return

    if mode == "int_returns_huge":
        class BadUUID(uuid.UUID):
            @property
            def int(self) -> int:
                return 1 << 200

        lib.dumps(BadUUID(int=123), option=opt)
        return

    if mode == "int_mutates_parent_list":
        class MutUUID(uuid.UUID):
            @property
            def int(self) -> int:
                parent_list.clear()
                gc.collect()
                _heap_spray()
                return 42

        parent_list.extend([MutUUID(int=123)] + [f"u_{i}" * 10 for i in range(size)])
        lib.dumps(parent_list, option=opt)
        return

    # nonstr_key_raises
    class BadUUID(uuid.UUID):
        @property
        def int(self) -> int:
            raise RuntimeError("uuid key int boom")

    lib.dumps({BadUUID(int=123): 1}, option=opt | lib.opt("OPT_NON_STR_KEYS"))


def _exec_hostile_subclass(lib: LibAdapter, mode: str, size: int, opt: int) -> None:
    parent_list: list[Any] = []
    parent_dict: dict[str, Any] = {}

    if mode == "str_override":
        class HStr(str):
            def __str__(self) -> str:
                raise RuntimeError("HStr __str__")
            def __len__(self) -> int:
                raise RuntimeError("HStr __len__")

        lib.dumps([HStr("hello"), {HStr("k"): HStr("v")}], option=opt)
        return

    if mode == "int_override":
        class HInt(int):
            def __int__(self) -> int:
                raise RuntimeError("HInt __int__")
            def __str__(self) -> str:
                raise RuntimeError("HInt __str__")

        lib.dumps([HInt(42), HInt(1 << 62)], option=opt)
        return

    if mode == "list_override":
        class HList(list):
            def __iter__(self) -> Any:
                raise RuntimeError("HList __iter__")
            def __len__(self) -> int:
                raise RuntimeError("HList __len__")
            def __getitem__(self, idx: Any) -> Any:
                raise RuntimeError("HList __getitem__")

        lib.dumps(HList([1, 2, 3]), option=opt)
        return

    if mode == "dict_override":
        class HDict(dict):
            def items(self) -> Any:
                raise RuntimeError("HDict items")
            def keys(self) -> Any:
                raise RuntimeError("HDict keys")
            def __len__(self) -> int:
                raise RuntimeError("HDict __len__")

        lib.dumps(HDict({"a": 1, "b": 2}), option=opt)
        return

    if mode == "str_passthrough_mutate":
        class HStr(str):
            pass

        parent_list.extend([HStr("a")] + [f"s_{i}" * 10 for i in range(size)])
        def default(o: Any) -> Any:
            parent_list.clear()
            _heap_spray()
            return str(o)
        lib.dumps(parent_list, default=default, option=opt | lib.opt("OPT_PASSTHROUGH_SUBCLASS"))
        return

    if mode == "list_passthrough_mutate":
        class HList(list):
            pass

        parent_list.extend([HList([1])] + [f"s_{i}" * 10 for i in range(size)])
        def default(o: Any) -> Any:
            parent_list.clear()
            _heap_spray()
            return list(o)
        lib.dumps(parent_list, default=default, option=opt | lib.opt("OPT_PASSTHROUGH_SUBCLASS"))
        return

    if mode == "dict_passthrough_mutate":
        class HDict(dict):
            pass

        parent_dict["first"] = HDict({"x": 1})
        for i in range(size):
            parent_dict[f"k_{i}" * 5] = f"v_{i}" * 10
        def default(o: Any) -> Any:
            parent_dict.clear()
            _heap_spray()
            return dict(o)
        lib.dumps(parent_dict, default=default, option=opt | lib.opt("OPT_PASSTHROUGH_SUBCLASS"))
        return

    # del_mutates_parent: object whose __del__ runs when container is cleared by default
    class HasDel:
        def __del__(self) -> None:
            parent_list.clear()

    class Trig:
        pass

    parent_list.extend([Trig(), HasDel()] + [f"d_{i}" * 10 for i in range(size)])
    def default(o: Any) -> Any:
        if len(parent_list) > 1:
            del parent_list[1]
        return None
    lib.dumps(parent_list, default=default, option=opt)


def _exec_hostile_fragment(lib: LibAdapter, mode: str, size: int, opt: int) -> None:
    if lib.Fragment is None:
        return
    if mode == "bad_type_int":
        lib.dumps(lib.Fragment(123), option=opt)
    elif mode == "bad_type_bytearray":
        lib.dumps(lib.Fragment(bytearray(b"{}")), option=opt)
    elif mode == "bad_type_memoryview":
        mv = memoryview(bytearray(b"{}"))
        mv.release()
        lib.dumps(lib.Fragment(mv), option=opt)
    elif mode == "lone_surrogate":
        lib.dumps(lib.Fragment("\ud800"), option=opt)
    else:
        class Trig:
            pass
        lst: list[Any] = [Trig(), lib.Fragment(b"1")] + [i for i in range(size)]
        def default(o: Any) -> Any:
            lst.clear()
            return None
        lib.dumps(lst, default=default, option=opt)


# ---------------------------------------------------------------------------
# Running them
# ---------------------------------------------------------------------------


def work(w: Worker) -> None:
    for cid in w.cases():
        spec = generate_spec(w.seed, cid)
        w.mark(spec_category(spec))
        try:
            execute_spec(w.lib, spec)
            w.accepted += 1
        except Exception:
            pass


def _code(lib_name: str, spec: dict[str, Any]) -> str:
    return ("from verify._harness import LibAdapter\n"
            "from verify.fuzz_dumps_hostile import execute_spec\n\n"
            f"spec = {spec!r}\n"
            f"execute_spec(LibAdapter({lib_name!r}), spec)\n")


def _minimize(target: Target, spec: dict[str, Any], f: Finding) -> dict[str, Any]:
    """A simpler scenario with the same effect."""

    def triggers(cand: dict[str, Any]) -> bool:
        return target.run_code(_code(target.lib, cand))[0] == f.kind

    for key, simple in (("opt_name", "none"), ("pos", "first")):
        if spec.get(key, simple) != simple and triggers({**spec, key: simple}):
            spec = {**spec, key: simple}
    low, high = 1, spec["size"]
    while low < high:
        middle = (low + high) // 2
        if triggers({**spec, "size": middle}):
            high = middle
        else:
            low = middle + 1
    return {**spec, "size": high}


def run_suite(target: Target, *, seconds: float = 10.0, seed: int = 1, workers: int = 2) -> SuiteResult:
    result = supervise("hostile", __file__, target, seconds=seconds, seed=seed, workers=workers, batch_size=40)
    for f in result.findings:
        spec = generate_spec(seed, f.case_id)
        if f.shows == "alone" and f.kind in ("crash", "hang"):
            spec = _minimize(target, spec, f)
        write_repro(__file__, target, f, _code(target.lib, spec), f"{spec_category(spec)}, size {spec['size']}")
    return result


if __name__ == "__main__":
    raise SystemExit(suite_main("Objects and callbacks that work against dumps", run_suite, work))
