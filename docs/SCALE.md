# Scale

What was measured and what it does not prove. The target is 1,000 agents at the same time and 10,000 waiting requests.

## How to measure
```sh
export PYTHONPATH=src
python3 -m tests.load.simulate --folder DIR      # 10,000 requests, 1,000 agents, 20 machines; DIR on a real disk
systemd-run --user --scope -p MemoryMax=2G python3 -m tests.load.simulate --real-agents 200 --requests 400
```

The first takes about 11 minutes. Both print JSON and fail when work was lost or done twice. `--profile FILE` adds a profile.

## What is real and what is simulated
| Part | Large run | Run with processes |
|---|---|---|
| Coordinator: process, HTTP, SQLite, every decision | real | real |
| Worker | real loops (heartbeat, claim, results), 20 in one process | 4 real processes |
| Agent | **a timer**: 20 to 40 s for a build, 5% die, 5% of reviews and 2% of checks fail | a shell script that commits for 30 s |
| Git, gates, network | simulated; commits are names in memory | real Git on the same disk, trivial gates, no network |

Faults of the large run: one of ten accounts runs out of quota; one machine disappears for ever; one loses its network, its work is given to
others, and it returns a minute later with late results. No AI model ran.

## Results
Laptop with 20 threads and 38 GB, shared with other work, Python 3.14, memory limit 2 GB. One run of each, so small differences mean
nothing; the other changes made to the code between the two runs are in "after" too. The worst cycles were not explained.

| 10,000 requests, 1,000 simulated agents, 20 machines | Before | After | Target |
|---|---:|---:|---:|
| Decision cycle p50 / p95 / p99 / worst, ms | 43 / 165 / 337 / 2,729 | 9 / 59 / 148 / 4,812 | p95 200 |
| Cycle with 500 subjects at once (start), p95, ms | 347 (7 cycles) | 274 (3 cycles) | 200, **missed** |
| Order of an agent to a machine holding it, p50 / p95, ms | 55 / 1,789 | 31 / 122 | p95 50, **missed** |
| Same for a command, p50 / p95, ms | 21 / 206 | 17 / 104 | p95 50, **missed** |
| Place of an agent empty between two jobs, p50 / p95, ms | 403 / 4,026 | 131 / 2,470 | none |
| Coordinator memory, highest, MB | 367 | 283 | 300 |
| Database and its log at the end, MB | 4,930 | 478 | none |
| Time to land all, s; mean agents at work in the middle | 740; 711 | 635; 859 | none |
| **Lost / run twice at once / answered twice / merged twice** | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | 0 |

With processes: 200 agents at once, 800 in total, 400 requests merged in 117 s; whole group 791 MB, coordinator 94 MB, each worker 65 MB;
nothing lost, run twice or merged twice. In two earlier runs a merge not proved within 2 s was ordered again and changed nothing.

## What was slow, and what changed
1. The log of the database never started again while somebody was reading, and grew to gigabytes. It now restarts at 64 MB.
2. A freed place woke two requests of every project that could use it. It now wakes two in all.
3. Every merge told all open requests again that they are not merged. A fact now changes only when its answer does.
4. A worker that waited for work said once how much room it had. The wait now ends when a finished job made room.

Decisions are one thread, and in the busy part it was at its limit: 36 agents started each second, on average. Describing
the offers of each account and machine costs most. Real builds last minutes and not 30 s, so 1,000 of them need far fewer decisions.

## What 1,000 real agents need
**Nobody ran this.** It is arithmetic from the numbers above and one real agent command line seen on the laptop, at 0.4 to 0.5 GB.

- **Memory:** 0.5 GB each is 500 GB before any build or test. With 1 GB each and a reserve, about 20 machines of 64 GB. Memory ends first.
- **Accounts:** 1,000 divided by what one account may run at once and, above all, by its quota: at 20 each, 50 accounts. Whether a provider
  allows several is for you to check in its terms. No quota was measured here.
- **Machines:** gates and tests need processors; here they took none. Plan them from your own test times.
- **Coordinator:** one process, 300 MB, one processor, and about 50 KB of disk for each request until old records are removed.
