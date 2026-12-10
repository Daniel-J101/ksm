#!/usr/bin/env bash
# Before the long per-repo matrix: replay every recorded cohort once with KSM off and compare exit codes with the
# recording. One failed or hung replay does not stop the others. Safe to re-run: finished cohorts are skipped.
#   sudo -E bash check_repos.sh            # all repos except the pilot (aiohttp); ~40 min
# Detached from the terminal:
#   sudo systemd-run --unit=ksm-check --setenv=SUDO_USER=$USER --setenv=HOME=$HOME bash $PWD/check_repos.sh
# Results: results/*-nocomp-exitcheck-r0-*.json, report in results/exitcheck.md, log in /mnt/data/work/exitcheck.log
set -uo pipefail
cd "$(dirname "$0")"
source ../env.sh
: "${TAG:=exitcheck}" "${LIMIT:=900}"
[ "$(id -u)" = 0 ] || { echo "run with sudo -E"; exit 1; }
mkdir -p "$DATA_DIR/work"
exec > >(tee -a "$DATA_DIR/work/$TAG.log") 2>&1
T=""
finish() {
    [ -z "$T" ] || WORKDIR="$T" bash ../phase1_zeroboot_cow/30_serve.sh stop
    bash ../tools/ksm_ctl.sh off
    "$R2E_DIR/.venv/bin/python" check_report.py --tag "$TAG"
    chown "$REAL_USER:" results/*"$TAG"*
    echo "=== $(date -u +%FT%TZ) finished"
}
trap finish EXIT
echo "=== $(date -u +%FT%TZ) start"
for d in ../traces/*/*/; do
    task="${d#../traces/}"; task="${task%/}"
    [ "${task%%/*}" != aiohttp ] || continue
    T="$TEMPLATES_DIR/$task"
    for c in rollout gaf; do
        compgen -G "results/${task/\//-}-$c-nocomp-$TAG-r0-*.json" >/dev/null && continue
        echo "=== $(date -u +%H:%M:%S) $task $c"
        timeout -k 30 "$LIMIT" python3 replay.py --template-dir "$T" --cohort "$d$c" --config nocomp --rep 0 --tag "$TAG" \
            || echo "FAILED $task $c (exit $?)"
        WORKDIR="$T" bash ../phase1_zeroboot_cow/30_serve.sh stop >/dev/null      # in case the replay died
        sleep 3
    done
done
