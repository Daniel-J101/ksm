#!/usr/bin/env python3
"""Replay one cohort in a NUMA layout (see numalib.py), with KSM off or on.

  sudo -E $R2E_DIR/.venv/bin/python numa_replay.py --template-dir $T --cohort ../../traces/aiohttp/f0d74880deec/rollout \\
       --layout split --ksm across1 [--ksmd-node 0] --rep 0
KSM settings: ksm_ctl.sh defaults (10000 pages / 20 ms, smart_scan off). Writes results/replay-*.json.
"""
import argparse
import glob
import json
import os
import sys
import threading
import time

from numalib import HERE, Host, KSM_CTL, ksm_counters, ksm_on, ksmd_cpu, ksmd_cpu_s, ksmd_pin, sh, vmstat
from replay import replay_one
from template_id import template_id, trace_mismatches


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template-dir", required=True)
    ap.add_argument("--cohort", required=True)
    ap.add_argument("--layout", required=True)
    ap.add_argument("--ksm", choices=("off", "across0", "across1"), required=True)
    ap.add_argument("--ksmd-node", type=int)
    ap.add_argument("--rep", type=int, default=0)
    a = ap.parse_args()
    T = os.path.abspath(a.template_dir)
    man = json.load(open(os.path.join(T, "manifest.json")))
    traces = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(a.cohort, "*.json")))]
    if not traces or any(trace_mismatches(t["meta"], man) for t in traces):
        sys.exit("no traces, or traces not recorded for this template")
    cohort = traces[0]["meta"]["cohort"]
    config = f"{a.layout}:{a.ksm}" + ("" if a.ksmd_node is None else f":ksmd{a.ksmd_node}")

    with Host(T, a.layout) as h:
        knobs = None
        if a.ksm != "off":
            ksmd_pin(a.ksmd_node)
            knobs = ksm_on(int(a.ksm[-1]))
        series, places, stop, t0 = [], [], threading.Event(), time.time()
        c0, v0 = ksmd_cpu_s(), vmstat()

        def sampler():
            k = 0
            while not stop.is_set():
                c = ksm_counters()
                p = h.private_kb()
                series.append({"t": round(time.time() - t0, 2), "private_kB": p, "ksm_saved_kB": c["pages_sharing"] * 4,
                               "M_kB": p - c["pages_sharing"] * 4, "full_scans": c["full_scans"], "ksmd_cpu": ksmd_cpu()})
                if k % 5 == 4:
                    places.append({"t": round(time.time() - t0, 2), **h.placement(),
                                   "threads": [s.threads_by_node() for s in h.serves]})
                k += 1
                stop.wait(max(0, t0 + k - time.time()))
        th = threading.Thread(target=sampler)
        th.start()
        res = {}
        ws = [threading.Thread(target=replay_one, args=(tr, i, t0, res), kwargs={"base": h.serve(i).base})
              for i, tr in enumerate(traces)]
        [w.start() for w in ws]
        [w.join() for w in ws]
        wall = time.time() - t0
        stop.set()
        th.join()
        c1, v1 = ksmd_cpu_s(), vmstat()
        template_mib = h.template_mib

    live = [s for s in series if s["t"] <= wall]

    def avg(k):
        return round(sum(s[k] for s in live) / len(live) / 1024, 2)
    summary = {"cohort": cohort, "config": config, "layout": a.layout, "ksm": a.ksm, "rep": a.rep, "wall_s": round(wall, 2),
               "M_avg_MiB": avg("M_kB"), "private_avg_MiB": avg("private_kB"), "ksm_saved_avg_MiB": avg("ksm_saved_kB"),
               "ksmd_cpu_s": round(c1 - c0, 2), "template_MiB_by_node": template_mib,
               "cmds": sum(r["n_cmds"] for r in res.values()), "code_match": sum(r["code_match"] for r in res.values()),
               "errors": [r["error"] for r in res.values() if r.get("error")],
               "vmstat": {k: v1[k] - v0[k] for k in v0}}
    print(json.dumps(summary), flush=True)
    for r in res.values():
        r.pop("sha_mismatches", None)
    json.dump({"summary": summary, "template_id": template_id(man), "ksm_status": knobs, "uname": os.uname().release,
               "trajectories": res, "series": series, "placement": places},
              open(os.path.join(HERE, "results", f"replay-{cohort}-{config.replace(':', '-')}-r{a.rep}.json"), "w"))


if __name__ == "__main__":
    main()
