"""NumPy objects for bench.py, which leaves the operation `numpy` out if NumPy is not installed.

The large arrays have the types of those in orjson's README, with a tenth of the rows: the rate does
not depend on that, and a run on all machines stays short.
"""

import numpy as np


def load():
    """{name: object for `dumps` with OPT_SERIALIZE_NUMPY}"""
    r = np.random.default_rng(0x5EED)
    f64 = r.random((5_000, 100))
    moments = r.integers(0, 4 * 10**15, 20_000)
    return {
        "np_f64": f64,
        "np_f64_short": np.round(f64 * 1000, 2),
        "np_f32": f64[:2_000].astype("f4"),
        "np_f16": f64[:2_000].astype("f2"),
        "np_i32": r.integers(-(2**31), 2**31, (10_000, 100), "i4"),
        "np_i64": r.integers(-(2**62), 2**62, (5_000, 100)),
        "np_i64_small": r.integers(0, 1000, (5_000, 100)),
        "np_i64_mid": np.random.default_rng(1).integers(0, 10**12, (5_000, 100)),
        "np_u64": r.integers(0, 2**64, (5_000, 100), "u8"),
        "np_i16": r.integers(-(2**15), 2**15, (5_000, 100), "i2"),
        "np_u8": r.integers(0, 256, (5_000, 100), "u1"),
        "np_bool": r.random((10_000, 200)) < 0.5,
        "np_datetime": moments.astype("M8[us]"),
        "np_datetime_ns": np.datetime64("2026-01-01", "ns") + np.arange(20_000) * 1_234_567,
        # many short rows
        "np_f64_points": f64.reshape(-1, 2)[:50_000],
        "np_i64_points": r.integers(0, 1000, (50_000, 3)),
        # one small array, and many of them: the cost of looking at an array
        "np_i64_3": np.array([1, 2, 3]),
        "np_f64_3": np.array([0.25, 1.5, 3.75]),
        "np_datetime_1": moments[:1].astype("M8[us]"),
        "np_arrays": [r.random(3) for _ in range(5_000)],
        # scalars
        "np_scalar_i64": np.int64(12345),
        "np_scalars_i64": list(r.integers(0, 10**6, 20_000)),
        "np_scalars_f64": list(r.random(20_000)),
        "np_scalars_f32": list(r.random(20_000, "f4")),
        "np_scalars_bool": list(r.random(20_000) < 0.5),
        "np_scalars_datetime": list(moments.astype("M8[us]")),
    }
