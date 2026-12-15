"""Frozen copy of the DRUP-to-LRAT elaborator at 4c7bb2ec99824f9c26c4add035ad1e5894fc14de.

Test-only reference: ``lrat_export.elaborate_drup(method="scan")`` must keep producing the same
bytes and the same refusals as this copy. Only the imports differ from the original module, so
that both raise the same ``NonRupProof`` class.
"""
from __future__ import annotations

from symq.labs import lrat_rup as kernel
from symq.labs.lrat_export import NonRupProof


def _rup_hints(database, clause, meter):
    # Deliberately a clause-searching producer, separate from the ordered-hint kernel.
    values = {abs(literal): literal < 0 for literal in clause}
    hints = []
    while True:
        progress = False
        for identifier, row in enumerate(database, 1):
            meter.tick()
            satisfied = False
            unknown = []
            for literal in row:
                meter.tick()
                truth = values.get(abs(literal))
                if truth is None:
                    unknown.append(literal)
                elif truth == (literal > 0):
                    satisfied = True
                    break
            if satisfied:
                continue
            if not unknown:
                return hints + [identifier]
            if len(unknown) == 1:
                literal = unknown[0]
                values[abs(literal)] = literal > 0
                hints.append(identifier)
                progress = True
        if not progress:
            return None


def elaborate_drup(cnf: str, drup: list[str], *, limits: kernel.Limits | None = None,
                   absolute_deadline: float | None = None) -> str:
    """Propose a standard positive-hint LRAT trace; caller must check it independently."""
    meter = kernel.Meter(kernel.Limits() if limits is None else limits, absolute_deadline)
    variables, initial = kernel.parse_dimacs(cnf, meter)
    if type(drup) is not list:
        raise NonRupProof('proof logging did not return an exact list')
    if len(drup) > meter.limits.max_steps:
        raise kernel.ProofLimit('raw trace step limit')
    database = list(initial)
    lines = []
    size = 0
    consumed = 0
    finished = False
    for raw in drup:
        meter.text(raw)
        consumed += len(raw)
        if consumed > meter.limits.max_bytes:
            raise kernel.ProofLimit('raw trace byte limit')
        words = raw.split()
        if not words:
            raise NonRupProof('empty raw trace instruction')
        deletion = words[0] == 'd'
        tokens = [kernel._integer(token, meter) for token in words[int(deletion):]]
        if not tokens or tokens[-1] != 0 or 0 in tokens[:-1]:
            raise NonRupProof('malformed raw trace clause')
        clause = kernel._clause(tokens[:-1], variables, meter)
        if deletion:
            continue
        if finished:
            raise NonRupProof('raw addition after final contradiction')
        hints = _rup_hints(database, clause, meter)
        if hints is None:
            raise NonRupProof('trace addition is not RUP; general RAT is unsupported')
        identifier = len(database) + 1
        line = f'{identifier} ' + ' '.join(map(str, clause)) + ' 0 ' + ' '.join(map(str, hints)) + ' 0\n'
        size += len(line)
        if size > meter.limits.max_bytes or len(database) >= meter.limits.max_clauses:
            raise kernel.ProofLimit('elaborated proof size limit')
        lines.append(line)
        database.append(clause)
        finished = not clause
    if not finished:
        # Solvers may report no learned clauses when loading the CNF already
        # finds a unit conflict. Derive this step rather than trusting UNSAT.
        hints = _rup_hints(database, (), meter)
        if hints is None:
            raise NonRupProof('trace does not derive the empty clause')
        line = f'{len(database) + 1} 0 ' + ' '.join(map(str, hints)) + ' 0\n'
        size += len(line)
        if size > meter.limits.max_bytes or len(database) >= meter.limits.max_clauses:
            raise kernel.ProofLimit('final proof size limit')
        lines.append(line)
    proof = ''.join(lines)
    meter.tick()
    return proof

