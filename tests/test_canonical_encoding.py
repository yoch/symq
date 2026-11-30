"""The opt-in canonicalizations of the SAT miter decide exactly what the default encoding decides.

``symq.labs.canonical_encoding`` changes the CNF (constant folding, sorted controls, k-ary AND) and
must never change a verdict. Three independent references are used:

* exhaustive concrete execution (``Circuit.run`` on every input that satisfies the contract,
  with the assumption evaluated by ``symq.sat.assumptions.evaluate``), which shares no code with
  any encoder;
* the default ``check_sat_equivalence``, whose verdict every option combination must reproduce;
* the default ``build_miter``, whose clauses the all-off combination must reproduce exactly.

The mutation tests break each option on purpose and check that this suite notices; the resource
tests use an injected clock, as ``tests/test_sat_encoding_deadline.py`` does.
"""
from __future__ import annotations

import random
import time
from itertools import product

import pytest

from symq import Budget, Circuit
from symq.circuit import Gate
from symq.errors import InternalInconsistency
from symq.generators import equivalent_variant, mutate, random_gate
from symq.labs import canonical_encoding as ce
from symq.labs.canonical_encoding import (
    ALL_OPTIONS,
    CanonicalEncoder,
    EncoderOptions,
    build_options_miter,
    check_options_equivalence,
    miter_size,
    timed_check_options_equivalence,
)
from symq.sat import Contract, build_miter, check_sat_equivalence
from symq.sat.assumptions import And, Const, Eq, Not, Var, Xor, evaluate
from symq.sat.encoding import Encoder

FOLD = EncoderOptions(fold_constants=True)
SORT = EncoderOptions(sort_controls=True)
KARY = EncoderOptions(kary_and=True)
POLL_INTERVAL = 64
"""Gates between two polls in ``symq.sat.encoding._poll_gates``."""


# --- independent references ---------------------------------------------------------------

def _pairs(contract: Contract, width: int) -> list[tuple[int, int]]:
    if contract.output_map:
        return sorted(contract.output_map.items())
    if contract.observed_outputs is not None:
        return [(wire, wire) for wire in contract.observed_outputs]
    return [(wire, wire) for wire in range(width)]


def _legal(contract: Contract, width: int, x: int) -> bool:
    if any(((x >> wire) & 1) != value for wire, value in contract.input_constants.items()):
        return False
    if contract.assumption is None:
        return True
    return evaluate(contract.assumption, {f"x.{wire}": (x >> wire) & 1 for wire in range(width)})


def _differs(left: Circuit, right: Circuit, contract: Contract, x: int) -> bool:
    a, b = left.run(x), right.run(x)
    if any(((a >> lw) & 1) != ((b >> rw) & 1) for lw, rw in _pairs(contract, left.width)):
        return True
    return any(((out >> wire) & 1) != ((x >> wire) & 1)
               for wire in contract.restored_wires for out in (a, b))


def exhaustive(left: Circuit, right: Circuit, contract: Contract) -> str:
    """``equivalent`` or ``different`` by execution on every input the contract allows."""
    for x in range(1 << left.width):
        if _legal(contract, left.width, x) and _differs(left, right, contract, x):
            return "different"
    return "equivalent"


def assert_witness_replays(left: Circuit, right: Circuit, contract: Contract, verdict) -> None:
    assert verdict.witness_checked is True
    assert 0 <= verdict.witness < 1 << left.width
    assert _legal(contract, left.width, verdict.witness)
    assert _differs(left, right, contract, verdict.witness)


# --- seeded random cases -------------------------------------------------------------------

def random_expression(rng: random.Random, width: int, depth: int):
    if depth == 0 or rng.random() < 0.3:
        return Var(f"x.{rng.randrange(width)}") if rng.random() < 0.9 else Const(rng.random() < 0.5)
    kind = rng.choice((Not, Xor, And, Eq))
    if kind is Not:
        return Not(random_expression(rng, width, depth - 1))
    return kind(random_expression(rng, width, depth - 1), random_expression(rng, width, depth - 1))


def random_contract(width: int, rng: random.Random) -> Contract:
    wires = list(range(width))
    constants = {}
    if rng.random() < 0.7:
        chosen = rng.sample(wires, rng.randint(1, width // 2 + 1))
        constants = {wire: rng.randint(0, 1) for wire in chosen}
    restored = tuple(rng.sample(wires, rng.randint(1, min(2, width)))) if rng.random() < 0.4 else ()
    style = rng.choice(("all", "observed", "map"))
    observed, output_map = None, {}
    free = [wire for wire in wires if wire not in restored]
    if style == "observed":
        observed = tuple(rng.sample(wires, rng.randint(0 if restored else 1, width)))
    elif style == "map" and free:
        keys = rng.sample(free, rng.randint(1, len(free)))
        output_map = dict(zip(keys, rng.sample(free, len(keys)), strict=True))
    assumption = random_expression(rng, width, 3) if rng.random() < 0.3 else None
    return Contract(constants, observed, restored, output_map, assumption)


def permuted_controls(circuit: Circuit, rng: random.Random) -> Circuit:
    gates = []
    for gate in circuit.gates:
        controls = list(gate.qubits[:-1])
        rng.shuffle(controls)
        gates.append(Gate(gate.name, (*controls, gate.qubits[-1])))
    return Circuit(circuit.width, gates)


def random_case(seed: int) -> tuple[Circuit, Circuit, Contract]:
    """Widths 2..10, X/CX/CCX/MCX with up to six controls, sound variants and mutants."""
    rng = random.Random(seed)
    width = 2 + seed % 9
    max_controls = min(6, width - 1)
    left = Circuit(width, [random_gate(width, rng, max_controls=max_controls)
                           for _ in range(rng.randint(0, 18))])
    contract = random_contract(width, rng)
    kind = seed % 6
    if kind == 0:  # sound rewrites: commuting swaps and inserted self-cancelling pairs
        right = equivalent_variant(left, rng, steps=rng.randint(1, 10), max_controls=max_controls)
    elif kind == 1:  # the same gates with their controls permuted
        right = permuted_controls(equivalent_variant(left, rng, steps=4,
                                                     max_controls=max_controls), rng)
    elif kind == 2:  # a mutant of a sound variant (it may still be equivalent)
        right, _ = mutate(equivalent_variant(left, rng, steps=4, max_controls=max_controls), rng)
    elif kind == 3:  # a gate that never fires on the contract's domain, then a variant
        right = equivalent_variant(left, rng, steps=4, max_controls=max_controls)
        zeros = [wire for wire, value in contract.input_constants.items() if value == 0]
        if zeros and width >= 2:
            guard = rng.choice(zeros)
            others = [wire for wire in range(width) if wire != guard]
            rng.shuffle(others)
            extra = others[:rng.randint(0, min(4, len(others) - 1))]
            target = others[-1]
            right.gates.insert(0, Gate("mcx", (*extra, guard, target)))
    elif kind == 4:  # unrelated circuits
        right = Circuit(width, [random_gate(width, rng, max_controls=max_controls)
                                for _ in range(rng.randint(0, 18))])
    else:  # a negated control on one side, its expansion on the other
        right = equivalent_variant(left, rng, steps=2, max_controls=max_controls)
        for _ in range(rng.randint(1, 4)):
            if width < 3:
                break
            left_gates, right_gates = negated_control(width, rng, max_controls)
            # Prepended or appended on both sides, so equal circuits stay equal.
            if rng.random() < 0.5:
                left.gates[0:0], right.gates[0:0] = left_gates, right_gates
            else:
                left.gates.extend(left_gates)
                right.gates.extend(right_gates)
        if rng.random() < 0.3:
            right, _ = mutate(right, rng)
    return left, right, contract


def negated_control(width: int, rng: random.Random, max_controls: int
                    ) -> tuple[list[Gate], list[Gate]]:
    """``X(a) MCX(C + a, t) X(a)`` and the equal ``MCX(C, t) MCX(C + a, t)``.

    Both compute ``t ^= AND(C) AND NOT a``; the first reads ``a`` negated, the second does not.
    """
    controls = rng.sample(range(width), rng.randint(2, max(2, max_controls)) + 1)
    *rest, negated, target = controls
    gate = Gate("mcx", (*rest, negated, target))
    flip = Gate("x", (negated,))
    shorter = Gate("x" if not rest else "mcx", (*rest, target))
    return [flip, gate, flip], [shorter, gate]


SEEDS = range(180)


@pytest.mark.parametrize("seed", SEEDS)
def test_all_options_off_reproduce_the_default_cnf_clause_for_clause(seed):
    left, right, contract = random_case(seed)
    reference = build_miter(left, right, contract)
    built = build_options_miter(left, right, contract, options=EncoderOptions())
    assert built.encoder.clauses == reference.encoder.clauses
    assert built.encoder.next_variable == reference.encoder.next_variable
    assert built.difference == reference.difference and built.inputs == reference.inputs
    if not contract.input_constants:  # nothing to fold
        folded = build_options_miter(left, right, contract, options=FOLD)
        assert folded.encoder.clauses == reference.encoder.clauses


@pytest.mark.parametrize("seed", range(60))
def test_sort_and_kary_change_nothing_without_a_gate_of_three_controls(seed):
    """Without folding no wire literal is constant, repeated or complemented on another wire
    (every prefix of a reversible circuit is a bijection), so k <= 2 is encoded as before."""
    rng = random.Random(seed)
    width = 2 + seed % 7
    left = Circuit(width, [random_gate(width, rng, max_controls=2) for _ in range(20)])
    right = equivalent_variant(left, rng, steps=6, max_controls=2)
    contract = random_contract(width, rng)
    reference = build_miter(left, right, contract)
    for options in (SORT, KARY, EncoderOptions(sort_controls=True, kary_and=True)):
        built = build_options_miter(left, right, contract, options=options)
        assert built.encoder.clauses == reference.encoder.clauses, options.label
        assert built.encoder.next_variable == reference.encoder.next_variable
        assert built.difference == reference.difference


@pytest.mark.sat
@pytest.mark.parametrize("seed", SEEDS)
def test_every_option_combination_agrees_with_the_default_and_with_execution(seed):
    left, right, contract = random_case(seed)
    expected = exhaustive(left, right, contract)
    default = check_sat_equivalence(left, right, contract, budget=Budget(max_seconds=60))
    assert default.outcome == expected
    for options in ALL_OPTIONS:
        verdict = check_options_equivalence(left, right, contract, Budget(max_seconds=60),
                                            options=options)
        assert verdict.outcome == expected, options.label
        assert (verdict.variables, verdict.clauses) == miter_size(left, right, contract,
                                                                   options=options)
        if verdict.outcome == "different":
            assert_witness_replays(left, right, contract, verdict)
        if options == EncoderOptions():
            assert (verdict.variables, verdict.clauses) == (default.variables, default.clauses)


@pytest.mark.sat
def test_the_random_corpus_exercises_both_outcomes_and_every_contract_field():
    outcomes, fields = set(), set()
    for seed in SEEDS:
        left, right, contract = random_case(seed)
        outcomes.add(exhaustive(left, right, contract))
        for name in ("input_constants", "restored_wires", "output_map", "assumption"):
            if getattr(contract, name):
                fields.add(name)
        if contract.observed_outputs is not None:
            fields.add("observed_outputs")
        if any(len(gate.qubits) >= 6 for gate in left.gates + right.gates):
            fields.add("five controls or more")
    assert outcomes == {"equivalent", "different"}
    assert fields == {"input_constants", "restored_wires", "output_map", "assumption",
                      "observed_outputs", "five controls or more"}


# --- each option does what it says ---------------------------------------------------------

def _satisfied(clauses: list[list[int]], assignment: dict[int, bool]) -> bool:
    return all(any(assignment[abs(lit)] == (lit > 0) for lit in clause) for clause in clauses)


@pytest.mark.parametrize("k", [3, 4, 6])
def test_the_kary_and_costs_one_variable_and_k_plus_one_clauses(k):
    encoder = CanonicalEncoder(KARY)
    controls = [encoder.new() for _ in range(k)]
    encoder.true()
    variables, clauses = encoder.next_variable, len(encoder.clauses)
    out = encoder.conjunction(controls)
    assert encoder.next_variable - variables == 1
    new = encoder.clauses[clauses:]
    assert len(new) == k + 1
    # Exactly out <-> AND(controls), checked on every assignment of the k + 1 variables.
    for bits in product((False, True), repeat=k + 1):
        assignment = dict(zip([*controls, out], bits, strict=True))
        assert _satisfied(new, assignment) == (bits[-1] == all(bits[:-1]))
    # Hashed on the sorted tuple: any order of the same literals is the same node, for free.
    assert encoder.conjunction(list(reversed(controls))) == out
    assert len(encoder.clauses) == clauses + k + 1
    # A different polarity is a different node.
    assert encoder.conjunction([-controls[0], *controls[1:]]) != out

    chain = Encoder()
    chain_controls = [chain.new() for _ in range(k)]
    chain.true()
    variables, clauses = chain.next_variable, len(chain.clauses)
    chain.conjunction(chain_controls)
    assert (chain.next_variable - variables, len(chain.clauses) - clauses) == (k - 1, 3 * (k - 1))


@pytest.mark.sat
def test_sorted_controls_let_permuted_gates_share_their_and_chain():
    left = Circuit(5).mcx(0, 1, 2, 3, 4)
    right = Circuit(5).mcx(2, 0, 3, 1, 4)
    # Default: two chains of three binary ANDs and two XORs, plus the output XOR.
    assert miter_size(left, right) == (15, 32)
    # Sorted: the right gate reuses the left chain and XOR; every output pair is then trivial.
    assert miter_size(left, right, options=SORT) == (10, 15)
    # k-ary: one node per gate, hashed on the sorted tuple, shared as well.
    assert miter_size(left, right, options=KARY) == (8, 11)
    for options in ALL_OPTIONS:
        assert check_options_equivalence(left, right, options=options).outcome == "equivalent"


def test_the_canonical_form_folds_constants_repeats_and_complements():
    encoder = CanonicalEncoder(SORT)
    a, b, c = encoder.new(), encoder.new(), encoder.new()
    true = encoder.true()
    assert encoder.canonical([c, true, a, c, b]) == [a, b, c]
    assert encoder.canonical([c, -a, b]) == [-a, b, c]
    assert encoder.canonical([c, a]) == [c, a]  # a binary AND is hashed on the unordered pair
    assert encoder.canonical([c, true, a, c]) == [c, a]
    assert encoder.canonical([a, -true, b]) is None
    assert encoder.canonical([a, b, -a]) is None
    assert encoder.conjunction([a, b, -a]) == -true
    assert encoder.conjunction([true, true]) == true
    assert encoder.conjunction([a, true, a]) == a
    unsorted = CanonicalEncoder(KARY)
    x, y, z = unsorted.new(), unsorted.new(), unsorted.new()
    unsorted.true()
    assert unsorted.canonical([z, x, y, x]) == [z, x, y]  # repeats dropped, order kept


@pytest.mark.sat
def test_folding_a_constant_zero_control_removes_the_gate():
    left = Circuit(4).mcx(0, 1, 2, 3)
    contract = Contract(input_constants={0: 0})
    plain = build_options_miter(left, Circuit(4), contract)
    folded = build_options_miter(left, Circuit(4), contract, options=FOLD)
    # 4 inputs + true; the clauses are: true, the unit clause of the constant, nothing else.
    assert folded.encoder.next_variable - 1 == 5
    assert folded.encoder.clauses == [[5], [-1]]
    # Inputs, true, two ANDs, the gate's XOR and the XOR comparing wire 3.
    assert plain.encoder.next_variable - 1 == 4 + 1 + 2 + 1 + 1
    assert folded.inputs == plain.inputs == [1, 2, 3, 4]  # witness bits are still read here
    for options in (EncoderOptions(), FOLD):
        assert check_options_equivalence(left, Circuit(4), contract,
                                         options=options).outcome == "equivalent"
        assert check_options_equivalence(left, Circuit(4),
                                         options=options).outcome == "different"


@pytest.mark.sat
@pytest.mark.parametrize("value", [0, 1])
def test_a_folded_restored_wire_is_compared_with_its_constant(value):
    contract = Contract(input_constants={2: value}, observed_outputs=(0, 1), restored_wires=(2,))
    flip = Circuit(3).ccx(0, 1, 2)
    cases = [
        (flip, Circuit(3), "different"),             # the ancilla is left dirty when x0 = x1 = 1
        (Circuit(3, flip.gates * 2), Circuit(3), "equivalent"),  # compute, uncompute
        (Circuit(3).x(2), Circuit(3).x(2), "different"),          # both sides leave it flipped
        (Circuit(3).x(2).cx(0, 1).x(2), Circuit(3).cx(0, 1), "equivalent"),
    ]
    for left, right, expected in cases:
        assert exhaustive(left, right, contract) == expected
        for options in ALL_OPTIONS:
            verdict = check_options_equivalence(left, right, contract, options=options)
            assert verdict.outcome == expected, (options.label, left.gates)
            if expected == "different":
                assert_witness_replays(left, right, contract, verdict)
                assert (verdict.witness >> 2) & 1 == value


def ladder(k: int) -> tuple[Circuit, Circuit, Contract]:
    """A ``k``-control MCX against a Toffoli V-chain with ``k - 2`` clean, restored ancillas."""
    width = 2 * k - 1
    direct = Circuit(width).mcx(*range(k + 1))
    chain = Circuit(width)
    ancillas = list(range(k + 1, width))
    steps = [(0, 1, ancillas[0])] + [(i + 2, ancillas[i], ancillas[i + 1]) for i in range(k - 3)]
    for step in steps:
        chain.ccx(*step)
    chain.ccx(k - 1, ancillas[-1], k)
    for step in reversed(steps):
        chain.ccx(*step)
    contract = Contract(input_constants=dict.fromkeys(ancillas, 0),
                        observed_outputs=tuple(range(k + 1)), restored_wires=tuple(ancillas))
    return direct, chain, contract


@pytest.mark.sat
@pytest.mark.parametrize("k", [3, 4, 5])
def test_a_clean_ancilla_ladder_is_equivalent_under_every_option(k):
    direct, chain, contract = ladder(k)
    assert exhaustive(direct, chain, contract) == "equivalent"
    sizes = {}
    for options in ALL_OPTIONS:
        verdict = check_options_equivalence(direct, chain, contract, options=options)
        assert verdict.outcome == "equivalent", options.label
        sizes[options.label] = (verdict.variables, verdict.clauses)
    # Folding turns each ancilla into the AND it holds, so the chain merges with the MCX chain.
    assert sizes["fold"] < sizes["default"]
    broken = Circuit(chain.width, chain.gates[:-1])  # the last uncompute step is missing
    for options in ALL_OPTIONS:
        verdict = check_options_equivalence(direct, broken, contract, options=options)
        assert verdict.outcome == "different", options.label
        assert_witness_replays(direct, broken, contract, verdict)


# --- mutation tests: the suite must notice a broken option --------------------------------

def _kary_without_long_clause(self, literals):
    key = tuple(sorted(literals, key=lambda literal: (abs(literal), literal)))
    out = self._kary.get(key)
    if out is None:
        out = self.new()
        for literal in key:
            self.add(-out, literal)
        self._kary[key] = out
    return out


def _kary_without_one_short_clause(self, literals):
    key = tuple(sorted(literals, key=lambda literal: (abs(literal), literal)))
    out = self._kary.get(key)
    if out is None:
        out = self.new()
        for literal in key[:-1]:
            self.add(-out, literal)
        self.add(out, *(-literal for literal in key))
        self._kary[key] = out
    return out


def _kary_hashed_without_polarity(self, literals):
    key = tuple(sorted(literals, key=lambda literal: (abs(literal), literal)))
    unsigned = tuple(abs(literal) for literal in key)
    out = self._kary.get(unsigned)
    if out is None:
        out = self.new()
        for literal in key:
            self.add(-out, literal)
        self.add(out, *(-literal for literal in key))
        self._kary[unsigned] = out
    return out


def _constant_with_wrong_polarity(self, value):
    true = self.true()
    return -true if value else true


_original_canonical = CanonicalEncoder.canonical


def _canonical_dropping_the_last_literal(self, literals):
    kept = _original_canonical(self, literals)
    return kept if kept is None or len(kept) < 2 else kept[:-1]


def _negated_mcx_pair() -> tuple[Circuit, Circuit, Contract]:
    """AND(x0, x1, x2) and AND(NOT x0, x1, x2) in one circuit, the second written another way."""
    left = Circuit(5).mcx(0, 1, 2, 3).x(0).mcx(0, 1, 2, 4).x(0)
    right = Circuit(5).mcx(0, 1, 2, 3).ccx(1, 2, 4).mcx(0, 1, 2, 4)
    return left, right, Contract()


MUTANTS = {
    "kary-missing-(out,-c1..-ck)": ("kary_conjunction", _kary_without_long_clause, KARY,
                                    lambda: ladder(4)),
    "kary-missing-(-out,ck)": ("kary_conjunction", _kary_without_one_short_clause, KARY,
                               lambda: ladder(4)),
    "kary-hash-ignores-polarity": ("kary_conjunction", _kary_hashed_without_polarity, KARY,
                                   _negated_mcx_pair),
    "fold-wrong-polarity": ("constant", _constant_with_wrong_polarity, FOLD,
                            lambda: (Circuit(3).ccx(0, 1, 2), Circuit(3),
                                     Contract(input_constants={0: 0}))),
    "sort-drops-a-control": ("canonical", _canonical_dropping_the_last_literal, SORT,
                             lambda: ladder(3)),
}


def _caught(left: Circuit, right: Circuit, contract: Contract, options: EncoderOptions) -> bool:
    """Does this case expose a wrong encoding (a wrong verdict or a witness that fails replay)?"""
    try:
        verdict = check_options_equivalence(left, right, contract, options=options)
    except InternalInconsistency:
        return True
    return verdict.outcome != exhaustive(left, right, contract)


@pytest.mark.sat
@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_the_suite_detects_a_deliberately_broken_option(monkeypatch, name):
    method, broken, options, targeted = MUTANTS[name]
    corpus = [random_case(seed) for seed in SEEDS]
    assert not _caught(*targeted(), options)
    assert not any(_caught(*case, options) for case in corpus[:40])
    monkeypatch.setattr(CanonicalEncoder, method, broken)
    assert _caught(*targeted(), options), name
    caught = sum(_caught(*case, options) for case in corpus)
    assert caught > 0, f"{name}: the random differential corpus alone misses this mutant"
    # The default encoder never goes through the patched method.
    left, right, contract = targeted()
    assert check_sat_equivalence(left, right, contract).outcome == exhaustive(left, right,
                                                                              contract)


# --- resource guards: injected clock, as in tests/test_sat_encoding_deadline.py ------------

class RecordingSolver:
    def __init__(self, events: dict, bootstrap_with) -> None:
        self.events = events
        events["bootstrap"] = [list(clause) for clause in bootstrap_with]
        events["create"] += 1

    def append_formula(self, formula, no_return=True) -> None:
        self.events["appended"].append([list(clause) for clause in formula])
        self.events["after_append"](self.events)

    def interrupt(self) -> None:
        self.events["interrupt"] += 1

    def conf_budget(self, _limit) -> None:
        pass

    def solve(self):
        self.events["solve"] += 1
        return self.events["answer"]()

    def solve_limited(self, *, expect_interrupt):
        self.events["solve"] += 1
        return self.events["answer"]()

    def get_model(self):
        return self.events["model"]()

    def delete(self) -> None:
        self.events["delete"] += 1


def install_fake_solver(monkeypatch) -> dict:
    events = {"create": 0, "solve": 0, "delete": 0, "interrupt": 0, "appended": [],
              "bootstrap": None, "after_append": lambda _events: None,
              "answer": lambda: False, "model": lambda: None}

    class Factory:
        name = "synthetic"

        def __call__(self, *, bootstrap_with):
            return RecordingSolver(events, bootstrap_with)

    monkeypatch.setattr(ce, "solver_available", lambda: True)
    monkeypatch.setattr(ce, "_solver_factory", lambda: Factory())
    return events


def install_clock(monkeypatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(time, "perf_counter", lambda: now[0])
    return now


def chain(gates: int, width: int = 5) -> Circuit:
    circuit = Circuit(width)
    for index in range(gates):
        circuit.mcx(*(((index + offset) % width) for offset in range(4)))
    return circuit


def count_encoded_gates(monkeypatch, on_gate) -> list[int]:
    """``_encode_gates`` calls ``xor_gate`` once per gate (differences come after the loop)."""
    encoded = [0]
    original = Encoder.xor_gate

    def counted(self, left, right):
        encoded[0] += 1
        on_gate(encoded[0])
        return original(self, left, right)

    monkeypatch.setattr(Encoder, "xor_gate", counted)
    return encoded


@pytest.mark.parametrize("options", ALL_OPTIONS, ids=lambda options: options.label)
def test_an_expired_deadline_stops_before_the_first_gate(monkeypatch, options):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)
    encoded = count_encoded_gates(monkeypatch, lambda _count: None)
    validate = ce._validate_miter_inputs

    def validate_then_expire(*arguments):
        validate(*arguments)
        now[0] = 2.0

    monkeypatch.setattr(ce, "_validate_miter_inputs", validate_then_expire)
    contract = Contract(input_constants={4: 0})
    verdict = check_options_equivalence(chain(500), chain(500), contract,
                                        Budget(max_seconds=1.0), options=options)
    assert verdict.outcome == "inconclusive" and verdict.equivalent is None
    assert verdict.detail == "wall-clock budget exhausted during encoding"
    assert encoded == [0]
    assert events["create"] == 0 and events["solve"] == 0


@pytest.mark.parametrize("options", ALL_OPTIONS, ids=lambda options: options.label)
@pytest.mark.parametrize("expire_after", [1, 64, 65, 700])
def test_at_most_one_poll_interval_is_encoded_after_the_deadline(monkeypatch, options,
                                                                 expire_after):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)

    def on_gate(count: int) -> None:
        if count == expire_after:
            now[0] = 5.0

    encoded = count_encoded_gates(monkeypatch, on_gate)
    verdict = check_options_equivalence(chain(500), chain(500), Contract(input_constants={4: 1}),
                                        Budget(max_seconds=1.0), options=options)
    assert verdict.outcome == "inconclusive"
    assert verdict.detail == "wall-clock budget exhausted during encoding"
    assert expire_after <= encoded[0] <= expire_after + POLL_INTERVAL
    assert encoded[0] < 1000
    assert events["create"] == 0 and events["solve"] == 0


@pytest.mark.parametrize("answer", [False, True])
def test_a_deadline_passing_while_solving_is_never_a_verdict(monkeypatch, answer):
    """A late UNSAT is not ``equivalent`` and a late SAT is not ``different``."""
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)

    def late() -> bool:
        now[0] = 5.0
        return answer

    events["answer"] = late
    for options in ALL_OPTIONS:
        now[0] = 0.0
        verdict = check_options_equivalence(chain(40), chain(40), budget=Budget(max_seconds=1.0),
                                            options=options)
        assert verdict.outcome == "inconclusive", options.label
        assert verdict.detail == "wall-clock budget exhausted"
    assert events["solve"] == events["delete"] == len(ALL_OPTIONS)


def test_a_deadline_passing_during_model_extraction_is_inconclusive(monkeypatch):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)
    events["answer"] = lambda: True

    def model():
        now[0] = 5.0
        return [1, 2, 3, 4, 5]

    events["model"] = model
    verdict = check_options_equivalence(chain(10), chain(10).x(0), budget=Budget(max_seconds=1.0),
                                        options=EncoderOptions(True, True, True))
    assert verdict.outcome == "inconclusive"
    assert verdict.detail == "wall-clock budget exhausted during model extraction"


def test_a_deadline_passing_while_clauses_are_loaded_stops_the_loading(monkeypatch):
    events = install_fake_solver(monkeypatch)
    now = install_clock(monkeypatch)
    monkeypatch.setattr(ce, "_CLAUSE_CHUNK", 8)

    def expire_after_two_chunks(recorded: dict) -> None:
        if len(recorded["appended"]) == 2:
            now[0] = 5.0

    events["after_append"] = expire_after_two_chunks
    verdict = check_options_equivalence(chain(40), chain(40).x(3), budget=Budget(max_seconds=1.0),
                                        options=KARY)
    assert verdict.outcome == "inconclusive"
    assert verdict.detail == "wall-clock budget exhausted during solver setup"
    assert len(events["appended"]) == 2
    assert events["solve"] == 0 and events["delete"] == 1


@pytest.mark.parametrize("options", ALL_OPTIONS, ids=lambda options: options.label)
def test_a_deadline_changes_how_clauses_are_loaded_not_which(monkeypatch, options):
    events = install_fake_solver(monkeypatch)
    install_clock(monkeypatch)  # frozen: the deadline never passes
    monkeypatch.setattr(ce, "_CLAUSE_CHUNK", 8)
    left, right = chain(40), chain(40).x(3).x(3)
    contract = Contract(input_constants={0: 1})
    verdict = check_options_equivalence(left, right, contract, Budget(max_seconds=1.0),
                                        options=options)
    reference = build_options_miter(left, right, contract, options=options)
    reference.encoder.add(*reference.difference)
    loaded = events["bootstrap"] + [clause for chunk in events["appended"] for clause in chunk]
    assert loaded == reference.encoder.clauses
    assert verdict.outcome == "equivalent" and verdict.clauses == len(loaded)


def test_the_builder_polls_on_entry_after_validation_and_every_64_gates():
    calls = []
    built = build_options_miter(chain(130), chain(130), options=EncoderOptions(True, True, True),
                                checkpoint=lambda: calls.append(1))
    assert len(calls) == 2 + 2 * 4  # entry, validation, then gates 0, 64, 128 and after the last
    plain = build_options_miter(chain(130), chain(130), options=EncoderOptions(True, True, True))
    assert built.encoder.clauses == plain.encoder.clauses

    def refuse():
        raise RuntimeError("refused on entry")

    with pytest.raises(RuntimeError, match="refused on entry"):
        build_options_miter("not a circuit", Circuit(1), checkpoint=refuse)


@pytest.mark.parametrize("left, right, contract, error", [
    ("not a circuit", Circuit(2), None, TypeError),
    (Circuit(2), Circuit(3), None, ValueError),
    (Circuit(2), Circuit(2), Contract(observed_outputs=(5,)), ValueError),
    (Circuit(2), Circuit(2), Contract(observed_outputs=()), ValueError),
    (Circuit(2), Circuit(2), Contract(input_constants={0: 2}), ValueError),
])
def test_invalid_inputs_raise_whatever_the_budget(monkeypatch, left, right, contract, error):
    events = install_fake_solver(monkeypatch)
    install_clock(monkeypatch)
    for options in ALL_OPTIONS:
        with pytest.raises(error):
            check_options_equivalence(left, right, contract, Budget(absolute_deadline=-1.0),
                                      options=options)
    assert events["create"] == 0


def test_options_are_typed():
    with pytest.raises(TypeError):
        EncoderOptions(fold_constants=1)
    with pytest.raises(TypeError):
        CanonicalEncoder("fold")
    with pytest.raises(TypeError):
        build_options_miter(Circuit(1), Circuit(1), options={"fold_constants": True})
    assert [options.label for options in ALL_OPTIONS] == [
        "default", "kary", "sort", "sort+kary", "fold", "fold+kary", "fold+sort",
        "fold+sort+kary"]


@pytest.mark.sat
@pytest.mark.parametrize("mutated", [False, True])
def test_chunked_loading_with_a_real_solver_gives_the_same_verdict(monkeypatch, mutated):
    monkeypatch.setattr(ce, "_CLAUSE_CHUNK", 16)
    left, right = chain(120, width=7), chain(120, width=7)
    if mutated:
        right.cx(0, 6)
    for options in ALL_OPTIONS:
        unbounded = check_options_equivalence(left, right, options=options)
        bounded, phases = timed_check_options_equivalence(left, right,
                                                          budget=Budget(max_seconds=60),
                                                          options=options)
        assert (unbounded.clauses, unbounded.variables) == (bounded.clauses, bounded.variables)
        assert bounded.outcome == unbounded.outcome == ("different" if mutated else "equivalent")
        assert phases.encode is not None and phases.solve is not None
        assert (phases.replay is not None) == mutated
        if mutated:
            assert_witness_replays(left, right, Contract(), bounded)
