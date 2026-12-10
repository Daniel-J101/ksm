"""Shared by the NUMA experiments: start serves in a layout, see which node every page is on.

Layouts (two serve processes = two KVM hosts; even sandboxes on the first, odd on the second):
  one         all sandboxes on node 0, memory on node 0 (every earlier run in this repo)
  split       half per node; each node has its own template copy and its own private pages
  split-rt    half per node, private pages local, but node 1's template copy sits on node 0.
              Same access cost as one template shared by both nodes (Zeroboot can't share one yet).
  allremote   CPUs on node 1, all memory on node 0: the worst case
  two         two serves like split, but both on node 0: separates "two processes" from "two nodes"
  auto        one serve, no pinning, automatic NUMA balancing on: what you get by default
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
P4 = os.path.dirname(HERE)
KSM_ROOT = os.path.dirname(P4)
sys.path.insert(0, P4)
sys.path.insert(0, os.path.join(KSM_ROOT, "phase2_sandbox"))
from replay import ksm_counters, ksmd_cpu_s, read_kv, sh  # noqa: E402,F401

SERVE = os.path.join(KSM_ROOT, "phase1_zeroboot_cow", "30_serve.sh")
KSM_CTL = os.path.join(KSM_ROOT, "tools", "ksm_ctl.sh")
BALANCING = "/proc/sys/kernel/numa_balancing"
K = "/sys/kernel/mm/ksm/"
PFN = np.uint64((1 << 55) - 1)
# (cpu node, mem node, cpu node after loading the template)
LAYOUTS = {"one": [(0, 0, None)], "two": [(0, 0, None), (0, 0, None)], "split": [(0, 0, None), (1, 1, None)], "split-rt": [(0, 0, None), (0, None, 1)],
           "allremote": [(1, 0, None)], "auto": [(None, None, None)]}


def node_cpus(n):
    return open(f"/sys/devices/system/node/node{n}/cpulist").read().strip()


def node1_pfn():
    n, best = None, None
    for line in open("/proc/zoneinfo"):
        f = line.replace(",", " ").split()
        if f[0] == "Node":
            n = int(f[1])
        elif f[0] == "start_pfn:" and n == 1 and int(f[1]):
            best = int(f[1]) if best is None else min(best, int(f[1]))
    return best


N1 = node1_pfn()


def shmem_mib(node):
    for line in open(f"/sys/devices/system/node/node{node}/meminfo"):
        if " Shmem:" in line:
            return int(line.split()[3]) / 1024


def vmstat():
    d = dict(line.split() for line in open("/proc/vmstat"))
    return {k: int(d[k]) for k in ("cow_ksm", "numa_hint_faults", "numa_pages_migrated", "numa_pte_updates")}


def ksmd_pin(node):
    pid = subprocess.check_output(["pgrep", "-x", "ksmd"], text=True).split()[0]
    cpus = f"0-{os.cpu_count() - 1}" if node is None else node_cpus(node)
    sh("taskset", "-cp", cpus, pid)


def ksmd_cpu():
    pid = subprocess.check_output(["pgrep", "-x", "ksmd"], text=True).split()[0]
    return int(open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[36])


class Serve:
    def __init__(self, template, port, cpu, mem, cpu_after):
        self.port, self.base, self.node = port, f"http://127.0.0.1:{port}", cpu if cpu_after is None else cpu_after
        self.home = mem if mem == self.node else None       # node that should hold all its pages, if there is one
        self.env = {"WORKDIR": template, "PORT": str(port), "NUMA_NODE": "",
                    "CPU_NODE": "" if cpu is None else str(cpu), "MEM_NODE": "" if mem is None else str(mem)}
        sh("bash", SERVE, "stop", env=self.env)
        time.sleep(0.5)
        sh("bash", SERVE, env={**self.env, "BACKGROUND": "1", "ZEROBOOT_KSM_MERGEABLE": "1"})
        for _ in range(600):
            try:
                urllib.request.urlopen(self.base + "/v1/health", timeout=2)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        name = "serve.pid" if port == 8080 else f"serve-{port}.pid"
        self.pid = int(open(os.path.join(template, name)).read())
        if cpu_after is not None:       # template is loaded: move every thread, later pages come from the new node
            sh("taskset", "-acp", node_cpus(cpu_after), str(self.pid))
        self.bytes = os.path.getsize(os.path.join(template, "snapshot", "mem"))
        self.pagemap = os.open(f"/proc/{self.pid}/pagemap", os.O_RDONLY)
        time.sleep(1)
        self.anon0 = self.anon_kb()

    def anon_kb(self):
        return read_kv(f"/proc/{self.pid}/smaps_rollup").get("Anonymous", 0)

    def guest_maps(self):
        out = []
        for line in open(f"/proc/{self.pid}/maps"):
            f = line.split()
            lo, hi = (int(x, 16) for x in f[0].split("-"))
            if hi - lo == self.bytes and "memfd:" in line and f[1].endswith("p"):
                out.append(lo)
        return out

    def placement(self):
        """Present guest pages by kind and node. merged = anonymous and mapped more than once (a KSM page)."""
        n, kinds, merged = self.bytes // 4096, {"private": [0, 0], "merged": [0, 0], "template": [0, 0]}, []
        for base in self.guest_maps():
            b = os.pread(self.pagemap, n * 8, base // 4096 * 8)
            if len(b) != n * 8:
                continue                                # unmapped meanwhile
            e = np.frombuffer(b, np.uint64)
            e = e[(e >> np.uint64(63)) == 1]
            node1 = (e & PFN) >= N1
            filep, excl = (e >> np.uint64(61) & np.uint64(1)) == 1, (e >> np.uint64(56) & np.uint64(1)) == 1
            for k, m in (("template", filep), ("private", ~filep & excl), ("merged", ~filep & ~excl)):
                c = int((m & node1).sum())
                kinds[k][0] += int(m.sum()) - c
                kinds[k][1] += c
            merged.append((e & PFN)[~filep & ~excl])
        return kinds, np.concatenate(merged) if merged else np.empty(0, np.uint64)

    def threads_by_node(self):
        out = [0, 0]
        for t in os.listdir(f"/proc/{self.pid}/task"):
            try:
                s = open(f"/proc/{self.pid}/task/{t}/stat").read()
            except OSError:
                continue
            if "(zb-" in s:
                out[int(s.rsplit(")", 1)[1].split()[36]) % 2] += 1      # even cpus = node 0 on this machine
        return out

    def stop(self):
        os.close(self.pagemap)
        sh("bash", SERVE, "stop", env=self.env)
        while os.path.exists(f"/proc/{self.pid}"):      # until its memory is really gone
            time.sleep(0.2)


class Host:
    """Serves of one layout; restores everything it changed on exit."""
    def __init__(self, template, layout):
        self.template, self.layout, self.serves = template, layout, []

    def __enter__(self):
        self.balancing = open(BALANCING).read().strip()
        try:
            sh("bash", KSM_CTL, "off")
            open(BALANCING, "w").write("1" if self.layout == "auto" else "0")
            s0 = [shmem_mib(0), shmem_mib(1)]
            for i, (cpu, mem, after) in enumerate(LAYOUTS[self.layout]):
                self.serves.append(Serve(self.template, 8080 + i, cpu, mem, after))
            self.template_mib = [round(shmem_mib(n) - s0[n]) for n in (0, 1)]
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        for s in self.serves:
            s.stop()
        sh("bash", KSM_CTL, "off")
        ksmd_pin(None)
        open(K + "merge_across_nodes", "w").write("1")
        open(BALANCING, "w").write(self.balancing)

    def serve(self, i):
        return self.serves[i % len(self.serves)]

    def pages_home(self):
        """Move pages back to their serve's node. Needed after an unmerge: the new private copies stay where
        the merged page was, so after merging across nodes "nothing merged" is not "everything local"."""
        for s in self.serves:
            if s.home is not None:
                sh("migratepages", str(s.pid), str(1 - s.home), str(s.home))

    def private_kb(self):
        return sum(s.anon_kb() - s.anon0 for s in self.serves)

    def placement(self):
        per, merged = [], []
        for s in self.serves:
            k, m = s.placement()
            per.append(k)
            merged.append(m)
        u = np.unique(np.concatenate(merged))
        n1 = int((u >= N1).sum())
        return {"serves": per, "merged_copies": [len(u) - n1, n1]}


def ksm_on(across, **knobs):
    sh("bash", KSM_CTL, "on", env={"MERGE_ACROSS_NODES": str(across), **knobs})
    return json.loads(sh("bash", KSM_CTL, "status").stdout)
