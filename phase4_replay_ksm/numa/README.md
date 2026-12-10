# KSM across NUMA nodes (2026-12-10)

What does it cost when sandboxes on both sockets share merged pages, and when should KSM be on?
Tested on aiohttp#0 only: 2 × Xeon E5-2683 v3, 14 cores and 35 MB L3 per socket, node distance 10/21.
All numbers: [`results/numa.md`](results/numa.md).

**Short answer:** for these agents, sharing merged pages across nodes is nearly free (about 1 % more command time than
one copy per node) and saves more memory. Running KSM at all is what costs (8 to 18 % more command time). Remote merged
pages do hurt workloads that stream a lot of identical data: up to 69 % less bandwidth per reader.

## Run

```bash
source ../../env.sh
sudo -E bash run_numa.sh $TEMPLATES_DIR/aiohttp/f0d74880deec ../../traces/aiohttp/f0d74880deec   # ~2.5 h, finished parts are skipped
$R2E_DIR/.venv/bin/python numa_report.py                                                         # -> results/numa.md, *.png
```

It restores every setting it changes (`numa_balancing`, `merge_across_nodes`, `smart_scan`, ksmd's CPUs) and leaves KSM off.

## Three experiments

| Part | What it isolates |
|---|---|
| `numa_bench.c` | Cost of one read or write to a merged page, local or remote. Host processes, no VMs |
| `numa_frozen.py` | The same 16 sandboxes unmerged, merged per node and merged machine-wide, with ksmd stopped: placement only |
| `numa_replay.py` | Full trace replays by layout, KSM off or on (10000 × 20 ms, smart_scan off), 3 reps: everything together |

Layouts (`numalib.py`): **one** = everything on node 0. **two** = two servers, both on node 0. **split** = one server per node, each
with its own template. **split-rt** = split, but both templates on node 0. **allremote** = CPUs on node 1, all memory on
node 0. **auto** = one server, not pinned, kernel NUMA balancing on.

## Replays

Rollout, 3 reps. Extra command time is the sum over all commands, against KSM off in the same layout. All exit codes match.

| Layout | KSM merges | **Memory saved** | **Extra command time** | Merged pages on the other node |
|---|---|---|---|---|
| one (ksmd on the same node) | machine | 14.2 ± 0.2 % | +17.6 ± 0.8 % | – |
| one (ksmd on the other node) | machine | 14.0 ± 0.1 % | +17.0 ± 0.4 % | – |
| auto | machine | 13.3 ± 0.4 % | +18.0 ± 0.4 % | not measured |
| two | machine | 13.7 ± 0.2 % | +11.5 ± 0.5 % | – |
| split | machine | 13.9 ± 0.3 % | +11.4 ± 0.4 % | 43 % |
| split | per node | 11.6 ± 0.1 % | +10.3 ± 0.4 % | 0 % |
| split-rt | machine | 13.9 ± 0.1 % | +11.9 ± 0.1 % | 41 % |

(The scan-rate sweep's "+26 %" is the ratio of the two median command times. By that measure: one +26 %, two +17 %, split +15 %.)

GAF (4 sandboxes), split: 7.2 ± 0.8 % saved and +9.0 ± 1.0 % machine-wide; 4.1 ± 0.5 % and +7.5 ± 0.4 % per node.

![replays](results/numa-replay.png)

- **Merging across nodes is the better setting here.** Against one copy per node, total command time is 0.6 to 2.0 %
  higher by cohort and node. One copy per node gives up 17 % of the saving for Rollout and 43 % for GAF: the fewer
  sandboxes per node, the fewer duplicates inside one node.
- **The lower slowdown when split is not a NUMA effect.** Two servers on one node show the same (+11.5 %) as two servers on
  two nodes (+11.4 %). One server process with all 16 sandboxes is at +17 to +18 %, pinned or not. Probable cause, not
  tested: ksmd and the sandboxes compete for the server process's memory-map lock, and two processes halve that.
- **ksmd's node does not matter** (17.6 vs 17.0 %, within the spread).
- **All memory on the wrong node costs only +1.7 % command time** with KSM off, so these agents are not memory-bound.
- **End-to-end time rises by at most 1.6 %,** because agents mostly wait for the model.

## Same sandboxes, ksmd stopped

| Job (change vs the same sandbox unmerged) | Merged per node | Merged machine-wide |
|---|---|---|
| pytest, first run after merging | +12.3 % | +12.4 % |
| pytest, second run | 0.0 % | +0.1 % |
| git search, first / second run | +2.1 / +0.1 % | +2.1 / +0.3 % |
| Read a merged 64 MiB file, one sandbox at a time: random latency | −2.2 % | −4.0 % on its own node, **+17.2 % on the other** |
| Same file, sequential bandwidth | +0.1 % | +0.1 % on its own node, **−18.5 % on the other** |

- **The cost is paid once after merging, wherever the copy is.** It is gone on the second run. The likely causes are
  copying pages back on write and re-faulting them.
- For pytest there was no difference even with 84 % of node 1's merged pages on node 0.
- When all 16 sandboxes read the file at once, every merged state lost 10 to 12 % bandwidth, remote or not.

## Microbenchmark

![microbenchmark](results/numa-bench.png)

- **Data that fits in L3: a remote merged page costs nothing extra.**
- **Beyond L3, one reader:** 155 vs 113 ns per random read (+37 %), 6.8 vs 8.6 GiB/s sequential (−21 %).
- **Worst case, 16 readers × 256 MiB:** readers of remote copies drop from 6.7 to 2.1 GiB/s each (−69 %). The link
  between the sockets is probably full (not measured; `perf` isn't available for this kernel).
- **KSM can make reads faster:** with 8 processes per node × 16 MiB, one merged copy fits in L3 and separate copies
  don't: 37 vs 101 ns, 17.3 vs 6.7 GiB/s.
- **First write to a merged page costs 3 to 6 µs** (the kernel copies it back), local or remote.

## When to turn KSM on

| Situation | Setting |
|---|---|
| Memory limits how many agents fit, and they mostly wait for the model | On, `merge_across_nodes=1` |
| Many sandboxes stream large identical data that doesn't fit in L3 | On, `merge_across_nodes=0`, or off |
| Few sandboxes per node | `merge_across_nodes=1`, otherwise much of the saving is lost |
| Command latency or CPU matters more than memory | Off: it uses about 0.65 cores and adds 8 to 18 % command time |

- **Share the template across nodes before tuning KSM.** A second template copy costs 3072 MiB; KSM saves about
  105 MiB here. A remote template had no measurable cost (split-rt vs split with KSM off: −1.7 vs −1.4 % against one).
  Zeroboot can't share one template between two servers yet. One unpinned server does share it, but pays the higher KSM slowdown.
- **Unmerging does not undo placement.** After merging across nodes and `run=2`, 73 % of node 0's private pages
  stayed on node 1 (in the part with the 64 MiB file). With pinned memory nothing moves them back; use
  `migratepages <pid> <from> <to>`. The first version of the frozen test had this bug in its baseline; its data is kept as
  `results/frozen-split-drift.json` for this number only.
- **Kernel NUMA balancing did not clash with KSM** in these 80 s runs: it migrated only 1500 to 2500 pages per run,
  KSM on or off. Longer runs are not tested.

## Limits

- One task, one machine, about 80 s per run, at the aggressive scan rate. Other repos may read more memory (pandas, numpy).
- 16 sandboxes on 56 CPU threads, mostly idle. A fuller machine would load the socket link more.
- The "two" runs were added after the others, not interleaved; they are compared with their own KSM-off runs.
- Where the single merged copy lands depends on scan order and is not balanced: in the frozen test node 0's sandboxes
  had 1 % of their merged pages remote and node 1's had 84 %.
