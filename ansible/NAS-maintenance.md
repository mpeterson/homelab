# HA NAS maintenance and recovery

**No live change is authorized by this procedure.** The only automated step
is observation. Do not use `just ansible nas` for maintenance: it configures
Samba. Never restart NFSD on the owner as a workaround.

## Collect evidence

With the private inventory selected, run:

```sh
just ansible playbook nas_preflight.yaml --check
```

Require two distinct hosts in the recap, both reachable, and evidence from
both. Ansible can exit successfully for an unmatched inventory. Do not use
limits, tags or task skipping. The probe runs even in check mode and uses
only local queries and cached DNF metadata, not a repository refresh.
`placement` is `[owner, standby]`, not inventory order. Resource counts
summarize the full ID/agent comparison. `builds` lists installed DKMS
builds, not proof of bootability. A single stack sample cannot establish
the duration or cause of a wait.

Stop on incomplete, stale or conflicting evidence. A failed fencing event
remains visible even after a successful retry. Review the complete history
and cause; do not clear history to get a green result. Persistent callback
waits require a separately approved incident handoff plan, not an ordinary
rolling update. A clean report does not test fencing, backups, package
compatibility or client recovery.

## Prepare a recovery point before scheduling

1. Record the owner, standby, current DC, `pcs status --full`, constraints,
   fencing history and resource inventory privately. Check `zpool status -xv`
   on the owner, errors, scrub/resilver activity and recent sync latency.
   Confirm no imports on the peer and no automatic shared-pool import via
   ZFS cache, scan, initramfs or custom units on either boot path.
2. Verify SCSI reservations cover all shared devices and both node identities.
   Review quorum policy (`ignore` does not isolate a partition), unfencing,
   persistent standby across reboot and evidence of a successful isolation
   test in both directions. A running fence agent is not proof. If missing,
   arrange a separately approved fencing exercise before proceeding.
3. Verify recent independent data backups with a restore test. Save private
   copies of the CIB, exports, host IDs, package manifest and boot settings.
   Verify console access and a restorable **OS-only** image for each VM
   including boot/EFI. Rehearse recovery isolated from cluster networking
   and shared disks. Never snapshot/revert shared data or replay a stale
   cluster configuration into a live pair.
4. Select and pin a supported AlmaLinux 9 transaction. Confirm the exact
   kernel includes [the callback fix](https://github.com/torvalds/linux/commit/036ac2778f7b)
   via [ALSA-2025:20518](https://errata.almalinux.org/9/ALSA-2025-20518.html)
   or a superseding erratum. The RPM floor is a screen, not proof. Verify
   signed stable ZFS userspace and matching DKMS RPMs against that EL minor,
   both kernels and current pool features. Reject testing, downgrades and
   unreviewed dependencies. Review fresh metadata and transaction on an
   isolated clone, including matching kernel-devel, build tools, initramfs,
   free space, HA mixed-version support and any service restarts.
5. Rehearse the exact transaction and fallback boot on the clone. Preserve
   the running kernel and initramfs. Check `dkms status`, `modinfo -k <release> zfs`
   and module loading for **both** boot paths. DKMS replacement can remove
   the previous module; neither selecting an old kernel nor DNF history undo
   restores the old stack. Require a tested OS image restore if either fails.

## Approved maintenance window only

1. Agree on an operator, console access, outage budget, explicit stop times,
   recovery owner and client checks. Quiesce writers as agreed, including
   iSCSI consumers. Capture baseline RPC counters, export availability,
   SMB access and iSCSI sessions/multipath. Keep NFS hard mounts unchanged.
2. Recheck both views immediately before acting. Update only the confirmed
   empty, persistent standby using the rehearsed transaction. Verify both
   DKMS builds and boot entries before a one-shot candidate boot with the
   known-good default retained. Monitor from console and owner. Require the
   expected kernel, loaded ZFS version, healthy membership, intact fencing,
   zero standby resources/imports and uninterrupted owner I/O. Verify the
   candidate default persists before allowing it to own data.
3. **Separate handoff approval:** verify no conflicting constraints or
   automatic failback. Use Pacemaker to make the updated peer eligible,
   then place the old owner in standby under observation. Track the entire
   resource set, not just the VIP. Require clean release or proven fencing
   before new ownership. Never force an import, bypass fencing, upgrade
   pool features or assume moving the VIP moves NFSD. Check exports and
   NFSv4 recovery independently on the new owner.
4. Verify exactly one ONLINE pool, the VIP, all targets/LUNs and Samba on
   the new owner. Require healthy client I/O and the checks below through
   the agreed soak. Keep the old host untouched as the recovery peer.
   Only after acceptance and renewed approval repeat the standby procedure
   on that host. Recheck both views and record the intended final placement;
   do not automatically fail back.

## Stop and recover

- **Before handoff:** leave the owner serving. Keep the candidate in standby.
  If boot or DKMS fails, use the console to boot the proven fallback or
  restore the isolated OS image. Verify identity, current cluster state and
  absence of imports before rejoining in standby.
- **During handoff or on lost contact:** stop orchestration. Treat ownership
  as unknown until confirmed independently. Require verified isolation of
  the losing node and exclusive storage access before any restart or move.
  Escalate if fencing, an export or a resource stop stalls. Never race a
  timeout with a second promotion.
- **After handoff:** if clients regress, quiesce writes and get approval
  for a reverse Pacemaker handoff to the unchanged, verified peer. Apply
  the same release, fencing and client gates. Restore only a non-owner.
  If neither peer is proven safe, stay stopped and escalate.

## Verify the original failure

Use a disposable client with no other mounts to this server and a dedicated
scratch export. Repeat normal NFSv4.2 hard mounts with `nconnect=16`, I/O,
close and final unmount at least ten times idle and ten times with concurrent
writes from a **different** client. Record durations, RPC counter progress
and NFSD stacks before and after. Stop on a stalled unmount, persistent
`nfsd4_shutdown_callback` or `nfs4_destroy_clientid`, RPC stalls or I/O
errors. Do not use lazy/forced unmounts. Test clean pod termination and a
separately approved normal Talos worker drain without forced removal.

Compare `zpool iostat -v 1`, `/proc/spl/kstat/zfs/nibbler/txgs` and kernel
logs with baseline under writes. Investigate long transaction-group syncs
and `dmu_tx_wait` separately; the NFSD fix does not establish ZFS health.
