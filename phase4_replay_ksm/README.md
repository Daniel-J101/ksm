# Phase 4 — replay traces in Zeroboot, measure what KSM saves

Replays a recorded cohort (Phase 3) into Zeroboot sandboxes (Phase 2) and samples
sandbox-owned memory every second, once with KSM off (**NoComp**) and once with
KSM on (**KSM**). This answers the headline question: how much does turning on
KSM save when N coding agents run concurrently from one template?

## Run

```bash
source ../env.sh
T=$TEMPLATES_DIR/aiohttp/f0d74880deec
sudo -E bash run_matrix.sh $T ../traces/aiohttp/f0d74880deec      # SMART_SCAN=1 reproduces the pilot (default is now 0); 3 reps x {rollout,gaf} x {nocomp,ksm}, ~30 min
$R2E_DIR/.venv/bin/python report.py                               # table -> results/summary.md, plots -> results/mt-*.png
$R2E_DIR/.venv/bin/python report.py --tag fresh1209               # print one tag only, write nothing ('' = untagged)
# one run:
sudo -E python3 replay.py --template-dir $T --cohort ../traces/aiohttp/f0d74880deec/rollout --config ksm --rep 0
```

Scan-rate sweep (6 settings + KSM off, 3 reps, ~70 min; safe to re-run, finished runs are skipped):

```bash
sudo -E bash run_sweep.sh $T ../traces/aiohttp/f0d74880deec
$R2E_DIR/.venv/bin/python sweep_report.py                         # -> results/sweep-scanrate.{md,png}
```

Check that other repos replay like their recordings, once each with KSM off (~40 min; run it detached, see the script header):

```bash
sudo -E bash check_repos.sh                                       # -> results/exitcheck.md
```

Runs with different `TAG`s are never mixed: `report.py` gives each cohort + tag its own
row and plot. `replay.py` refuses traces that were not recorded for the given template.

## Method

- **Replay.** All trajectories of the cohort start together, one sandbox each,
  forked from the task template, as in paper §5.2: Rollout's 16 run concurrently,
  GAF's 4 run concurrently. Before each recorded agent command the sandbox sits
  idle for the recorded `think_time_ms_before`. The command then runs through
  `ZerobootRuntime.run`, which wraps it exactly like R2E's `DockerRuntime.run`.
  A sandbox is deleted when its trajectory ends.
- **Configs.**
  - Both configs: fork mappings are `MADV_MERGEABLE` (patch 0003), and serve is
    pinned to NUMA node 0.
  - **NoComp:** `ksm_ctl.sh off`.
  - **KSM:** `ksm_ctl.sh on` (`pages_to_scan=10000`, `sleep_millisecs=20`,
    `merge_across_nodes=1`, `use_zero_pages=0`). This is an aggressive scan rate;
    see the scan-rate sweep below for slower ones.
  - Runs are interleaved NoComp/KSM within each repetition.
- **What KSM scans** (verified 2026-11-19 via `/proc/<serve>/smaps` VmFlags `mg`):
  - Only each sandbox's **guest-RAM mapping**: a `MAP_PRIVATE` view of the template
    memfd, guest-RAM sized (3 GiB here), marked by patch 0003. Two sandboxes → exactly
    2 of serve's 233 VMAs. Nothing else in serve is mergeable: no heap, stacks or
    libraries, and no process-wide `PR_SET_MEMORY_MERGE`.
  - Firecracker isn't running at all: it's only used once, to boot and snapshot the
    template.
  - Within those mappings KSM can only merge **anonymous** pages, i.e. pages the
    sandbox wrote (CoW copies). Pages still served from the template memfd are shmem
    pages, already shared by all sandboxes and not KSM candidates.
  - Candidates are therefore all private guest memory: guest kernel data, process
    heaps, page cache, files written into the tmpfs root, and pages the guest freed
    (still dirty on the host).
  - ksmd still walks the page tables of the whole 3 GiB per sandbox each pass.
- **Metric** (paper §5.4, without a compression pool): sandbox-owned physical memory
  `M(t) = (serve Anonymous − its value before any sandbox) − pages_sharing × 4 KiB`.
  - `Anonymous` = the forks' copy-on-write private pages.
  - `pages_sharing` = pages KSM deduplicated. The Phase 1b gate showed serve's Pss
    drops by exactly this amount.
  - `M_avg` = average of M(t) over the replay's wall time.
  - `S = 1 − M_avg(KSM)/M_avg(NoComp)`; slowdown = wall(KSM)/wall(NoComp).
- **Fidelity.** Every replayed command's exit code is compared to the recording,
  and its output hash too. Output differences seen so far are only pytest durations,
  `ls` timestamps, object addresses and tmpfs directory order and sizes.

## Pilot results (2026-11-19)

Task aiohttp#0 (`f0d74880deec`), 3 GiB guest RAM per sandbox, DeepSeek-flash traces,
3 reps each, host E5-2683 v3 / kernel 6.18.

| cohort | sandboxes | M_avg NoComp (MiB) | M_avg KSM (MiB) | **KSM saving S** | wall NoComp (s) | slowdown | ksmd CPU (s) | exit codes match |
|---|---|---|---|---|---|---|---|---|
| Rollout | 16 | 679.7 ± 1.3 | 609.2 ± 4.4 | **10.4 ± 0.6 %** | 80.7 | 1.011× | 46.3 | 2778/2778 |
| GAF | 4 | 207.0 ± 0.5 | 199.8 ± 0.7 | **3.5 ± 0.5 %** | 79.0 | 1.008× | 42.8 | 720/720 |

![M(t) Rollout](results/mt-aiohttp-f0d74880deec-rollout.png)

Reading it:
- **Most sharing is already done by copy-on-write.** Each sandbox has 3 GiB of
  guest RAM but owns only ~40–60 MiB privately. KSM then removes another ~10% of
  that for 16 sibling sandboxes and ~3.5% for 4 GAF candidates. More, and more
  similar, siblings give KSM more byte-identical private pages to merge.
- **Cost:**
  - **CPU.** ksmd used ~45 s of CPU per ~80 s run, about half a core the whole
    time. At this scan rate (10 000 pages / 20 ms = 100× the kernel default, 1000×
    this image's boot setting) it re-scanned the whole mergeable set ~460 times per
    Rollout run.
  - **Tool latency.** Median command time rose 134 → 157 ms (+17%) for Rollout
    and 128 → 140 ms (+9%) for GAF; summed command time went 127 → 141 s. Merged
    pages are write-protected (the next write takes a copy-on-write fault), and
    ksmd competes for memory bandwidth and page-table locks.
  - **End-to-end wall time** rose only ≈ 1%. Agents spend most of a trajectory
    idle in LLM think time (median 1.6 s vs ~0.15 s per command), and the node had
    spare cores, so ksmd never competed with vCPUs for CPU.
- **For comparison with the paper** (not like for like: the paper only reports
  KSM+zswap and zswap): Rollout 51.24% vs 48.66% with zswap alone; GAF 21.25% vs
  4.86%. Our KSM-alone numbers are consistent with its claim that exact-match
  dedup has little left after CoW.

**NUMA (verified 2026-11-19):** serve, i.e. every sandbox, was pinned to node 0
(`numactl --cpunodebind=0 --membind=0`, `NUMA_NODE=0`): all vCPU threads ran on
node-0 CPUs, 99.7% of the process's pages were on node 0, so every KSM-merged page
was node-local. ksmd itself is not pinned (it was seen on a node-1 CPU, scanning
node-0 memory remotely). So these latencies are the **best case for KSM**: no
sandbox ever read a merged page across the socket interconnect. A deployment
spanning both sockets faces `merge_across_nodes=1` (remote reads of merged pages)
vs `=0` (local, but one copy per node, so less saving). That's a planned experiment.

### Rerun on a freshly provisioned node (2026-12-09)

New node (same CPU model and host kernel), provisioned only from `ksm`, template
rebuilt, same committed traces, 3 reps. Files are tagged `fresh1209`. The Phase 2 gate
passed first (0 diffs vs docker).

| cohort | run | M_avg NoComp (MiB) | M_avg KSM (MiB) | **S** | slowdown | exit codes match |
|---|---|---|---|---|---|---|
| Rollout | pilot | 679.7 ± 1.3 | 609.2 ± 4.4 | 10.4 ± 0.6 % | 1.011× | 2778/2778 |
| Rollout | fresh | 764.4 ± 1.6 | 684.1 ± 0.4 | **10.5 ± 0.1 %** | 1.013× | 2778/2778 |
| GAF | pilot | 207.0 ± 0.5 | 199.8 ± 0.7 | 3.5 ± 0.5 % | 1.008× | 720/720 |
| GAF | fresh | 224.2 ± 0.2 | 214.1 ± 0.5 | **4.5 ± 0.1 %** | 1.007× | 720/720 |

- **Reproduces:** Rollout S, slowdown, command latency, ksmd CPU (within 3%), exit codes.
- **Does not reproduce within noise:** absolute memory (NoComp +12% Rollout, +8% GAF)
  and, by about 1 point, GAF S.
- The extra memory is zero at the start and grows as commands run (Rollout: +0.6
  MiB/sandbox at 2 s, +7.8 at 40 s). Guest RAM size, content size and serve's baseline are
  the same as in the pilot. **Cause not established.** Untested hypothesis: each template
  build snapshots a different guest memory layout, which changes how many host pages the
  same work dirties. Test: rebuild the template on one node and replay again.
- So the ± above is replay noise on one template only. It does not include
  template-to-template variation. Compare NoComp and KSM only on the same template build.

## Scan-rate sweep (2026-12-09)

`run_sweep.sh`, aiohttp#0, the fresh node and template build of the rerun above. 3 reps;
each setting is paired with the KSM-off run of the same rep. All exit codes match (12 243 commands).
Full table: [`results/sweep-scanrate.md`](results/sweep-scanrate.md).

| pages × sleep | max rate (MiB/s) | **S Rollout** | **S GAF** | ksmd, cores (Rollout / GAF) | Rollout cmd median (ms) |
|---|---|---|---|---|---|
| KSM off | 0 | – | – | 0 | 132.8 |
| 100 × 200 ms (this image's boot setting) | 2 | −0.2 ± 0.2 % | 0.0 ± 0.0 % | 0.001 / 0.001 | 133.8 |
| 100 × 20 ms (kernel default) | 20 | 0.4 ± 0.9 % | 1.8 ± 0.1 % | 0.011 / 0.021 | 133.8 |
| 300 × 20 ms | 59 | 3.5 ± 0.7 % | 2.7 ± 0.1 % | 0.055 / 0.082 | 135.2 |
| 1000 × 20 ms | 195 | 7.2 ± 0.7 % | 3.5 ± 0.3 % | 0.21 / 0.22 | 142.2 |
| 3000 × 20 ms | 586 | 9.0 ± 0.2 % | 4.1 ± 0.2 % | 0.44 / 0.43 | 149.5 |
| 10000 × 20 ms (pilot setting) | 1953 | 10.4 ± 0.1 % | 4.5 ± 0.3 % | 0.58 / 0.55 | 157.3 |

![scan-rate sweep](results/sweep-scanrate.png)

- **At stock settings KSM saves almost nothing here.** ksmd only completes 1 to 6 full
  scans of the 16 Rollout sandboxes in 80 s, and it needs at least two to merge a page.
- **Rollout needs faster scanning than GAF** because there is more memory to cover: at
  the kernel default it saves less than GAF, at the pilot setting more than twice as much.
- **Diminishing returns.** 1000 × 20 ms gets about 70% of the pilot setting's Rollout
  saving (78% for GAF) for under 40% of the ksmd CPU, with +7% median command time instead of +18%.
- **The saving is still rising at the fastest setting** (Rollout 9.0 → 10.4 %), so the pilot
  number is the best measured with smart_scan on, not KSM's ceiling (see the similarity section: smart_scan holds it back).
- End-to-end slowdown is at most 1.4% at every setting.
- These are ~80 s trajectories. Longer-lived sandboxes give a slow ksmd more time, so the
  rate needed should drop; not tested.

## Scan-rate sweep with smart_scan off (2026-12-09/10)

Same sweep, node, template build and traces, with `smart_scan=0` and its own KSM-off runs
(`sudo -E env SMART_SCAN=0 SWEEP=smartoff bash run_sweep.sh <template dir> <traces dir>`). 3 reps, all exit
codes match. Full table: [`results/sweep-smartoff.md`](results/sweep-smartoff.md). The smart_scan = 1 sweep is in brackets.

| pages × sleep | **S Rollout** | **S GAF** | ksmd cores, Rollout | Rollout cmd median (ms) |
|---|---|---|---|---|
| KSM off | – | – | 0 | 132.1 (132.8) |
| 100 × 200 ms | 0.0 ± 1.1 % (−0.2) | 0.1 ± 0.2 % (0.0) | 0.001 (0.001) | 132.1 (133.8) |
| 100 × 20 ms | 0.2 ± 1.0 % (0.4) | 2.1 ± 0.1 % (1.8) | 0.011 (0.011) | 133.4 (133.8) |
| 300 × 20 ms | 3.1 ± 0.1 % (3.5) | 4.0 ± 0.2 % (2.7) | 0.050 (0.055) | 137.7 (135.2) |
| 1000 × 20 ms | 9.0 ± 0.8 % (7.2) | 5.1 ± 0.5 % (3.5) | 0.22 (0.21) | 145.0 (142.2) |
| 3000 × 20 ms | 12.2 ± 0.6 % (9.0) | 6.1 ± 0.5 % (4.1) | 0.47 (0.44) | 156.4 (149.5) |
| 10000 × 20 ms | **13.6 ± 0.8 %** (10.4) | **7.2 ± 1.0 %** (4.5) | 0.67 (0.58) | 165.9 (157.3) |

![scan-rate sweep, smart_scan off](results/sweep-smartoff.png)

- **Turning smart_scan off raises the best saving** from 10.4 to 13.6 % (Rollout) and 4.5 to 7.2 % (GAF).
- **That is close to the ceiling.** At 10000 × 20 ms KSM merges 13.7 % of private memory for Rollout (identical
  pages: 16.8 %) and 7.1 % for GAF (7.6 %). With smart_scan on it was 9.8 % and 4.4 %.
- **It costs more at the same setting:** about 16 % more ksmd CPU at 10000 × 20 ms, and the median command is
  26 % slower than KSM off for Rollout (17 % GAF), against 18 % (9 %) with smart_scan on. End-to-end slowdown is at most 1.5 %.
- **But it is the better trade for Rollout:** 3000 × 20 ms with it off saves more than 10000 × 20 ms with it on
  (12.2 vs 10.4 %) for less ksmd CPU (0.47 vs 0.58 cores) and the same command time (156 vs 157 ms).
- **The scan rate still matters most.** At the kernel's default rate the saving stays near zero for Rollout
  and about 2 % for GAF, whatever smart_scan is.
- The two sweeps ran one after the other, not interleaved; their KSM-off runs agree within 0.3 % in memory.

## Do the 9 new repos replay like their recordings? (2026-12-10)

`check_repos.sh`: one run per cohort, KSM off. Full table: [`results/exitcheck.md`](results/exitcheck.md).
4310 of the 4332 commands that ran have the recorded exit code. Three repos are not ready for the matrix:

- **orange3 does not run at all.** `fork failed: File exists`. Its guest has 4352 MiB of RAM, and Zeroboot gives KVM the memory
  as one block from address 0. Guests above 3328 MiB run into the address range reserved for devices. Needs a Zeroboot
  patch that maps the memory in two blocks.
- **tornado: sandboxes have no loopback network.** `lo` is down and `/etc/hosts` is empty, so tests that connect to
  localhost fail. All 20 trajectories are affected (84 commands), but only 10 exit codes show it: `| tail` hides the rest. Found
  in no other repo's differing outputs, nor aiohttp's. Needs a guest agent fix and a template rebuild.
- **pillow Rollout #2 runs out of guest memory.** Its full test run includes `large_memory_test.py`; the guest has 1.4 GiB free.
  The sandbox hangs and 11 commands are lost, while its memory stays allocated, so this cohort's memory numbers are not usable.
  The other 15 trajectories and GAF are fine. Needs a template with more RAM, which needs the orange3 patch.

pandas Rollout has one harmless difference: a command cut off at 90 s in the recording finished in 87.8 s.

## KSM on 7 repos (2026-12-10)

`run_repos.sh`: KSM off, 100 × 20 ms (kernel default rate) and 10000 × 20 ms, smart_scan off, 3 interleaved reps per cohort,
108 runs in about 3.5 h. aiohttp comes from the smart_scan-off sweep above. `repos_report.py` writes the full table with ± sd:
[`results/repos.md`](results/repos.md).

| 10000 × 20 ms | Rollout: M_avg off | saved | saved at 100 × 20 | typical command | wall | GAF: M_avg off | saved | saved at 100 × 20 | typical command | wall |
|---|---|---|---|---|---|---|---|---|---|---|
| aiohttp | 762 MiB | 13.6 % | 0.2 % | +19 % | +1.5 % | 224 MiB | 7.2 % | 2.1 % | +12 % | +1.1 % |
| coveragepy | 356 | 14.7 % | 0.3 % | +17 % | +1.3 % | 107 | 11.6 % | 4.7 % | +15 % | +1.5 % |
| datalad | 777 | 15.1 % | 2.2 % | +14 % | +1.3 % | 215 | 9.0 % | 4.8 % | +12 % | +2.1 % |
| numpy | 539 | **23.2 %** | 0.2 % | +16 % | +0.9 % | 214 | **15.1 %** | 6.9 % | +11 % | +0.6 % |
| pandas | 1840 | 15.9 % | 0.4 % | +8 % | +1.1 % | 512 | 11.2 % | 6.3 % | +7 % | +0.9 % |
| pyramid | 649 | 12.9 % | 0.4 % | +16 % | +1.6 % | 173 | 5.8 % | 1.7 % | +10 % | +1.0 % |
| scrapy | 614 | 14.6 % | 0.8 % | +16 % | +1.4 % | 136 | 8.7 % | 2.7 % | +13 % | +1.2 % |
| **mean of 7** | | **15.7 %** | 0.6 % | +15 % | +1.3 % | | **9.8 %** | 4.2 % | +11 % | +1.2 % |

- **The pilot result holds:** Rollout saves 13–16 % in six of seven repos, and more than GAF in every one. At the kernel's
  default rate the Rollout saving is near zero everywhere.
- **numpy is the outlier at 23 %.** Its saving is front-loaded: in rep 1 ksmd had merged 43 % of private memory 17 s in and about 22 %
  from 35 s on. Which pages those are was not traced.
- **GAF varies more** (6–15 %).
- **At peak memory** the saving is within about 3 points of the average (12.7–22.1 % Rollout, 5.5–14.1 % GAF).
- **Wall time stays within about 2 %, even for command-heavy repos.** pandas spends 66 s per sandbox in commands, against 4–14 s elsewhere, but
  its long commands slow down least: +4.7 % total command time (Rollout).
- **A small slowdown can still trip a time limit.** pandas Rollout #0 command 34 takes 85–87 s with KSM off and has a 90 s limit. With
  fast KSM it timed out in 2 of 3 reps. This is the only command that failed because of KSM.
- Exit codes: 34 420 of 34 425 match. The other 3 mismatches are pandas Rollout #12 command 35, which sits at the same limit with KSM off too.

orange3, tornado and pillow are missing until the fixes above are made.

## Page similarity: what can KSM merge at best? (2026-12-09)

`similarity_capture.py` replays a cohort with KSM off and copies every sandbox's private
pages every 5 s (and at 25/50/75/100 % of each sandbox's own commands).
`similarity_analyze.py` then counts duplicates and near-duplicates offline. aiohttp#0,
same node and template build as the sweep, 3 replays per cohort, all exit codes match. Dumped pages
agree with the kernel's count to within 3 MiB. Full tables: [`results/similarity.md`](results/similarity.md).

```bash
sudo -E $R2E_DIR/.venv/bin/python similarity_capture.py --template-dir $T --cohort ../traces/aiohttp/f0d74880deec/rollout  # also gaf, --rep 1, 2
$R2E_DIR/.venv/bin/python similarity_analyze.py                   # ~2 min -> results/similarity.{md,json,png}
sudo -E SMART_SCAN=0 $R2E_DIR/.venv/bin/python similarity_capture.py ... --ksm-check 30   # does ksmd reach the ceiling?
```
Dumps go to `/mnt/data/pagedumps` (59 GB for all six; safe to delete, the capture can be rerun).

| % of private memory, averaged over the replay | Rollout | GAF |
|---|---|---|
| **identical pages: KSM's ceiling** | **16.8 ± 0.1** | **7.6 ± 0.0** |
| merged by KSM in the sweep (10000 × 20 ms, smart_scan on) | 9.8 ± 0.2 | 4.4 ± 0.1 |
| zlib on each page alone | 73.3 | 73.2 |
| XOR with the template page, then zlib | 57.9 | 57.6 |
| merge identical pages, then the better of those two | 80.0 | 77.5 |

![page similarity](results/similarity.png)

The solid and dashed lines come from different runs, matched by share of the replay completed, so they can
cross slightly near the end, when sandboxes exit.

**`smart_scan` keeps KSM from reaching its ceiling.** `--ksm-check 30` freezes the replay at
30 s with KSM on, waits 30 s, then counts duplicates in that same memory (one run each):

| 10000 × 20 ms | identical pages | merged, smart_scan = 1 (kernel default) | merged, smart_scan = 0 |
|---|---|---|---|
| Rollout | 17.2 % | 14.5 % after 30 s frozen (9.5 % when frozen) | **17.2 %** (14.1 % when frozen) |
| GAF | 7.7 % | 4.9 % (4.2 %) | **7.7 %** (7.1 %) |

- With smart_scan off, KSM merges exactly the pages we count, so the ceiling is right.
- With it on, KSM stops short even after 80–300 more scans of frozen memory. smart_scan makes ksmd
  skip pages that did not merge on earlier scans; why some duplicates stay unmerged for good
  was not traced.
- So **the 10.4 % / 4.5 % in the pilot and first sweep are smart_scan = 1 results.** With it off the
  time-averaged saving is 13.6 % / 7.2 % (see the smart_scan-off sweep above).

Other readings:
- **Duplicates fade as agents diverge:** Rollout's ceiling falls from 22.7 % of private memory at
  25 % progress to 13.5 % at completion.
- **More siblings help, with diminishing returns:** Rollout 3.2 % (1 sandbox), 8.3 % (2), 11.2 % (4),
  15.4 % (8), 17.8 % (16).
- **Most private memory is new data, not edited template pages:** 67 % of pages differ from their
  template page in more than 1 KiB; 23 % differ in 1–64 bytes. So the template helps
  less here than compressing each page alone.
- The compression rows are space bounds: no metadata, no CPU or fault cost. Cohort
  dictionaries (the paper's other codec) were not tried.

**The paper's 76–96 % (§6.5) is not reproduced.** It reports the share of Rollout pages whose content matches
siblings at the same address. Over private pages we get 17 % → 9 % (25 % → 100 % progress); over
all guest pages, 98.8 % → 97.6 %, because most are still shared. The paper does not say which
pages it counts. Its figure is therefore no evidence that KSM should save 76–96 %.

## Caveats and next

One task per repo, short trajectories (Rollout ~55–260 s). The scan-rate sweep and similarity analysis cover aiohttp only.
Sandboxes have no disk: the files live in template memory, so a file that is only read costs nothing. VMs that each cache their
files from a disk would probably give KSM more to merge; not tested. Everything above ran on one NUMA node; for sandboxes on
both nodes see [`numa/README.md`](numa/README.md). Next: fix orange3, tornado and pillow, then run them the same way.
