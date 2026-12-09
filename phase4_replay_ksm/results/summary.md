| cohort | tag | sandboxes | M_avg NoComp (MiB) | M_avg KSM (MiB) | **KSM saving S** | wall NoComp (s) | slowdown | ksmd CPU (s) | exit codes match | reps |
|---|---|---|---|---|---|---|---|---|---|---|
| aiohttp-f0d74880deec-gaf | - | 4 | 207.0 ± 0.5 | 199.8 ± 0.7 | **3.5 ± 0.5 %** | 79.0 ± 0.1 | 1.008× | 42.8 ± 0.5 | 720/720 | 3 |
| aiohttp-f0d74880deec-gaf | fresh1209 | 4 | 224.2 ± 0.2 | 214.1 ± 0.5 | **4.5 ± 0.1 %** | 79.0 ± 0.1 | 1.007× | 43.7 ± 0.4 | 720/720 | 3 |
| aiohttp-f0d74880deec-rollout | - | 16 | 679.7 ± 1.3 | 609.2 ± 4.4 | **10.4 ± 0.6 %** | 80.7 ± 0.1 | 1.011× | 46.3 ± 0.2 | 2778/2778 | 3 |
| aiohttp-f0d74880deec-rollout | fresh1209 | 16 | 764.4 ± 1.6 | 684.1 ± 0.4 | **10.5 ± 0.1 %** | 80.6 ± 0.1 | 1.013× | 47.6 ± 0.1 | 2778/2778 | 3 |
