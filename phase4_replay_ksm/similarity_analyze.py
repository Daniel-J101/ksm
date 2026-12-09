#!/usr/bin/env python3
"""How much of the sandboxes' private memory is duplicate or near-duplicate?
Offline analysis of similarity_capture.py dumps.

  $R2E_DIR/.venv/bin/python similarity_analyze.py [--jobs 40]   # all $DATA_DIR/pagedumps/*-r*

Per set of pages (all live sandboxes at one time, or all at one progress point):
  dup      KSM's ceiling: private pages that could be freed by merging every
           byte-identical page, whatever its address. A merged page serves at most
           max_page_sharing = 256 mappings, as in the kernel.
  tmpl_eq  private pages whose content equals their template page (written, then the
           same again). KSM can't merge these with the template: it is shmem, not anonymous.
  sib_any / sib_maj  pages whose content equals the same-address page of at least one
           sibling / of a majority of siblings (a sibling that has not written that
           page holds the template's content there).
  all_maj  the same majority test over ALL guest pages, shared ones included.
  codecs   bytes saved by compressing each page on its own: zlib (no reference page),
           tmpl (XOR with the template page, then zlib), best (the smaller of the two),
           dup+best (merge duplicates first), dup+sib (also allow XOR with the
           same-address page of an earlier sibling). zlib -1, a page never costs more
           than 4 KiB. No metadata, no CPU or fault cost: space bounds, not a system.
Time averages weight each snapshot by its size, like M_avg.
Writes results/similarity.json, results/similarity.md, results/similarity.png.
"""

import argparse
import glob
import hashlib
import json
import os
import statistics as st
import zlib
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
from random import Random

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE, MAX_SHARE = 4096, 256


def freed(h):
    """Pages KSM could free among pages with these content hashes."""
    c = np.unique(h, return_counts=True)[1]
    return int((c - -(-c // MAX_SHARE)).sum())


def content_hashes(pages):
    return np.array([int.from_bytes(hashlib.blake2b(x, digest_size=8).digest(), "little") for x in pages], np.uint64)


def zsize(b):
    return min(PAGE, len(zlib.compress(b, 1)))


def analyze(job):
    d, kind, label, sbs, template = job
    tm = np.memmap(os.path.join(template, "snapshot", "mem"), np.uint8, "r").reshape(-1, PAGE)
    G, P, H = [], [], []
    for i in sbs:
        stem = os.path.join(d, f"{kind}{label:g}_sb{i:02d}")
        g, p = np.load(stem + "_gfn.npy"), np.load(stem + "_pages.npy", mmap_mode="r")
        G.append(g.astype(np.int64))
        P.append(p)
        H.append(content_hashes(p))
    n, total = len(sbs), sum(map(len, G))
    allh = np.concatenate(H)
    zero = int.from_bytes(hashlib.blake2b(bytes(PAGE), digest_size=8).digest(), "little")
    r = {"kind": kind, "label": label, "n": n, "pages": total, "dup": freed(allh),
         "dup_within": sum(freed(h) for h in H), "zero": int((allh == np.uint64(zero)).sum())}

    # effective content hash at every address any sandbox wrote: rows = sandboxes
    addr = np.unique(np.concatenate(G))
    th = np.array([int.from_bytes(hashlib.blake2b(tm[g], digest_size=8).digest(), "little") for g in addr], np.uint64)
    E = np.tile(th, (n, 1))
    own = np.zeros((n, len(addr)), bool)
    for i in range(n):
        pos = np.searchsorted(addr, G[i])
        E[i, pos], own[i, pos] = H[i], True
    same = np.stack([(E == E[i]).sum(0) - 1 for i in range(n)])          # siblings that agree
    r["tmpl_eq"] = int((own & (E == th)).sum())
    r["tmpl_zero"] = int((own & (th == np.uint64(zero))).sum())
    if n > 1:
        maj = same * 2 > n - 1
        r["sib_any"], r["sib_maj"] = int((own & (same > 0)).sum()), int((own & maj).sum())
        r["all_maj"] = 1 - float((~maj).sum()) / (n * len(tm))

    # KSM ceiling vs cohort size: mean over up to 12 random subsets
    rng, r["by_size"] = Random(0), {}
    for k in (1, 2, 4, 8, 16):
        if k <= n:
            combos = list(combinations(range(n), k)) if n <= 8 else [rng.sample(range(n), k) for _ in range(12 if k < n else 1)]
            v = [np.concatenate([H[i] for i in c]) for c in combos]
            r["by_size"][k] = float(np.mean([freed(h) / len(h) for h in v]))

    # codecs
    z = defaultdict(int)
    seen, first = defaultdict(int), {}
    close = np.zeros(4, np.int64)                                        # bytes unlike the template page
    for i in range(n):
        for s in range(0, len(G[i]), 4096):
            p = np.asarray(P[i][s:s + 4096])
            g = G[i][s:s + 4096]
            x = p ^ tm[g]
            diff = np.count_nonzero(x, axis=1)
            close += [(diff == 0).sum(), ((diff > 0) & (diff <= 64)).sum(), ((diff > 64) & (diff <= 1024)).sum(), (diff > 1024).sum()]
            for j in range(len(p)):
                a, b = zsize(p[j]), zsize(x[j])
                z["zlib"] += a
                z["tmpl"] += b
                best = min(a, b)
                z["best"] += best
                z["tmpl_half"] += b <= PAGE // 2
                h, gg = int(H[i][s + j]), int(g[j])
                if seen[h] % MAX_SHARE == 0:                             # a copy that merging must keep
                    z["dup_best"] += best
                    ref = first.get(gg)
                    z["dup_sib"] += min(best, zsize(p[j] ^ ref)) if ref is not None else best
                seen[h] += 1
                first.setdefault(gg, p[j])
    r["z"] = {k: int(v) for k, v in z.items()}
    r["close"] = close.tolist()
    return d, r


def ms(v, d=1):
    return f"{st.mean(v):.{d}f} ± {st.stdev(v):.{d}f}" if len(v) > 1 else f"{v[0]:.{d}f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=40)
    a = ap.parse_args()
    root = os.path.join(os.environ.get("DATA_DIR", "/mnt/data"), "pagedumps")
    metas, jobs = {}, []
    for f in sorted(glob.glob(os.path.join(root, "*-r*", "meta.json"))):
        m = json.load(open(f))
        d = os.path.dirname(f)
        metas[d] = {k: v for k, v in m.items() if k != "dumps"}
        sets = defaultdict(list)
        for k, l, i in m["dumps"]:
            sets[k, l].append(i)
        jobs += [(d, k, l, sorted(s), m["template"]) for (k, l), s in sets.items()]
    if not jobs:
        raise SystemExit(f"no dumps in {root}")
    jobs.sort(key=lambda j: -len(j[3]))
    with ProcessPoolExecutor(a.jobs) as ex:
        res = list(ex.map(analyze, jobs))
    runs = defaultdict(dict)                                             # cohort -> rep -> {meta, time, progress}
    for d, m in metas.items():
        mine = [r for dd, r in res if dd == d]
        runs[m["cohort"]][m["rep"]] = {"meta": m, **{k: sorted((r for r in mine if r["kind"] == k), key=lambda r: r["label"])
                                                    for k in ("time", "progress")}}
    json.dump(runs, open(os.path.join(HERE, "results", "similarity.json"), "w"), indent=1)

    L = []
    cohorts = sorted(runs, reverse=True)
    name = {c: c.split("-")[-1] for c in cohorts}
    L += ["Percent of private pages (or bytes), averaged over replay time; mean ± sd over replays.", "",
          "| | " + " | ".join(name[c] for c in cohorts) + " |", "|---|" + "---|" * len(cohorts)]

    def row(title, fn):
        L.append(f"| {title} | " + " | ".join(ms([100 * fn(r["time"]) for r in runs[c].values()]) for c in cohorts) + " |")

    def frac(key):
        return lambda t: sum(r.get(key, 0) for r in t) / sum(r["pages"] for r in t)

    def saved(key):
        return lambda t: 1 - sum(r["z"][key] for r in t) / sum(r["pages"] * PAGE for r in t)

    def close(j):
        return lambda t: sum(r["close"][j] for r in t) / sum(r["pages"] for r in t)
    row("**KSM ceiling: freed by merging all identical pages**", frac("dup"))
    row("– of which: duplicates within one sandbox", frac("dup_within"))
    row("all-zero pages", frac("zero"))
    row("identical to own template page", frac("tmpl_eq"))
    row("template page at that address was all-zero", frac("tmpl_zero"))
    row("1–64 bytes differ from template page", close(1))
    row("65–1024 bytes differ", close(2))
    row("> 1024 bytes differ", close(3))
    row("template delta at most half a page", lambda t: sum(r["z"]["tmpl_half"] for r in t) / sum(r["pages"] for r in t))
    row("saved by zlib per page", saved("zlib"))
    row("saved by template delta + zlib", saved("tmpl"))
    row("saved by the better of the two", saved("best"))
    row("saved by merging, then the better of the two", saved("dup_best"))
    row("saved by merging, then also sibling delta", saved("dup_sib"))
    L += ["", "By agent progress (each sandbox at the same share of its own commands):", "",
          "| cohort | progress | private MiB/sandbox | KSM ceiling % | same as ≥ 1 sibling % | same as majority % | majority, all guest pages % | template delta ≤ half page % |",
          "|---|---|---|---|---|---|---|---|"]
    for c in cohorts:
        for k in range(len(next(iter(runs[c].values()))["progress"])):
            v = [r["progress"][k] for r in runs[c].values()]

            def pc(fn):
                return ms([100 * fn(x) for x in v])
            L.append(f"| {name[c]} | {v[0]['label']:g} % | {ms([x['pages'] * 4 / 1024 / x['n'] for x in v])} | "
                     f"{pc(lambda x: x['dup'] / x['pages'])} | {pc(lambda x: x['sib_any'] / x['pages'])} | "
                     f"{pc(lambda x: x['sib_maj'] / x['pages'])} | {ms([100 * x['all_maj'] for x in v], 2)} | "
                     f"{pc(lambda x: x['z']['tmpl_half'] / x['pages'])} |")
    L += ["", "KSM ceiling by cohort size (progress sets, mean over 25–100 %, random subsets):", "",
          "| cohort | 1 | 2 | 4 | 8 | 16 |", "|---|---|---|---|---|---|"]
    size = {c: {k: [100 * st.mean(p["by_size"][k] for p in r["progress"]) for r in runs[c].values()]
                for k in next(iter(runs[c].values()))["progress"][0]["by_size"]} for c in cohorts}
    for c in cohorts:
        L.append(f"| {name[c]} | " + " | ".join(ms(size[c][k]) + " %" if k in size[c] else "–" for k in (1, 2, 4, 8, 16)) + " |")
    text = "\n".join(L)
    print(text)
    open(os.path.join(HERE, "results", "similarity.md"), "w").write(text + "\n")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(1, 2, figsize=(9, 3.4))
    for c, color in zip(cohorts, ("#d1603d", "#5b6b7f")):
        t = runs[c][0]["time"]
        ax[0].plot([r["label"] for r in t], [100 * r["dup"] / r["pages"] for r in t], "o-", ms=3, color=color, label=f"{name[c]}: ceiling")
        # what ksmd achieved at the same share of the replay, at the fastest sweep setting (the
        # capture's clock stops during dumps while running commands finish, so it ends sooner)
        wall = runs[c][0]["meta"]["wall_s"]
        k = [json.load(open(f)) for f in glob.glob(os.path.join(HERE, "results", f"{c}-ksm-scanrate@10000x20-r*.json"))]
        if k:
            y = []
            for r in t:
                at = [min(s["series"], key=lambda p: abs(p["t"] / s["summary"]["wall_s"] - r["label"] / wall)) for s in k]
                y.append(100 * st.mean(p["ksm_saved_kB"] / p["private_kB"] for p in at))
            ax[0].plot([r["label"] for r in t], y, "--", color=color, label=f"{name[c]}: KSM as run (smart_scan on)")
        ks = sorted(size[c])
        ax[1].plot(ks, [st.mean(size[c][k]) for k in ks], "o-", ms=4, color=color, label=name[c])
    ax[0].set_xlabel("replay time (s)")
    ax[0].set_ylabel("mergeable private pages (%)")
    ax[1].set_xscale("log", base=2)
    ax[1].set_xticks([1, 2, 4, 8, 16], ["1", "2", "4", "8", "16"])
    ax[1].set_xlabel("sandboxes")
    ax[1].set_ylabel("KSM ceiling (%)")
    for x in ax:
        x.set_ylim(bottom=0)
        x.grid(alpha=0.25)
        x.legend(frameon=False, fontsize=7)
        for s in ("top", "right"):
            x.spines[s].set_visible(False)
    fig.tight_layout()
    fig.savefig(os.path.join(HERE, "results", "similarity.png"), dpi=130)


if __name__ == "__main__":
    main()
