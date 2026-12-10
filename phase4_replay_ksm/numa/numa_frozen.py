#!/usr/bin/env python3
"""What does page PLACEMENT cost a sandbox, with ksmd out of the picture?

The 16 Rollout sandboxes are brought to the end of their traces (commands only, no think
time) and stay alive. Then, in rotating order, the SAME sandboxes are put in each state:
  private   nothing merged          across0  merged, one copy per node
  across1   merged, one copy for the machine
Before each state everything is unmerged and moved back to its own node.
After merging ksmd is stopped (pages stay merged), and each sandbox in turn runs:
  pytest    the task's own test file (twice: "first" pays re-faults and copy-backs after merging)
  git       a history search
With --blob-mib a second part follows: every sandbox writes the same file to its RAM, and the
read speed of that file is measured in the guest. Worst case: hot data that is entirely merged.

  sudo -E $R2E_DIR/.venv/bin/python numa_frozen.py --template-dir $T --cohort <rollout traces> \\
       --layout split --rounds 6 --blob-mib 64
Layouts with one state only (--states private) give the cost of a remote template (split-rt)
and of everything remote (allremote). Writes results/frozen-<layout>.json.
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import threading
import time

from numalib import HERE, Host, K, ksm_counters, ksm_on
from template_id import template_id, trace_mismatches
from zbsandbox import ZerobootRuntime

CMDS = [("pytest", "execute_bash --cmd 'cd /testbed && python -m pytest tests/test_urldispatch.py -q 2>&1 | tail -3'"),
        ("git", "execute_bash --cmd 'cd /testbed && git log --all --oneline -S \"separated by dot\" -- aiohttp/web_urldispatcher.py | head -5'")]
BLOB = "/tmp/zb-blob"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template-dir", required=True)
    ap.add_argument("--cohort", required=True)
    ap.add_argument("--layout", default="split")
    ap.add_argument("--states", default="private,across0,across1")
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--blob-mib", type=int, default=0)
    a = ap.parse_args()
    T = os.path.abspath(a.template_dir)
    man = json.load(open(os.path.join(T, "manifest.json")))
    traces = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(a.cohort, "*.json")))]
    if not traces or any(trace_mismatches(t["meta"], man) for t in traces):
        sys.exit("no traces, or traces not recorded for this template")
    states, rows, info = a.states.split(","), [], []
    tool = os.path.join(T, "guest_mem")
    subprocess.run(["musl-gcc", "-static", "-O2", "-march=x86-64", "-o", tool, os.path.join(HERE, "guest_mem.c")], check=True)

    with Host(T, a.layout) as h:
        rts = [ZerobootRuntime(seed=10_000 + i, base=h.serve(i).base) for i in range(len(traces))]

        def everywhere(f):
            errs = []

            def g(i):
                try:
                    f(i)
                except Exception as e:  # noqa: BLE001
                    errs.append(repr(e))
            ws = [threading.Thread(target=g, args=(i,)) for i in range(len(rts))]
            [w.start() for w in ws]
            [w.join() for w in ws]
            if errs:
                sys.exit(f"sandbox errors: {errs}")

        def warm(i):
            for s in traces[i]["replay"]:
                rts[i].run(s["code"], timeout=s["timeout"], args=s["args"] or "", workdir=s["workdir"])
        everywhere(warm)

        def enter(state, part, rnd):
            open(K + "run", "w").write("2")                     # unmerge
            h.pages_home()
            if state != "private":
                ksm_on(int(state[-1]))
                s0, last = ksm_counters()["full_scans"], -1
                for _ in range(120):
                    time.sleep(1)
                    c = ksm_counters()
                    if c["full_scans"] >= s0 + 3 and c["pages_sharing"] == last:
                        break
                    last = c["pages_sharing"]
            open(K + "run", "w").write("0")
            info.append({"state": state, "part": part, "round": rnd, "private_MiB": round(h.private_kb() / 1024, 1),
                         "saved_MiB": round(ksm_counters()["pages_sharing"] / 256, 1), **h.placement()})
            x = info[-1]
            print(f"{time.strftime('%H:%M:%S')} {part} r{rnd} {state}: private {x['private_MiB']} MiB, saved {x['saved_MiB']} MiB, "
                  f"merged copies by node {x['merged_copies']}", flush=True)

        def part(name, jobs):
            for rnd in range(a.rounds):
                for k in range(len(states)):
                    state = states[(k + rnd) % len(states)]
                    enter(state, name, rnd)
                    for label, run in jobs:
                        for i, rt in enumerate(rts):
                            rows.append({"state": state, "job": label, "round": rnd, "sandbox": i, "node": h.serve(i).node, **run(rt)})

        def timed(cmd):
            def run(rt):
                t = time.time()
                r = rt.sandbox.exec(f"timeout 120 {cmd}", cwd="/testbed")
                return {"ms": r["exec_ms"], "client_ms": round((time.time() - t) * 1000, 2), "rc": r["exit_code"]}
            return run
        part("commands", [(f"{n}-{w}", timed(c)) for w in ("first", "second") for n, c in CMDS])

        if a.blob_mib:
            data = open(tool, "rb").read()

            def blob(i):
                rts[i].sandbox.put("/tmp/guest_mem", data, 0o755)
                r = rts[i].sandbox.exec(f"/tmp/guest_mem make {BLOB} {a.blob_mib}")
                assert r["exit_code"] == 0, r
            everywhere(blob)

            def read(rt):
                r = rt.sandbox.exec(f"/tmp/guest_mem read {BLOB}")
                return {**json.loads(r["output"]), "rc": r["exit_code"]}

            def read_all(label, rnd, state):
                out = [None] * len(rts)
                everywhere(lambda i: out.__setitem__(i, read(rts[i])))
                for i, o in enumerate(out):
                    rows.append({"state": state, "job": label, "round": rnd, "sandbox": i, "node": h.serve(i).node, **o})
            for rnd in range(a.rounds):
                for k in range(len(states)):
                    state = states[(k + rnd) % len(states)]
                    enter(state, "blob", rnd)
                    for i, rt in enumerate(rts):
                        rows.append({"state": state, "job": "blob-solo", "round": rnd, "sandbox": i, "node": h.serve(i).node, **read(rt)})
                    read_all("blob-all", rnd, state)
        for rt in rts:
            rt.close()
        mib = h.template_mib
    os.remove(tool)
    out = os.path.join(HERE, "results", f"frozen-{a.layout}.json")
    json.dump({"layout": a.layout, "template_id": template_id(man), "template_MiB_by_node": mib, "blob_mib": a.blob_mib,
               "rows": rows, "states": info}, open(out, "w"))
    print("wrote", out, "nonzero exits:", sum(r["rc"] != 0 for r in rows))


if __name__ == "__main__":
    main()
