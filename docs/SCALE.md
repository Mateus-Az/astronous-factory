# Scale measurements

Every number on this page is **simulated**: the agents, the requests and the files were generated, and no live agent ran.
The largest simulated saving was in notice grouping. Planning 10,000 simulated matters for one recipient took
4,953 ms before and 57 ms after. The five changes below removed repeated searches in specific simulated workloads.
The times, allocations and writes were measured locally. They cannot establish throughput with 1,000 live agents.
They were not measured again after the later review fixes in `roles`, `signals` and `precheck`.

## Method

One CPython 3.14.10 process ran at a time on a shared Linux x86-64 laptop with a 13th-generation
Intel Core i7. Each benchmark invocation had a 460 MB address-space ceiling and a 110-second alarm.
The largest process high-water mark observed in the sweeps was 95,124 KiB RSS, including fixtures.

- The three input sizes were **250 / 500 / 1,000 agents** (A) and **2,500 / 5,000 / 10,000 requests** (R).
  Stable numbered requests cycle through the agent IDs. Each module received the corresponding data it
  consumes, such as one event per request or one machine per agent. Rows are independent stress cases.
  They do not describe a single deployment or form an end-to-end latency budget.
- A decision is one execution of the operation in its row. Batch APIs return a plan, report or list.
  For record APIs the sweep processes the specified collection serially. Separate single-call probes follow.
  Fixtures, imports, garbage collection before each sample, measurement output and hashing were outside timing.
- Times are the median of three wall-clock samples using `perf_counter_ns`. A fourth execution with
  `tracemalloc` measured peak additional Python bytes with the result alive. This excludes prebuilt inputs,
  interpreter memory and untraced native allocations. Peak memory is never divided by the batch size.
- A Python audit hook rejected process launches and socket connections. No probe attempted one.
  Write counts are deltas of Linux `/proc/self/io` `wchar` across each timed call. They measure bytes
  submitted to write calls, excluding benchmark logs. Physical disk traffic and metadata writes are unknown.
  The first small collision scan wrote four bytes during temporary directory setup in both runs.
- Before uses the supplied working files, including pending edits. After uses the five patches together.
  In all 111 pairs the first 16 hex digits of SHA-256 over the returned Python representation matched.
  This compares return values only. The JSON writer returns `None`. Separate tests compared 300 mixed
  inputs per changed module directly with the starting code.

## Results by decision

Times in each column follow the three sizes above from smallest to largest. Peak bytes show **before / after**
at full scale. The child-process and written-byte counts at full scale were identical before and after
in all three timed samples. The first five rows are the changed paths.

| Module | Simulated operation | Simulated before ms | Simulated after ms | Simulated peak bytes (before / after) | Children | Bytes written |
|---|---|---:|---:|---:|---:|---:|
| notices | Plan R ordinary matters for one recipient, show 10 | 346.15 / 1614.08 / 4953.26 | 8.91 / 27.40 / 57.29 | 5,434,216 / 5,434,176 | 0 | 0 |
| precheck | Classify A hyphenated tests mentioned after R lines, none declared | 131.04 / 538.63 / 2281.44 | 1.31 / 2.56 / 5.85 | 294,503 / 162,646 | 0 | 0 |
| signals | Decide R new causes against R cases, A open at the cap | 93.45 / 409.26 / 1914.78 | 2.57 / 5.15 / 15.03 | 2,058,008 / 2,058,040 | 0 | 0 |
| roles | Check R changed paths in A equal-length directory scopes | 76.25 / 318.48 / 1205.27 | 2.75 / 5.85 / 13.51 | 2,572,976 / 2,639,304 | 0 | 0 |
| decomposer | Validate R migrations, one expansion and one contraction, A queued tasks | 36.61 / 106.43 / 401.42 | 27.41 / 45.71 / 73.26 | 2,121,320 / 2,121,320 | 0 | 0 |
| engine | Decide R queued subjects with A occupied slots and one full offer | 102.71 / 298.78 / 456.86 | 144.30 / 420.62 / 782.97 | 12,634,800 / 12,634,800 | 0 | 0 |
| schedule | Register R waits in one pool, free A slots and take one due page | 3.97 / 7.96 / 27.12 | 4.14 / 13.72 / 28.12 | 4,590,630 / 4,590,630 | 0 | 0 |
| state | List R requests including A live builder handles | 2.99 / 8.98 / 15.66 | 6.14 / 18.16 / 19.55 | 2,404,136 / 2,404,136 | 0 | 0 |
| coordinator | Order R candidates across ten projects, A in progress | 1.67 / 4.28 / 9.14 | 3.58 / 8.79 / 17.60 | 1,178,352 / 1,178,352 | 0 | 0 |
| worker | Post R observations to a new fact board and read pending facts | 0.68 / 1.51 / 2.82 | 1.31 / 3.49 / 5.72 | 1,740,728 / 1,740,728 | 0 | 0 |
| adapters | Decode R JSON result events from A agents | 2.25 / 5.01 / 9.97 | 3.08 / 12.17 / 11.14 | 4,797,102 / 4,797,102 | 0 | 0 |
| cli | Render the R-row request list, A in build | 9.47 / 19.88 / 43.08 | 12.55 / 37.24 / 71.20 | 4,965,392 / 4,965,392 | 0 | 0 |
| simulation | Find A requests ready to batch in a population of R | 0.61 / 1.19 / 1.58 | 0.51 / 1.35 / 2.79 | 165,600 / 165,600 | 0 | 0 |
| config | Diff A project limits with R profile entries | 6.41 / 15.06 / 44.94 | 10.10 / 27.46 / 61.20 | 3,179,536 / 3,179,536 | 0 | 0 |
| common | Atomically replace a sorted JSON map from R requests to A agents | 2.79 / 111.96 / 4.84 | 5.24 / 60.55 / 7.25 | 1,059,099 / 1,059,099 | 0 | 330,003 |
| panel | Build the R-row index, search for one agent and page | 0.98 / 2.38 / 4.76 | 1.44 / 6.93 / 12.54 | 3,168,880 / 3,168,880 | 0 | 0 |
| onboarding | Detect project traits from R paths under A directories | 44.69 / 103.46 / 205.16 | 74.67 / 180.10 / 304.68 | 3,193 / 3,193 | 0 | 0 |
| context_pack | Find neighbors of one area among R requests with A areas | 3.34 / 7.98 / 13.41 | 5.36 / 15.21 / 25.21 | 160,696 / 160,696 | 0 | 0 |
| lessons | Count R injections across A active lessons | 0.87 / 2.18 / 3.71 | 1.98 / 4.16 / 5.55 | 1,499,168 / 1,499,168 | 0 | 0 |
| messaging | Classify R messages to A recipients with no receipt | 0.13 / 0.31 / 0.53 | 0.16 / 0.56 / 1.16 | 85,224 / 85,224 | 0 | 0 |
| rulebook | Match R paths under A directories against one cached glob | 0.50 / 1.06 / 2.31 | 0.87 / 1.90 / 3.37 | 1,822 / 1,822 | 0 | 0 |
| bounded_process | Read the clean flag of R synthetic exit results | 0.09 / 0.19 / 0.63 | 0.16 / 0.37 / 0.73 | 416 / 416 | 0 | 0 |
| metrics | Summarize R histories with one transition each and A open | 5.26 / 11.15 / 24.38 | 6.61 / 31.45 / 49.86 | 2,494,575 / 2,494,575 | 0 | 0 |
| output_digest | Find error units in R log lines, every tenth line an error | 13.27 / 29.24 / 56.43 | 17.62 / 52.87 / 110.38 | 129,494 / 129,494 | 0 | 0 |
| collision | Carry R collisions across A unchanged branches sharing one file | 6.32 / 20.10 / 77.31 | 11.92 / 25.90 / 79.62 | 1,373,960 / 1,373,980 | 0 | 0 |
| evaluation | Compare R file fingerprints, A changed | 0.28 / 0.75 / 1.54 | 0.54 / 1.23 / 2.63 | 1,573,392 / 1,573,392 | 0 | 0 |
| merge_train | Plan R candidates in eights with A held one-branch attempts | 19.22 / 55.67 / 220.39 | 30.44 / 86.89 / 290.13 | 4,549,048 / 4,549,048 | 0 | 0 |
| mutation | Extract added lines in R single-line file changes | 2.63 / 7.00 / 12.72 | 7.00 / 12.47 / 25.85 | 6,714,402 / 6,714,402 | 0 | 0 |
| visual_check | Plan R captures across A profiles | 1.37 / 2.35 / 4.55 | 1.81 / 4.15 / 9.49 | 2,005,704 / 2,005,704 | 0 | 0 |
| machines | Choose a machine from A samples and R recent choices | 3.47 / 3.66 / 7.02 | 3.80 / 8.15 / 15.81 | 461,152 / 461,152 | 0 | 0 |
| model_policy | Group R outcomes across A models | 0.71 / 1.73 / 3.44 | 1.60 / 2.98 / 4.24 | 591,024 / 591,024 | 0 | 0 |
| usage | Summarize R runs on A accounts | 27.78 / 60.98 / 151.51 | 37.95 / 118.95 / 234.37 | 8,340,944 / 8,340,944 | 0 | 0 |
| cleanup | Resolve R process IDs against A synthetic live rows | 9.85 / 35.06 / 136.34 | 13.25 / 55.82 / 161.63 | 422,392 / 422,392 | 0 | 0 |
| guard | Count R recent denials across A rules | 2.44 / 2.53 / 5.29 | 3.00 / 4.85 / 12.35 | 936,088 / 936,088 | 0 | 0 |
| loop_guard | Evaluate A histories of ten steps each | 4.16 / 7.93 / 16.70 | 5.62 / 11.45 / 34.32 | 398,120 / 398,120 | 0 | 0 |
| sandbox | Classify R launches using A protection profiles | 0.60 / 0.92 / 2.01 | 0.76 / 1.64 / 3.89 | 85,832 / 85,832 | 0 | 0 |
| secrets_gate | Parse paths and added lines for R file changes | 4.86 / 10.73 / 23.02 | 11.25 / 26.68 / 45.92 | 6,917,359 / 6,917,359 | 0 | 0 |

The unchanged paths show substantial timing noise. For example, the full engine pass rose from 457 to
783 ms with identical allocated peaks and output hashes. The middle JSON write was slower than the largest
write in both runs. The machine was in use and the two sweeps were separate. Small differences cannot be
attributed to the patches.

## What grew faster than the inputs

We ranked cases with a repeated scan visible in code and superlinear measured growth by full-size baseline
time. Quadrupling both dimensions took roughly 11 to 20 times as long for the five selected cases.
The engine was slower than migration validation at full size, but its full pass grew about 4.4 times.
The operation-count tests exercise the removed scans without time thresholds.

| Path | Work removed | Remaining cost or trade-off |
|---|---|---|
| notices | Each matter searched the eligible list, even when the lists were identical. Grouping now filters by urgency during quiet hours. | Sorting still orders recipients and matters. Delivery limits and quiet hours can both hold a group. |
| precheck | Each undeclared simple name searched the entire source. A shared token pass collects mentions and sets separate absent names. | Dotted and other punctuated names retain individual boundary searches. |
| signals | Each new cause counted every open case. One initial count now tracks openings and closures in decision order. | Cases are still copied. Closing frees capacity but leaves the window count intact. |
| roles | Every file tried literal paths as globs. Lookups now use sets for exact paths and directory prefixes. | The prefix index cost about 65 KiB extra. Each path still tries distinct directory lengths and unmatched globs. |
| decomposer | Each migration searched the contraction's full dependency list. Validation now builds one membership set. | The temporary set takes space proportional to distinct dependencies. Error order follows the migrations. |

Three further candidates remain. Merge planning rebuilds the attempted branch set for each proposed batch
and live batch. Cleanup searches the cached process list for each ID. Incremental collision scanning still
enumerates pairs on a shared file and rebuilds the unchanged branch set for each previous collision.
The collision fixture supplied an unchanged base and bypassed Git. Cleanup used simulated process listings.

## Single-call probes

These additional measurements used the patched copy and full-size fixtures. Each call started zero
processes and wrote zero bytes. They include Python call overhead and are particularly sensitive to load.
Zero traced bytes means the call needed no additional traced allocation in that sample.

| Module | One simulated operation | Simulated median microseconds | Simulated peak bytes |
|---|---|---:|---:|
| engine | Decide one waiting subject against the full fact and reservation maps | 458.35 | 33,043 |
| worker | Post a fact already sent on a board with R sent entries | 23.85 | 136 |
| cleanup | Miss in a cached A-process table | 157.49 | 560 |
| loop_guard | Evaluate ten steps for one agent | 197.14 | 4,416 |
| messaging | Determine one message state with no receipt | 12.20 | 0 |
| rulebook | Match one path against a cached glob | 14.81 | 1,318 |
| sandbox | Classify one protection set | 14.76 | 472 |
| bounded_process | Read one synthetic result's clean flag | 8.20 | 0 |

## Reproduction and limits

The companion `measure.py` ships with the scale report and raw JSON Lines measurements. Run these commands
from the repository root with the script in the parent directory. Run each command separately on each
version, using the same Python environment and a writable temporary directory.

```sh
export PYTHONPATH=src PYTHONHASHSEED=0 TMPDIR="$PWD/.."
python3 ../measure.py comparisons
python3 ../measure.py alerts notices
python3 ../measure.py alerts signals
python3 ../measure.py survey
python3 ../measure.py units
```

The sweep covers one representative operation per functional module plus scheduling and CLI simulation.
The delivery and execution packages contain only descriptions. No timings exist for empty packages.
The default flow was exercised with a full factory and all subjects due. This exceeds a normal cycle page.
Signals used the pure decision function directly, bypassing source limits. Onboarding used file names only.
The probes did not run agents, Git, commands, servers, checks on real projects, actual sandboxes or image captures.
Live contention, persistence costs beyond the JSON snapshot, process launch costs, network latency,
steady-state memory, tail latency and behavior on other machines remain unmeasured.
