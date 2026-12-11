#!/usr/bin/env bash
# The Phase 4 matrix over all recorded repos: KSM off, kernel default rate and best rate, smart_scan off. ~6 h.
# aiohttp already has these runs (sweep "smartoff"). Every repo gets rep 0 before any gets rep 1.
# A failed or hung replay skips the rest of that repo's round; a last pass retries. Safe to re-run.
#   sudo systemd-run --unit=ksm-repos --setenv=SUDO_USER=$USER --setenv=HOME=$HOME bash $PWD/run_repos.sh
# Results: results/*-repos@*.json, report in results/repos.md, log in /mnt/data/work/repos.log
set -uo pipefail
cd "$(dirname "$0")"
source ../env.sh
: "${ROUNDS:=3}" "${ONLY:=}"
export SWEEP=repos SETTINGS="${SETTINGS:-100x20 10000x20}" SMART_SCAN=0
[ "$(id -u)" = 0 ] || { echo "run with sudo -E"; exit 1; }
mkdir -p "$DATA_DIR/work"
exec > >(tee -a "$DATA_DIR/work/repos.log") 2>&1
echo "=== $(date -u +%FT%TZ) start"
for n in $(seq 1 "$ROUNDS") "$ROUNDS"; do
    for d in ../traces/*/*/; do
        task="${d#../traces/}"; task="${task%/}"; repo="${task%%/*}"
        [ "$repo" != aiohttp ] || continue
        [ -z "$ONLY" ] || [[ " $ONLY " == *" $repo "* ]] || continue
        echo "=== $(date -u +%H:%M:%S) reps 0-$((n - 1))  $task"
        REPS=$n bash run_sweep.sh "$TEMPLATES_DIR/$task" "$PWD/${d%/}" || echo "FAILED $task (exit $?)"
    done
done
# Say plainly if anything is missing: 2 cohorts x (KSM off + settings) x rounds per repo.
want=$((2 * (1 + $(wc -w <<<"$SETTINGS")) * ROUNDS)); missing=0
for d in ../traces/*/*/; do
    task="${d#../traces/}"; task="${task%/}"; repo="${task%%/*}"
    [ "$repo" != aiohttp ] || continue
    [ -z "$ONLY" ] || [[ " $ONLY " == *" $repo "* ]] || continue
    have=$(ls results/"${task/\//-}"-*-repos@*.json 2>/dev/null | wc -l)
    echo "$task: $have of $want runs"; [ "$have" -ge "$want" ] || missing=1
done
"$R2E_DIR/.venv/bin/python" repos_report.py
chown "$REAL_USER:" results/repos.md
[ $missing = 0 ] && echo "=== $(date -u +%FT%TZ) finished, all runs present" || echo "=== $(date -u +%FT%TZ) ended, RUNS MISSING (see above)"
