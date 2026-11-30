"""Lot S3: a non-interruptible SAT solver inside a killable worker (``symq.labs.isolated_decide``).

Every verdict is checked independently of the module: ``equivalent`` and ``different`` against
exhaustive execution on every input the contract allows and against the in-process miter, and
every ``different`` witness by ``Circuit.run``. Forged worker output is injected by replacing the
worker command (or the worker file the real bootstrap runs). A forged frame never gives
``equivalent``, with one documented exception: an UNSAT frame when no proof was requested is
reported as *solver-trusted*, because nothing in it can be checked. That is the trust boundary.
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
import time

import pytest

import symq.labs.isolated_decide as isolated
from symq import Circuit
from symq.errors import InternalInconsistency
from symq.generators import equivalent_variant, mutate, random_circuit
from symq.labs import _isolated_decide_worker as protocol
from symq.labs import lrat_rup
from symq.labs.lrat_export import NonRupProof, elaborate_drup
from symq.labs.miter_cnf import export_classical_miter_cnf
from symq.resources import Budget, ResourceLimitExceeded, VerificationSession
from symq.sat import Contract, check_sat_equivalence
from symq.sat.assumptions import Var

LINUX = sys.platform.startswith("linux")
linux_only = pytest.mark.skipif(not LINUX, reason="the isolated worker is qualified on Linux only")


# --- independent oracle -------------------------------------------------------------------------

def _exhaustive(left: Circuit, right: Circuit, contract: Contract) -> tuple[str, set[int]]:
    """The verdict and every differing allowed input, by running both circuits on all inputs."""
    width = left.width
    if contract.output_map:
        pairs = sorted(contract.output_map.items())
    elif contract.observed_outputs is not None:
        pairs = [(wire, wire) for wire in contract.observed_outputs]
    else:
        pairs = [(wire, wire) for wire in range(width)]
    bad = set()
    for value in range(1 << width):
        if any(((value >> wire) & 1) != bit for wire, bit in contract.input_constants.items()):
            continue
        lo, ro = left.run(value), right.run(value)
        if any(((lo >> a) & 1) != ((ro >> b) & 1) for a, b in pairs) or any(
                ((lo >> wire) & 1) != ((value >> wire) & 1)
                or ((ro >> wire) & 1) != ((value >> wire) & 1)
                for wire in contract.restored_wires):
            bad.add(value)
    return ("different" if bad else "equivalent"), bad


def _random_contract(width: int, rng: random.Random) -> Contract:
    constants = {}
    if rng.random() < 0.5:
        for wire in rng.sample(range(width), rng.randint(1, width - 1)):
            constants[wire] = rng.randint(0, 1)
    restored: tuple[int, ...] = ()
    if rng.random() < 0.2:
        restored = tuple(sorted(rng.sample(range(width), rng.randint(1, 2))))
    free = [wire for wire in range(width) if wire not in restored]
    shape = rng.choice(("all", "observed", "map-identity", "map-permuted"))
    if shape == "all" or not free:
        return Contract(constants, None, restored)
    chosen = rng.sample(free, rng.randint(1, len(free)))
    if shape == "observed":
        return Contract(constants, tuple(sorted(chosen)), restored)
    images = list(chosen) if shape == "map-identity" else rng.sample(free, len(chosen))
    return Contract(constants, None, restored, dict(zip(chosen, images, strict=True)))


def _random_case(rng: random.Random) -> tuple[Circuit, Circuit, Contract]:
    width = rng.randint(2, 6)
    left = random_circuit(width, rng.randint(1, 12), rng)
    draw = rng.random()
    if draw < 0.55:
        right = equivalent_variant(left, rng, steps=rng.randint(1, 8))
    elif draw < 0.9:
        right = mutate(left, rng)[0]
    else:
        right = random_circuit(width, rng.randint(0, 12), rng)
    return left, right, _random_contract(width, rng)


# --- forged worker output -----------------------------------------------------------------------

def _emit(tmp_path, raw: bytes, *, exit_code: int = 0):
    """A worker command that prints ``raw`` (read from a file) and exits with ``exit_code``."""
    path = tmp_path / f"frame-{len(list(tmp_path.iterdir()))}.bin"
    path.write_bytes(raw)
    code = ("import sys;sys.stdout.buffer.write(open(sys.argv[1],'rb').read());"
            f"sys.stdout.flush();sys.exit({exit_code})")
    return lambda *_a, **_kw: [sys.executable, "-I", "-c", code, str(path)]


def _frame(**fields) -> bytes:
    return protocol.canonical({"schema_version": 1, **fields})


def _trap(*_a, **_kw):
    raise AssertionError("no worker may be started here")


EQUAL = (Circuit(2).cx(0, 1), Circuit(2).cx(0, 1))
TOFFOLI = (Circuit(3).ccx(0, 1, 2), Circuit(3))


def _variables(left: Circuit, right: Circuit, contract: Contract | None = None) -> int:
    return export_classical_miter_cnf(left, right, contract).variables


# --- differential --------------------------------------------------------------------------------

@pytest.mark.sat
@linux_only
@pytest.mark.parametrize("solver", isolated.SOLVERS)
def test_both_solvers_agree_with_the_miter_and_exhaustive_execution(solver):
    rng = random.Random(2026113001)
    decided = {"equivalent": 0, "different": 0}
    for index in range(28):
        left, right, contract = _random_case(rng)
        expected, bad = _exhaustive(left, right, contract)
        assert check_sat_equivalence(left, right, contract).outcome == expected, index
        result = isolated.decide_isolated(left, right, contract, solver=solver, wall_seconds=30)
        assert result.outcome == expected, (index, result)
        assert result.solver == solver and result.cnf_sha256 is not None
        if expected == "different":
            assert result.witness_checked and result.witness in bad, (index, result)
            assert result.proof_status == "none"
            assert result.first_differing_output is not None
        else:
            assert result.proof_status == "solver_trusted", result
            assert result.detail == f"UNSAT (solver-trusted, isolated {solver})"
            assert result.witness is None
        assert result.stages["worker"] > 0 and result.worker_solve_seconds is not None
        decided[expected] += 1
    assert decided["equivalent"] >= 8 and decided["different"] >= 8, decided


@pytest.mark.sat
@linux_only
@pytest.mark.parametrize("solver", isolated.SOLVERS)
def test_requested_proofs_reach_proof_checked_in_the_parent(solver):
    rng = random.Random(7)
    ancilla = Circuit(4).ccx(0, 1, 3).cx(3, 2).ccx(0, 1, 3)
    cases = [
        (Circuit(3).ccx(0, 1, 2).ccx(0, 1, 2), Circuit(3), None),
        (*EQUAL, None),
        # Clean ancilla 3: the Toffoli pair computes and uncomputes AND(0, 1) into it.
        (ancilla, Circuit(4).ccx(0, 1, 2), Contract({3: 0}, None, (3,))),
    ]
    for _ in range(4):
        left = random_circuit(5, 10, rng)
        cases.append((left, equivalent_variant(left, rng, steps=10), None))
    for left, right, contract in cases:
        assert _exhaustive(left, right, contract or Contract())[0] == "equivalent"
        result = isolated.decide_isolated(left, right, contract, solver=solver, want_proof=True,
                                          wall_seconds=60,
                                          proof_limits=lrat_rup.Limits(max_seconds=60))
        assert result.outcome == "equivalent", result
        assert result.proof_status == "proof_checked", result
        assert result.lrat_sha256 is not None and "proof" in result.stages
        assert "LRAT checked" in result.detail
    # A requested proof does not change a refutation: it still needs a replayed witness.
    different = isolated.decide_isolated(*TOFFOLI, solver=solver, want_proof=True)
    assert different.outcome == "different" and different.witness_checked
    assert different.witness in _exhaustive(*TOFFOLI, Contract())[1]
    assert different.proof_status == "none"


@pytest.mark.sat
@linux_only
def test_a_conflict_budget_gives_no_verdict():
    rng = random.Random(12)
    left = random_circuit(10, 60, rng)
    right = equivalent_variant(left, rng, steps=40)
    for solver in isolated.SOLVERS:
        result = isolated.decide_isolated(left, right, solver=solver, max_conflicts=1)
        assert result.outcome == "inconclusive", result
        assert result.reason == "solver_unknown" and result.proof_status == "none"


# --- proofs: tampering and the kernel as the only authority -------------------------------------

def _real_drup(left: Circuit, right: Circuit, solver: str) -> tuple[object, list[str]]:
    from pysat.solvers import Solver

    cnf = export_classical_miter_cnf(left, right)
    clauses = [[int(t) for t in line.split()[:-1]] for line in cnf.dimacs.splitlines()[1:]]
    with Solver(name=solver, bootstrap_with=clauses, with_proof=True) as engine:
        assert engine.solve() is False
        proof = engine.get_proof()
    return cnf, list(proof)


def _flip_first_addition(trace: list[str]) -> list[str]:
    for index, line in enumerate(trace):
        words = line.split()
        if words[0] != "d" and len(words) > 1:
            return trace[:index] + [" ".join([str(-int(words[0])), *words[1:]])] + trace[index + 1:]
    raise AssertionError("no learned clause to tamper with")


@pytest.mark.sat
@linux_only
@pytest.mark.parametrize("solver", isolated.SOLVERS)
def test_a_tampered_drup_trace_never_reaches_proof_checked(solver, tmp_path, monkeypatch):
    rng = random.Random(3)
    left = random_circuit(6, 14, rng)
    right = equivalent_variant(left, rng, steps=12)
    cnf, proof = _real_drup(left, right, solver)
    limits = lrat_rup.Limits(max_seconds=30)
    # Positive control: the untampered trace through the same forged-frame path is accepted.
    monkeypatch.setattr(isolated, "_worker_command",
                        _emit(tmp_path, _frame(status="unsat", proof=proof, solve_seconds=0.0)))
    control = isolated.decide_isolated(left, right, solver=solver, want_proof=True,
                                       proof_limits=limits)
    assert control.proof_status == "proof_checked", control

    tampered = {
        "empty": [],
        "deletions only": [line for line in proof if line.startswith("d ")],
        "flipped literal": _flip_first_addition(proof),
        "non-integer token": ["1 x 0", *proof],
        "foreign variable": [f"{cnf.variables + 7} 0", *proof],
        "missing terminator": [proof[0].removesuffix(" 0")] if proof else ["1"],
    }
    refused = 0
    for name, trace in tampered.items():
        try:
            elaborate_drup(cnf.dimacs, trace, limits=limits)
        except (NonRupProof, lrat_rup.InvalidProof):
            pass  # the tampering really breaks the trace
        else:
            assert name == "flipped literal", f"{name} did not break the trace"
            continue  # a flipped learned clause may stay RUP by chance: then it is still valid
        monkeypatch.setattr(isolated, "_worker_command",
                            _emit(tmp_path, _frame(status="unsat", proof=trace,
                                                   solve_seconds=0.0)))
        result = isolated.decide_isolated(left, right, solver=solver, want_proof=True,
                                          proof_limits=limits)
        assert result.outcome == "inconclusive", (name, result)
        assert result.proof_status == "none" and result.reason == "proof_refused", (name, result)
        refused += 1
    assert refused >= 5


@linux_only
def test_a_forged_unsat_frame_with_a_bad_proof_is_refused(tmp_path, monkeypatch):
    # TOFFOLI is genuinely different: any "proof" of its miter is forged.
    for trace in ([], ["0"], ["1 0", "-1 0", "0"], ["d 1 0"]):
        monkeypatch.setattr(isolated, "_worker_command",
                            _emit(tmp_path, _frame(status="unsat", proof=trace,
                                                   solve_seconds=0.0)))
        result = isolated.decide_isolated(*TOFFOLI, want_proof=True)
        assert result.outcome == "inconclusive", (trace, result)
        assert result.reason == "proof_refused" and result.proof_status == "none"


@pytest.mark.sat
@linux_only
def test_only_the_lrat_kernel_can_accept_a_proof(monkeypatch):
    left, right = Circuit(3).ccx(0, 1, 2).ccx(0, 1, 2), Circuit(3)
    # Mutation: an elaborator that emits an unrelated "proof" is caught by the kernel.
    monkeypatch.setattr(isolated, "elaborate_drup", lambda *_a, **_kw: "100 0 1 0\n")
    bogus = isolated.decide_isolated(left, right, want_proof=True)
    assert bogus.outcome == "inconclusive" and bogus.reason == "proof_refused"
    monkeypatch.undo()
    # Mutation: a kernel that refuses (or only times out) refuses the verdict.
    for status in ("invalid", "inconclusive"):
        monkeypatch.setattr(lrat_rup, "check_lrat", lambda *_a, _s=status, **_kw: {
            "status": _s, "verified_unsat": False, "steps": 0, "visits": 0, "reason": "mutant"})
        result = isolated.decide_isolated(left, right, want_proof=True)
        assert result.outcome == "inconclusive" and result.proof_status == "none"
        assert result.reason == ("proof_refused" if status == "invalid" else "proof_limit")
        monkeypatch.undo()


# --- forged frames --------------------------------------------------------------------------------

@linux_only
def test_a_forged_unsat_without_proof_is_only_solver_trusted(tmp_path, monkeypatch):
    """The trust boundary: an unproved UNSAT frame is believed, and labelled as such."""
    monkeypatch.setattr(isolated, "_worker_command",
                        _emit(tmp_path, _frame(status="unsat", proof=None, solve_seconds=0.0)))
    # TOFFOLI really differs; the forged frame still yields a solver-trusted "equivalent".
    trusted = isolated.decide_isolated(*TOFFOLI, solver="cadical195")
    assert trusted.outcome == "equivalent" and trusted.proof_status == "solver_trusted"
    assert trusted.detail == "UNSAT (solver-trusted, isolated cadical195)"
    # Asking for a proof closes that gap: the same frame is no longer a verdict.
    checked = isolated.decide_isolated(*TOFFOLI, want_proof=True)
    assert checked.outcome == "inconclusive" and checked.reason == "proof_missing"
    assert checked.proof_status == "none"


@linux_only
def test_a_forged_model_must_replay(tmp_path, monkeypatch):
    variables = _variables(*EQUAL)
    everything = list(range(1, variables + 1))
    monkeypatch.setattr(isolated, "_worker_command",
                        _emit(tmp_path, _frame(status="sat", model=everything,
                                               solve_seconds=0.0)))
    with pytest.raises(InternalInconsistency, match="not a counterexample"):
        isolated.decide_isolated(*EQUAL)

    # On a pair that does differ, only a real counterexample is accepted, and it is the
    # replayed input that is reported, not anything else the frame says.
    variables = _variables(*TOFFOLI)
    wrong = [-v for v in range(1, variables + 1)]
    monkeypatch.setattr(isolated, "_worker_command",
                        _emit(tmp_path, _frame(status="sat", model=wrong, solve_seconds=0.0)))
    with pytest.raises(InternalInconsistency):
        isolated.decide_isolated(*TOFFOLI)
    real = [1, 2, *(-v for v in range(3, variables + 1))]
    monkeypatch.setattr(isolated, "_worker_command",
                        _emit(tmp_path, _frame(status="sat", model=real, solve_seconds=0.0)))
    result = isolated.decide_isolated(*TOFFOLI)
    assert result.outcome == "different" and result.witness == 0b011 and result.witness_checked
    # The same counterexample violates a contract that pins wire 0 to 0.
    monkeypatch.setattr(isolated, "_worker_command",
                        _emit(tmp_path, _frame(status="sat", model=real, solve_seconds=0.0)))
    with pytest.raises(InternalInconsistency, match="input contract"):
        isolated.decide_isolated(*TOFFOLI, Contract({0: 0}))


def _malformed_frames(variables: int) -> dict[str, tuple[bytes, bool]]:
    """name -> (raw stdout, want_proof). None of these is a frame of the closed schema."""
    good_unsat = _frame(status="unsat", proof=None, solve_seconds=0.0)
    return {
        "empty": (b"", False),
        "not json": (b"UNSAT", False),
        "trailing bytes": (good_unsat + b"\n", False),
        "spaces": (good_unsat.replace(b",", b", "), False),
        "duplicate key": ((b'{"proof":null,"schema_version":1,"solve_seconds":0.0,'
                           b'"status":"unknown","status":"unsat"}'), False),
        "NaN time": (b'{"schema_version":1,"solve_seconds":NaN,"status":"unknown"}', False),
        "integer time": (_frame(status="unknown", solve_seconds=0), False),
        "negative time": (_frame(status="unknown", solve_seconds=-1.0), False),
        "extra field": (_frame(status="unsat", proof=None, solve_seconds=0.0,
                               verified=True), False),
        "missing field": (_frame(status="unsat", solve_seconds=0.0), False),
        "schema 2": (protocol.canonical({"proof": None, "schema_version": 2,
                                         "solve_seconds": 0.0, "status": "unsat"}), False),
        "schema true": (protocol.canonical({"proof": None, "schema_version": True,
                                            "solve_seconds": 0.0, "status": "unsat"}), False),
        "unknown status": (_frame(status="proved", solve_seconds=0.0), False),
        "not an object": (b"[1]", False),
        "unrequested proof": (_frame(status="unsat", proof=["0"], solve_seconds=0.0), False),
        "proof not a list": (_frame(status="unsat", proof="0", solve_seconds=0.0), True),
        "proof of numbers": (_frame(status="unsat", proof=[0], solve_seconds=0.0), True),
        "literal zero": (_frame(status="sat", model=[0], solve_seconds=0.0), False),
        "boolean literal": (_frame(status="sat", model=[True], solve_seconds=0.0), False),
        "out of range": (_frame(status="sat", model=[variables + 1], solve_seconds=0.0), False),
        "repeated variable": (_frame(status="sat", model=[1, -1], solve_seconds=0.0), False),
        "model not a list": (_frame(status="sat", model={"1": True}, solve_seconds=0.0), False),
        "unknown error code": (_frame(status="error", code="proved"), False),
        "over-nested": (b"[" * 100000 + b"]" * 100000, False),
        "non-ASCII": ('{"code":"mémoire","schema_version":1,"status":"error"}'
                      .encode(), False),
    }


@linux_only
def test_malformed_frames_are_never_a_verdict(tmp_path, monkeypatch):
    variables = _variables(*EQUAL)
    for name, (raw, want_proof) in _malformed_frames(variables).items():
        monkeypatch.setattr(isolated, "_worker_command", _emit(tmp_path, raw))
        result = isolated.decide_isolated(*EQUAL, want_proof=want_proof)
        assert result.outcome == "inconclusive", (name, result)
        assert result.reason == "malformed_frame", (name, result)
        assert result.proof_status == "none" and result.witness is None


@linux_only
def test_unknown_error_and_failed_worker_frames(tmp_path, monkeypatch):
    cases = {
        "solver_unknown": (_frame(status="unknown", solve_seconds=0.5), 0),
        "worker_error": (_frame(status="error", code="memory"), 0),
        # A valid-looking UNSAT from a worker that then fails is not accepted.
        "worker_failed": (_frame(status="unsat", proof=None, solve_seconds=0.0), 3),
    }
    for reason, (raw, exit_code) in cases.items():
        monkeypatch.setattr(isolated, "_worker_command",
                            _emit(tmp_path, raw, exit_code=exit_code))
        result = isolated.decide_isolated(*EQUAL)
        assert result.outcome == "inconclusive" and result.reason == reason, result


# --- isolation ------------------------------------------------------------------------------------

@pytest.mark.timing
@linux_only
def test_a_sleeping_worker_group_is_killed_at_the_deadline(monkeypatch):
    # The worker leaves a grandchild holding the pipes: the whole process group is killed.
    code = ("import subprocess,sys,time;"
            "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            "time.sleep(60)")
    monkeypatch.setattr(isolated, "_worker_command",
                        lambda *_a, **_kw: [sys.executable, "-I", "-c", code])
    started = time.monotonic()
    result = isolated.decide_isolated(*EQUAL, wall_seconds=0.3)
    elapsed = time.monotonic() - started
    assert elapsed < 4
    assert result.outcome == "inconclusive" and result.reason == "deadline", result


@linux_only
def test_a_stdout_flood_is_capped(monkeypatch):
    monkeypatch.setattr(isolated, "_worker_command", lambda *_a, **_kw: [
        sys.executable, "-I", "-c", "import sys;sys.stdout.write('X'*1000000)"])
    result = isolated.decide_isolated(*EQUAL, max_output_bytes=128)
    assert result.outcome == "inconclusive" and result.reason == "output_limit", result
    assert "stdout limit" in result.detail


@linux_only
def test_memory_limits_give_no_verdict(tmp_path, monkeypatch):
    # A child that exceeds its own address-space cap (independent of the bootstrap).
    hog = ("import resource;"
           "resource.setrlimit(resource.RLIMIT_AS,(134217728,134217728));"
           "x=bytearray(536870912)")
    monkeypatch.setattr(isolated, "_worker_command",
                        lambda *_a, **_kw: [sys.executable, "-I", "-c", hog])
    result = isolated.decide_isolated(*EQUAL)
    assert result.outcome == "inconclusive" and result.reason == "worker_failed", result
    monkeypatch.undo()
    # The real bootstrap installs RLIMIT_AS before it runs the worker file.
    worker = tmp_path / "hog.py"
    worker.write_text("x = bytearray(1 << 30)\nprint('{}')\n")
    monkeypatch.setattr(isolated, "_WORKER", worker)
    result = isolated.decide_isolated(*EQUAL, memory_bytes=128 << 20)
    assert result.outcome == "inconclusive" and result.reason == "worker_failed", result


def test_oversized_request_and_cnf_are_refused_before_spawning(monkeypatch):
    monkeypatch.setattr(isolated, "_worker_command", _trap)
    if not LINUX:
        pytest.skip("the limits are reached only after the platform check")
    request = isolated.decide_isolated(*TOFFOLI, max_request_bytes=64)
    assert request.outcome == "inconclusive" and request.reason == "request_limit"
    assert "no worker was started" in request.detail and "worker" not in request.stages
    encoding = isolated.decide_isolated(*TOFFOLI, max_clauses=5)
    assert encoding.outcome == "inconclusive" and encoding.reason == "encoding_limit"


@pytest.mark.parametrize("name", ["minisat22", "cadical153", "Cadical195", "glucose4 ", "", None,
                                  4, "lingeling"])
def test_solvers_outside_the_allowlist_are_refused(monkeypatch, name):
    monkeypatch.setattr(isolated, "_worker_command", _trap)
    with pytest.raises(ValueError, match="solver"):
        isolated.decide_isolated(*EQUAL, solver=name)
    with pytest.raises(ValueError, match="solver"):
        protocol.make_request("p cnf 0 0\n", solver=name, want_proof=False, max_conflicts=None,
                              max_output_bytes=1024)


@linux_only
def test_the_worker_itself_refuses_a_request_outside_the_schema(tmp_path):
    good = protocol.make_request("p cnf 1 1\n1 0\n", solver="glucose4", want_proof=False,
                                 max_conflicts=None, max_output_bytes=4096)
    forged = json.loads(good)
    forged["solver"] = "lingeling"
    for index, raw in enumerate((protocol.canonical(forged), good + b" ")):
        path = tmp_path / f"request-{index}.json"
        path.write_bytes(raw)
        done = subprocess.run([sys.executable, "-I", str(isolated._WORKER), str(path),
                               str(len(raw))], capture_output=True, timeout=60, check=True)
        assert done.stdout == _frame(status="error", code="request")


def test_other_platforms_and_inherited_budgets(monkeypatch):
    monkeypatch.setattr(isolated, "_worker_command", _trap)
    with monkeypatch.context() as patch:
        patch.setattr(isolated.sys, "platform", "darwin")
        result = isolated.decide_isolated(*EQUAL)
    assert result.outcome == "unsupported" and result.reason == "platform"
    if not LINUX:
        return
    with VerificationSession(Budget(max_nodes=100)):
        result = isolated.decide_isolated(*EQUAL)
    assert result.outcome == "unsupported" and result.reason == "inherited_budget"
    # An enclosing session whose deadline has passed: no worker, no verdict (the session's own
    # exit then reports the overrun).
    with pytest.raises(ResourceLimitExceeded), VerificationSession(Budget(max_seconds=0.01)):
        time.sleep(0.05)
        result = isolated.decide_isolated(*EQUAL)
    assert result.outcome == "inconclusive" and result.reason == "deadline"


def test_invalid_inputs_raise_like_the_miter(monkeypatch):
    monkeypatch.setattr(isolated, "_worker_command", _trap)
    with pytest.raises(ValueError, match="width"):
        isolated.decide_isolated(Circuit(2), Circuit(3))
    with pytest.raises(ValueError, match="observes nothing"):
        isolated.decide_isolated(*EQUAL, Contract(observed_outputs=()))
    with pytest.raises(ValueError, match="assumption"):
        isolated.decide_isolated(*EQUAL, Contract(assumption=Var("x.0")))
    with pytest.raises(TypeError):
        isolated.decide_isolated("circuit", Circuit(1))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        isolated.decide_isolated(*EQUAL, want_proof=1)  # type: ignore[arg-type]
    for keyword, value in (("wall_seconds", 0), ("wall_seconds", float("inf")),
                           ("wall_seconds", 301), ("memory_bytes", 1 << 20),
                           ("max_output_bytes", 0), ("max_request_bytes", 1 << 40),
                           ("max_conflicts", 0), ("max_clauses", True)):
        with pytest.raises(ValueError):
            isolated.decide_isolated(*EQUAL, **{keyword: value})
    with pytest.raises(TypeError):
        isolated.decide_isolated(*EQUAL, proof_limits={"max_seconds": 1})


@pytest.mark.sat
@linux_only
def test_a_decision_after_the_deadline_is_inconclusive(monkeypatch):
    real = isolated._checked_model

    def slow_replay(*args, **kwargs):
        verdict = real(*args, **kwargs)
        time.sleep(1.2)
        return verdict

    monkeypatch.setattr(isolated, "_checked_model", slow_replay)
    late = isolated.decide_isolated(*TOFFOLI, wall_seconds=1.0)
    assert late.outcome == "inconclusive" and late.reason == "deadline", late
    monkeypatch.undo()
    real_elaborate = isolated.elaborate_drup

    def slow_elaborate(*args, **kwargs):
        time.sleep(1.2)
        return real_elaborate(*args, **kwargs)

    monkeypatch.setattr(isolated, "elaborate_drup", slow_elaborate)
    late = isolated.decide_isolated(*EQUAL, want_proof=True, wall_seconds=1.0)
    assert late.outcome == "inconclusive" and late.reason == "deadline", late


# --- the request protocol and the bootstrap ------------------------------------------------------

def test_request_schema_is_closed_and_canonical():
    good = protocol.make_request("p cnf 2 2\n1 -2 0\n2 0\n", solver="cadical195",
                                 want_proof=True, max_conflicts=10, max_output_bytes=4096)
    request = protocol.parse_request(good)
    assert request["solver"] == "cadical195" and request["want_proof"] is True
    assert protocol.parse_dimacs(request["dimacs"]) == (2, [[1, -2], [2]])
    base = json.loads(good)
    mutations = {
        "extra field": lambda r: r.update(module="os"),
        "missing field": lambda r: r.pop("limits"),
        "kind": lambda r: r.update(kind="symq_classical_miter_isolated_v1"),
        "schema": lambda r: r.update(schema_version=2),
        "proof flag": lambda r: r.update(want_proof="true"),
        "limits field": lambda r: r["limits"].update(executable="/bin/sh"),
        "conflicts": lambda r: r["limits"].update(max_conflicts=0),
        "output": lambda r: r["limits"].update(max_output_bytes=1 << 40),
        "dimacs type": lambda r: r.update(dimacs=["p cnf 0 0"]),
    }
    for name, mutation in mutations.items():
        changed = json.loads(good)
        mutation(changed)
        with pytest.raises(ValueError):
            protocol.parse_request(protocol.canonical(changed))
        assert changed != base, name
    for raw in (good + b" ", good.replace(b'"kind"', b' "kind"'),
                good[:-1] + b',"kind":"shadow"}', b"", good.replace(b"true", b"1")):
        with pytest.raises(ValueError):
            protocol.parse_request(raw)
    with pytest.raises(ValueError):
        protocol.parse_request(good, max_request_bytes=len(good) - 1)


@pytest.mark.parametrize("text", [
    "", "p cnf 1\n", "p cnf 1 2\n1 0\n", "p cnf 1 1\n2 0\n", "p cnf 1 1\n1\n",
    "p cnf 1 1\n1 0 0\n", "p cnf 01 1\n1 0\n", "p cnf 1 1\n+1 0\n", "p cnf 1 1\n-0 0\n",
    "p cnf 1 1\n1  0\n", "c comment\np cnf 1 1\n1 0\n", "p cnf 1 1\n1 0\n\n",
])
def test_the_worker_dimacs_parser_is_strict(text):
    with pytest.raises(ValueError):
        protocol.parse_dimacs(text)


def test_the_bootstrap_sets_limits_before_running_the_fixed_worker():
    command = isolated._worker_command(1 << 30, 7, "/tmp/request.json", 4096)
    assert command[:3] == [sys.executable, "-I", "-c"]
    boot = command[3]
    assert boot.index("RLIMIT_AS") < boot.index("RLIMIT_CPU") < boot.index("runpy.run_path")
    assert "RLIMIT_CORE,(0,0)" in boot and "import symq" not in boot
    assert command[4:] == [str(1 << 30), "7", str(isolated._WORKER), "/tmp/request.json", "4096"]
    assert isolated._WORKER.name == "_isolated_decide_worker.py"
    assert isolated._WORKER.parent == __import__("pathlib").Path(isolated.__file__).resolve().parent
    source = isolated._WORKER.read_text("utf-8")
    assert "import symq" not in source and "from symq" not in source
