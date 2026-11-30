"""Bit-parallel concrete simulation and a refutation pre-pass (roadmap lot R1; no API promise).

A wire holds one Python integer whose bit ``i`` is the wire's value in *lane* ``i``, so one pass
over the gate list evaluates every lane at once: ``X`` is ``word ^= full``, ``CX`` is
``word ^= control`` and an ``MCX`` flips its target by the AND of its control words. Nothing here
is symbolic, approximate or cached.

The pre-pass looks for a lane where two circuits differ under a ``symq.sat.Contract``:

* contract constants are forced in every lane, and lanes violating the contract's assumption are
  discarded (the assumption is evaluated bit-parallel, with the same grammar as
  ``symq.sat.assumptions.evaluate``);
* observed outputs, ``output_map`` and restored wires are compared exactly as the SAT miter
  compares them;
* a differing lane is turned into an input assignment and replayed through the same concrete
  check as a SAT model (``Circuit.run`` and the contract), and a replay that disagrees raises
  :class:`~symq.errors.InternalInconsistency`.

Its only claim is ``different``, with that replayed witness. Finding no differing lane is *not*
evidence of equivalence: ``refute`` then returns ``no_difference_found`` and the composite
checks hand the pair to a complete engine. A difference that occurs on very few inputs (for
example one inserted gate with many controls) can be missed; the deterministic lanes (all-zero,
all-one, weight 1, 2, ``w-1`` and ``w-2``) catch the common shapes, the seeded random lanes the
rest with the probability their number allows.
"""
from __future__ import annotations

import random
import time
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations, islice

from symq.backends.base import Stats
from symq.circuit import Circuit
from symq.equivalence import EquivalenceResult, check_equivalence
from symq.errors import InternalInconsistency
from symq.resources import Budget, Guard, ResourceLimitExceeded
from symq.sat.assumptions import And, Const, Eq, Not, Var, Xor
from symq.sat.encoding import Contract, SatVerdict
from symq.sat.miter import _validate_miter_inputs, check_sat_equivalence, observed_pairs

DEFAULT_LANES = 1024
"""Lanes per round; a pass costs about ``gates * lanes / 64`` machine-word operations."""
DEFAULT_ROUNDS = 1
ENGINE = "bit-parallel"


@dataclass(frozen=True)
class Refutation:
    """What the pre-pass found.

    ``outcome`` is ``different`` (``witness`` replayed and differing on
    ``first_differing_output``) or ``no_difference_found``, which proves nothing. ``lanes`` counts
    evaluated lanes and ``legal_lanes`` those satisfying the contract.
    """

    outcome: str
    witness: int | None
    first_differing_output: int | None
    lanes: int
    legal_lanes: int
    rounds: int
    seconds: float


def simulate_words(circuit: Circuit, words: Sequence[int], lanes: int, *,
                   guard: Guard | None = None) -> list[int]:
    """Run ``circuit`` on ``lanes`` inputs at once; ``words[w]`` holds wire ``w`` of every lane.

    Returns the output words. ``circuit`` is validated first; ``guard`` (optional) is polled every
    64 gates.
    """
    if not isinstance(circuit, Circuit):
        raise TypeError("a Circuit is required")
    circuit.validate()
    if type(lanes) is not int or lanes < 1:
        raise ValueError("lanes must be a positive integer")
    if len(words) != circuit.width:
        raise ValueError("one word per wire is required")
    full = (1 << lanes) - 1
    for word in words:
        if type(word) is not int or word < 0 or word > full:
            raise ValueError("each word must be a nonnegative integer below 2**lanes")
    return _simulate_validated(circuit, list(words), full, guard)


def _simulate_validated(circuit: Circuit, state: list[int], full: int,
                        guard: Guard | None) -> list[int]:
    """``simulate_words`` for a circuit and words validated by the caller (``state`` is reused)."""
    for index, gate in enumerate(circuit.gates):
        if guard is not None and index % 64 == 0:
            guard.check_time()
        *controls, target = gate.qubits
        mask = full
        for control in controls:
            mask &= state[control]
        state[target] ^= mask
    if guard is not None:
        guard.check_time()
    return state


def _simulate(circuit: Circuit, state: list[int], full: int, guard: Guard | None) -> list[int]:
    return _simulate_validated(circuit, state, full, guard)


def pack(assignments: Sequence[int], width: int) -> list[int]:
    """Transpose input assignments (LSB-first bitmasks) into one word per wire."""
    words = [0] * width
    for lane, value in enumerate(assignments):
        for wire in range(width):
            if (value >> wire) & 1:
                words[wire] |= 1 << lane
    return words


def lane_assignment(words: Sequence[int], lane: int) -> int:
    """The input assignment of one lane."""
    return sum(((word >> lane) & 1) << wire for wire, word in enumerate(words))


def structured_words(width: int, budget: int) -> tuple[list[int], int]:
    """The deterministic lanes, already transposed: ``(words, lane count)``.

    Lane order: all-zero, all-one, weight 1 (wire ``j`` alone), weight ``w-1`` (all but ``j``),
    then pairs ``{a, b}`` and their complements, as many as ``budget`` allows. Built block by
    block in ``O(width + pairs)`` integer operations, never lane by lane. Lanes may repeat for
    tiny widths; that costs coverage, not correctness.
    """
    if width < 1 or budget < 1:
        return [0] * max(width, 0), 0
    words = [0] * width
    pairs = list(islice(combinations(range(width), 2), max(0, (budget - 2 - 2 * width) // 2)))
    lanes = 2 + 2 * width + 2 * len(pairs)
    single_block = ((1 << width) - 1) << (2 + width)
    pair_start = 2 + 2 * width
    pair_block = ((1 << len(pairs)) - 1) << (pair_start + len(pairs))
    in_pairs = [0] * width
    for index, (a, b) in enumerate(pairs):
        in_pairs[a] |= 1 << index
        in_pairs[b] |= 1 << index
    for wire in range(width):
        word = 1 << 1                                   # the all-one lane
        word |= 1 << (2 + wire)                         # weight 1
        word |= single_block ^ (1 << (2 + width + wire))  # weight w-1
        word |= in_pairs[wire] << pair_start            # pairs
        word |= pair_block ^ (in_pairs[wire] << (pair_start + len(pairs)))  # pair complements
        words[wire] = word
    used = min(lanes, budget)
    mask = (1 << used) - 1
    return [word & mask for word in words], used


def input_words(width: int, lanes: int, round_index: int, seed: int,
                constants: dict[int, int]) -> list[int]:
    """Round ``round_index`` of the lane schedule, with contract constants forced in every lane.

    Round 0 starts with the structured lanes (half the round at most); every other lane is drawn
    from a generator seeded by ``(seed, round_index)``.
    """
    rng = random.Random(seed * 1_000_003 + round_index)
    words = [rng.getrandbits(lanes) for _ in range(width)]
    if round_index == 0:
        fixed, used = structured_words(width, max(1, lanes // 2))
        mask = (1 << used) - 1
        words = [(word & ~mask) | fixed[wire] for wire, word in enumerate(words)]
    full = (1 << lanes) - 1
    for wire, bit in constants.items():
        words[wire] = full if bit else 0
    return words


def assumption_mask(expression, words: Sequence[int], full: int) -> int:
    """Lanes satisfying ``expression`` (names ``x.<wire>``), evaluated bit-parallel."""
    if isinstance(expression, Const):
        return full if expression.value else 0
    if isinstance(expression, Var):
        prefix, _, wire = expression.name.partition(".")
        if prefix != "x" or not wire.isdigit():
            raise ValueError(f"assumption variable {expression.name!r} is not an input wire")
        return words[int(wire)]
    if isinstance(expression, Not):
        return full ^ assumption_mask(expression.operand, words, full)
    left = assumption_mask(expression.left, words, full)
    right = assumption_mask(expression.right, words, full)
    if isinstance(expression, Xor):
        return left ^ right
    if isinstance(expression, And):
        return left & right
    if isinstance(expression, Eq):
        return full ^ left ^ right
    raise TypeError(f"not an assumption node: {type(expression).__name__}")


def _replay(left: Circuit, right: Circuit, contract: Contract, witness: int) -> int:
    """The concrete check of a SAT model, applied to a lane; returns the differing wire."""
    from symq.sat.assumptions import evaluate

    for wire, expected in contract.input_constants.items():
        if ((witness >> wire) & 1) != expected:
            raise InternalInconsistency("a bit-parallel witness violates the input contract")
    if contract.assumption is not None:
        bits = {f"x.{wire}": (witness >> wire) & 1 for wire in range(left.width)}
        if not evaluate(contract.assumption, bits):
            raise InternalInconsistency("a bit-parallel witness violates the assumption")
    left_out, right_out = left.run(witness), right.run(witness)
    for left_wire, right_wire in observed_pairs(contract, left.width):
        if ((left_out >> left_wire) & 1) != ((right_out >> right_wire) & 1):
            return left_wire
    for wire in contract.restored_wires:
        initial = (witness >> wire) & 1
        if ((left_out >> wire) & 1) != initial or ((right_out >> wire) & 1) != initial:
            return wire
    raise InternalInconsistency("a bit-parallel lane differs but its replay does not")


def _validate_arguments(left: Circuit, right: Circuit, contract: Contract, lanes: int,
                        rounds: int, seed: int) -> None:
    """Every refusal of the pre-pass, raised before any budget is read."""
    _validate_miter_inputs(left, right, contract)
    if type(lanes) is not int or lanes < 1 or type(rounds) is not int or rounds < 1:
        raise ValueError("lanes and rounds must be positive integers")
    if type(seed) is not int:
        raise TypeError("seed must be an integer")


def refute(left: Circuit, right: Circuit, contract: Contract | None = None, *,
           lanes: int = DEFAULT_LANES, rounds: int = DEFAULT_ROUNDS, seed: int = 0,
           budget: Budget | None = None) -> Refutation:
    """Search for a replayed counterexample by bit-parallel simulation; never proves equivalence.

    Inputs and contract are validated exactly as for the SAT miter. A deadline in ``budget`` is
    polled every 64 gates and raises :class:`~symq.errors.ResourceLimitExceeded`.
    """
    started = time.perf_counter()
    contract = contract if contract is not None else Contract()
    _validate_arguments(left, right, contract, lanes, rounds, seed)
    guard = Guard(budget)
    full = (1 << lanes) - 1
    pairs = observed_pairs(contract, left.width)
    evaluated = legal_total = 0
    for round_index in range(rounds):
        words = input_words(left.width, lanes, round_index, seed, contract.input_constants)
        legal = full if contract.assumption is None else (
            assumption_mask(contract.assumption, words, full) & full)
        evaluated += lanes
        legal_total += legal.bit_count()
        if not legal:
            continue
        outputs_left = _simulate(left, list(words), full, guard)
        outputs_right = _simulate(right, list(words), full, guard)
        difference = 0
        for left_wire, right_wire in pairs:
            difference |= outputs_left[left_wire] ^ outputs_right[right_wire]
        for wire in contract.restored_wires:
            difference |= (outputs_left[wire] ^ words[wire]) | (outputs_right[wire] ^ words[wire])
        difference &= legal
        if difference:
            lane = (difference & -difference).bit_length() - 1
            witness = lane_assignment(words, lane)
            output = _replay(left, right, contract, witness)
            return Refutation("different", witness, output, evaluated, legal_total,
                              round_index + 1, time.perf_counter() - started)
    return Refutation("no_difference_found", None, None, evaluated, legal_total, rounds,
                      time.perf_counter() - started)


def refute_then_sat(left: Circuit, right: Circuit, contract: Contract | None = None,
                    budget: Budget | None = None, *, lanes: int = DEFAULT_LANES,
                    rounds: int = DEFAULT_ROUNDS, seed: int = 0) -> SatVerdict:
    """The pre-pass, then ``check_sat_equivalence`` on the remaining budget if it found nothing.

    The deadline is shared: the SAT call receives the pre-pass's absolute deadline, never a
    restarted clock. A deadline reached during the pre-pass gives ``inconclusive``.
    """
    started = time.perf_counter()
    _validate_arguments(left, right, contract if contract is not None else Contract(),
                        lanes, rounds, seed)
    guard = Guard(budget)
    ignored = tuple(name for name in ("max_terms", "max_nodes", "max_bytes")
                    if getattr(guard.budget, name) is not None)

    def inconclusive(detail: str) -> SatVerdict:
        return SatVerdict("inconclusive", seconds=time.perf_counter() - started, detail=detail,
                          solver=ENGINE, ignored_limits=ignored)

    try:
        found = refute(left, right, contract, lanes=lanes, rounds=rounds, seed=seed,
                       budget=guard.inherited_budget())
    except ResourceLimitExceeded:
        return inconclusive("wall-clock budget exhausted during the bit-parallel pre-pass")
    if found.outcome == "different":
        if guard.deadline is not None and time.perf_counter() >= guard.deadline:
            # As in check_sat_equivalence: a decision completed late is not within budget.
            return inconclusive("wall-clock budget exhausted during witness replay")
        return SatVerdict("different", witness=found.witness, witness_checked=True,
                          first_differing_output=found.first_differing_output,
                          seconds=time.perf_counter() - started,
                          detail=f"refuted by bit-parallel simulation ({found.lanes} lanes)",
                          solver=ENGINE, ignored_limits=ignored)
    try:
        remaining = guard.inherited_budget()
    except ResourceLimitExceeded:
        return inconclusive("wall-clock budget exhausted after the bit-parallel pre-pass")
    verdict = check_sat_equivalence(left, right, contract, remaining)
    verdict.seconds = time.perf_counter() - started
    return verdict


def refute_then_check(left: Circuit, right: Circuit, *, backend: str = "zdd-native",
                      budget: Budget | None = None, order=None, lanes: int = DEFAULT_LANES,
                      rounds: int = DEFAULT_ROUNDS, seed: int = 0, **backend_options
                      ) -> EquivalenceResult:
    """The pre-pass on full outputs, then ``check_equivalence`` if it found nothing.

    A refutation is reported with ``backend="bit-parallel"`` and the replayed witness. Its
    ``output`` is the first output wire that differs *at that witness*: a wire whose polynomials
    do differ, but not necessarily the lowest such wire that ``check_equivalence`` would report.
    Invalid inputs raise before any budget is read; deadlines raise, as in ``check_equivalence``.
    """
    _validate_arguments(left, right, Contract(), lanes, rounds, seed)
    guard = Guard(budget)
    found = refute(left, right, Contract(), lanes=lanes, rounds=rounds, seed=seed,
                   budget=guard.inherited_budget())
    guard.check_time()  # a refutation completed after the deadline is not within budget
    if found.outcome == "different":
        return EquivalenceResult(False, ENGINE, Stats(), found.first_differing_output,
                                 found.witness)
    return check_equivalence(left, right, backend=backend, budget=guard.inherited_budget(),
                             order=order, backend_options=backend_options or None)
