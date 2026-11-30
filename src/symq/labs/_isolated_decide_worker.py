"""Untrusted child of ``symq.labs.isolated_decide``: one SAT call on one closed DIMACS formula.

This file is the request/frame protocol and the worker. The parent runs it **by path** under
``python -I`` behind a fixed bootstrap that installs ``RLIMIT_AS``, ``RLIMIT_CPU`` and
``RLIMIT_CORE`` before this file is read. It imports only the standard library and, once the
request has been validated, ``pysat``; it never imports SymQ, so the child does not depend on
which ``symq`` the isolated interpreter would find first.

The request is canonical JSON with a closed vocabulary: a kind, a schema version, a solver
name from a fixed allowlist, a proof flag, the DIMACS text and two numeric limits. No path,
module name, executable or Python object comes from it. The frame written on stdout is
**untrusted**: the parent replays any model through ``Circuit.run`` and checks any proof with
``symq.labs.lrat_rup``; an UNSAT frame without a checked proof is reported as solver-trusted.
"""
from __future__ import annotations

import json
import sys
import time

KIND = "symq_isolated_decide_request_v1"
SCHEMA_VERSION = 1
SOLVERS = ("glucose4", "cadical195")
"""The only solver names a request may carry (exact strings, no aliases)."""
ERROR_CODES = ("request", "solver_unavailable", "solver", "memory", "output_limit")
MAX_REQUEST_BYTES = 64 << 20
MAX_OUTPUT_BYTES = 256 << 20
MAX_CONFLICTS = 1 << 40
_REQUEST_KEYS = {"kind", "schema_version", "solver", "want_proof", "dimacs", "limits"}
_LIMIT_KEYS = {"max_conflicts", "max_output_bytes"}


def _strict_pairs(values):
    output = {}
    for key, value in values:
        if key in output:
            raise ValueError("duplicate JSON object field")
        output[key] = value
    return output


def _no_constant(name: str):
    raise ValueError(f"non-finite JSON constant {name}")


def canonical(document: dict) -> bytes:
    """The one byte form of a request or frame: sorted keys, no spaces, ASCII, finite numbers."""
    return json.dumps(document, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def strict_loads(data: bytes):
    """Decode JSON refusing duplicate keys and NaN/Infinity; nesting errors become ValueError."""
    try:
        return json.loads(data.decode("ascii"), object_pairs_hook=_strict_pairs,
                          parse_constant=_no_constant)
    except RecursionError as error:
        raise ValueError("over-nested JSON") from error


def _check_limits(max_conflicts, max_output_bytes) -> None:
    if max_conflicts is not None and (type(max_conflicts) is not int
                                      or not 1 <= max_conflicts <= MAX_CONFLICTS):
        raise ValueError("max_conflicts must be None or an integer in [1, 2**40]")
    if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= MAX_OUTPUT_BYTES:
        raise ValueError("max_output_bytes outside [1, 256 MiB]")


def make_request(dimacs: str, *, solver: str, want_proof: bool,
                 max_conflicts: int | None, max_output_bytes: int) -> bytes:
    """The canonical request bytes. The caller bounds their length, then checks them with
    :func:`parse_request` (the parent does both before it spawns anything)."""
    if type(solver) is not str or solver not in SOLVERS:
        raise ValueError(f"solver must be one of {SOLVERS}")
    if type(want_proof) is not bool:
        raise TypeError("want_proof must be a bool")
    if type(dimacs) is not str or not dimacs.isascii():
        raise ValueError("DIMACS text must be an ASCII string")
    _check_limits(max_conflicts, max_output_bytes)
    return canonical({
        "kind": KIND, "schema_version": SCHEMA_VERSION, "solver": solver,
        "want_proof": want_proof, "dimacs": dimacs,
        "limits": {"max_conflicts": max_conflicts, "max_output_bytes": max_output_bytes},
    })


def parse_request(data: bytes, *, max_request_bytes: int = MAX_REQUEST_BYTES) -> dict:
    """Bound the bytes, then accept only the closed canonical schema; raise ``ValueError``."""
    if type(max_request_bytes) is not int or not 1 <= max_request_bytes <= MAX_REQUEST_BYTES:
        raise ValueError("request byte limit outside range")
    if type(data) is not bytes or not data or len(data) > max_request_bytes:
        raise ValueError("invalid or oversized request bytes")
    try:
        request = strict_loads(data)
    except UnicodeDecodeError as error:
        raise ValueError("request is not ASCII") from error
    if type(request) is not dict or set(request) != _REQUEST_KEYS:
        raise ValueError("unsupported request fields")
    if (type(request["kind"]) is not str or request["kind"] != KIND
            or type(request["schema_version"]) is not int
            or request["schema_version"] != SCHEMA_VERSION):
        raise ValueError("unsupported request kind or schema version")
    if type(request["solver"]) is not str or request["solver"] not in SOLVERS:
        raise ValueError("solver outside the allowlist")
    if type(request["want_proof"]) is not bool:
        raise ValueError("want_proof must be a JSON boolean")
    if type(request["dimacs"]) is not str:
        raise ValueError("dimacs must be a string")
    limits = request["limits"]
    if type(limits) is not dict or set(limits) != _LIMIT_KEYS:
        raise ValueError("unsupported request limits")
    _check_limits(limits["max_conflicts"], limits["max_output_bytes"])
    if canonical(request) != data:
        raise ValueError("request must use canonical JSON bytes")
    return request


def parse_dimacs(text: str) -> tuple[int, list[list[int]]]:
    """Closed DIMACS: one ``p cnf V C`` header, then exactly ``C`` zero-terminated clause lines."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise ValueError("empty DIMACS")
    header = lines[0].split(" ")
    if len(header) != 4 or header[:2] != ["p", "cnf"]:
        raise ValueError("malformed DIMACS header")
    variables, declared = _natural(header[2]), _natural(header[3])
    if len(lines) - 1 != declared:
        raise ValueError("DIMACS clause count mismatch")
    clauses: list[list[int]] = []
    for line in lines[1:]:
        tokens = line.split(" ")
        if not tokens or tokens[-1] != "0":
            raise ValueError("clause line must end with 0")
        clause = []
        for token in tokens[:-1]:
            literal = _literal(token)
            if not 1 <= abs(literal) <= variables:
                raise ValueError("literal outside the declared variables")
            clause.append(literal)
        clauses.append(clause)
    return variables, clauses


def _natural(token: str) -> int:
    if not token.isdigit() or not token.isascii() or (len(token) > 1 and token[0] == "0"):
        raise ValueError("noncanonical DIMACS count")
    value = int(token)
    if value > 2_147_483_647:
        raise ValueError("DIMACS count outside 31 bits")
    return value


def _literal(token: str) -> int:
    body = token.removeprefix("-")
    if not body or not body.isdigit() or not body.isascii() or body[0] == "0" or len(body) > 10:
        raise ValueError("noncanonical DIMACS literal")
    return int(token)


def solve(request: dict) -> dict:
    """Run the requested solver once on the request's formula; the frame it returns."""
    _variables, clauses = parse_dimacs(request["dimacs"])
    from pysat.solvers import Solver

    want_proof = request["want_proof"]
    conflicts = request["limits"]["max_conflicts"]
    started = time.perf_counter()
    with Solver(name=request["solver"], bootstrap_with=clauses, with_proof=want_proof) as solver:
        del clauses
        if conflicts is None:
            answer = solver.solve()
        else:
            solver.conf_budget(conflicts)
            answer = solver.solve_limited()
        seconds = time.perf_counter() - started
        if answer is True:
            model = solver.get_model()
            if model is None:
                raise RuntimeError("satisfiable answer without a model")
            return {"schema_version": SCHEMA_VERSION, "status": "sat",
                    "model": [int(literal) for literal in model], "solve_seconds": seconds}
        if answer is False:
            proof = solver.get_proof() if want_proof else None
            return {"schema_version": SCHEMA_VERSION, "status": "unsat",
                    "proof": None if proof is None else [str(line) for line in proof],
                    "solve_seconds": seconds}
    return {"schema_version": SCHEMA_VERSION, "status": "unknown", "solve_seconds": seconds}


def _error(code: str) -> dict:
    return {"schema_version": SCHEMA_VERSION, "status": "error", "code": code}


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        if len(arguments) != 2:
            raise ValueError("worker arguments unavailable")
        limit = int(arguments[1])
        if not 1 <= limit <= MAX_REQUEST_BYTES:
            raise ValueError("worker request limit outside range")
        with open(arguments[0], "rb") as stream:
            data = stream.read(limit + 1)
        request = parse_request(data, max_request_bytes=limit)
    except Exception:  # noqa: BLE001 - a refused request is an error frame, never a verdict
        output = canonical(_error("request"))
    else:
        maximum = request["limits"]["max_output_bytes"]
        try:
            frame = solve(request)
            output = canonical(frame)
            del frame
            if len(output) > maximum:
                output = canonical(_error("output_limit"))
        except MemoryError:
            output = canonical(_error("memory"))
        except ImportError:
            output = canonical(_error("solver_unavailable"))
        except Exception:  # noqa: BLE001 - any other failure is an error frame
            output = canonical(_error("solver"))
    sys.stdout.buffer.write(output)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
