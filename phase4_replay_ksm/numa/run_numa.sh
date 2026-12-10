#!/usr/bin/env bash
# All NUMA experiments for one task (~2.5 h on a 2-socket E5-2683 v3). Safe to re-run: finished parts are skipped.
#   sudo -E bash run_numa.sh $TEMPLATES_DIR/aiohttp/f0d74880deec ../../traces/aiohttp/f0d74880deec
# Parts (PARTS="bench frozen replay"): host microbenchmark, frozen-ksmd sandboxes, trace replay by layout.
# Then: $R2E_DIR/.venv/bin/python numa_report.py
set -euo pipefail
cd "$(dirname "$0")"
source ../../env.sh
T="${1:?template dir}"; TR="${2:?traces dir (contains rollout/ gaf/)}"
: "${REPS:=3}" "${PARTS:=bench frozen replay}"
PY="$R2E_DIR/.venv/bin/python"
[ "$(id -u)" = 0 ] || { echo "run with sudo -E"; exit 1; }
SMART="$(cat /sys/kernel/mm/ksm/smart_scan)"
cleanup() {
    bash ../../tools/ksm_ctl.sh off || true
    echo "$SMART" > /sys/kernel/mm/ksm/smart_scan
    [ -z "${SUDO_USER:-}" ] || chown -R "$SUDO_USER:" results
}
trap cleanup EXIT
mkdir -p results

if [[ " $PARTS " == *" bench "* ]] && [ ! -s results/numa_bench.jsonl ]; then
    B="$(mktemp)"; gcc -O2 -o "$B" numa_bench.c -lpthread
    for n in 1 8; do for m in 2 4 16 64 256; do "$B" $m $n 3; done; done > results/numa_bench.tmp
    mv results/numa_bench.tmp results/numa_bench.jsonl; rm -f "$B"
fi
if [[ " $PARTS " == *" frozen "* ]]; then
    [ -s results/frozen-split.json ] || $PY numa_frozen.py --template-dir "$T" --cohort "$TR/rollout" --layout split --rounds 6 --blob-mib 64
    for l in one split-rt allremote; do
        [ -s results/frozen-$l.json ] || $PY numa_frozen.py --template-dir "$T" --cohort "$TR/rollout" --layout $l --states private --rounds 6
    done
fi
if [[ " $PARTS " == *" replay "* ]]; then
    for rep in $(seq 0 $((REPS - 1))); do
        for c in rollout gaf; do
            runs="one:off one:across1:0 one:across1:1 split:off split:across1 split:across0"
            [ $c = gaf ] || runs="$runs split-rt:off split-rt:across1 allremote:off auto:off auto:across1 two:off two:across1"
            [ $((rep % 2)) = 0 ] || runs="$(tr ' ' '\n' <<<"$runs" | tac | tr '\n' ' ')"
            for r in $runs; do
                IFS=: read -r layout ksm kn <<<"$r"
                compgen -G "results/replay-*-$c-$layout-$ksm${kn:+-ksmd$kn}-r$rep.json" >/dev/null && continue
                echo "=== $(date -u +%H:%M:%S) rep $rep $c $r"
                $PY numa_replay.py --template-dir "$T" --cohort "$TR/$c" --layout "$layout" --ksm "$ksm" ${kn:+--ksmd-node "$kn"} --rep "$rep"
            done
        done
    done
fi
