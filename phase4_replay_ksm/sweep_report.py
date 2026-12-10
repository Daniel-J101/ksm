#!/usr/bin/env python3
"""Table + plot for a run_sweep.sh scan-rate sweep.

  $R2E_DIR/.venv/bin/python sweep_report.py [--sweep scanrate]

Every KSM run is paired with the KSM-off run of the same cohort and rep. Values
are mean +- sd over reps.
  max rate     pages_to_scan * 4 KiB / sleep_millisecs: an upper bound, since the
               time spent scanning is not counted
  full scans   passes over all mergeable memory during the replay
  ksmd         ksmd CPU time / wall time, in cores
  cmd median   median time of a replayed command (ms), next to the KSM-off value
Writes results/sweep-<sweep>.md and results/sweep-<sweep>.png.
"""

import argparse
import glob
import json
import os
import statistics as st
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))


def ms(v, d=1):
    return f"{st.mean(v):.{d}f} ± {st.stdev(v):.{d}f}" if len(v) > 1 else f"{v[0]:.{d}f}"


def sd(v):
    return st.stdev(v) if len(v) > 1 else 0


def cmd_median(r):
    return st.median(e for t in r["trajectories"].values() for e in t["exec_ms"])


def full_scans(r):
    s = [p["ksm_full_scans"] for p in r["series"] if p["t"] <= r["summary"]["wall_s"]]
    return s[-1] - s[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sweep", default="scanrate")
    a = ap.parse_args()
    runs = defaultdict(lambda: defaultdict(dict))       # cohort -> setting -> rep -> run
    for f in sorted(glob.glob(os.path.join(HERE, "results", f"*-{a.sweep}@*.json")), key=lambda f: f[-20:]):
        r = json.load(open(f))
        s = r["summary"]
        setting = s["tag"].split("@")[1]
        if setting != "nocomp":
            k = r["ksm_status"]
            got = f"{k['pages_to_scan']}x{k['sleep_millisecs']}"
            if got != setting or k["run"] != 1:
                raise SystemExit(f"{f}: tagged {setting} but KSM ran with {got}, run={k['run']}")
        runs[s["cohort"]][setting][s["rep"]] = r
    smart = {r["ksm_status"].get("smart_scan") for by in runs.values() for s, v in by.items() if s != "nocomp"
             for r in v.values()}
    if len(smart) > 1:
        raise SystemExit(f"sweep {a.sweep} mixes smart_scan values {smart}")
    if not runs:
        raise SystemExit(f"no results for sweep {a.sweep}")

    lines = [f"smart_scan = {smart.pop() if smart else '-'}", "", "| cohort | pages × sleep | max rate (MiB/s) | M_avg (MiB) | **KSM saving S** | full scans | ksmd (cores) | cmd median (ms) | slowdown | exit codes match | reps |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    curves = {}
    for cohort, by in sorted(runs.items(), reverse=True):
        base = by.pop("nocomp", {})
        if base:
            v = [base[i] for i in sorted(base)]
            lines.append(f"| {cohort} | KSM off | 0 | {ms([r['summary']['M_avg_MiB'] for r in v])} | – | 0 | 0 | "
                         f"{ms([cmd_median(r) for r in v])} | 1× | {sum(r['summary']['code_match'] for r in v)}/"
                         f"{sum(r['summary']['cmds'] for r in v)} | {len(v)} |")
        rate = {s: int(s.split("x")[0]) * 4 / 1024 / (int(s.split("x")[1]) / 1000) for s in by}
        curve = []
        for s in sorted(by, key=rate.get):
            reps = sorted(set(by[s]) & set(base))
            if len(reps) < len(by[s]):
                print(f"NOTE: {cohort} {s}: reps {sorted(set(by[s]) - set(base))} have no KSM-off run; left out")
            if not reps:
                continue
            v, b = [by[s][i] for i in reps], [base[i] for i in reps]
            S = [100 * (1 - x["summary"]["M_avg_MiB"] / y["summary"]["M_avg_MiB"]) for x, y in zip(v, b)]
            cpu = [x["summary"]["ksmd_cpu_s"] / x["summary"]["wall_s"] for x in v]
            slow = [x["summary"]["wall_s"] / y["summary"]["wall_s"] for x, y in zip(v, b)]
            lines.append(f"| {cohort} | {s.replace('x', ' × ')} ms | {rate[s]:.0f} | "
                         f"{ms([x['summary']['M_avg_MiB'] for x in v])} | **{ms(S)} %** | "
                         f"{st.mean(full_scans(x) for x in v):.0f} | {ms(cpu, 3)} | {ms([cmd_median(x) for x in v])} | "
                         f"{st.mean(slow):.3f}× | {sum(x['summary']['code_match'] for x in v)}/"
                         f"{sum(x['summary']['cmds'] for x in v)} | {len(reps)} |")
            curve.append((rate[s], S, cpu))
        curves[cohort] = curve
    table = "\n".join(lines)
    print(table)
    out = os.path.join(HERE, "results", f"sweep-{a.sweep}")
    open(out + ".md", "w").write(table + "\n")
    print(f"\nwrote {out}.md")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("(matplotlib not available: skipping plot)")
        return
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.4))
    for (cohort, curve), color in zip(curves.items(), ("#d1603d", "#5b6b7f")):
        x = [c[0] for c in curve]
        for ax, i in ((axes[0], 1), (axes[1], 2)):
            ax.errorbar(x, [st.mean(c[i]) for c in curve], yerr=[sd(c[i]) for c in curve], color=color,
                        marker="o", ms=4, lw=1.6, capsize=2, label=cohort.split("-")[-1])
    for ax, label in zip(axes, ("KSM saving S (%)", "ksmd CPU (cores)")):
        ax.set_xscale("log")
        ax.set_xlabel("maximum scan rate (MiB/s, log)")
        ax.set_ylabel(label)
        ax.grid(alpha=0.25)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    axes[0].axhline(0, color="#999999", lw=0.8)
    axes[1].set_ylim(bottom=0)
    axes[0].legend(frameon=False, fontsize=8)
    fig.tight_layout()
    fig.savefig(out + ".png", dpi=130)
    print(f"wrote {out}.png")


if __name__ == "__main__":
    main()
