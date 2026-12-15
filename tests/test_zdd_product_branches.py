"""The pure-Python ZDD product skips the products by 0 of its unequal-level branches.

``ZDDAlgebra.multiply`` used one four-product recurrence for every pair of operands. When the two
top variables differ, two of those four products have a 0 operand and two of the XORs a 0 side;
they returned before any cache lookup or tick. The specialized branches must therefore leave
everything observable unchanged. The reference here, ``FourWay``, is a literal copy of the former
recursion; both are compared on the whole node table, both operation caches and the tick count,
not only on the ANF of the outputs.
"""
from __future__ import annotations

import random

import pytest

from symq import simulate
from symq.backends import ZDDAlgebra
from symq.generators import random_circuit


class FourWay(ZDDAlgebra):
    """The former recursion, kept as the reference: four products and two XORs at every level."""

    def multiply(self, left: int, right: int) -> int:
        if left == 0 or right == 0:
            return 0
        if left == 1:
            return right
        if right == 1 or left == right:
            return left
        if left > right:
            left, right = right, left
        key = (left, right)
        cached = self._mul_cache.get(key)
        if cached is not None:
            return cached
        self._tick()
        var, lo, hi = self._var, self._lo, self._hi
        v = min(var[left], var[right])
        l0, l1 = (lo[left], hi[left]) if var[left] == v else (left, 0)
        r0, r1 = (lo[right], hi[right]) if var[right] == v else (right, 0)
        low = self.multiply(l0, r0)
        high = self._xor(
            self._xor(self.multiply(l0, r1), self.multiply(l1, r0)), self.multiply(l1, r1)
        )
        return self._remember(self._mul_cache, key, self._mk(v, low, high))


class Counting(ZDDAlgebra):
    """Records the relative level of every recursive product that reaches the recurrence."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.shapes = {"equal": 0, "left": 0, "right": 0}

    def multiply(self, left: int, right: int) -> int:
        if left > 1 and right > 1 and left != right:
            a, b = min(left, right), max(left, right)
            if (a, b) not in self._mul_cache:
                va, vb = self._var[a], self._var[b]
                self.shapes["equal" if va == vb else "left" if va < vb else "right"] += 1
        return super().multiply(left, right)


def _state(algebra: ZDDAlgebra) -> tuple:
    return (
        list(algebra._var), list(algebra._lo), list(algebra._hi),
        dict(algebra._mul_cache), dict(algebra._xor_cache), algebra._ticks,
    )


def _case(seed: int):
    rng = random.Random(seed)
    width = rng.randrange(2, 10)
    circuit = random_circuit(width, rng.randrange(1, 50), rng, max_controls=4)
    order = list(range(width))
    rng.shuffle(order)
    return width, circuit, (order if seed % 2 else None)


@pytest.mark.parametrize("seed", range(120))
def test_the_specialized_product_leaves_every_node_cache_and_tick_unchanged(seed):
    width, circuit, order = _case(seed)
    reference, candidate = FourWay(width, order=order), ZDDAlgebra(width, order=order)
    expected = simulate(circuit, reference)
    assert simulate(circuit, candidate) == expected
    assert _state(candidate) == _state(reference)


def test_the_corpus_of_seeds_reaches_both_unequal_level_branches():
    """Without this, the equality above could hold only because no branch ran."""
    totals = {"equal": 0, "left": 0, "right": 0}
    for seed in range(120):
        width, circuit, order = _case(seed)
        algebra = Counting(width, order=order)
        simulate(circuit, algebra)
        for shape, count in algebra.shapes.items():
            totals[shape] += count
    assert all(count > 0 for count in totals.values()), totals


def test_direct_products_of_unequal_levels_against_the_reference():
    """Single products, in both argument orders, outside any circuit simulation."""
    rng = random.Random(17)
    for _ in range(200):
        width = rng.randrange(2, 8)
        reference, candidate = FourWay(width), ZDDAlgebra(width)
        operands = []
        for _ in range(2):
            terms = {rng.getrandbits(width) for _ in range(rng.randrange(1, 6))}
            operands.append((reference.from_terms(terms), candidate.from_terms(terms)))
        (ra, ca), (rb, cb) = operands
        assert candidate.multiply(cb, ca) == reference.multiply(rb, ra)
        assert _state(candidate) == _state(reference)
