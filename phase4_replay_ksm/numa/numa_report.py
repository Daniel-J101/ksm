#!/usr/bin/env python3
"""Tables and plots for the NUMA experiments: results/*.json -> results/numa.md, numa-bench.png, numa-replay.png.

Replays: every command is compared with the same command in the reference layout (median over reps first).
Frozen: every sandbox is compared with itself in the "private" state of the same round.
  $R2E_DIR/.venv/bin/python numa_report.py
"""
import collections
import glob
import json
import os
import statistics as st

R = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
ORDER = ["one:off", "one:across1:ksmd0", "one:across1:ksmd1", "two:off", "two:across1", "split:off", "split:across1",
         "split:across0", "split-rt:off", "split-rt:across1", "allremote:off", "auto:off", "auto:across1"]
LINES = []


def out(s=""):
    LINES.append(s)
    print(s)


def table(head, rows):
    out("| " + " | ".join(head) + " |")
    out("|" + "---|" * len(head))
    for r in rows:
        out("| " + " | ".join(str(x) for x in r) + " |")
    out()


def pm(xs, f=".1f"):
    return f"{st.mean(xs):{f}}" + (f" ± {st.stdev(xs):{f.lstrip('+')}}" if len(xs) > 1 else "")


def cmds(d):
    return {(t, i): ms for t, v in d["trajectories"].items() for i, ms in enumerate(v["exec_ms"])}


def med(ds):
    xs = [cmds(d) for d in ds]
    return {k: st.median(x[k] for x in xs) for k in xs[0]}


def remote_share(d):
    """Share of mapped merged pages whose single copy is on the other node. Serves are bound to node = index."""
    far = tot = 0
    for p in d["placement"]:
        if len(p["serves"]) == 2:
            for home, s in enumerate(p["serves"]):
                tot += sum(s["merged"])
                far += s["merged"][1 - home]
    return far / tot if tot else None


def replays():
    runs = collections.defaultdict(list)
    for f in sorted(glob.glob(os.path.join(R, "replay-*.json"))):
        d = json.load(open(f))
        runs["rollout" if d["summary"]["cohort"].endswith("rollout") else "gaf", d["summary"]["config"]].append(d)
    res = {}
    for c in ("rollout", "gaf"):
        rows = []
        for k in [k for k in ORDER if (c, k) in runs]:
            ds, sm = runs[c, k], [d["summary"] for d in runs[c, k]]
            off = runs[c, k.split(":")[0] + ":off"]
            m, b, o = med(ds), med(runs[c, "one:off"]), med(off)
            m_off = st.mean(d["summary"]["M_avg_MiB"] for d in off)
            S = [100 * (1 - x["M_avg_MiB"] / m_off) for x in sm]
            slow = [100 * (st.median(m1[q] / o[q] for q in o) - 1) for m1 in (cmds(d) for d in ds)]
            total = [100 * (sum(cmds(d).values()) / sum(o.values()) - 1) for d in ds]
            far = None if k.startswith("two") else [remote_share(d) for d in ds]
            far = f"{100 * st.mean(far):.0f} %" if far and far[0] is not None else "–"
            res[c, k] = {"S": S, "slow": slow, "total": total}
            rows.append([k, len(ds), pm([x["wall_s"] for x in sm]), f"{100 * (sum(m.values()) / sum(b.values()) - 1):+.1f} %",
                         "–" if ds is off else pm(slow, "+.1f") + " %", "–" if ds is off else pm(total, "+.1f") + " %",
                         "–" if ds is off else pm(S) + " %", pm([x["ksmd_cpu_s"] / x["wall_s"] for x in sm], ".2f"), far,
                         f"{st.mean(x['vmstat']['cow_ksm'] for x in sm) / 1000:.0f}k",
                         " / ".join(str(round(v)) for v in sm[0]["template_MiB_by_node"]),
                         f"{sum(x['code_match'] for x in sm)}/{sum(x['cmds'] for x in sm)}"])
        out(f"### Replays, {c}\n")
        table(["config", "reps", "wall s", "command time vs one:off", "KSM: median command", "KSM: total command time", "S",
               "ksmd cores", "merged pages on the other node", "writes to merged pages", "template MiB node 0 / 1", "exit codes"], rows)
        a0, a1 = (med(runs[c, f"split:across{x}"]) for x in (0, 1))
        for n in (0, 1):
            idx = {t for j, t in enumerate(sorted(runs[c, "split:off"][0]["trajectories"], key=int)) if j % 2 == n}
            r = [a1[q] / a0[q] for q in a0 if q[0] in idx]
            out(f"- {c}, sandboxes on node {n}: one copy per machine vs one per node, median command "
                f"{100 * (st.median(r) - 1):+.1f} %, total {100 * (sum(a1[q] for q in a0 if q[0] in idx) / sum(a0[q] for q in a0 if q[0] in idx) - 1):+.1f} %")
        out()
    return res


def frozen():
    d = json.load(open(os.path.join(R, "frozen-split.json")))
    share, worst = {}, 0
    for x in d["states"]:
        for home, s in enumerate(x["serves"]):
            worst = max(worst, s["private"][1 - home] / sum(s["private"]))
            if sum(s["merged"]):
                share[x["state"], x["part"], x["round"], home] = s["merged"][1 - home] / sum(s["merged"])
    out(f"### Same 16 sandboxes, ksmd stopped\n\nPrivate pages on the wrong node: at most {100 * worst:.1f} %. "
        "Each cell: median change vs the same sandbox unmerged in the same round (range of round medians).\n")
    base = {(r["job"], r["round"], r["sandbox"]): r for r in d["rows"] if r["state"] == "private"}
    rows = []
    for job, key in [(j, "ms") for j in ("pytest-first", "pytest-second", "git-first", "git-second")] + \
                    [(j, k) for j in ("blob-solo", "blob-all") for k in ("chase_ns", "scan_GiBs")]:
        groups = collections.defaultdict(lambda: collections.defaultdict(list))
        for r in d["rows"]:
            if r["job"] == job and r["state"] != "private":
                g = "one copy per node"
                if r["state"] == "across1":
                    f = share[r["state"], "blob" if "blob" in job else "commands", r["round"], r["node"]]
                    g = ("copy on own node" if f < .5 else "copy on other node") if "blob" in job else "one copy per machine"
                groups[g][r["round"]].append(r[key] / base[job, r["round"], r["sandbox"]][key])
        cell = lambda g: "–" if g not in groups else (lambda rs: f"{100 * (st.median(x for v in groups[g].values() for x in v) - 1):+.1f} % ({100 * (min(rs) - 1):+.1f} to {100 * (max(rs) - 1):+.1f})")([st.median(v) for v in groups[g].values()])  # noqa: E731
        b = st.median(r[key] for q, r in base.items() if q[0] == job)
        rows.append([job, key, f"{b:.1f}", cell("one copy per node"), cell("one copy per machine"), cell("copy on own node"), cell("copy on other node")])
    table(["job", "unit", "unmerged", "one copy per node", "one per machine", "one per machine, on own node", "one per machine, on other node"], rows)
    f = [v for k, v in share.items() if k[0] == "across1" and k[1] == "commands"]
    out(f"- Commands, one copy per machine: {100 * min(f):.0f} to {100 * max(f):.0f} % of a node's merged pages were on the other node.")
    for s in ("across0", "across1"):
        out(f"- Saved while frozen, {s}: " + ", ".join(f"{p} {st.mean(x['saved_MiB'] for x in d['states'] if x['state'] == s and x['part'] == p):.0f} MiB" for p in ("commands", "blob")))
    out()
    rows = []
    for l in ("one", "split", "split-rt", "allremote"):
        rs = [r for r in json.load(open(os.path.join(R, f"frozen-{l}.json")))["rows"] if r["state"] == "private"]
        rows.append([l] + [" / ".join(f"{st.median(v):.0f}" if (v := [r["ms"] for r in rs if r["job"] == j and r["node"] == n]) else "–" for n in (0, 1))
                           for j in ("pytest-first", "git-first")])
    out("Unmerged, by layout (median ms, sandboxes on node 0 / node 1):\n")
    table(["layout", "pytest", "git"], rows)
    f = os.path.join(R, "frozen-split-drift.json")
    if os.path.exists(f):
        x = [x for x in json.load(open(f))["states"] if x["state"] == "private" and x["part"] == "blob"]
        p = x[1]["serves"][0]["private"]
        out(f"- Without moving pages back (frozen-split-drift.json): after merging across nodes and unmerging, {100 * p[1] / sum(p):.0f} % of node 0's private pages stay on node 1.\n")


def bench():
    g = collections.defaultdict(list)
    for line in open(os.path.join(R, "numa_bench.jsonl")):
        r = json.loads(line)
        if r["state"] == "across0" and r["procs_per_node"] == 1:
            continue        # one process per node has no duplicate on its node: nothing was merged
        where = "private" if r["state"] == "private" else "merged, local" if r["local"] > .5 else "merged, remote"
        for k in ("chase_ns", "scan_GiBs", "write_ns_per_page"):
            if k in r:
                g[r["procs_per_node"], r["mode"], r["MiB"], where, k].append(r[k])
    return {k: st.median(v) for k, v in g.items()}


def plots(res, b):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "sans-serif", "font.size": 9, "text.color": "#191919", "axes.labelcolor": "#666666", "xtick.color": "#666666",
                         "ytick.color": "#666666", "axes.edgecolor": "#c2c2c2", "axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.color": "#e7e7e7", "grid.linewidth": .6, "axes.axisbelow": True, "axes.titlesize": 10})
    col = {"private": "#257de0", "merged, local": "#f47230", "merged, remote": "#00b894"}
    mk = {"private": "o", "merged, local": "s", "merged, remote": "^"}
    fig, axs = plt.subplots(1, 3, figsize=(11, 3.4))
    X = [2, 4, 16, 64, 256]
    for ax, (n, mode, k, t) in zip(axs, [(1, "solo", "chase_ns", "Random read, one process at a time (ns)"),
                                         (8, "all", "chase_ns", "Random read, 16 processes at once (ns)"),
                                         (8, "all", "scan_GiBs", "Sequential read, 16 at once (GiB/s each)")]):
        for w in col:
            ax.plot(range(5), [b.get((n, mode, m, w, k)) for m in X], color=col[w], marker=mk[w], ms=6, lw=2, label=w, mec="white")
        ax.set_xticks(range(5), X)
        ax.set_ylim(0)
        ax.set_xlabel("identical data per process (MiB)")
        ax.set_title(t, loc="left")
        ax.grid(axis="x", visible=False)
    axs[0].legend(frameon=False)
    fig.tight_layout()
    fig.savefig(os.path.join(R, "numa-bench.png"), dpi=150)

    ks = [k for k in ("one:across1:ksmd0", "one:across1:ksmd1", "auto:across1", "two:across1", "split-rt:across1", "split:across1", "split:across0") if ("rollout", k) in res]
    name = {"one:across1:ksmd0": "one node, 1 server, ksmd local", "one:across1:ksmd1": "one node, 1 server, ksmd remote", "auto:across1": "not pinned, 1 server",
            "two:across1": "one node, 2 servers", "split-rt:across1": "split, shared-template cost", "split:across1": "split, 1 copy per machine", "split:across0": "split, 1 copy per node"}
    fig, axs = plt.subplots(1, 2, figsize=(10, 3.4), sharey=True)
    for ax, (key, t) in zip(axs, [("S", "Memory saved by KSM, Rollout (%)"), ("total", "Extra command time with KSM, Rollout (%)")]):
        v = [res["rollout", k][key] for k in ks]
        ax.barh(range(len(ks)), [st.mean(x) for x in v], height=.55, color="#257de0")
        for i, x in enumerate(v):
            ax.text(st.mean(x) + .3, i, pm(x), va="center", color="#191919")
        ax.set_yticks(range(len(ks)), [name[k] for k in ks])
        ax.set_xlim(0, max(st.mean(x) for x in v) * 1.25)
        ax.set_title(t, loc="left")
        ax.grid(axis="y", visible=False)
    axs[0].invert_yaxis()
    fig.tight_layout()
    fig.savefig(os.path.join(R, "numa-replay.png"), dpi=150)


def main():
    out("# NUMA results (generated by numa_report.py)\n")
    res = replays()
    frozen()
    b = bench()
    out("### Host microbenchmark (medians)\n")
    W = ("private", "merged, local", "merged, remote")
    rows = [[n, mode, m, k] + [f"{b[n, mode, m, w, k]:.1f}" if (n, mode, m, w, k) in b else "–" for w in W]
            for n in (1, 8) for mode in ("solo", "all", "write1") for k in ("chase_ns", "scan_GiBs", "write_ns_per_page") for m in (2, 4, 16, 64, 256) if (n, mode, m, "private", k) in b]
    table(["processes per node", "reading", "MiB each", "unit", *W], rows)
    open(os.path.join(R, "numa.md"), "w").write("\n".join(LINES) + "\n")
    plots(res, b)


if __name__ == "__main__":
    main()
