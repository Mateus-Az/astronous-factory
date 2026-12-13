# machines

Package `astronous.routing.machines`. Picks a machine by kind of work and measured free capacity, gives out slots with an owner
and a deadline, and reports idle paid machines. It reads measurements that others write and never connects to a machine.

## How it decides

1. **Out:** disabled, marked `out`, `preparing`, failing probes, unreachable, no reading or an old one, below a minimum, without a
   free slot, or not listed for that work. Every refusal carries its reason. What was not measured never counts as free.
2. **Free share, 0 to 1:** free load (0.4), free CPU (0.3) and free slots (0.3), divided by 1 + queue. GPU work uses the busier of CPU
   and GPU.
3. **Headroom:** the free share times the machine's compute as a share of the largest candidate. Compute is cores times
   `build_speed`, the measured speed of one core, so a busy 48-core machine can beat an idle 12-core one, and a faster
   12-core one can beat a slower 48-core one. A figure counts only when every candidate reports it: an unmeasured machine never
   looks slower or faster than the others. A paid machine that is idle gets `idle_paid_bonus` on top.
4. **Ties:** shorter queue, more processors, then id. The same facts in any order give the same choice.
5. A choice counts as queue for `recent_choice_seconds`, so requests in the same second spread out.
6. `jobs` is the parallelism that fits in free memory and processors.
7. A **pinned** request runs on its machine or is refused. Work that `measures_time` runs only on `reference_environment`.

Unused for `idle_window_minutes` without a break, a paid machine becomes an alert: `reroute_work`, `send_gpu_work` (only the GPU is
idle) or `consider_shutdown` (only when the queue is known and empty). `preparing` becomes a failure after `preparation_minutes`.

## Configuration

`$ASTRONOUS_HOME/config/machines.yaml`, over `defaults.yaml`, which explains each policy value. Unknown keys are refused.

```yaml
policy: {reference_environment: linux-a, minimum_free: {disk_gb: 20}}
machines:
  - {id: machine-a, host: machine-a, environment: linux-a, cpu_slots: 4, work: [build, test]}
  - id: machine-b
    host: machine-b-container      # builds here
    gpu_host: machine-b            # GPU work here: the container cannot see the GPU
    paid: true
    hourly_cost: 0.80
    gpu_slots: 3
    work: [build, capture]
```

Readings go to `$ASTRONOUS_HOME/machines/samples.json`: `{"machines": {"machine-a": {"measured_at": 1800000000, "reachable": true,
"load1": 2, "cpu_count": 16, "cpu_percent": 9, "free_memory_gb": 40, "free_disk_gb": 90}}}`. Optional: `build_speed`, `gpu_percent`, `queue`,
`free_gpu_memory_gb`, `cpu_slots_used`, `gpu_slots_used`.

## API

`MachineRouter(root, load_catalog(path))`: `choose`, `reserve`, `release`, `reservations`, `set_state`, `record_probe`,
`record_samples`, `idle_report`, `diagnose`. The same as commands, with JSON output and exit code 0 (yes), 1 (no) or 2 (error):
`python3 -m astronous.routing.machines choose build --pinned machine-a`. Run `record-samples` every few minutes.

## Limits

- An expired reservation frees its slot but does not stop the process; it stays listed, with owner and pid, as a trail for cleanup.
- State is one small JSON file per subject, rewritten on change. A router parses a file again only when its inode, time or size changed,
  so a long-running caller does not re-read a thousand reservations per request.
- `probe_failures_to_exclude` must be 1 or more.
