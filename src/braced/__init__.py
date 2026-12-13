"""braced: a fast, small, hardened JSON library for CPython.

The interface is orjson's: ``dumps``, ``loads``, ``Fragment``, ``JSONEncodeError``,
``JSONDecodeError`` and the ``OPT_*`` flags. NumPy objects are not supported.
"""

import os as _os

from ._braced import *  # noqa: F403
from ._braced import __version__

# BRACED_DUMPS=c selects the C `dumps` of a development build (BRACED_C_DUMPS=1, see setup.py).
if _os.environ.get("BRACED_DUMPS") == "c":
    from ._braced import dumps
else:
    from ._dumps_rs import dumps
del _os

__all__ = (
    "__version__",
    "dumps",
    "Fragment",
    "JSONDecodeError",
    "JSONEncodeError",
    "loads",
    "OPT_APPEND_NEWLINE",
    "OPT_CACHE_UTF8",
    "OPT_INDENT_2",
    "OPT_NAIVE_UTC",
    "OPT_NON_STR_KEYS",
    "OPT_OMIT_MICROSECONDS",
    "OPT_PASSTHROUGH_DATACLASS",
    "OPT_PASSTHROUGH_DATETIME",
    "OPT_PASSTHROUGH_SUBCLASS",
    "OPT_SERIALIZE_DATACLASS",
    "OPT_SERIALIZE_NUMPY",
    "OPT_SERIALIZE_UUID",
    "OPT_SORT_KEYS",
    "OPT_STRICT_INTEGER",
    "OPT_UTC_Z",
)
