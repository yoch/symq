"""Bounded exact escalation across engines (roadmap lot P1; research, no API promise).

``verify_escalating`` tries cheap exact engines first and hands over to the next one only when a
stage cannot decide within its own bound. Every stage either *decides with exact evidence* or
*hands over*:

1. **Bit-parallel pre-pass** (``symq.labs.bit_parallel.refute``), only when the two circuits
   have at least ``prepass_min_gates`` gates together. It can only claim ``different``, with a
   replayed witness.
2. **``linear``**, only when every gate has at most two qubits (X/CX) and the contract compares
   every output. Affine ANFs are canonical, so it decides either way.
3. **``zdd-native``** with ``order="auto"``, bounded by ``zdd_max_nodes`` nodes and
   ``zdd_max_seconds`` seconds, only for full-observation contracts. Canonical ZDD equality
   decides ``equivalent``; a difference comes with a replayed witness. Exceeding a bound hands
   over.
4. **SAT** (``symq.sat.check_sat_equivalence``) on whatever remains of the deadline. UNSAT of
   the miter gives ``equivalent``; a model is replayed before ``different`` is returned.

The whole call shares one deadline: no stage restarts the clock. A decision that completes after
the deadline is reported ``inconclusive``. Invalid inputs raise before any budget is read. No
stage changes a verdict another would give; the policy only changes the cost.

``FROZEN`` is the policy declared in the 2026-11-30 protocol amendment of the performance
roadmap, before any measurement of this module. Its parameters come from the M0 and R1
development records. Its single confirmatory measurement is the frozen holdout of
``benchmarks/perf_families_manifest.json``.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from symq.backends import has_native
from symq.circuit import Circuit
from symq.equivalence import check_equivalence
from symq.errors import ResourceLimitExceeded
from symq.resources import Budget, Guard
from symq.sat.encoding import Contract
from symq.sat.miter import _validate_miter_inputs, check_sat_equivalence

from .bit_parallel import DEFAULT_LANES, refute


@dataclass(frozen=True)
class Policy:
    """The parameters of one escalation policy."""

    prepass_min_gates: int = 150
    prepass_lanes: int = DEFAULT_LANES
    zdd_max_nodes: int = 1_000_000
    zdd_max_seconds: float = 0.25
    zdd_order: str = "auto"

    def __post_init__(self) -> None:
        for name in ("prepass_min_gates", "prepass_lanes", "zdd_max_nodes"):
            value = getattr(self, name)
            if type(value) is not int or value < 0 or (name != "prepass_min_gates"
                                                       and value < 1):
                raise ValueError(f"{name} must be a positive integer")
        if not (isinstance(self.zdd_max_seconds, (int, float)) and self.zdd_max_seconds > 0):
            raise ValueError("zdd_max_seconds must be positive")


FROZEN = Policy()
"""The policy of the 2026-11-30 protocol amendment; do not change it to fit a measurement."""


@dataclass(frozen=True)
class Stage:
    """What one stage did: ``decided``, ``handed_over`` or ``skipped``, why, and its cost."""

    name: str
    action: str
    detail: str
    seconds: float


@dataclass(frozen=True)
class EscalationResult:
    """``outcome`` is ``equivalent``, ``different`` or ``inconclusive``.

    ``decided_by`` names the stage that decided (``None`` when inconclusive). ``witness`` is
    the replayed counterexample of a ``different`` outcome.
    """

    outcome: str
    decided_by: str | None
    witness: int | None
    seconds: float
    stages: tuple[Stage, ...] = field(default_factory=tuple)

    @property
    def equivalent(self) -> bool | None:
        return {"equivalent": True, "different": False}.get(self.outcome)


def _full_observation(contract: Contract) -> bool:
    return (not contract.input_constants and contract.observed_outputs is None
            and not contract.restored_wires and not contract.output_map
            and contract.assumption is None)


def _native_backend(width: int) -> str | None:
    if not has_native():
        return None
    if width <= 64:
        return "zdd-native"
    return "zdd-native-wide" if width <= 128 else None


def verify_escalating(left: Circuit, right: Circuit, contract: Contract | None = None,
                      budget: Budget | None = None, *, policy: Policy = FROZEN
                      ) -> EscalationResult:
    """Decide ``left`` against ``right`` under ``contract`` by bounded exact escalation."""
    started = time.perf_counter()
    contract = contract if contract is not None else Contract()
    _validate_miter_inputs(left, right, contract)
    if not isinstance(policy, Policy):
        raise TypeError("policy must be a Policy")
    guard = Guard(budget)
    stages: list[Stage] = []

    def finish(outcome: str, by: str | None, witness: int | None = None) -> EscalationResult:
        if outcome != "inconclusive" and guard.deadline is not None \
                and time.perf_counter() >= guard.deadline:
            outcome, by, witness = "inconclusive", None, None  # decided, but after the deadline
        return EscalationResult(outcome, by, witness, time.perf_counter() - started, tuple(stages))

    def record(name: str, action: str, detail: str, since: float) -> None:
        stages.append(Stage(name, action, detail, time.perf_counter() - since))

    full = _full_observation(contract)
    gates = len(left.gates) + len(right.gates)

    # 1. bit-parallel pre-pass
    since = time.perf_counter()
    if gates < policy.prepass_min_gates:
        record("prepass", "skipped", f"{gates} gates < {policy.prepass_min_gates}", since)
    else:
        try:
            found = refute(left, right, contract, lanes=policy.prepass_lanes,
                           budget=guard.inherited_budget())
        except ResourceLimitExceeded as error:
            record("prepass", "handed_over", f"{error.resource} limit", since)
            return finish("inconclusive", None)
        if found.outcome == "different":
            record("prepass", "decided", "replayed bit-parallel witness", since)
            return finish("different", "prepass", found.witness)
        record("prepass", "handed_over", f"no difference in {found.lanes} lanes", since)

    # 2. linear: X/CX circuits under full observation
    since = time.perf_counter()
    linear = full and all(len(gate.qubits) <= 2 for c in (left, right) for gate in c.gates)
    if not linear:
        record("linear", "skipped", "a gate has two controls" if full
               else "contract is not full observation", since)
    else:
        try:
            result = check_equivalence(left, right, backend="linear",
                                       budget=guard.inherited_budget())
        except ResourceLimitExceeded as error:
            record("linear", "handed_over", f"{error.resource} limit", since)
            return finish("inconclusive", None)
        record("linear", "decided", "canonical affine ANF", since)
        return finish("equivalent" if result.equivalent else "different", "linear",
                      result.witness)

    # 3. bounded native ZDD
    since = time.perf_counter()
    backend = _native_backend(left.width)
    if not full or backend is None:
        record("zdd", "skipped", "contract is not full observation" if not full
               else "native core unavailable or too wide", since)
    else:
        try:
            outer = guard.inherited_budget()
            local = min(time.perf_counter() + policy.zdd_max_seconds,
                        outer.absolute_deadline if outer.absolute_deadline is not None
                        else float("inf"))
            result = check_equivalence(
                left, right, backend=backend, order=policy.zdd_order,
                budget=Budget(max_nodes=policy.zdd_max_nodes, absolute_deadline=local))
        except ResourceLimitExceeded as error:
            record("zdd", "handed_over", f"{error.resource} limit", since)
            if guard.deadline is not None and time.perf_counter() >= guard.deadline:
                return finish("inconclusive", None)
        else:
            record("zdd", "decided", f"{backend}, order {policy.zdd_order}", since)
            return finish("equivalent" if result.equivalent else "different", "zdd",
                          result.witness)

    # 4. SAT on the remaining deadline
    since = time.perf_counter()
    try:
        remaining = guard.inherited_budget()
    except ResourceLimitExceeded:
        record("sat", "handed_over", "time limit", since)
        return finish("inconclusive", None)
    verdict = check_sat_equivalence(left, right, contract, remaining)
    if verdict.outcome == "inconclusive":
        record("sat", "handed_over", verdict.detail, since)
        return finish("inconclusive", None)
    record("sat", "decided", f"{verdict.solver}: {verdict.detail}", since)
    return finish(verdict.outcome, "sat", verdict.witness)
