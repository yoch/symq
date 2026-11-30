#!/usr/bin/env bash
# Z1 paired measurement: A/B (base vs head) and A/A (base vs base) in every round, arms rotated.
# Usage: z1_rounds.sh HEAD_TREE BASE_TREE OUT ROUNDS REPETITIONS SPLIT...
set -euo pipefail
WT=$1; BASE=$2; OUT=$3; ROUNDS=$4; REPS=$5; shift 5; SPLITS=("$@")
arms=(base head aa)
for r in $(seq 1 "$ROUNDS"); do
  mkdir -p "$OUT/r$r/ab" "$OUT/r$r/aa"
  k=$(( (r - 1) % 3 ))
  order=("${arms[@]:k}" "${arms[@]:0:k}")
  for arm in "${order[@]}"; do
    case $arm in
      base) src=$BASE/src; dir=$OUT/r$r/ab; side=base ;;
      head) src=$WT/src;   dir=$OUT/r$r/ab; side=head ;;
      aa)   src=$BASE/src; dir=$OUT/r$r/aa; side=head ;;
    esac
    for split in "${SPLITS[@]}"; do
      echo "round $r arm $arm split $split" >&2
      (cd "$WT" && PYTHONPATH=$src python -m benchmarks.quick --split "$split" \
         --backends zdd-native --repetitions "$REPS" --output "$dir/$split-$side.json" >/dev/null)
    done
  done
  for split in "${SPLITS[@]}"; do
    cp "$OUT/r$r/ab/$split-base.json" "$OUT/r$r/aa/$split-base.json"
  done
done
