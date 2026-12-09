Percent of private pages (or bytes), averaged over replay time; mean ± sd over replays.

| | rollout | gaf |
|---|---|---|
| **KSM ceiling: freed by merging all identical pages** | 16.8 ± 0.1 | 7.6 ± 0.0 |
| – of which: duplicates within one sandbox | 2.6 ± 0.0 | 2.0 ± 0.0 |
| all-zero pages | 1.7 ± 0.0 | 1.6 ± 0.0 |
| identical to own template page | 4.8 ± 0.0 | 4.3 ± 0.0 |
| template page at that address was all-zero | 1.0 ± 0.0 | 0.9 ± 0.0 |
| 1–64 bytes differ from template page | 23.4 ± 0.0 | 22.6 ± 0.0 |
| 65–1024 bytes differ | 5.1 ± 0.0 | 4.9 ± 0.0 |
| > 1024 bytes differ | 66.7 ± 0.0 | 68.1 ± 0.0 |
| template delta at most half a page | 54.9 ± 0.1 | 54.6 ± 0.0 |
| saved by zlib per page | 73.3 ± 0.0 | 73.2 ± 0.0 |
| saved by template delta + zlib | 57.9 ± 0.1 | 57.6 ± 0.0 |
| saved by the better of the two | 76.6 ± 0.0 | 76.3 ± 0.0 |
| saved by merging, then the better of the two | 80.0 ± 0.0 | 77.5 ± 0.0 |
| saved by merging, then also sibling delta | 80.0 ± 0.0 | 77.6 ± 0.0 |

By agent progress (each sandbox at the same share of its own commands):

| cohort | progress | private MiB/sandbox | KSM ceiling % | same as ≥ 1 sibling % | same as majority % | majority, all guest pages % | template delta ≤ half page % |
|---|---|---|---|---|---|---|---|
| rollout | 25 % | 38.1 ± 0.0 | 22.7 ± 0.2 | 17.4 ± 0.8 | 8.8 ± 0.1 | 98.81 ± 0.00 | 56.4 ± 0.0 |
| rollout | 50 % | 64.3 ± 0.0 | 19.0 ± 0.0 | 9.9 ± 0.0 | 5.8 ± 0.0 | 97.83 ± 0.00 | 48.6 ± 0.0 |
| rollout | 75 % | 71.9 ± 0.0 | 15.8 ± 0.0 | 9.2 ± 0.0 | 5.7 ± 0.0 | 97.65 ± 0.00 | 55.1 ± 0.0 |
| rollout | 100 % | 77.6 ± 0.0 | 13.5 ± 0.0 | 8.5 ± 0.0 | 6.1 ± 0.0 | 97.62 ± 0.00 | 58.5 ± 0.0 |
| gaf | 25 % | 37.4 ± 0.0 | 12.8 ± 0.6 | 13.7 ± 1.0 | 10.0 ± 1.1 | 98.90 ± 0.01 | 56.2 ± 0.1 |
| gaf | 50 % | 77.2 ± 0.0 | 7.5 ± 0.0 | 5.9 ± 0.1 | 4.7 ± 0.2 | 97.27 ± 0.01 | 48.1 ± 0.0 |
| gaf | 75 % | 87.5 ± 0.0 | 7.6 ± 0.0 | 5.9 ± 0.0 | 4.5 ± 0.2 | 97.18 ± 0.01 | 57.0 ± 0.0 |
| gaf | 100 % | 87.8 ± 0.0 | 7.8 ± 0.0 | 5.9 ± 0.0 | 4.8 ± 0.2 | 97.18 ± 0.01 | 57.5 ± 0.1 |

KSM ceiling by cohort size (progress sets, mean over 25–100 %, random subsets):

| cohort | 1 | 2 | 4 | 8 | 16 |
|---|---|---|---|---|---|
| rollout | 3.2 ± 0.0 % | 8.3 ± 0.1 % | 11.2 ± 0.0 % | 15.4 ± 0.1 % | 17.8 ± 0.1 % |
| gaf | 2.7 ± 0.0 % | 6.2 ± 0.1 % | 8.9 ± 0.1 % | – | – |
