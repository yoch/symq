"""``from_terms`` builds its diagram by partitioning the term buffer in place.

``build_rec`` used to copy the two cofactors of every split level into two fresh arrays. It now
partitions the caller's buffer, so the order of the masks changes during the build. The result
must not: a ZDD is canonical, so in one manager ``from_terms(S)`` is the node that the XOR of the
single monomials of ``S`` reaches by a different route. Inputs cover the three shapes of a level
(no term, some terms and every term carrying its variable), full 64-bit masks and variable orders.
"""
from __future__ import annotations

import random

import pytest

from symq.anf import ANF

try:
    from symq.backends.zdd_native import NativeZDDAlgebra
except ImportError:  # the native core is optional; the ``native`` marker skips these tests
    NativeZDDAlgebra = None

pytestmark = pytest.mark.native


def _xor_of_monomials(algebra, terms):
    value = algebra.zero()
    for term in sorted(terms, reverse=True):  # another order than the build's
        value = algebra.xor(value, algebra.from_terms({term}))
    return value


def _sets(rng, width):
    full = (1 << width) - 1
    yield set()
    yield {0}
    yield {full}
    yield {1 << (width - 1), full}  # every term carries the last variable
    yield {t | 1 for t in (rng.getrandbits(width) for _ in range(40))}  # all share variable 0
    for size in (2, 7, 60, 400):
        yield {rng.getrandbits(width) & rng.getrandbits(width) for _ in range(size)}


@pytest.mark.parametrize("seed", range(40))
def test_from_terms_is_the_canonical_node_of_its_set(seed):
    rng = random.Random(seed)
    width = rng.choice([1, 2, 5, 13, 31, 63, 64])
    order = list(range(width))
    rng.shuffle(order)
    algebra = NativeZDDAlgebra(width, order=order if seed % 2 else None)
    for terms in _sets(rng, width):
        built = algebra.from_terms(terms)
        assert algebra.to_anf(built) == ANF(frozenset(terms))
        assert built == _xor_of_monomials(algebra, terms)
        assert algebra.terms(built) == len(terms)


def test_the_callers_set_is_not_modified():
    """The in-place partition works on the native copy, never on the Python argument."""
    algebra = NativeZDDAlgebra(8)
    terms = {0b1, 0b11, 0b10000000, 0b1010101}
    snapshot = set(terms)
    algebra.from_terms(terms)
    assert terms == snapshot
