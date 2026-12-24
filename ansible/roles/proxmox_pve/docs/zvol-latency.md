# Cross-pool ZVOL latency

Separate pools do not isolate Linux ZVOL workers. On OpenZFS 2.2.9, a
slow pool can occupy every worker on one queue. An unrelated request
assigned to that queue can then wait for the slow pool's transaction
group (TXG), even when its own disk is idle. This reproduced in a VM;
the production incident in [#1173](https://github.com/mpeterson/homelab/issues/1173)
had matching stacks and queue saturation but no per-request trace.

**Keep the host defaults outside an approved trial.** Inline dispatch
protected the other pool in the lab. It does not make the busy disk
faster and can block the submitting QEMU thread instead. This is a
host-wide tradeoff, particularly for guests without dedicated I/O threads.

## Reproduction

Use a disposable Linux VM with no production data, attached host disks,
or shared mounts. The ARM64 lab used 8 vCPUs, 8 GiB RAM, Linux 6.8,
upstream OpenZFS 2.2.9 kernel modules and Ubuntu 2.2.2 user tools.

1. Use two separate 1 GiB tmpfs-backed loop devices. Put `dm-delay` on
   the slow one only, with zero read delay and 4 ms write delay. Create
   one pool per device, `ashift=12`, `sync=standard`, compression off,
   and sparse 16 KiB-block ZVOLs (4 GiB slow, 16 GiB fast). Only touch
   the ranges below; the volumes are deliberately thin-provisioned.
2. Match the 64-CPU production queue geometry explicitly: `zvol_threads=64`,
   `zvol_num_taskqs=8`, `zvol_use_blk_mq=0`. Cap ARC at 1 GiB and use
   a scaled 128 MiB dirty-data budget, not the production 4 GiB.
3. Run fio 3.36 with `libaio`, direct I/O, repeatable random offsets,
   buffer refills and 25 seconds per profile. Use 1 MiB sequential writes
   or 64 KiB random I/O (25% reads) in the first 384 MiB. For distributed
   I/O use eight 16 MiB windows spaced 512 MiB apart, one job per window,
   depth 16 each. Leave the slow pool populated between runs.
4. Concurrently issue one 4 KiB `O_DSYNC` write at a time on the fast
   ZVOL. For probe number `i` starting at 1 use byte offset
   `(i % 32) * 512 MiB + (i % 127) * 4096`. Measure each `pwrite`
   with a monotonic clock and sleep 5 ms after completion. Record
   `/proc/spl/taskq`, both pools' TXG `stime` and fio throughput.
5. Run all profiles with `zvol_request_sync=0`, then `1`, then `0`,
   draining pending writes between trials. Verify pool health after
   each pass. Do not disable synchronous writes.

## Results

Fast-pool probe p99 and maximum in milliseconds, with slow-pool aggregate
throughput in MiB/s. Each cell is **before / inline / restored**.

| Load and total queue depth | Probe p99 | Probe maximum | Throughput |
| --- | ---: | ---: | ---: |
| Sequential 32 | 3459 / 0.22 / 3610 | 3531 / 1.29 / 4168 | 10.89 / 10.15 / 9.78 |
| Random 32 | 1154 / 0.36 / 1196 | 1172 / 27.07 / 1229 | 12.07 / 11.48 / 11.39 |
| Distributed random 128 | 2360 / 0.36 / 4243 | 2360 / 4.18 / 4243 | 14.60 / 12.80 / 12.44 |
| Single-region random 128 | 1140 / 0.70 / 1260 | 1189 / 4.41 / 1357 | 12.16 / 11.54 / 11.57 |

This closed-loop probe stops submitting while stalled. Some baseline
runs had fewer than 100 probes, so p99 is the maximum in those runs.
Throughput drifted as the small pool fragmented. An earlier random trial
fell from 35.81 to 25.09 MiB/s inline. These are mechanism tests, not
NVMe benchmarks, a migration speed recommendation, or a Nethermind replay.

During a five-minute playbook trial, repeating each profile for 45 seconds
gave fast-pool p99 of 0.19–0.49 ms and a worst probe of 15.23 ms across
32,004 writes. The busy pool still had write p99 up to 4.60 seconds.
On the fast pool alone, 16 KiB direct random I/O (70% reads, depth 32)
delivered 173k / 161k / 189k IOPS in 15-second runs. Both stopping the
service early and letting it expire restored mode `0`.

## Comparison with upstream

- [Queue selection](https://github.com/openzfs/zfs/blob/zfs-2.2.9/module/os/linux/zfs/zvol_os.c#L594-L607)
  hashes the ZVOL, 512 MiB region and hardware queue. The
  [maintainer's explanation](https://github.com/openzfs/zfs/pull/15992#issuecomment-2277693287)
  describes lock contention, not pool isolation. A single 64-worker
  queue still produced a 419 ms outlier. Eight queues of 64 workers
  protected depth 32 but still stalled for 1087 ms at depth 128 in one
  region. Both sizing knobs require module reload, normally a reboot on
  a ZFS root host. Reducing fio depth to four helped but does not bound
  aggregate in-flight requests from multiple VMs.
- [OpenZFS write throttling](https://openzfs.github.io/openzfs-docs/Performance%20and%20Tuning/ZFS%20Transaction%20Delay.html)
  is workload-specific. Reducing the dirty budget from 128 to 32 MiB
  still left sequential and random probe maxima of 868 and 382 ms.
- [A Proxmox writeback report](https://github.com/openzfs/zfs/issues/18995)
  describes similar symptoms with buffered I/O. Both sampled production
  data disks were open with `O_DIRECT`, and direct fio reproduced the
  stalls. Buffered writeback is not necessary for this failure.
- [The dispatch path](https://github.com/openzfs/zfs/blob/zfs-2.2.9/module/os/linux/zfs/zvol_os.c#L640-L709)
  warns of throughput loss when a submitter blocks. The
  [corrected manual](https://github.com/openzfs/zfs/pull/18887) confirms
  `zvol_request_sync` affects both submission paths. It changes where
  work runs, not the ZFS `sync` property.

## Temporary production trial

Only after approval, with healthy quorum, out-of-band access, no active
migration and independent monitoring, choose the host with at most one
control-plane VM. Verify the other members can maintain quorum. Do not
generate load, trigger resync, or move guests to create a test case.
Record baseline guest responsiveness, actual workload progress, p99 and
worst flush times, I/O pressure and `zpool iostat -ly 1` under comparable
natural load. Agree on a throughput floor before starting.

```sh
just ansible playbook proxmox_pve/zvol_canary.yaml --limit HOST --check
just ansible playbook proxmox_pve/zvol_canary.yaml --limit HOST
```

The standalone playbook requires initial mode `0`. A transient systemd
service sets `1` for five minutes and restores `0` on exit even if SSH
disconnects. No boot configuration, reboot or persistent host tuning.
Check the actual value on the host; a successful playbook means the trial
started, not that it passed.

```sh
cat /sys/module/zfs/parameters/zvol_request_sync
systemctl status zvol-inline-canary.service
```

Stop early on a stalled guest, throughput below the agreed floor, pool
errors, leader loss, API timeouts, controller restarts, or etcd WAL fsync
p99 at or above 10 ms or backend commit p99 at or above 25 ms. Monitor
these directly if etcd metrics are not scraped. On the trial host:

```sh
systemctl stop zvol-inline-canary.service
cat /sys/module/zfs/parameters/zvol_request_sync
```

After early stop or expiry verify `0`, pool health and guest recovery.
If the service failed to restore `0`, restore it as root with
`echo 0 > /sys/module/zfs/parameters/zvol_request_sync` and verify again.
An idle window or missing measurements are inconclusive. Do not persist
the setting on that basis.
