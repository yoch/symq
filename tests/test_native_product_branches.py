"""``product_rec`` skips the trivial calls of its unequal-level branches; nothing else may change.

With ``P = P0 + vP1`` and ``Q = Q0 + vQ1``, the C product computes ``P0Q0 + v(P0Q1 + P1Q0 + P1Q1)``.
When only one operand tests the top variable ``v``, the other one has cofactors (itself, 0): two
of the three high products then have a 0 operand, and both XORs a 0 operand. Those four calls
return at their first test, before the cache, ``tick`` and ``mk``, so the specialized branches
(``P0Q + v(P1Q)`` and ``PQ0 + v(PQ1)``, as ``xor_rec`` already does) must leave results, node ids,
``node_count`` and ``cache_info()["misses"]`` exactly as the unspecialized recurrence gives them.

The old binary is not available in-process, so two independent references stand for it:

* the pure-Python :class:`ZDDAlgebra`, whose ``multiply`` is the four-way recurrence, with a
  cache that never evicts. Its ``_ticks`` counts the ``_xor``/``multiply`` recursions that missed
  the cache, the quantity native ``misses`` counts for ``xor_rec``/``product_rec``; ids are
  allocated in creation order in both. This pins whole simulations, where the operation order is
  the gate loop's;
* :class:`FourWay`, a literal transcription of the C recursion as it was before the
  specialization, driven by explicit operation sequences. Its whole unique table and operation
  cache are compared with the native ones (:func:`_assert_same_tables`). It also records which
  branch every product took, so the tests show that both unequal-level branches were exercised,
  and models the ``max_nodes`` check of ``mk`` to pin the abort path.

The same file run against the unspecialized build passes too (the equalities are those of the
original algorithm), so equal values here mean equal values to that build.
"""
from __future__ import annotations

import random
from collections import Counter
from pathlib import Path

import pytest

from symq import Budget, ResourceLimitExceeded, simulate
from symq.backends import ZDDAlgebra
from symq.generators import random_circuit
from symq.resources import Guard

try:
    from symq.backends.zdd_native import NativeZDDAlgebra
except ImportError:  # the native core is optional; the ``native`` marker skips these tests
    NativeZDDAlgebra = None

pytestmark = pytest.mark.native

NEVER_EVICT = 1 << 62
"""``ZDDAlgebra`` clears its caches when one reaches ``cache_limit``; this one is never reached."""


class NodeBudget(Exception):
    """Raised by :meth:`FourWay.mk` where the native ``mk`` reports ``max_nodes``."""


class FourWay:
    """The native product before the specialization: four products and two XORs on every miss.

    Same unique-table semantics (ids in creation order, terminals 0 and 1, ``hi == 0`` reduced),
    one lossless cache keyed by ``(op, min, max)`` and one tick per recursion that missed it.
    """

    def __init__(self, width: int, order: list[int], max_nodes: int = 0) -> None:
        self.order = list(order)
        self.level_of = [0] * width
        for level, variable in enumerate(order):
            self.level_of[variable] = level
        self.level = [width, width]
        self.lo = [0, 0]
        self.hi = [0, 0]
        self.unique: dict[tuple[int, int, int], int] = {}
        self.cache: dict[tuple[int, int, int], int] = {}
        self.ticks = 0
        self.max_nodes = max_nodes
        self.branches: Counter[str] = Counter()

    @property
    def node_count(self) -> int:
        return len(self.unique)

    def mk(self, level: int, lo: int, hi: int) -> int:
        if hi == 0:
            return lo
        key = (level, lo, hi)
        node = self.unique.get(key)
        if node is None:
            if self.max_nodes and len(self.unique) + 1 > self.max_nodes:
                raise NodeBudget(len(self.unique) + 1)
            node = len(self.level)
            self.level.append(level)
            self.lo.append(lo)
            self.hi.append(hi)
            self.unique[key] = node
        return node

    def variable(self, index: int) -> int:
        return self.mk(self.level_of[index], 0, 1)

    def families(self) -> list[frozenset[int]]:
        """The monomials (variable masks) of every node, by id."""
        out = [frozenset(), frozenset({0})]
        for node in range(2, len(self.level)):  # children always have smaller ids
            bit = 1 << self.order[self.level[node]]
            out.append(out[self.lo[node]] | {mask | bit for mask in out[self.hi[node]]})
        return out

    def xor(self, left: int, right: int) -> int:
        if left == 0:
            return right
        if right == 0:
            return left
        if left == right:
            return 0
        left, right = min(left, right), max(left, right)
        key = (0, left, right)
        if key in self.cache:
            return self.cache[key]
        self.ticks += 1
        ll, rl = self.level[left], self.level[right]
        if ll == rl:
            lo = self.xor(self.lo[left], self.lo[right])
            result = self.mk(ll, lo, self.xor(self.hi[left], self.hi[right]))
        elif ll < rl:
            result = self.mk(ll, self.xor(self.lo[left], right), self.hi[left])
        else:
            result = self.mk(rl, self.xor(left, self.lo[right]), self.hi[right])
        self.cache[key] = result
        return result

    def product(self, left: int, right: int) -> int:
        if left == 0 or right == 0:
            return 0
        if left == 1:
            return right
        if right == 1 or left == right:
            return left
        left, right = min(left, right), max(left, right)
        key = (1, left, right)
        if key in self.cache:
            return self.cache[key]
        self.ticks += 1
        ll, rl = self.level[left], self.level[right]
        level = min(ll, rl)
        self.branches["equal" if ll == rl else "left-tests-v" if ll < rl else "right-tests-v"] += 1
        l0, l1 = (self.lo[left], self.hi[left]) if ll == level else (left, 0)
        r0, r1 = (self.lo[right], self.hi[right]) if rl == level else (right, 0)
        low = self.product(l0, r0)
        t1 = self.product(l0, r1)
        t2 = self.product(l1, r0)
        t3 = self.product(l1, r1)
        high = self.xor(self.xor(t1, t2), t3)
        result = self.mk(level, low, high)
        self.cache[key] = result
        return result


def _random_circuit(seed: int):
    rng = random.Random(seed)
    width = rng.randint(1, 10)
    return rng, width, random_circuit(width, rng.randint(0, 80), rng, max_controls=5)


def _order(rng: random.Random, width: int, kind: str) -> list[int]:
    order = list(range(width))
    if kind == "reversed":
        order.reverse()
    elif kind == "shuffled":
        rng.shuffle(order)
    return order


def _assert_same_run(native, python, got, expected, label) -> None:
    assert list(got) == list(expected), f"{label}: output node ids"
    assert native.node_count == python.node_count, f"{label}: node_count"
    assert native.cache_info()["misses"] == python._ticks, f"{label}: cache misses"
    assert native.cache_info()["lossy"] is False


@pytest.mark.parametrize("kind", ["identity", "reversed", "shuffled"])
@pytest.mark.parametrize("seed", range(60))
def test_simulate_matches_the_unspecialized_python_recurrence(seed, kind):
    rng, width, circuit = _random_circuit(seed)
    order = _order(rng, width, kind)
    python = ZDDAlgebra(width, order=order, cache_limit=NEVER_EVICT)
    native = NativeZDDAlgebra(width, order=order)
    expected = simulate(circuit, python)
    got = simulate(circuit, native)
    _assert_same_run(native, python, got, expected, f"seed {seed}, {kind}")
    assert [native.to_anf(v) for v in got] == [python.to_anf(v) for v in expected]


def test_the_qcec_corpus_matches_the_unspecialized_python_recurrence():
    from symq.corpus import load_corpus

    root = Path(__file__).resolve().parents[1]
    manifest = root / "benchmarks" / "corpus" / "qcec" / "MANIFEST.json"
    checked = 0
    for entry in load_corpus(manifest).entries:
        if not entry.supported:
            continue
        circuit = entry.load()
        for kind in ("identity", "reversed"):
            order = _order(random.Random(0), circuit.width, kind)
            python = ZDDAlgebra(circuit.width, order=order, cache_limit=NEVER_EVICT)
            native = NativeZDDAlgebra(circuit.width, order=order)
            expected = simulate(circuit, python)
            got = simulate(circuit, native)
            _assert_same_run(native, python, got, expected, f"{entry.name}, {kind}")
        checked += 1
    assert checked >= 19


def _operations(seed: int, steps: int = 160):
    """A seeded sequence of ``variable``/``xor``/``product`` calls on earlier results."""
    rng = random.Random(30_000 + seed)
    width = rng.randint(3, 8)
    order = _order(rng, width, rng.choice(["identity", "reversed", "shuffled"]))
    plan = [("variable", index, 0.0) for index in range(width)]
    while len(plan) < steps:
        roll = rng.random()
        if roll < 0.1:
            plan.append(("variable", rng.randrange(width), 0.0))
        else:
            # Positions in the pool of values produced so far, skewed towards the latest ones.
            op = "xor" if roll < 0.55 else "product"
            plan.append((op, rng.random() ** 0.5, rng.random() ** 0.5))
    return width, order, plan


def _replay(plan, native_manager, reference):
    """Run ``plan`` on both; return the number of completed steps (it stops at the first abort)."""
    pool = [0, 1]
    for step, (op, first, second) in enumerate(plan):
        native_call, reference_call = getattr(native_manager, op), getattr(reference, op)
        if op == "variable":
            args = (first,)
        else:
            args = (pool[int(first * len(pool))], pool[int(second * len(pool))])
        try:
            expected = reference_call(*args)
        except NodeBudget as error:
            with pytest.raises(ResourceLimitExceeded) as caught:
                native_call(*args)
            assert caught.value.resource == "nodes"
            assert caught.value.observed == error.args[0]
            return step
        got = native_call(*args)
        assert got == expected, f"step {step}: {op}{args}"
        if got > 1:  # keep the operands non-trivial; the terminals stay at the front
            pool.append(got)
    return len(plan)


@pytest.mark.parametrize("seed", range(40))
def test_explicit_products_match_the_literal_four_way_recursion(seed):
    width, order, plan = _operations(seed)
    native = NativeZDDAlgebra(width, order=order)
    reference = FourWay(width, order)
    assert _replay(plan, native.manager, reference) == len(plan)
    _assert_same_tables(native, reference)
    # The comparison only says something about the specialized code if it ran.
    assert reference.branches["left-tests-v"] > 0, reference.branches
    assert reference.branches["right-tests-v"] > 0, reference.branches


def _assert_same_tables(native, reference, *, aborted: bool = False) -> None:
    """The unique tables and the operation caches of both are identical.

    Node ``i`` denotes the same family in both, and both diagrams are canonical for the same
    order, so the two tables are equal node for node. Every entry of the reference cache is then
    looked up natively: each must be a hit (``misses`` does not move) with the same value. Without
    an abort every miss stored one entry, so in lossless mode the native cache holds exactly
    ``misses`` entries, as many as the reference (after an abort, the recursions it interrupted
    ticked without storing). This also observes the ids of intermediate products, which the
    returned ids alone may not.
    """
    assert native.node_count == reference.node_count
    families = reference.families()
    assert [native.manager.anf(node) for node in range(len(families))] == families
    misses = native.cache_info()["misses"]
    assert misses == reference.ticks
    if not aborted:
        assert misses == len(reference.cache)
    for (op, left, right), value in reference.cache.items():
        call = native.manager.xor if op == 0 else native.manager.product
        assert call(left, right) == value, (op, left, right)
    assert native.cache_info()["misses"] == misses, "a reference cache entry missed natively"
    assert native.node_count == reference.node_count


def _both(native_manager, reference, op, *args):
    expected = getattr(reference, op)(*args)
    got = getattr(native_manager, op)(*args)
    assert got == expected, f"{op}{args}"
    return got


@pytest.mark.parametrize("seed", range(30))
def test_products_of_dense_polynomials_match_the_literal_four_way_recursion(seed):
    """Both cofactors of each operand are rich, so both sub-products of a specialized branch
    create nodes, and computing them in another order would change the ids."""
    rng = random.Random(40_000 + seed)
    width = rng.randint(4, 8)
    order = _order(rng, width, rng.choice(["identity", "reversed", "shuffled"]))
    native = NativeZDDAlgebra(width, order=order)
    reference = FourWay(width, order)
    variables = [_both(native.manager, reference, "variable", i) for i in range(width)]
    polynomials = []
    for _ in range(6):
        value = 0
        for _ in range(rng.randint(2, 6)):
            monomial = 1
            for variable in rng.sample(variables, rng.randint(1, max(1, width // 2))):
                monomial = _both(native.manager, reference, "product", monomial, variable)
            value = _both(native.manager, reference, "xor", value, monomial)
        polynomials.append(value)
    running = 1
    for left in polynomials:
        for right in polynomials:
            _both(native.manager, reference, "product", left, right)
        running = _both(native.manager, reference, "product", running, left)
    _assert_same_tables(native, reference)
    assert reference.branches["left-tests-v"] > 0, reference.branches
    assert reference.branches["right-tests-v"] > 0, reference.branches


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("fraction", [0.2, 0.5, 0.8])
def test_a_node_budget_aborts_at_the_same_point_as_the_four_way_recursion(seed, fraction):
    width, order, plan = _operations(seed, steps=240)
    unbounded = FourWay(width, order)
    _replay(plan, NativeZDDAlgebra(width, order=order).manager, unbounded)
    max_nodes = max(1, int(unbounded.node_count * fraction))
    native = NativeZDDAlgebra(width, Guard(Budget(max_nodes=max_nodes)), order=order)
    reference = FourWay(width, order, max_nodes=max_nodes)
    completed = _replay(plan, native.manager, reference)
    assert completed < len(plan), "the budget must fire inside the sequence"
    # The abort leaves the table, and the recursions that had started, as the reference has them.
    assert native.node_count == reference.node_count == max_nodes
    _assert_same_tables(native, reference, aborted=True)
