#!/usr/bin/env bash
# Run one selftest N times, JOBS at a time, optionally under stress-ng CPU load.
# Usage: tests/soak.sh TEST N [JOBS] [STRESS_CPUS]
# Prints the failure count and keeps each failing run's output in $SOAK_OUT.
set -uo pipefail
TEST=${1:?test file}; N=${2:?iterations}; JOBS=${3:-4}; STRESS=${4:-0}
OUT=${SOAK_OUT:-$(mktemp -d "${TMPDIR:-/tmp}/sa-soak.XXXX")}
mkdir -p "$OUT"
spid=
if (( STRESS > 0 )); then
    command -v stress-ng >/dev/null || { echo "stress-ng not installed" >&2; exit 2; }
    stress-ng --cpu "$STRESS" --timeout 0 >/dev/null 2>&1 &
    spid=$!
    trap '[[ -n $spid ]] && kill $spid 2>/dev/null' EXIT
fi
start=$SECONDS
seq 1 "$N" | xargs -P "$JOBS" -I{} bash -c '
    log="$0/run-{}.log"
    timeout 300 python3 "$1" >"$log" 2>&1
    rc=$?
    if (( rc == 0 )); then rm -f "$log"; else echo "run {} rc=$rc"; fi
' "$OUT" "$TEST"
fails=$(find "$OUT" -name 'run-*.log' | wc -l)
echo "SOAK $(basename "$TEST"): $fails/$N failed in $((SECONDS-start))s (jobs=$JOBS stress=$STRESS) logs=$OUT"
(( fails == 0 ))
