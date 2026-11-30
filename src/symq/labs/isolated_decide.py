"""Research-only: decide a classical SAT miter with a non-interruptible solver in a killable process.

``symq.sat.check_sat_equivalence`` keeps to solvers whose ``interrupt()`` works (Glucose), because
its deadline is enforced inside the calling process. CaDiCaL's ``interrupt()`` raises
``NotImplementedError``, so a deadline can only be imposed on it from outside. Here the solver
runs in its own Linux process group, which the parent kills with ``SIGKILL`` at the wall
deadline. This is lot S3 of the performance roadmap of 29 November 2026; nothing in SymQ calls
it, and no default or engine choice changes.

The parent validates the circuits and the contract as the miter does, builds the closed CNF of
``symq.labs.miter_cnf.export_classical_miter_cnf`` (its bounded encoder), and writes a canonical
request with a closed schema (``symq.labs._isolated_decide_worker``): kind, schema version, a
solver name from an allowlist, a proof flag, the DIMACS text and two numeric limits. It spawns a
fixed ``python -I -c`` bootstrap that installs ``RLIMIT_AS``, ``RLIMIT_CPU`` and ``RLIMIT_CORE``
before it reads the worker file shipped next to this module, and supervises it with
``isolated_miter_supervisor._run_capped`` (bounded output, kill of the whole group, reap, fail
closed).

What a result means:

* ``different`` -- only after ``symq.sat.miter._checked_model`` has replayed the model through
  ``Circuit.run`` and the contract. A well-formed model that is not a counterexample raises
  ``InternalInconsistency``, as in ``check_sat_equivalence``: the parent cannot tell a forged
  model from an encoding bug, and neither is a verdict.
* ``equivalent`` -- from an UNSAT frame, with ``proof_status``:

  - ``"solver_trusted"``: no proof was requested. The claim rests on the isolated solver and the
    worker transport, exactly like an in-process solver UNSAT. A forged UNSAT frame cannot be
    told apart from a real one: **this is the trust boundary**.
  - ``"proof_checked"``: a DRUP trace was requested, elaborated by
    ``symq.labs.lrat_export.elaborate_drup`` and accepted by ``symq.labs.lrat_rup.check_lrat`` in
    the parent, within the remaining deadline, against the parent's own CNF and its SHA-256.

* ``inconclusive`` -- anything else, with a short ``reason`` (deadline, memory or CPU limit,
  output limit, malformed frame, missing or refused proof, ...). A malformed or forged frame
  never gives ``equivalent``; when a proof was requested, nothing but a checked proof does.
* ``unsupported`` -- off Linux, or under an inherited node or term budget it cannot apply.

The threat model is untrusted *data and solver output*, not hostile code: the worker shares the
user, the interpreter and the files of the parent. The CNF export and the proof check run in the
parent and are cooperative (they poll the deadline); only the worker is OS-limited.
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from symq.circuit import Circuit
from symq.labs import _isolated_decide_worker as protocol
from symq.labs import lrat_rup
from symq.labs.isolated_miter import _TransportLimit
from symq.labs.isolated_miter_supervisor import _run_capped
from symq.labs.lrat_export import NonRupProof, elaborate_drup
from symq.labs.miter_cnf import export_classical_miter_cnf
from symq.resources import Budget, Guard, ResourceLimitExceeded
from symq.sat.encoding import Contract, Encoder
from symq.sat.miter import _checked_model, _validate_miter_inputs

SOLVERS = protocol.SOLVERS
"""Solvers a request may name: Glucose 4 (interruptible) and CaDiCaL 1.9.5 (not interruptible)."""
_WORKER = Path(protocol.__file__).resolve()
"""The worker file the bootstrap runs: the one shipped with this module, never a request field."""
_BOOT = (
    "import resource,runpy,sys;"
    "m=int(sys.argv[1]);c=int(sys.argv[2]);"
    "resource.setrlimit(resource.RLIMIT_AS,(m,m));"
    "resource.setrlimit(resource.RLIMIT_CPU,(c,c+1));"
    "resource.setrlimit(resource.RLIMIT_CORE,(0,0));"
    "w=sys.argv[3];sys.argv=['_isolated_decide_worker']+sys.argv[4:];"
    "runpy.run_path(w,run_name='__main__')"
)
_REQUIRED_OS = ("killpg", "waitid", "WNOWAIT", "WNOHANG", "WEXITED", "P_PID")
_MEMORY_RANGE = (128 << 20, 16 << 30)
_FRAME_KEYS = {
    "sat": {"schema_version", "status", "model", "solve_seconds"},
    "unsat": {"schema_version", "status", "proof", "solve_seconds"},
    "unknown": {"schema_version", "status", "solve_seconds"},
    "error": {"schema_version", "status", "code"},
}


@dataclass(frozen=True)
class IsolatedDecision:
    """The parent's verdict on one isolated SAT call.

    ``outcome`` is ``equivalent``, ``different``, ``inconclusive`` or ``unsupported``.
    ``proof_status`` is ``"solver_trusted"`` or ``"proof_checked"`` for ``equivalent`` and
    ``"none"`` otherwise. ``reason`` is a short code for the last two outcomes (empty for a
    decision); ``detail`` is a sentence. ``stages`` holds the parent-side seconds of ``export``
    (CNF construction), ``worker`` (spawn to reaped exit), ``replay`` and ``proof``.
    ``worker_solve_seconds`` is the solve time the worker *reported*: informative, untrusted.
    """

    outcome: str
    solver: str
    proof_status: str = "none"
    reason: str = ""
    detail: str = ""
    witness: int | None = None
    first_differing_output: int | None = None
    witness_checked: bool = False
    variables: int = 0
    clauses: int = 0
    cnf_sha256: str | None = None
    lrat_sha256: str | None = None
    seconds: float = 0.0
    stages: dict[str, float] = field(default_factory=dict)
    worker_solve_seconds: float | None = None

    @property
    def equivalent(self) -> bool | None:
        """``True`` if proved equivalent, ``False`` if proved different, ``None`` otherwise."""
        return {"equivalent": True, "different": False}.get(self.outcome)


class _MalformedFrame(ValueError):
    """The worker's stdout is not exactly one frame of the closed schema."""


def _worker_command(memory_bytes: int, cpu_seconds: int, request_path: str,
                    request_limit: int) -> list[str]:
    # -I drops PYTHONPATH, the user site and the working directory from sys.path. The bootstrap
    # sets the limits before it reads the worker, which imports only the standard library and
    # pysat. Nothing in this command comes from the request.
    return [sys.executable, "-I", "-c", _BOOT, str(memory_bytes), str(cpu_seconds),
            str(_WORKER), request_path, str(request_limit)]


def _decode_frame(raw: bytes, *, variables: int, want_proof: bool) -> dict:
    """Accept one canonical frame of the closed schema, or raise ``_MalformedFrame``."""
    try:
        frame = protocol.strict_loads(raw)
    except ValueError as error:  # includes UnicodeDecodeError and over-nesting
        raise _MalformedFrame("worker frame is not strict ASCII JSON") from error
    if type(frame) is not dict or type(frame.get("status")) is not str:
        raise _MalformedFrame("worker frame is not an object with a status")
    status = frame["status"]
    if status not in _FRAME_KEYS or set(frame) != _FRAME_KEYS[status]:
        raise _MalformedFrame("worker frame fields do not match its status")
    if type(frame["schema_version"]) is not int or frame["schema_version"] != 1:
        raise _MalformedFrame("worker frame schema version")
    if protocol.canonical(frame) != raw:
        raise _MalformedFrame("worker frame is not canonical JSON")
    if status != "error":
        seconds = frame["solve_seconds"]
        if type(seconds) is not float or not math.isfinite(seconds) or seconds < 0:
            raise _MalformedFrame("worker solve time is not a finite non-negative float")
    if status == "sat":
        model = frame["model"]
        if type(model) is not list:
            raise _MalformedFrame("model must be a list")
        seen: set[int] = set()
        for literal in model:
            if (type(literal) is not int or literal == 0 or abs(literal) > variables
                    or abs(literal) in seen):
                raise _MalformedFrame("model literal outside the formula or repeated")
            seen.add(abs(literal))
    elif status == "unsat":
        proof = frame["proof"]
        if not want_proof and proof is not None:
            raise _MalformedFrame("unsat frame carries a proof that was not requested")
        if proof is not None and (type(proof) is not list
                                  or any(type(line) is not str for line in proof)):
            raise _MalformedFrame("proof must be a list of strings")
    elif status == "error" and (type(frame["code"]) is not str
                                or frame["code"] not in protocol.ERROR_CODES):
        raise _MalformedFrame("unknown worker error code")
    return frame


def _transport_reason(error: _TransportLimit) -> str:
    text = str(error)
    if "deadline" in text:
        return "deadline"
    if "limit exceeded" in text:
        return "output_limit"
    if "failed" in text:
        return "worker_failed"
    return "transport"


def _bounded(name: str, value: object, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")


def decide_isolated(
    left: Circuit,
    right: Circuit,
    contract: Contract | None = None,
    *,
    solver: str = "cadical195",
    want_proof: bool = False,
    wall_seconds: float = 10.0,
    memory_bytes: int = 1 << 30,
    max_conflicts: int | None = None,
    max_variables: int = 200_000,
    max_clauses: int = 200_000,
    max_cnf_bytes: int = 8_000_000,
    max_request_bytes: int = 16 << 20,
    max_output_bytes: int = 32 << 20,
    proof_limits: lrat_rup.Limits | None = None,
) -> IsolatedDecision:
    """Decide the classical miter of ``left`` and ``right`` under ``contract`` in a killed worker.

    Invalid arguments raise (``ValueError``/``TypeError``) before anything runs, as in
    ``check_sat_equivalence``: an unknown solver name, a contract that observes nothing, an
    ``assumption`` (not part of the exported CNF), circuits of different widths. Every phase
    shares one deadline: ``wall_seconds`` from entry, or an enclosing ``VerificationSession``'s
    if earlier. A decisive answer obtained after it is ``inconclusive``, as in the in-process
    miter. ``max_conflicts`` passes a conflict budget to the solver (``conf_budget``).
    ``memory_bytes`` is the worker's ``RLIMIT_AS`` (virtual address space, not RSS).
    """
    started = time.perf_counter()
    if type(solver) is not str or solver not in SOLVERS:
        raise ValueError(f"solver must be one of {SOLVERS}")
    if type(want_proof) is not bool:
        raise TypeError("want_proof must be a bool")
    if (type(wall_seconds) not in (int, float) or not math.isfinite(wall_seconds)
            or not 0 < wall_seconds <= 300):
        raise ValueError("wall_seconds must be finite in (0, 300]")
    _bounded("memory_bytes", memory_bytes, *_MEMORY_RANGE)
    _bounded("max_request_bytes", max_request_bytes, 1, protocol.MAX_REQUEST_BYTES)
    _bounded("max_output_bytes", max_output_bytes, 1, protocol.MAX_OUTPUT_BYTES)
    for name, cap in (("max_variables", max_variables), ("max_clauses", max_clauses),
                      ("max_cnf_bytes", max_cnf_bytes)):
        _bounded(name, cap, 1, 1 << 31)
    if max_conflicts is not None:
        _bounded("max_conflicts", max_conflicts, 1, protocol.MAX_CONFLICTS)
    bounds = lrat_rup.Limits() if proof_limits is None else proof_limits
    if type(bounds) is not lrat_rup.Limits:
        raise TypeError("proof_limits must be exact lrat_rup.Limits or None")
    bounds.validate()
    if type(left) is not Circuit or type(right) is not Circuit:
        raise TypeError("two exact Circuits are required")
    if contract is not None and type(contract) is not Contract:
        raise TypeError("contract must be an exact Contract or None")
    lhs, rhs = left.snapshot(), right.snapshot()
    value = Contract() if contract is None else contract.snapshot()
    _validate_miter_inputs(lhs, rhs, value)
    if value.assumption is not None:
        raise ValueError("an assumption is not part of the exported CNF; use check_sat_equivalence")

    stages: dict[str, float] = {}

    def result(outcome: str, reason: str, detail: str, **fields) -> IsolatedDecision:
        return IsolatedDecision(outcome, solver, reason=reason, detail=detail,
                                stages=dict(stages), seconds=time.perf_counter() - started,
                                **fields)

    if (not sys.platform.startswith("linux")
            or any(not hasattr(os, name) for name in _REQUIRED_OS)):
        return result("unsupported", "platform",
                      "a Linux process group, waitid(WNOWAIT) and RLIMIT_AS are required")
    guard = Guard(Budget(absolute_deadline=started + wall_seconds))
    if guard.budget.max_nodes is not None or guard.budget.max_terms is not None:
        return result("unsupported", "inherited_budget",
                      "an inherited node or term budget cannot be applied to a SAT worker")
    deadline = started + wall_seconds if guard.deadline is None else guard.deadline
    try:
        guard.check_time()
        mark = time.perf_counter()
        cnf = export_classical_miter_cnf(
            lhs, rhs, value, budget=Budget(absolute_deadline=deadline),
            max_variables=max_variables, max_clauses=max_clauses, max_bytes=max_cnf_bytes)
        stages["export"] = time.perf_counter() - mark
    except ResourceLimitExceeded as error:
        reason = "deadline" if error.resource == "seconds" else "encoding_limit"
        return result("inconclusive", reason, f"CNF export stopped: {error}")
    sizes = {"variables": cnf.variables, "clauses": cnf.clauses, "cnf_sha256": cnf.cnf_sha256}

    request = protocol.make_request(cnf.dimacs, solver=solver, want_proof=want_proof,
                                    max_conflicts=max_conflicts, max_output_bytes=max_output_bytes)
    if len(request) > max_request_bytes:
        return result("inconclusive", "request_limit",
                      f"request of {len(request)} bytes exceeds max_request_bytes="
                      f"{max_request_bytes}; no worker was started", **sizes)
    protocol.parse_request(request, max_request_bytes=max_request_bytes)

    mark = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="symq-isolated-decide-") as directory:
            path = str(Path(directory) / "request.json")
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(request)
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise _TransportLimit("worker deadline before spawn")
            command = _worker_command(memory_bytes, max(1, math.ceil(remaining)), path,
                                      max_request_bytes)
            raw = _run_capped(command, deadline=deadline, max_output_bytes=max_output_bytes)
    except _TransportLimit as error:
        stages["worker"] = time.perf_counter() - mark
        return result("inconclusive", _transport_reason(error), str(error), **sizes)
    except OSError as error:
        stages["worker"] = time.perf_counter() - mark
        return result("inconclusive", "worker_failed", f"worker could not run: {error}", **sizes)
    stages["worker"] = time.perf_counter() - mark

    try:
        frame = _decode_frame(raw, variables=cnf.variables, want_proof=want_proof)
    except _MalformedFrame as error:
        return result("inconclusive", "malformed_frame", str(error), **sizes)
    status = frame["status"]
    if status == "error":
        return result("inconclusive", "worker_error", f"worker error frame: {frame['code']}",
                      **sizes)
    reported = frame["solve_seconds"]
    if status == "unknown":
        return result("inconclusive", "solver_unknown",
                      "the solver gave no answer within max_conflicts",
                      worker_solve_seconds=reported, **sizes)

    def late(what: str) -> IsolatedDecision | None:
        if time.perf_counter() < deadline:
            return None
        return result("inconclusive", "deadline", f"wall-clock budget exhausted during {what}",
                      worker_solve_seconds=reported, **sizes)

    if status == "sat":
        mark = time.perf_counter()
        # Raises InternalInconsistency unless the model is a real, contract-respecting witness.
        checked = _checked_model(lhs, rhs, value, frame["model"], list(cnf.input_literals),
                                 Encoder(next_variable=cnf.variables + 1), f"isolated {solver}")
        stages["replay"] = time.perf_counter() - mark
        return late("witness replay") or result(
            "different", "", f"model replayed through Circuit.run (isolated {solver})",
            witness=checked.witness, first_differing_output=checked.first_differing_output,
            witness_checked=True, worker_solve_seconds=reported, **sizes)

    if not want_proof:
        return late("the worker call") or result(
            "equivalent", "", f"UNSAT (solver-trusted, isolated {solver})",
            proof_status="solver_trusted", worker_solve_seconds=reported, **sizes)
    proof = frame["proof"]
    if proof is None:
        return result("inconclusive", "proof_missing",
                      "UNSAT frame without the requested proof; not reported as equivalent",
                      worker_solve_seconds=reported, **sizes)
    mark = time.perf_counter()
    try:
        lrat = elaborate_drup(cnf.dimacs, proof, limits=bounds, absolute_deadline=deadline)
        checked_proof = lrat_rup.check_lrat(cnf.dimacs, lrat, expected_cnf_sha256=cnf.cnf_sha256,
                                            limits=bounds, absolute_deadline=deadline)
    except lrat_rup.ProofLimit as error:
        stages["proof"] = time.perf_counter() - mark
        reason = "deadline" if "deadline" in str(error) else "proof_limit"
        return result("inconclusive", reason, f"proof elaboration stopped: {error}",
                      worker_solve_seconds=reported, **sizes)
    except (lrat_rup.InvalidProof, NonRupProof) as error:
        stages["proof"] = time.perf_counter() - mark
        return result("inconclusive", "proof_refused", f"proof refused: {error}",
                      worker_solve_seconds=reported, **sizes)
    stages["proof"] = time.perf_counter() - mark
    if checked_proof["status"] == "inconclusive":
        text = str(checked_proof.get("reason", ""))
        return result("inconclusive", "deadline" if "deadline" in text else "proof_limit",
                      f"LRAT check stopped: {text}", worker_solve_seconds=reported, **sizes)
    if (checked_proof["status"] != "verified_unsat" or checked_proof["verified_unsat"] is not True
            or checked_proof.get("cnf_sha256") != cnf.cnf_sha256):
        return result("inconclusive", "proof_refused",
                      f"LRAT kernel refused the trace: {checked_proof.get('reason', '')}",
                      worker_solve_seconds=reported, **sizes)
    return late("proof checking") or result(
        "equivalent", "",
        f"UNSAT (LRAT checked by symq.labs.lrat_rup; trace from isolated {solver})",
        proof_status="proof_checked", lrat_sha256=checked_proof["lrat_sha256"],
        worker_solve_seconds=reported, **sizes)
