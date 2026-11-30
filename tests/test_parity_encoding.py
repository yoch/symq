"""The parity-form miter (``symq.labs.parity_encoding``, roadmap lot S4) against simple references.

Every verdict is compared with two references that share no code with the parity encoder:
exhaustive ``Circuit.run`` over every legal input of the contract (constants, assumption,
observed pairs or output map, restored wires), and the default miter
``check_sat_equivalence``. Every ``different`` is replayed here once more, independently of
``_checked_model``.

The mutation tests install deliberately broken variants of the encoder and require the same
differential sweep to catch each one: a reference that cannot tell a broken encoder from the
real one proves nothing. The deadline tests use an injected clock and a stand-in solver, never
the wall clock.
"""
from __future__ import annotations

import random
import time

import pytest

from symq import Budget, Circuit, Gate
from symq.errors import InternalInconsistency
from symq.generators import equivalent_variant, gf2n, mutate
from symq.labs import parity_encoding as module
from symq.labs.parity_encoding import (
    NEAREST_WINDOW,
    POLICIES,
    POLL_INTERVAL,
    ParityEncoder,
    build_parity_miter,
    check_parity_equivalence,
    parity_miter_size,
)
from symq.sat import Contract, check_sat_equivalence
from symq.sat.assumptions import And, Const, Eq, Not, Var, Xor, evaluate

pytestmark = pytest.mark.sat

GENEROUS = Budget(max_seconds=60)
SEEDS = range(300)
"""Seeds of the differential sweep; the mutation tests replay the same cases."""


# --- independent references ----------------------------------------------------------------

def compared_pairs(contract: Contract, width: int) -> list[tuple[int, int]]:
    if contract.output_map:
        return sorted(contract.output_map.items())
    if contract.observed_outputs is not None:
        return [(wire, wire) for wire in contract.observed_outputs]
    return [(wire, wire) for wire in range(width)]


def legal(contract: Contract, width: int, x: int) -> bool:
    if any(((x >> wire) & 1) != value for wire, value in contract.input_constants.items()):
        return False
    if contract.assumption is None:
        return True
    return evaluate(contract.assumption, {f"x.{w}": (x >> w) & 1 for w in range(width)})


def counterexample(left: Circuit, right: Circuit, contract: Contract, x: int) -> bool:
    a, b = left.run(x), right.run(x)
    if any(((a >> lw) & 1) != ((b >> rw) & 1) for lw, rw in compared_pairs(contract, left.width)):
        return True
    return any(((a >> w) & 1) != ((x >> w) & 1) or ((b >> w) & 1) != ((x >> w) & 1)
               for w in contract.restored_wires)


def exhaustive(left: Circuit, right: Circuit, contract: Contract) -> str:
    for x in range(1 << left.width):
        if legal(contract, left.width, x) and counterexample(left, right, contract, x):
            return "different"
    return "equivalent"


def assert_replayed(left: Circuit, right: Circuit, contract: Contract, verdict) -> None:
    assert verdict.witness_checked is True
    x = verdict.witness
    assert type(x) is int and 0 <= x < 1 << left.width
    assert legal(contract, left.width, x)
    assert counterexample(left, right, contract, x)


# --- random material -----------------------------------------------------------------------

def gate(width: int, rng: random.Random) -> Gate:
    """X, CX, CCX or MCX (up to six controls), XOR-heavy like the multiplier families."""
    most = min(6, width - 1)
    roll = rng.random()
    controls = 0 if roll < 0.15 or most == 0 else 1 if roll < 0.6 or most == 1 else (
        2 if roll < 0.85 or most == 2 else rng.randint(3, most))
    qubits = tuple(rng.sample(range(width), controls + 1))
    return Gate({0: "x", 1: "cx", 2: "ccx"}.get(controls, "mcx"), qubits)


def circuit(width: int, count: int, rng: random.Random) -> Circuit:
    return Circuit(width, [gate(width, rng) for _ in range(count)])


def semantic_variant(source: Circuit, rng: random.Random, rewrites: int) -> Circuit:
    """Rewrite some multi-controlled gates into semantically equal, structurally different code.

    ``AND(C) = AND(C - c) XOR (AND(C - c) AND NOT c)`` for a control ``c``, so
    ``MCX(C, t)`` equals ``MCX(C - c, t)`` followed by ``X(c) MCX(C, t) X(c)``; and for a
    Toffoli, ``AND(a, a XOR b) = a AND NOT b``, so ``CCX(a, b, t)`` equals
    ``CX(a, b) CCX(a, b, t) CX(a, b) CX(a, t)``. Unlike commuting swaps and cancelling pairs,
    these change the conjunctions, so the parity forms of the two sides differ and only the
    solver can show the outputs equal.
    """
    gates = list(source.gates)
    candidates = [i for i, g in enumerate(gates) if len(g.qubits) >= 3]
    for index in sorted(rng.sample(candidates, min(rewrites, len(candidates))), reverse=True):
        old = gates[index]
        *controls, target = old.qubits
        if len(controls) == 2 and rng.random() < 0.5:
            a, b = controls
            replacement = [Gate("cx", (a, b)), old, Gate("cx", (a, b)), Gate("cx", (a, target))]
        else:
            c = rng.choice(controls)
            rest = [w for w in controls if w != c]
            reduced = Gate({1: "cx", 2: "ccx"}.get(len(rest), "mcx"), (*rest, target))
            replacement = [reduced, Gate("x", (c,)), old, Gate("x", (c,))]
        gates[index:index + 1] = replacement
    return Circuit(source.width, gates)


def contract_equivalent(source: Circuit, rng: random.Random
                        ) -> tuple[Circuit, Contract, Circuit]:
    """A right side equal to the left one only under a contract: one clean, restored ancilla.

    The ancilla carries a V-chain step (``MCX(c1, c2, c3.., t)`` as ``CCX(c1, c2, anc)``,
    ``MCX(anc, c3.., t)``, ``CCX(c1, c2, anc)``) and controls an inserted CX while it is zero.
    """
    width = source.width
    ancilla = rng.randrange(width)
    gates = [g for g in source.gates if ancilla not in g.qubits]
    others = [w for w in range(width) if w != ancilla]
    right = list(gates)
    if len(others) >= 4:
        count = rng.randint(3, min(6, len(others) - 1))
        *controls, target = rng.sample(others, count + 1)
        position = rng.randint(0, len(right))
        c1, c2, *more = controls
        rest = Gate({1: "ccx"}.get(len(more), "mcx"), (ancilla, *more, target))
        right[position:position] = [Gate("ccx", (c1, c2, ancilla)), rest,
                                    Gate("ccx", (c1, c2, ancilla))]
        gates.insert(position, Gate("mcx", (*controls, target)))
    if others:
        # A gate controlled by the ancilla while it is zero never fires.
        edge = 0 if rng.random() < 0.5 else len(right)
        right.insert(edge, Gate("cx", (ancilla, rng.choice(others))))
    contract = Contract(input_constants={ancilla: 0}, restored_wires=(ancilla,),
                        observed_outputs=tuple(others))
    return Circuit(width, gates), contract, Circuit(width, right)


def expression(rng: random.Random, width: int, depth: int = 3):
    if depth == 0 or rng.random() < 0.3:
        return Var(f"x.{rng.randrange(width)}") if rng.random() < 0.9 else Const(rng.random() < 0.5)
    kind = rng.choice(("not", "xor", "and", "eq"))
    if kind == "not":
        return Not(expression(rng, width, depth - 1))
    node = {"xor": Xor, "and": And, "eq": Eq}[kind]
    return node(expression(rng, width, depth - 1), expression(rng, width, depth - 1))


CONTRACT_KINDS = ("none", "constants", "observed", "restored", "output_map", "assumption",
                  "mixed")


def random_contract(rng: random.Random, width: int, kind: str) -> Contract:
    wires = list(range(width))
    constants = {}
    if kind in ("constants", "mixed"):
        constants = {w: rng.randint(0, 1) for w in rng.sample(wires, rng.randint(1, width))}
    assumption = expression(rng, width) if kind in ("assumption", "mixed") else None
    restored: tuple[int, ...] = ()
    if kind in ("restored", "mixed", "output_map") and rng.random() < 0.8:
        restored = tuple(rng.sample(wires, rng.randint(1, max(1, width // 2))))
    if kind == "output_map":
        free = [w for w in wires if w not in restored]
        if not free:
            return Contract(restored_wires=restored)
        sources = rng.sample(free, rng.randint(1, len(free)))
        targets = rng.sample(free, len(sources))
        return Contract(input_constants=constants, restored_wires=restored,
                        output_map=dict(zip(sources, targets)))
    observed = None
    if kind in ("observed", "mixed", "restored"):
        observed = tuple(rng.sample(wires, rng.randint(0 if restored else 1, width)))
    return Contract(input_constants=constants, observed_outputs=observed,
                    restored_wires=restored, assumption=assumption)


def random_case(seed: int) -> tuple[Circuit, Circuit, Contract]:
    rng = random.Random(seed)
    width = rng.randint(2, 10)
    left = circuit(width, rng.randint(0, 30), rng)
    shape = rng.random()
    if shape < 0.15:
        left, contract, right = contract_equivalent(left, rng)
        if rng.random() < 0.4:
            right = mutate(right, rng)[0]
        return left, right, contract
    if shape < 0.3:
        right = equivalent_variant(left, rng, steps=rng.randint(1, 30),
                                   max_controls=min(6, width - 1))
    elif shape < 0.6:
        right = semantic_variant(left, rng, rng.randint(1, 4))
        right = equivalent_variant(right, rng, steps=rng.randint(0, 10),
                                   max_controls=min(6, width - 1))
    elif shape < 0.9:
        source = semantic_variant(left, rng, 2) if rng.random() < 0.5 else left
        right = mutate(source, rng)[0]
    else:
        right = circuit(width, rng.randint(0, 30), rng)
    kind = CONTRACT_KINDS[seed % len(CONTRACT_KINDS)]
    return left, right, random_contract(rng, width, kind)


def check_all(left: Circuit, right: Circuit, contract: Contract) -> str:
    """Every policy agrees with exhaustive execution and with the default miter."""
    expected = exhaustive(left, right, contract)
    default = check_sat_equivalence(left, right, contract, GENEROUS)
    assert default.outcome == expected
    for policy in POLICIES:
        verdict = check_parity_equivalence(left, right, contract, GENEROUS, policy=policy)
        assert verdict.outcome == expected, (policy, verdict)
        assert verdict.solver == default.solver
        if expected == "different":
            assert_replayed(left, right, contract, verdict)
        else:
            assert verdict.witness is None and verdict.equivalent is True
    return expected


# --- differential --------------------------------------------------------------------------

@pytest.mark.parametrize("seed", SEEDS)
def test_every_policy_agrees_with_exhaustive_execution_and_the_default_miter(seed):
    check_all(*random_case(seed))


def test_the_sweep_covers_both_outcomes_every_contract_kind_and_every_gate_shape():
    """Equivalent pairs include many whose parity forms differ: only the solver decides them."""
    counts: dict[tuple[str, bool], int] = {}
    shapes, kinds = set(), set()
    for seed in SEEDS:
        left, right, contract = random_case(seed)
        outcome = exhaustive(left, right, contract)
        materialized = parity_miter_size(left, right, contract)["difference_literals"] > 0
        counts[outcome, materialized] = counts.get((outcome, materialized), 0) + 1
        shapes |= {len(g.qubits) for c in (left, right) for g in c.gates}
        kinds |= {name for name, present in (
            ("constants", contract.input_constants), ("observed", contract.observed_outputs),
            ("restored", contract.restored_wires), ("output_map", contract.output_map),
            ("assumption", contract.assumption is not None)) if present}
    assert counts["different", True] >= 100, counts
    assert counts["equivalent", True] >= 60, counts
    assert counts["equivalent", False] >= 40, counts
    assert {1, 2, 3, 4, 5, 6, 7} <= shapes
    assert kinds == {"constants", "observed", "restored", "output_map", "assumption"}


@pytest.mark.parametrize("kind", CONTRACT_KINDS)
def test_each_contract_kind_on_equivalent_variants_and_mutants(kind):
    for seed in range(12):
        rng = random.Random(1000 + seed)
        width = rng.randint(2, 9)
        left = circuit(width, rng.randint(1, 25), rng)
        for right in (equivalent_variant(left, rng, steps=20, max_controls=min(6, width - 1)),
                      mutate(left, rng)[0]):
            check_all(left, right, random_contract(rng, width, kind))


def test_contract_equivalences_need_the_contract():
    for seed in range(30):
        rng = random.Random(2000 + seed)
        left, contract, right = contract_equivalent(circuit(6, 15, rng), rng)
        assert check_all(left, right, contract) == "equivalent"
        unconstrained = Contract(observed_outputs=contract.observed_outputs)
        check_all(left, right, unconstrained)


def test_an_assumption_can_make_a_pair_equivalent():
    left = Circuit(3).ccx(0, 1, 2)
    right = Circuit(3)
    assert check_all(left, right, Contract()) == "different"
    # x.0 AND x.1 never holds: the Toffoli never fires.
    never = Contract(assumption=Not(And(Var("x.0"), Var("x.1"))))
    assert check_all(left, right, never) == "equivalent"
    # x.0 == x.1 leaves x.0 = x.1 = 1, where it fires.
    assert check_all(left, right, Contract(assumption=Eq(Var("x.0"), Var("x.1")))) == "different"


def test_small_development_family_pairs_have_their_declared_outcome():
    from benchmarks import perf_families

    checked = 0
    for pair in perf_families.pairs("development"):
        if pair.left.width > 12:
            continue
        checked += 1
        for policy in POLICIES:
            verdict = check_parity_equivalence(pair.left, pair.right, budget=GENEROUS,
                                               policy=policy)
            assert verdict.outcome == pair.expected, (pair.id, policy)
    assert checked >= 9


# --- CNF facts -----------------------------------------------------------------------------

def linear(width: int, count: int, rng: random.Random) -> Circuit:
    result = Circuit(width)
    for _ in range(count):
        if rng.random() < 0.3:
            result.x(rng.randrange(width))
        else:
            result.cx(*rng.sample(range(width), 2))
    return result


@pytest.mark.parametrize("policy", POLICIES)
def test_a_pure_x_cx_pair_has_no_and_variable(policy):
    for seed in range(25):
        rng = random.Random(seed)
        width = rng.randint(2, 10)
        left = linear(width, rng.randint(0, 40), rng)
        right = (equivalent_variant(left, rng, steps=20, max_controls=1) if seed % 2
                 else linear(width, rng.randint(0, 40), rng))
        right = Circuit(width, [g if len(g.qubits) != 2 else Gate("cx", g.qubits)
                                for g in right.gates])
        size = parity_miter_size(left, right, policy=policy)
        assert size["and_variables"] == 0
        check_all(left, right, Contract())
        if exhaustive(left, right, Contract()) == "equivalent":
            # Equal affine maps: every difference is the constant zero, nothing is materialized.
            assert size["constant_differences"] == width
            assert size["difference_literals"] == size["xor_variables"] == 0
            assert (size["variables"], size["clauses"]) == (width + 1, 2)


def test_syntactically_equal_outputs_give_constant_differences():
    left = Circuit(4).cx(0, 1).cx(2, 1).ccx(0, 2, 3).mcx(0, 1, 2, 3)
    commuted = Circuit(4).cx(2, 1).cx(0, 1).ccx(2, 0, 3).mcx(2, 1, 0, 3)
    for right in (Circuit(4, list(left.gates)), commuted):
        for policy in POLICIES:
            miter = build_parity_miter(left, right, policy=policy)
            assert miter.difference == []
            assert miter.stats["constant_differences"] == 4
            # Both sides share every AND: one per distinct conjunction, not per gate and side.
            assert miter.stats["and_variables"] == 2
            assert check_parity_equivalence(left, right, policy=policy).outcome == "equivalent"


def test_a_constant_one_difference_is_the_true_literal():
    left = Circuit(3).ccx(0, 1, 2)
    right = Circuit(3).ccx(1, 0, 2).x(2)
    miter = build_parity_miter(left, right)
    true = miter.encoder.true()
    assert miter.difference == [true]
    verdict = check_parity_equivalence(left, right)
    assert verdict.outcome == "different" and verdict.first_differing_output == 2


def test_permuted_controls_share_one_and_across_sides():
    left = Circuit(5).mcx(0, 1, 2, 3, 4)
    right = Circuit(5).mcx(3, 1, 0, 2, 4)
    size = parity_miter_size(left, right)
    assert size["and_variables"] == 1 and size["difference_literals"] == 0
    # One fresh variable for the four-way conjunction and its five clauses, plus T and NOT T.
    assert (size["variables"], size["clauses"]) == (5 + 1 + 1, 5 + 2)


def test_folded_constants_emit_nothing_for_inert_gates():
    contract = Contract(input_constants={0: 0, 1: 1})
    base = Circuit(5).ccx(2, 3, 4)
    inert = Circuit(5, list(base.gates)).ccx(0, 2, 3).mcx(0, 1, 2, 3)  # wire 0 is zero
    reduced = Circuit(5, list(base.gates)).ccx(1, 2, 3)  # wire 1 is one: a CX from wire 2
    assert parity_miter_size(base, inert, contract) == parity_miter_size(base, base, contract)
    assert parity_miter_size(base, reduced, contract)["and_variables"] == 1  # base's own
    check_all(base, inert, contract)
    check_all(base, reduced, contract)
    check_all(Circuit(5, list(base.gates)).cx(2, 3), reduced, contract)


def test_repeated_and_complementary_controls_are_folded():
    contract = Contract(input_constants={2: 0}, observed_outputs=(0, 1, 3))
    # Wire 2 becomes a copy of wire 0: f AND f is f, so the Toffoli is a CX.
    same = Circuit(4).cx(0, 2).ccx(0, 2, 3)
    assert parity_miter_size(same, same, contract)["and_variables"] == 0
    assert check_all(same, Circuit(4).cx(0, 2).cx(0, 3), contract) == "equivalent"
    # Wire 2 becomes NOT wire 0: f AND NOT f is zero, so the Toffoli never fires.
    complement = Circuit(4).cx(0, 2).x(2).ccx(0, 2, 3)
    assert parity_miter_size(complement, complement, contract)["and_variables"] == 0
    assert check_all(complement, Circuit(4).cx(0, 2).x(2), contract) == "equivalent"


def test_nearest_reuses_a_materialized_mask_and_stays_exact():
    left = Circuit(8)
    for wire in range(1, 7):
        left.cx(wire, 0)  # wire 0 = x0 + ... + x6
    left.ccx(0, 7, 6)
    left.cx(1, 0)  # wire 0 loses one bit
    left.ccx(0, 7, 5)
    whole = parity_miter_size(left, left, policy="whole")
    nearest = parity_miter_size(left, left, policy="nearest")
    assert nearest["nearest_reuses"] >= 1 and whole["nearest_reuses"] == 0
    assert nearest["xor_variables"] < whole["xor_variables"]
    mutant = Circuit(8, list(left.gates)).cx(1, 0)
    check_all(left, mutant, Contract())


def test_the_nearest_window_bounds_the_scan():
    width = 3 * NEAREST_WINDOW
    encoder = ParityEncoder(width, "nearest")
    for wire in range(2, width):
        encoder.materialize(0b11 | (1 << wire))
    assert len(encoder._recent) > NEAREST_WINDOW
    scanned = []

    class Counting(list):
        def __getitem__(self, index):
            scanned.append(index)
            return list.__getitem__(self, index)

    encoder._recent = Counting(encoder._recent)
    assert encoder._closest((1 << width) - 1) is not None
    assert len(scanned) == NEAREST_WINDOW


@pytest.mark.parametrize("n, method", [(4, "schoolbook"), (4, "karatsuba"), (6, "karatsuba")])
def test_tower_multipliers_agree_with_the_default_miter(n, method):
    tower = gf2n.tower_multiplier(n, modulus=gf2n.MODULI[n])
    reference = gf2n.multiplier(n, method)
    flipped = Circuit(tower.width, list(tower.gates)).x(2 * n)
    for right, expected in ((tower, "equivalent"), (flipped, "different")):
        default = check_sat_equivalence(reference, right, budget=GENEROUS)
        assert default.outcome == expected
        for policy in POLICIES:
            verdict = check_parity_equivalence(reference, right, budget=GENEROUS, policy=policy)
            assert verdict.outcome == expected
            if expected == "different":
                assert_replayed(reference, right, Contract(), verdict)


@pytest.mark.corpus_bilinear
def test_the_public_kmb_gf16_pairs_agree():
    from benchmarks import stage_profile

    cases = {case["id"]: case for case in stage_profile._cases("comparative", "development")}
    for name in ("kmb-gf16-original-vs-tower", "kmb-gf16-target-flip-mutant"):
        case = cases[name]
        for policy in POLICIES:
            verdict = check_parity_equivalence(case["left"], case["right"], budget=GENEROUS,
                                               policy=policy)
            assert verdict.outcome == case["expected"]
            if verdict.outcome == "different":
                assert_replayed(case["left"], case["right"], Contract(), verdict)


def test_invalid_requests_raise_whatever_the_budget():
    left, right = Circuit(2).cx(0, 1), Circuit(3)
    for budget in (None, Budget(max_seconds=1e-9)):
        with pytest.raises(ValueError, match="same width"):
            check_parity_equivalence(left, right, budget=budget)
        with pytest.raises(ValueError, match="policy"):
            check_parity_equivalence(left, left, budget=budget, policy="balanced")
        with pytest.raises(ValueError, match="observes nothing"):
            check_parity_equivalence(left, left, Contract(observed_outputs=()), budget=budget)
    with pytest.raises(ValueError, match="nonzero"):
        ParityEncoder(2).materialize(0)


def test_set_symbolic_limits_are_reported_as_ignored():
    circuit_ = Circuit(2).cx(0, 1)
    verdict = check_parity_equivalence(circuit_, circuit_, budget=Budget(max_nodes=5))
    assert verdict.outcome == "equivalent" and verdict.ignored_limits == ("max_nodes",)


# --- mutation tests ------------------------------------------------------------------------

def killed(policies: tuple[str, ...] = POLICIES, seeds: range = SEEDS) -> str | None:
    """The first sweep case on which the (patched) encoder is caught, or ``None``.

    The cases are those of the differential test above, which the unpatched encoder passes.
    """
    for seed in seeds:
        left, right, contract = random_case(seed)
        expected = exhaustive(left, right, contract)
        for policy in policies:
            try:
                verdict = check_parity_equivalence(left, right, contract, GENEROUS,
                                                   policy=policy)
            except InternalInconsistency:
                return f"seed {seed} {policy}: model is not a counterexample"
            if verdict.outcome != expected:
                return f"seed {seed} {policy}: {verdict.outcome}, expected {expected}"
    return None


def _or_on_cx(self, masks, constants, control, target):
    masks[target] |= masks[control]
    constants[target] ^= constants[control]


def _cx_without_constant(self, masks, constants, control, target):
    masks[target] ^= masks[control]


def _conjunction_without(position):
    def conjunction(self, literals):
        key = tuple(sorted(literals))
        index = self._ands.get(key)
        if index is not None:
            return index
        variable = self.cnf.new()
        clauses = [[-variable, literal] for literal in key]
        clauses.append([variable, *(-literal for literal in key)])
        del clauses[position]
        for clause in clauses:
            self.cnf.add(*clause)
        self.base.append(variable)
        self._ands[key] = len(self.base) - 1
        self.stats["and_variables"] += 1
        return len(self.base) - 1

    return conjunction


def _swapped_polarity(self, mask, constant):
    variable = self.materialize(mask)
    return variable if constant else -variable


def _xor_without_clause(self, left, right):
    out = self.cnf.new()
    self.cnf.add(-out, left, right)
    self.cnf.add(-out, -left, -right)
    self.cnf.add(out, -left, right)
    self.stats["xor_variables"] += 1
    return out


def _unfolded_constants(self, constants):
    masks = [0 if wire in constants else 1 << wire for wire in range(self.width)]
    return masks, [0] * self.width


def _nearest_with(rest, base):
    """A copy of ``ParityEncoder._nearest`` with the difference or the reused literal wrong."""
    def nearest(self, mask):
        steps = []
        current = mask
        while True:
            if current & (current - 1) == 0:
                variable = self.base[current.bit_length() - 1]
                break
            if current in self._parity:
                variable = self._parity[current]
                break
            reuse = self._closest(current)
            if reuse is None:
                variable = self._chain(current)
                break
            steps.append((current, reuse))
            current = rest(current, reuse)
        for whole, reuse in reversed(steps):
            variable = self._xor2(base(self, reuse), variable)
            self._register(whole, variable)
            self.stats["nearest_reuses"] += 1
        return variable

    return nearest


def _neighbour(self, reuse):
    """The literal registered just before (or after) ``reuse``, not ``reuse``'s own."""
    recent = self._recent
    position = recent.index(reuse)
    other = recent[position - 1] if position else recent[min(1, len(recent) - 1)]
    return self._parity[other]


MUTANTS = {
    "cx ORs masks instead of XORing them": ("_cx", _or_on_cx, POLICIES),
    "cx drops the control's constant": ("_cx", _cx_without_constant, POLICIES),
    "and drops its (a OR NOT l1 ... OR NOT lk) clause": (
        "conjunction", _conjunction_without(-1), POLICIES),
    "and drops its first (NOT a OR l) clause": ("conjunction", _conjunction_without(0), POLICIES),
    "materialized literal has the wrong polarity": ("literal", _swapped_polarity, POLICIES),
    "xor node drops a clause": ("_xor2", _xor_without_clause, POLICIES),
    "contract constants folded with the wrong value": ("initial", _unfolded_constants, POLICIES),
    "nearest subtracts B instead of XORing it": (
        "_nearest", _nearest_with(lambda a, b: a & ~b, lambda self, b: self._parity[b]),
        ("nearest",)),
    "nearest XORs the literal of the wrong base": (
        "_nearest", _nearest_with(lambda a, b: a ^ b, _neighbour), ("nearest",)),
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_every_mutant_is_caught_by_the_differential_sweep(monkeypatch, name):
    attribute, replacement, policies = MUTANTS[name]
    monkeypatch.setattr(ParityEncoder, attribute, replacement)
    assert killed(policies) is not None, f"mutant survived: {name}"


# --- resource guards -----------------------------------------------------------------------

class RecordingSolver:
    """A stand-in solver that records what it is given; ``answer`` is returned by a solve."""

    def __init__(self, events: dict, bootstrap_with) -> None:
        self.events = events
        events["create"] += 1
        events["bootstrap"] = [list(clause) for clause in bootstrap_with]

    def append_formula(self, formula, no_return=True) -> None:
        self.events["appended"] += 1
        self.events["after_append"]()

    def interrupt(self) -> None:
        pass

    def conf_budget(self, _limit) -> None:
        pass

    def solve(self):
        return self.solve_limited(expect_interrupt=False)

    def solve_limited(self, *, expect_interrupt):
        self.events["solve"] += 1
        self.events["during_solve"]()
        return self.events["answer"]

    def get_model(self):
        return self.events["model"]

    def delete(self) -> None:
        self.events["delete"] += 1


def install_fake_solver(monkeypatch, answer=False) -> dict:
    events = {"create": 0, "solve": 0, "delete": 0, "appended": 0, "bootstrap": None,
              "answer": answer, "model": None, "after_append": lambda: None,
              "during_solve": lambda: None}

    class Factory:
        name = "synthetic"

        def __call__(self, *, bootstrap_with):
            return RecordingSolver(events, bootstrap_with)

    monkeypatch.setattr(module, "solver_available", lambda: True)
    monkeypatch.setattr(module, "_solver_factory", lambda: Factory())
    return events


def install_clock(monkeypatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(time, "perf_counter", lambda: now[0])
    return now


def toffoli_chain(gates: int, width: int = 6) -> Circuit:
    result = Circuit(width)
    for index in range(gates):
        result.cx(index % width, (index + 3) % width)
        result.ccx(index % width, (index + 1) % width, (index + 2) % width)
    return result


def count_gates(monkeypatch, on_gate) -> list[int]:
    encoded = [0]
    original = ParityEncoder._apply_gate

    def counted(self, masks, constants, qubits):
        encoded[0] += 1
        on_gate(encoded[0])
        return original(self, masks, constants, qubits)

    monkeypatch.setattr(ParityEncoder, "_apply_gate", counted)
    return encoded


@pytest.mark.parametrize("policy", POLICIES)
def test_a_deadline_passed_before_encoding_is_inconclusive(monkeypatch, policy):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)
    encoded = count_gates(monkeypatch, lambda _count: None)
    validate = module._validate_miter_inputs

    def validate_then_expire(*arguments):
        validate(*arguments)
        now[0] = 2.0

    monkeypatch.setattr(module, "_validate_miter_inputs", validate_then_expire)
    verdict = check_parity_equivalence(toffoli_chain(300), toffoli_chain(300),
                                       budget=Budget(max_seconds=1.0), policy=policy)
    assert verdict.outcome == "inconclusive" and verdict.equivalent is None
    assert verdict.detail == "wall-clock budget exhausted during encoding"
    assert encoded == [0]
    assert (verdict.clauses, verdict.variables) == (0, 6)  # only the shared inputs exist
    assert events["create"] == 0 and events["solve"] == 0


@pytest.mark.parametrize("expire_after", [1, 63, 64, 65, 500, 1100])
def test_a_deadline_within_the_gate_loop_stops_within_one_poll_interval(monkeypatch,
                                                                         expire_after):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)

    def on_gate(count: int) -> None:
        if count == expire_after:
            now[0] = 5.0

    encoded = count_gates(monkeypatch, on_gate)
    verdict = check_parity_equivalence(toffoli_chain(600), toffoli_chain(600).x(0).x(0),
                                       budget=Budget(max_seconds=1.0))
    assert verdict.outcome == "inconclusive"
    assert verdict.detail == "wall-clock budget exhausted during encoding"
    assert expire_after <= encoded[0] <= expire_after + POLL_INTERVAL
    assert encoded[0] < 2 * 1200 + 2
    assert events["create"] == 0
    assert verdict.variables >= 6


def test_a_deadline_while_the_differences_are_materialized_is_inconclusive(monkeypatch):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)
    original = ParityEncoder.difference

    def expiring(self, mask, constant, out):
        now[0] = 5.0
        return original(self, mask, constant, out)

    monkeypatch.setattr(ParityEncoder, "difference", expiring)
    left = toffoli_chain(30)
    verdict = check_parity_equivalence(left, mutate(left, random.Random(3))[0],
                                       budget=Budget(max_seconds=1.0))
    assert verdict.outcome == "inconclusive" and "encoding" in verdict.detail
    assert events["create"] == 0


def test_a_deadline_inside_a_long_materialization_is_noticed(monkeypatch):
    """One gate can create many XOR nodes: they are polled too, not only the gates."""
    install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)
    created = [0]
    original = ParityEncoder._xor2

    def counted(self, left, right):
        created[0] += 1
        if created[0] == 3:
            now[0] = 5.0
        return original(self, left, right)

    monkeypatch.setattr(ParityEncoder, "_xor2", counted)
    width = 3 * POLL_INTERVAL
    wide = Circuit(width)
    for wire in range(2, width):
        wide.cx(wire, 0)
    wide.ccx(0, 1, 2)  # a single control read of a (width - 1)-bit mask
    verdict = check_parity_equivalence(wide, Circuit(width, list(wide.gates)),
                                       budget=Budget(max_seconds=1.0))
    assert verdict.outcome == "inconclusive"
    assert created[0] <= 3 + POLL_INTERVAL < width - 2


def test_a_deadline_during_chunked_loading_is_inconclusive(monkeypatch):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)
    monkeypatch.setattr(module, "_CLAUSE_CHUNK", 8)

    def expire() -> None:
        now[0] = 5.0

    events["after_append"] = expire
    left = toffoli_chain(40)
    verdict = check_parity_equivalence(left, mutate(left, random.Random(1))[0],
                                       budget=Budget(max_seconds=1.0))
    assert verdict.outcome == "inconclusive"
    assert verdict.detail == "wall-clock budget exhausted during solver setup"
    assert events["appended"] == 1 and events["solve"] == 0 and events["delete"] == 1


@pytest.mark.parametrize("answer", [False, True])
def test_an_answer_after_the_deadline_is_inconclusive_never_a_verdict(monkeypatch, answer):
    events = install_fake_solver(monkeypatch, answer=answer)
    now = install_clock(monkeypatch)

    def expire() -> None:
        now[0] = 5.0

    events["during_solve"] = expire
    left = toffoli_chain(10)
    verdict = check_parity_equivalence(left, Circuit(left.width, list(left.gates)),
                                       budget=Budget(max_seconds=1.0))
    assert verdict.outcome == "inconclusive" and verdict.equivalent is None
    assert events["solve"] == 1 and events["delete"] == 1


def test_without_a_deadline_the_whole_formula_is_given_at_once(monkeypatch):
    events = install_fake_solver(monkeypatch)
    monkeypatch.setattr(module, "_CLAUSE_CHUNK", 8)
    left = toffoli_chain(40)
    right = mutate(left, random.Random(2))[0]
    verdict = check_parity_equivalence(left, right, budget=Budget(max_terms=3))
    reference = build_parity_miter(left, right)
    reference.close()
    assert events["bootstrap"] == reference.encoder.clauses and events["appended"] == 0
    assert verdict.outcome == "equivalent"  # what the stand-in solver answered
    assert verdict.ignored_limits == ("max_terms",)


@pytest.mark.parametrize("policy", POLICIES)
def test_a_real_budget_that_cannot_be_met_is_never_equivalent(policy):
    left = toffoli_chain(400, width=24)
    right = equivalent_variant(left, random.Random(4), steps=200, max_controls=3)
    verdict = check_parity_equivalence(left, right, budget=Budget(max_seconds=1e-9),
                                       policy=policy)
    assert verdict.outcome == "inconclusive" and verdict.equivalent is None
