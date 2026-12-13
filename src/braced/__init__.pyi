"""Types of braced. docs/compatibility.md describes the supported types and all options."""

import json
from collections.abc import Callable
from typing import Any, Final

__version__: Final[str]

def loads(obj: bytes | bytearray | memoryview | str, /) -> Any:
    """Parse one JSON document, in UTF-8 if given as bytes.

    Raises JSONDecodeError if the input is not valid.
    """

def dumps(obj: Any, /, default: Callable[[Any], Any] | None = None, option: int | None = None) -> bytes:
    """Write `obj` as JSON in UTF-8.

    `default` is called with every object of a type that is not supported, NumPy arrays included,
    and returns what to write in its place. `option` is a combination of OPT_* flags, joined with `|`.

    Raises JSONEncodeError if there is an object that cannot be written.
    """

class JSONEncodeError(TypeError):
    """Raised by dumps."""

class JSONDecodeError(json.JSONDecodeError):
    """Raised by loads. A ValueError with the attributes msg, doc, pos, lineno and colno."""

class Fragment:
    """JSON text that dumps copies into its output as it is, without checking it."""

    def __init__(self, contents: bytes | str) -> None: ...
    @property
    def contents(self) -> bytes | str: ...

# Layout of the output
OPT_APPEND_NEWLINE: Final[int]  # end with a newline
OPT_INDENT_2: Final[int]  # indent by two spaces
OPT_SORT_KEYS: Final[int]  # sort the keys of dicts

# Keys and numbers
OPT_NON_STR_KEYS: Final[int]  # also allow keys such as int, float, bool, None, dates, UUIDs and enums
OPT_STRICT_INTEGER: Final[int]  # refuse integers of more than 53 bits

# Dates and times
OPT_NAIVE_UTC: Final[int]  # treat a datetime without a time zone as UTC
OPT_OMIT_MICROSECONDS: Final[int]  # leave out fractions of seconds
OPT_UTC_Z: Final[int]  # write Z in place of +00:00

# Types to hand to `default`
OPT_PASSTHROUGH_DATACLASS: Final[int]
OPT_PASSTHROUGH_DATETIME: Final[int]  # datetime, date and time
OPT_PASSTHROUGH_SUBCLASS: Final[int]  # subclasses of str, int, list and dict

# Accepted, without effect
OPT_SERIALIZE_DATACLASS: Final[int]  # always on
OPT_SERIALIZE_NUMPY: Final[int]  # NumPy is not supported: its objects go to `default`
OPT_SERIALIZE_UUID: Final[int]  # always on

# Only in braced: store the UTF-8 form of strings that are not ASCII inside them. Writing the same
# objects again is then faster, and the strings take more memory.
OPT_CACHE_UTF8: Final[int]
