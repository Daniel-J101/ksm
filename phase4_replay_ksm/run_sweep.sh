#!/usr/bin/env bash
# KSM scan-rate sweep for one task: REPS x {rollout, gaf} x {KSM off, each setting}.
# One KSM-off baseline per rep is shared by all settings (scan knobs don't matter
# when ksmd is off). Odd reps run in reverse order, so slow drift doesn't favour
# one end of the sweep.
#
#   sudo -E bash run_sweep.sh $TEMPLATES_DIR/aiohttp/f0d74880deec ../traces/aiohttp/f0d74880deec
#   sudo -E REPS=1 COHORTS=gaf SETTINGS="100x20 10000x20" SWEEP=try bash run_sweep.sh ...
#
# SETTINGS = <pages_to_scan>x<sleep_millisecs>. Result tags: <SWEEP>@nocomp, <SWEEP>@100x20, ...
# Other knobs come from the environment (default SMART_SCAN=0); use one SWEEP name per value.
# Existing sweeps: scanrate = SMART_SCAN=1, smartoff = SMART_SCAN=0.
# Safe to re-run: finished runs of the same SWEEP are skipped. ~95 s per run.
# Then: $R2E_DIR/.venv/bin/python sweep_report.py --sweep <SWEEP>
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
T="${1:?template dir}"; TR="${2:?traces dir (contains rollout/ gaf/)}"
: "${REPS:=3}" "${COHORTS:=rollout gaf}" "${SWEEP:=scanrate}"
: "${SETTINGS:=100x200 100x20 300x20 1000x20 3000x20 10000x20}"
[ "$(id -u)" = 0 ] || { echo "run with sudo -E"; exit 1; }
TR="$(cd "$TR" && pwd)"; TASK="$(basename "$(dirname "$TR")")-$(basename "$TR")"      # <repo>-<commit12>, as in result names
cleanup() {     # also on failure or Ctrl-C: leave no server, KSM off, files owned by the user
    WORKDIR="$T" bash "$HERE/../phase1_zeroboot_cow/30_serve.sh" stop || true
    bash "$HERE/../tools/ksm_ctl.sh" off || true
    [ -z "${SUDO_USER:-}" ] || chown -R "$SUDO_USER:" "$HERE/results"
}
trap cleanup EXIT

for rep in $(seq 0 $((REPS - 1))); do
    order="nocomp $SETTINGS"
    [ $((rep % 2)) = 0 ] || order="$(tr ' ' '\n' <<<"$order" | tac | tr '\n' ' ')"
    for c in $COHORTS; do
        for s in $order; do
            tag="$SWEEP@$s"; cfg=ksm; [ "$s" != nocomp ] || cfg=nocomp
            if compgen -G "$HERE/results/$TASK-$c-$cfg-$tag-r$rep-*.json" >/dev/null; then
                echo "=== rep $rep  $c  $s  already done"; continue
            fi
            echo "=== rep $rep  $c  $s  ($(date -u +%H:%M:%S))"
            if [ "$cfg" = ksm ]; then export PAGES_TO_SCAN="${s%x*}" SLEEP_MILLISECS="${s#*x}"; fi
            timeout -k 30 "${LIMIT:-900}" python3 "$HERE/replay.py" --template-dir "$T" --cohort "$TR/$c" --config "$cfg" --rep "$rep" \
                --tag "$tag" | grep -E '^\{|^wrote'
        done
    done
done
