"""Differential test: braced.loads against orjson.loads, results and errors.

Quick by default. `BRACED_FUZZ_N=2000000 BRACED_FUZZ_SEED=7 pytest ...` (or running
this file as a script: `python tests/test_loads_differential.py SECONDS SEED`) goes long.
"""

import os
import random
import sys
import time

import pytest

import needs
from test_loads_common import (FIXTURE_NAMES, FIXTURES, check_same, exact, fixture_pieces, mutate,
                               rand_document, std_loads)

import braced

orjson = needs.module("orjson")

N = int(os.environ.get("BRACED_FUZZ_N", "20000"))
SEED = int(os.environ.get("BRACED_FUZZ_SEED", "20261211"))


def inputs(r, pieces):
    """Endless stream: valid documents, their mutations, mutated fixture pieces."""
    while True:
        doc = rand_document(r)
        yield doc
        for _ in range(3):
            yield mutate(r, doc)
        piece = r.choice(pieces)
        for _ in range(3):
            yield mutate(r, piece)


def run(n, seed, seconds=None):
    r = random.Random(seed)
    stop = None if seconds is None else time.monotonic() + seconds
    done = 0
    for data in inputs(r, fixture_pieces()):
        check_same(orjson, data)
        done += 1
        if done == n or (stop is not None and done % 256 == 0 and time.monotonic() > stop):
            return done


def test_differential():
    needs.data()
    assert run(N, SEED) == N


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture(name):
    needs.data()
    raw = (FIXTURES / f"{name}.json").read_bytes()
    check_same(orjson, raw)
    r = random.Random(name)
    for _ in range(10):
        check_same(orjson, mutate(r, raw))


def test_valid_documents_match_stdlib():
    r = random.Random(SEED)
    for _ in range(min(N, 5000)):
        doc = rand_document(r)
        assert exact(braced.loads(doc)) == exact(std_loads(doc)), doc


if __name__ == "__main__":
    secs, seed0 = float(sys.argv[1]), int(sys.argv[2])
    print(f"seed {seed0}: {run(-1, seed0, secs)} inputs, 0 differences", flush=True)
