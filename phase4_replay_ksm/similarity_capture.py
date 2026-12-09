#!/usr/bin/env python3
"""Replay a cohort with KSM OFF and dump every sandbox's private pages, for
similarity_analyze.py (what could KSM merge, and what is only similar?).

Two kinds of dump:
  time      every --every seconds of replay time, all live sandboxes together.
            New commands are held and running ones finish first. A sandbox's vCPU
            only runs during a command, so the copy is consistent. The replay clock
            stops meanwhile, so think times still hold.
  progress  each sandbox after 25/50/75/100 % of its own commands (paper Fig. 11).

Private page = present and anonymous in serve's pagemap, i.e. a copy-on-write copy:
exactly what M(t) counts and what ksmd may merge. Its offset in the mapping is the
guest-physical address, and also the offset of its original in snapshot/mem.
Dumps use a few GB of RAM while running, then go to the data disk:
  $DATA_DIR/pagedumps/<cohort>-r<rep>/{meta.json, <kind><label>_sb<k>_{gfn,pages}.npy}

  sudo -E $R2E_DIR/.venv/bin/python similarity_capture.py \\
       --template-dir $TEMPLATES_DIR/aiohttp/f0d74880deec --cohort ../traces/aiohttp/f0d74880deec/rollout

Ceiling check (saves nothing): run with KSM ON, freeze the replay at time T for
--check-secs, watch pages_sharing, then count identical pages in the same memory:
  ... --ksm-check 30        (KSM knobs: ksm_ctl.sh env, e.g. SMART_SCAN=0)
"""

import argparse
import glob
import json
import math
import os
import shutil
import sys
import threading
import time
import urllib.request
from contextlib import contextmanager

import numpy as np

from replay import KSM_ROOT, ksm_counters, read_kv, sh
from template_id import build_sha, template_id, trace_mismatches
from zbsandbox import ZerobootRuntime

PAGE = 4096
PROGRESS = (25, 50, 75, 100)


class Gate:
    """Commands enter(); hold() waits for running ones, keeps new ones out and
    stops the replay clock."""
    def __init__(self):
        self.c, self.active, self.held = threading.Condition(), 0, False
        self.t0, self.paused = time.time(), 0.0

    def now(self):
        return time.time() - self.t0 - self.paused

    @contextmanager
    def enter(self):
        with self.c:
            self.c.wait_for(lambda: not self.held)
            self.active += 1
        try:
            yield
        finally:
            with self.c:
                self.active -= 1
                self.c.notify_all()

    @contextmanager
    def hold(self):
        with self.c:
            t = time.time()
            self.held = True
            self.c.wait_for(lambda: self.active == 0)
        try:
            yield
        finally:
            with self.c:
                self.paused += time.time() - t
                self.held = False
                self.c.notify_all()


class Serve:
    def __init__(self, pid, mem_bytes):
        self.pid, self.bytes = pid, mem_bytes
        self.mem = os.open(f"/proc/{pid}/mem", os.O_RDONLY)
        self.pagemap = os.open(f"/proc/{pid}/pagemap", os.O_RDONLY)

    def guest_maps(self):
        out = set()
        for line in open(f"/proc/{self.pid}/maps"):
            f = line.split()
            lo, hi = (int(x, 16) for x in f[0].split("-"))
            if hi - lo == self.bytes and "memfd:" in line and f[1].endswith("p"):
                out.add(lo)
        return out

    def anon_kb(self):
        return read_kv(f"/proc/{self.pid}/smaps_rollup").get("Anonymous", 0)

    def dump(self, base):
        n = self.bytes // PAGE
        pm = np.frombuffer(os.pread(self.pagemap, n * 8, base // PAGE * 8), dtype=np.uint64)
        assert len(pm) == n, "short pagemap read"
        assert not (pm >> np.uint64(62) & np.uint64(1)).any(), "swapped-out guest pages"
        gfn = np.flatnonzero((pm >> np.uint64(63)).astype(bool) & ~(pm >> np.uint64(61) & np.uint64(1)).astype(bool))
        pages = np.empty((len(gfn), PAGE), np.uint8)
        view, done = memoryview(pages).cast("B"), 0
        if len(gfn):
            cut = np.flatnonzero(np.diff(gfn) != 1) + 1
            for s, e in zip(np.r_[0, cut], np.r_[cut, len(gfn)]):
                want = int(e - s) * PAGE
                got = os.preadv(self.mem, [view[int(s) * PAGE:int(e) * PAGE]], base + int(gfn[s]) * PAGE)
                assert got == want, "short memory read"
                done += got
        return gfn.astype(np.uint32), pages


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template-dir", required=True)
    ap.add_argument("--cohort", required=True)
    ap.add_argument("--rep", type=int, default=0)
    ap.add_argument("--every", type=float, default=5.0)
    ap.add_argument("--numa-node", default="0")
    ap.add_argument("--ksm-check", type=float, metavar="T")
    ap.add_argument("--check-secs", type=int, default=30)
    a = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run as root")
    T = os.path.abspath(a.template_dir)
    man_path = os.path.join(T, "manifest.json")
    man = json.load(open(man_path))
    traces = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(a.cohort, "*.json")))]
    if not traces or any(trace_mismatches(t["meta"], man) for t in traces):
        sys.exit("no traces, or traces not recorded for this template")
    cohort = traces[0]["meta"]["cohort"]
    out = os.path.join(os.environ.get("DATA_DIR", "/mnt/data"), "pagedumps", f"{cohort}-r{a.rep}")

    serve_sh = os.path.join(KSM_ROOT, "phase1_zeroboot_cow", "30_serve.sh")
    ksm_ctl = os.path.join(KSM_ROOT, "tools", "ksm_ctl.sh")
    senv = {"WORKDIR": T, "NUMA_NODE": a.numa_node}
    sh("bash", serve_sh, "stop", env=senv)
    time.sleep(1)
    sh("bash", ksm_ctl, "off" if a.ksm_check is None else "on")
    sh("bash", serve_sh, env={**senv, "BACKGROUND": "1", "ZEROBOOT_KSM_MERGEABLE": "1"})
    try:
        for _ in range(600):
            try:
                urllib.request.urlopen("http://127.0.0.1:8080/v1/health", timeout=2)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        srv = Serve(int(open(os.path.join(T, "serve.pid")).read()), os.path.getsize(os.path.join(T, "snapshot", "mem")))
        anon0 = srv.anon_kb()
        dumps, checks, live, errors, match = {}, [], {}, [], [0, 0]
        create, finished = threading.Lock(), threading.Event()
        gate = Gate()

        def worker(i, tr):
            steps = tr["replay"]
            at = {math.ceil(len(steps) * p / 100): p for p in PROGRESS}
            rt = None
            try:
                with gate.enter(), create:
                    before = srv.guest_maps()
                    rt = ZerobootRuntime(seed=10_000 + i)
                    new = srv.guest_maps() - before
                    assert len(new) == 1, f"expected 1 new guest mapping, got {len(new)}"
                    live[i] = new.pop()
                prev = gate.now()
                for n, s in enumerate(steps, 1):
                    while (d := prev + s["think_time_ms_before"] / 1000 - gate.now()) > 0:
                        time.sleep(d)
                    with gate.enter():
                        _, c = rt.run(s["code"], timeout=s["timeout"], args=s["args"] or "", workdir=s["workdir"])
                        prev = gate.now()
                        match[0] += c == s["rec_error_code"]
                        match[1] += 1
                        if n in at:
                            dumps["progress", at[n], i] = srv.dump(live[i])
            except Exception as e:  # noqa: BLE001
                errors.append(f"sandbox {i}: {e!r}")
            finally:
                with gate.enter(), create:      # create lock: an unmap must not race a maps diff
                    live.pop(i, None)
                    if rt:
                        rt.close()

        def check():
            from similarity_analyze import content_hashes, freed
            while (d := a.ksm_check - gate.now()) > 0:
                time.sleep(d)
            with gate.hold():
                trail = []
                for _ in range(a.check_secs + 1):
                    c = ksm_counters()
                    trail.append((c["pages_sharing"], c["full_scans"]))
                    time.sleep(1)
                h = [content_hashes(srv.dump(b)[1]) for b in live.values()]
                last = ksm_counters()
            h = np.concatenate(h)
            print(f"KSM check at t={a.ksm_check:g}s, {len(live)} sandboxes, {len(h)*4/1024:.1f} MiB private, "
                  f"smart_scan={json.loads(sh('bash', ksm_ctl, 'status').stdout)['smart_scan']}")
            for i in (0, 1, 2, 5, 10, 20, a.check_secs):
                if i < len(trail):
                    print(f"  frozen {i:3}s: merged {100*trail[i][0]/len(h):5.2f} % ({trail[i][1]-trail[0][1]} scans)")
            print(f"  identical pages counted in the same memory: {100*freed(h)/len(h):.2f} %; KSM: {100*last['pages_sharing']/len(h):.2f} %")

        def snapshots():
            if a.ksm_check is not None:
                return check()
            k = 1
            while not finished.is_set():
                d = k * a.every - gate.now()
                if d > 0:
                    finished.wait(min(d, 0.2))
                    continue
                with gate.hold():
                    t, pages = k * a.every, 0
                    for i, base in sorted(live.items()):
                        dumps["time", t, i] = srv.dump(base)
                        pages += len(dumps["time", t, i][0])
                    checks.append({"t": t, "live": len(live), "dumped_MiB": pages * 4 / 1024,
                                   "smaps_private_MiB": (srv.anon_kb() - anon0) / 1024})
                k += 1

        ws = [threading.Thread(target=worker, args=x) for x in enumerate(traces)]
        sn = threading.Thread(target=snapshots)
        [w.start() for w in ws]
        sn.start()
        [w.join() for w in ws]
        wall = gate.now()
        finished.set()
        sn.join()
    finally:
        sh("bash", serve_sh, "stop", env=senv)
        sh("bash", ksm_ctl, "off")

    if a.ksm_check is not None:
        return print(f"  exit codes {match[0]}/{match[1]}, errors {errors}")
    print(f"{cohort} rep {a.rep}: replay {wall:.1f}s (+{gate.paused:.1f}s held), exit codes {match[0]}/{match[1]}, errors {errors}")
    for c in checks:
        print(f"  t={c['t']:5.0f}s live={c['live']:2} dumped {c['dumped_MiB']:7.1f} MiB, smaps {c['smaps_private_MiB']:7.1f} MiB")
    if errors:
        sys.exit("replay errors: nothing saved")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    for (kind, label, i), (gfn, pages) in dumps.items():
        stem = os.path.join(out, f"{kind}{label:g}_sb{i:02d}")
        np.save(stem + "_gfn.npy", gfn)
        np.save(stem + "_pages.npy", pages)
    json.dump({"cohort": cohort, "rep": a.rep, "template": T, "template_id": template_id(man),
               "template_build_sha": build_sha(man_path), "n": len(traces), "wall_s": round(wall, 2),
               "held_s": round(gate.paused, 2), "code_match": match, "checks": checks,
               "dumps": [[k, l, i] for k, l, i in dumps]}, open(os.path.join(out, "meta.json"), "w"), indent=1)
    print(f"saved {sum(p.nbytes for _, p in dumps.values())/2**30:.1f} GiB to {out}")


if __name__ == "__main__":
    main()
