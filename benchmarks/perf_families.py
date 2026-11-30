"""Generated circuit-pair families for the 2026-11-29 performance roadmap (lot M0).

Every pair is rebuilt deterministically from a declared specification. ``perf_families_manifest.json``
freezes, for each pair, its partition (``development`` or ``holdout``), its expected outcome and
the SHA-256 of both circuits, so a generator change cannot silently change what is measured.

The holdout partition is frozen here and must not be timed while a lot is being developed or
tuned: only ``development`` pairs are run by ``benchmarks.stage_profile`` unless a lot's
predeclared protocol says otherwise. Each specification gives three pairs: an equivalent one,
a ``mutant`` (one ``symq.generators.mutate`` edit, labelled when the manifest was frozen from a
concrete differing input), and a ``rare`` mutant (one inserted MCX with many controls, different
by construction on about ``2**-k`` of the inputs, its label checked on a computed witness).
Equivalent pairs are equivalent by construction (two proven multiplier decompositions, or the
semantics-preserving rewrites of ``symq.generators.equivalent_variant``).

Commands::

    python -m benchmarks.perf_families --check     # rebuild every pair and compare digests
    python -m benchmarks.perf_families --freeze    # rewrite the manifest (maintainers only)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from symq.circuit import Circuit

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "benchmarks" / "perf_families_manifest.json"
NAME = "symq-perf-families-v1"
PARTITIONS = ("development", "holdout")

# (family, partition, parameters). Holdout parameters never coincide with development ones.
SPECS: tuple[tuple[str, str, dict], ...] = (
    *(("gf2n-impl", "development", {"n": n}) for n in (3, 4, 6)),
    *(("gf2n-impl", "holdout", {"n": n}) for n in (5, 7)),
    *(("cuccaro-variant", "development", {"n": n, "seed": 11 + n}) for n in (4, 8, 12)),
    *(("cuccaro-variant", "holdout", {"n": n, "seed": 111 + n}) for n in (6, 10, 14)),
    *(("mcx-cascade", "development", {"width": w, "seed": 21 + w}) for w in (8, 16, 24)),
    *(("mcx-cascade", "holdout", {"width": w, "seed": 121 + w}) for w in (12, 20)),
    *(("random-variant", "development", {"width": w, "gates": g, "seed": s})
      for w, g, s in ((12, 60, 31), (20, 120, 32), (32, 200, 33))),
    *(("random-variant", "holdout", {"width": w, "gates": g, "seed": s})
      for w, g, s in ((16, 90, 131), (24, 150, 132))),
)
MUTATION_ATTEMPTS = 64


@dataclass(frozen=True)
class Pair:
    """One declared pair: its identity, both circuits and the expected outcome."""

    id: str
    family: str
    partition: str
    parameters: dict
    expected: str
    left: Circuit
    right: Circuit


def digest(circuit: Circuit) -> str:
    """SHA-256 of the canonical JSON form of a circuit."""
    text = json.dumps(circuit.to_dict(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def mcx_cascade(width: int) -> Circuit:
    """An ``width``-bit incrementer: one cascade of MCX gates of decreasing arity, then X(0)."""
    circuit = Circuit(width)
    for target in range(width - 1, 0, -1):
        circuit.mcx(*range(target), target)
    return circuit.x(0)


def _base(family: str, parameters: dict) -> tuple[Circuit, Circuit]:
    """The equivalent pair of a specification (before any mutation)."""
    from symq.generators import equivalent_variant, random_circuit
    from symq.generators.arithmetic import cuccaro_adder
    from symq.generators.gf2n import multiplier

    if family == "gf2n-impl":
        n = parameters["n"]
        return multiplier(n, "schoolbook"), multiplier(n, "karatsuba")
    rng = random.Random(parameters["seed"])
    if family == "cuccaro-variant":
        left = cuccaro_adder(parameters["n"])
    elif family == "mcx-cascade":
        left = mcx_cascade(parameters["width"])
    elif family == "random-variant":
        left = random_circuit(parameters["width"], parameters["gates"], rng, max_controls=3)
    else:
        raise ValueError(f"unknown family {family!r}")
    return left, equivalent_variant(left, rng, steps=4 * len(left.gates), max_controls=3)


def _seed(parameters: dict) -> int:
    return int(parameters.get("seed", parameters.get("n", 0)))


def _mutant(right: Circuit, parameters: dict, attempt: int) -> Circuit:
    from symq.generators import mutate

    rng = random.Random(1_000_003 * (attempt + 1) + _seed(parameters))
    return mutate(right, rng)[0]


def rare_controls(width: int) -> int:
    """Arity of the inserted rare-difference MCX: it changes about ``2**-k`` of the inputs."""
    return min(width - 1, max(6, width // 2))


def _rare_insert(right: Circuit, parameters: dict) -> tuple[dict, Circuit]:
    """Insert one wide MCX at a seeded position; the result always differs from ``right``.

    ``right`` is a bijection ``suffix . prefix``; the mutant is ``suffix . G . prefix`` with ``G``
    a non-identity permutation, so they differ exactly on the inputs whose state after
    ``prefix`` satisfies every control of ``G``.
    """
    rng = random.Random(2_000_029 + _seed(parameters))
    wires = rng.sample(range(right.width), rare_controls(right.width) + 1)
    position = rng.randrange(len(right.gates) + 1)
    spec = {"kind": "rare_mcx", "position": position, "qubits": wires}
    return spec, _apply_rare(right, spec)


def _apply_rare(right: Circuit, spec: dict) -> Circuit:
    gates = list(right.gates)
    mutant = Circuit(right.width, gates[:spec["position"]])
    mutant.mcx(*spec["qubits"])
    for gate in gates[spec["position"]:]:
        mutant.append(gate.name, *gate.qubits)
    return mutant


def rare_witness(right: Circuit, spec: dict, rng: random.Random) -> int:
    """An input on which the rare mutant of ``right`` differs (computed, then replayable)."""
    prefix = Circuit(right.width, list(right.gates)[:spec["position"]])
    state = rng.getrandbits(right.width)
    for wire in spec["qubits"][:-1]:
        state |= 1 << wire
    return prefix.inverse().run(state)


def _differs(left: Circuit, right: Circuit) -> bool | None:
    """Label a mutant: ``True`` (different), ``False`` (equivalent) or ``None`` (unknown).

    Used only when the manifest is frozen. Exhaustive up to 16 wires; above, a seeded concrete
    sample, then a bounded SAT miter, then a bounded native ZDD. A ``different`` label always
    rests on a concrete input where the two circuits disagree; an unknown label makes the caller
    try the next mutation instead of guessing.
    """
    if left.width <= 16:
        return not left.equivalent(right)
    sampler = random.Random(left.width * 7919 + len(right.gates))
    for _ in range(2048):
        value = sampler.getrandbits(left.width)
        if left.run(value) != right.run(value):
            return True
    from symq import Budget, check_equivalence
    from symq.resources import ResourceLimitExceeded
    from symq.sat import check_sat_equivalence

    verdict = check_sat_equivalence(left, right, budget=Budget(max_seconds=10.0))
    if verdict.outcome == "different":
        witness = verdict.witness
        if witness is not None and left.run(witness) != right.run(witness):
            return True
        return None  # a difference that does not replay is an engine fault, never a label
    if verdict.outcome == "equivalent":
        return False
    try:
        result = check_equivalence(left, right, backend="zdd-native",
                                   budget=Budget(max_seconds=10.0, max_nodes=2_000_000))
    except ResourceLimitExceeded:
        return None
    if result.equivalent:
        return False
    witness = result.witness
    if witness is not None and left.run(witness) != right.run(witness):
        return True
    return None


def _identifier(family: str, parameters: dict, mutation: dict | None) -> str:
    keys = "-".join(f"{k}{v}" for k, v in sorted(parameters.items()))
    suffix = {None: "equiv", "mutate": "mutant", "rare_mcx": "rare"}[
        None if mutation is None else mutation["kind"]]
    return f"{family}-{keys}-{suffix}"


def _build(entry: dict) -> Pair:
    left, right = _base(entry["family"], entry["parameters"])
    mutation = entry["mutation"]
    if mutation is not None and mutation["kind"] == "mutate":
        right = _mutant(right, entry["parameters"], mutation["attempt"])
    elif mutation is not None and mutation["kind"] == "rare_mcx":
        right = _apply_rare(right, mutation)
    elif mutation is not None:
        raise ValueError(f"unknown mutation {mutation!r}")
    return Pair(entry["id"], entry["family"], entry["partition"], dict(entry["parameters"]),
                entry["expected"], left, right)


def freeze() -> dict:
    """Recompute every pair, choose each mutant's attempt index, and return the manifest."""
    entries = []
    for family, partition, parameters in SPECS:
        left, right = _base(family, parameters)
        if left.width != right.width:
            raise AssertionError("generated pair widths differ")
        common = {"family": family, "partition": partition, "parameters": parameters,
                  "left_sha256": digest(left)}
        entries.append({**common, "expected": "equivalent", "mutation": None,
                        "right_sha256": digest(right)})
        for attempt in range(MUTATION_ATTEMPTS):
            candidate = _mutant(right, parameters, attempt)
            if candidate.width == left.width and _differs(left, candidate) is True:
                entries.append({**common, "expected": "different",
                                "mutation": {"kind": "mutate", "attempt": attempt},
                                "right_sha256": digest(candidate)})
                break
        else:
            raise AssertionError(f"no differing mutant for {family} {parameters}")
        spec, rare = _rare_insert(right, parameters)
        witness = rare_witness(right, spec, random.Random(_seed(parameters)))
        if left.run(witness) == rare.run(witness):
            raise AssertionError(f"rare mutant of {family} {parameters} does not differ")
        entries.append({**common, "expected": "different", "mutation": spec,
                        "right_sha256": digest(rare)})
    for entry in entries:
        entry["id"] = _identifier(entry["family"], entry["parameters"], entry["mutation"])
    ids = [entry["id"] for entry in entries]
    if len(set(ids)) != len(ids):
        raise AssertionError("duplicate pair identifiers")
    return {"name": NAME, "schema_version": 1,
            "policy": ("holdout pairs are frozen for later confirmatory runs and are not timed "
                       "while a lot is developed; development pairs may be explored freely"),
            "pairs": entries}


def load_manifest(path: Path = MANIFEST) -> dict:
    data = json.loads(path.read_text("utf-8"))
    if data.get("name") != NAME or data.get("schema_version") != 1:
        raise ValueError("unexpected performance family manifest")
    for entry in data["pairs"]:
        if entry["partition"] not in PARTITIONS or entry["expected"] not in (
                "equivalent", "different"):
            raise ValueError(f"invalid manifest entry {entry.get('id')!r}")
    return data


def pairs(partition: str = "development", *, verify: bool = True,
          manifest: dict | None = None) -> Iterator[Pair]:
    """Rebuild the pairs of one partition; ``verify`` checks both digests against the manifest."""
    if partition not in PARTITIONS:
        raise ValueError(f"partition must be one of {PARTITIONS}")
    data = load_manifest() if manifest is None else manifest
    for entry in data["pairs"]:
        if entry["partition"] != partition:
            continue
        pair = _build(entry)
        if verify and (digest(pair.left) != entry["left_sha256"]
                       or digest(pair.right) != entry["right_sha256"]):
            raise ValueError(f"{entry['id']}: generated circuits differ from the frozen digests")
        yield pair


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="rebuild and verify every digest")
    group.add_argument("--freeze", action="store_true", help="rewrite the manifest")
    args = parser.parse_args(argv)
    if args.freeze:
        MANIFEST.write_text(json.dumps(freeze(), indent=1, sort_keys=True) + "\n", "utf-8")
        print(f"wrote {MANIFEST.relative_to(ROOT)}")
        return 0
    data = load_manifest()
    counts = {partition: sum(1 for _ in pairs(partition, manifest=data))
              for partition in PARTITIONS}
    print(f"all digests match: {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
