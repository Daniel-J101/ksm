#!/usr/bin/env python3
"""Record Rollout (16) + GAF (4) for every built template, one cohort at a time.

  sudo -E $R2E_DIR/.venv/bin/python record_all.py --total-usd 6 [--cohort-usd 1] [--repos pandas,numpy]

Runs record.py per cohort, so trajectories that already exist are skipped and it is safe
to re-run. Before each cohort it stops if the total is used up. Spend = the larger of the
DeepSeek balance drop (exact, but updates late) and the token-based estimates of the traces
recorded by this run. Within a cohort all trajectories start together, so a cap can
be overshot by what is already in flight. Stops if a cohort leaves more than 1/4 of its trajectories
unrecorded (something is wrong; don't keep paying for it).
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time

import record

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.environ.get("TEMPLATES_DIR", "/mnt/data/templates")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--total-usd", type=float, required=True)
    ap.add_argument("--cohort-usd", type=float, default=1.0)
    ap.add_argument("--repos", default="", help="comma list; default: every template")
    a = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run as root (sudo -E ...)")
    key = record.load_key()
    b0, t0 = record.balance_usd(key), time.time()

    def traces(d):
        return glob.glob(os.path.join(d, "*.json"))

    def spent():
        est = sum(json.load(open(f))["result"]["cost_usd_est"]
                  for f in traces(os.path.join(record.KSM, "traces", "*", "*", "*")) if os.path.getmtime(f) >= t0)
        return max(est, b0 - record.balance_usd(key))

    want = set(filter(None, a.repos.split(",")))
    # template builder writes "mem_mib" last, so its presence means the build finished
    mans = [m for m in sorted(glob.glob(os.path.join(TEMPLATES, "*", "*", "manifest.json")))
            if "mem_mib" in json.load(open(m))]
    ts = [os.path.dirname(m) for m in mans if not want or m.split(os.sep)[-3] in want]
    missing = want - {t.split(os.sep)[-2] for t in ts}
    if missing:
        sys.exit(f"no finished template for: {sorted(missing)}")
    print(f"start balance ${b0:.2f}; {len(ts)} templates: {[t.split(os.sep)[-2] for t in ts]}", flush=True)
    for t in ts:
        repo, commit = t.split(os.sep)[-2:]
        for mode, n in (("rollout", 16), ("gaf", 4)):
            out = os.path.join(record.KSM, "traces", repo, commit, mode)
            if len(traces(out)) >= n:
                print(f"=== {repo} {mode}: already recorded", flush=True)
                continue
            s = spent()
            if s >= a.total_usd:
                sys.exit(f"STOP: total ${s:.2f} reached ${a.total_usd}")
            print(f"=== {repo} {mode}  ({time.strftime('%H:%M:%S', time.gmtime())}, spent ${s:.2f})", flush=True)
            r = subprocess.run([sys.executable, os.path.join(HERE, "record.py"), "--template-dir", t, "--mode", mode,
                                "--n", str(n), "--parallel", str(n),
                                "--budget-usd", f"{min(a.cohort_usd, a.total_usd - s):.3f}"])
            got = len(traces(out))
            if r.returncode or got < 0.75 * n:
                sys.exit(f"STOP: {repo} {mode}: recorded {got}/{n} (rc={r.returncode}); see $DATA_DIR/traces/{repo}/")
    print(f"ALL DONE; spent about ${spent():.2f}")


if __name__ == "__main__":
    main()
