# Rolling NAS maintenance

`just ansible nas-update` **inspects only**. `just ansible nas` configures Samba;
it is not an update command. This workflow targets the two AlmaLinux 9 guests
sharing the `nibbler` pool, not arbitrary Pacemaker clusters.

**Use manual approval and a planned workload outage for transfers.**
The [first rehearsal](https://github.com/mpeterson/homelab/issues/1202#issuecomment-8181303820)
exposed a read-only 32 KiB placeholder during live iSCSI reconnection. Cleanly
detach clients before moving service and keep them offline until every real
LUN is mapped. This avoids depending on seamless recovery; it does not fix
[live failover](https://github.com/mpeterson/homelab/issues/1208).
The [production incident](https://github.com/mpeterson/homelab/issues/1208#issuecomment-8216860318)
also affected already-mounted sessions. Pod readiness and a later correct
server mapping did not prove that the initiator had recovered.
In the lab, a kernel NFS export reference survived the final unmount.
The ZFS agent's first export failed with a busy dataset and triggered fencing.
Require a demonstrated safe release and recovery path before production
handoff, not automatic failback.
Have a second operator or independent console available. Never work on the
active node, force an import, change pool features, restart NFSD on the active
node or weaken fencing to make a check pass.

## Set up once

Use one designated controller account, the repository's mise tools and the
private `ANSIBLE_INVENTORY`. The two `nas_nodes` inventory names must start
with the corresponding short cluster names (for example `nas-01.example.org`).
Use SSH for both NAS hosts with the normal admin user and sudo. Only the
controller uses a local connection. Do not use host limits, tags,
`--start-at-task`, multiple controllers, or simultaneous manual maintenance.
The controller journal is a local interlock, not a distributed cluster lock.

Copy the commented `nas_update` example from
[sample inventory](../../sample_inventory/group_vars/nas.yaml) into private
NAS group variables. Review the enabled repository allowlist and the exact
upstream-final OpenZFS RPM release on every run. Keep the existing `zfs-testing`
source for ZFS and DKMS. Do not choose a lower version or a release candidate.
Cross-name replacements are denied by default. If RPM metadata declares an
intentional rename, review it and list the old and new package names under
`nas_update.obsoletes` for this run only. The replacement must be unique,
match the installed version's Obsoletes dependency and preserve architecture.
Review the exact `obsoleted` pairs in the staged transactions. This cannot
authorize pruning install-only packages or dropping a package without replacement.
Map each Talos node IP in `10.3.0.0/24` to its unique current iSCSI initiator
IQN. Obtain these from the node configuration, not by guessing from socket
order. Update the map after reprovisioning a node. Keep all host-specific
identifiers and the run journal out of Git.

## Inspect and prepare

```sh
just ansible nas-update
just ansible nas-update prepare stage
```

Inspection compares both cluster views, local pool and VIP placement, SCSI
device visibility, exports, boot state, blocked NFSD threads and connected
clients. Missing or ambiguous evidence is not success. Inspect reports
unconfirmed clients even without the private IQN map; prepare requires it.
Pacemaker's designated controller is not proof of storage ownership.
Inspection accepts an eligible, empty peer. Normal maintenance requires a
persistent standby and matching cluster configuration on both nodes.

`prepare stage` explicitly authorizes metadata and package downloads on both
nodes, not installation. It resolves full DNF upgrades, retains install-only
kernels and stages signed RPMs under `/var/cache/nas-maintenance/<run-id>`.
The new cache isolates each run. Review both transactions in
`~/.local/state/homelab/nas-update/<run-id>.packages.json`, including sources,
checksums, installed package fingerprints, replacements and target versions.
Differences in starting packages can require different RPMs. The critical
target stack must match. No changes on either node ends the run.

For a nonempty transaction, review the following evidence and set the
corresponding fields in `<run-id>.review.json` to `true` **only after verifying
each item**. Leave `automatic` and `workloads_healthy` false for now.
These are operator attestations; the playbook cannot establish
them from a healthy service status. Refresh the evidence if the file is older
than a day or conditions change.

| Field | Required evidence |
| --- | --- |
| `backups_and_console` | Recent restore-tested OS backups including EFI and TPM where present, independent shared-data protection, private CIB and boot records, working independent console and recovery operator. VM backups exclude the SAS shelf. |
| `fencing_and_reservations` | Review `pcs status --full`, fencing history, persistent standby, constraints, actual SCSI reservation coverage and prior successful isolation in both directions. `fence_scsi` is not a VM reset. Quorum alone is insufficient with `no-quorum-policy=ignore`. |
| `rolling_compatibility` | Review full RPM changes, supported EL minor, kernel, matching devel, DKMS/toolchain, pool feature support, mixed-version Pacemaker/Corosync, resource and fence agents, iSCSI, Samba and NFS. Reject unreviewed restarts, schema changes, repository/key changes or incompatible rolling upgrades. |
| `boot_and_import_safety` | Check space on root and boot, saved GRUB default, BLS one-shot support, both boot paths, module signing, and no automatic imports from cache, initramfs, custom units or scan. Verify a recoverable OS image even if DKMS replaces the old module. |
| `maintenance_window` | Confirm identities, client impact, recovery owner and stop conditions. Freeze competing maintenance, provisioning and changes to the resource set. Check pool errors, scrub/resilver, latency and service I/O. |
| `incident_release_plan` | Confirm no active incident or an explicitly approved release procedure for the existing NFSD fault. Review the installed ZFS agent's forced import/export behavior and stop timeouts before allowing handoff. |

### Standby only, without a handoff

When independent shared-data protection is unavailable, the operator may
explicitly accept that risk **for the manual standby update only**. Both
machines can access the shelf, so this is not risk-free. Keep
`backups_and_console`, `incident_release_plan`, `automatic` and
`workloads_healthy` false. Complete the other four reviews as usual. Add
these fields to the private review file only after confirming each item:

```json
{
  "standby_only": "<run-id>",
  "os_backups_and_console": true,
  "accept_unprotected_shared_data": true,
  "keep_active_serving": true
}
```

All OS backup, boot record, console and recovery requirements still apply.
The incident plan is to keep the current owner serving, leave workloads
running and stop on any unexpected change. Use the normal manual `standby`
command below. The run ends after verifying the standby, with no handoff
token. A later transfer requires a new preparation and full review.

### Isolated recovery after an unplanned transfer

An older Pacemaker can reject the owner's newer CIB feature set yet still
report itself online with obsolete placement or standby state. Never accept
one of two conflicting live views as a normal preflight. Do not change the
CIB version, disable fencing or force a pool import.

This manual path is only for the **former owner** after a completed
standby-only run. It does not perform a transfer or stop workloads.
Use the original controller and inventory; remove any old incident boot
exception. Retain the original journal, transaction file and RPM cache.

1. Independently verify the serving owner, current configuration, quorum,
   reservations, pool, VIP, all real LUNs and workload I/O. Confirm the
   other node has no pool, mounts, VIP, targets, kernel exports or clients.
   Record persistent standby for that node on the owner. If and only if
   isolation is approved and safe, run `pcs cluster disable` and
   `pcs cluster stop` **locally on the empty peer only**, never `--all`.
   Confirm both units inactive and disabled and the owner still serving.
2. Run `just ansible nas-update recover-plan <completed-run-id>`. This
   verifies the original signed transaction against installed packages,
   checks the offline CIB cannot supersede the owner's and simulates a
   standby join. Only monitors and unfencing on the joining peer are allowed.
   A new journal and review file capture the current baseline. Compare
   `identity` and `clients` in `current.json` with independent PV, zvol,
   serial, capacity, target, initiator, placement and mounted-device evidence.
   Account explicitly for replaced ephemeral volumes and moved workloads.
   Do not approve unexplained differences or edit the archived journal.
3. Complete the standby-only reviews for this new run. For compatibility,
   verify the isolated upgrade to the **same** serving stack, not mixed
   cluster operation. Confirm `isolated_recovery`, `reconciled_mappings`
   and `workloads_healthy` only after those checks. Leave `automatic` and
   `rejoin` false. Run `just ansible nas-update recover <recover-token>`.
   If stale ZFS rules remain, they must match the owner's generated rules
   and mounted shared datasets, with no local paths or other exports.
   The role moves the file to `/etc/exports.d/zfs.exports.<run-id>.saved`,
   checks its SHA-256 and runs `exportfs -ra` only on the isolated peer.
   Keep the saved file for diagnosis. Do not restore it on an empty node;
   ZFS generates the shares on the next authorized ownership change.
   The role installs and boots with cluster services disabled, verifies
   the target stack, commits the default and stops.
4. Recheck the candidate, boot/import settings, multipath, reservations,
   owner and clients. Only then set `rejoin` true in the fresh review and
   run `just ansible nas-update rejoin <rejoin-token>`. This repeats the
   simulation and starts local cluster services in persistent standby.
   Both nodes must agree on the owner's CIB configuration, generation,
   placement, fencing and service before restoring startup at boot.
   A failed join may leave services running but disabled: inspect both
   views immediately; do not blindly stop, restart or clear standby.
5. Verify both registrations on every shared device and current application
   I/O. The run ends without a handoff token. Restoring eligibility is
   separate: obtain approval, simulate clearing standby on a fresh private
   CIB copy, reject any service movement or fencing and verify both views
   and clients again afterward. Never trigger failback as a health check.

## Manual approvals (default)

Use each phase's **own** printed approval value, after obtaining approval
for that specific operation. The value identifies the run; it is not a secret
or authorization by itself. Omit the last argument or pass `--manual`.
Do not chain manual commands.

1. `just ansible nas-update standby <standby-token>` rechecks both transactions,
   installs only on the empty persistent standby, verifies DKMS for both
   kernels and uses a one-shot boot. When packages change, a reboot is
   intentional even for userspace updates. Commit the default only after
   the new boot, membership, standby isolation and peer service pass. The
   last serving sample records the client baseline **before** the outage.
2. `just ansible nas-update handoff <handoff-token>` requires separate
   approval. **Before invoking it**, record current replicas, placement and
   application health. Suspend reconciliation, scheduled jobs and provisioning
   that could bring clients back. Stop writers and other NAS consumers
   gracefully, including non-Kubernetes SMB/NFS clients. Wait for normal CSI
   unstage, unmount and logout. Never force unmounts, detach live devices or
   disconnect clients to make the checks pass. If the existing NFSD fault
   prevents clean release, stop and use the approved incident procedure.
   Keep clients offline throughout the transition. The role checks both nodes
   for NFS client records, LIO sessions and established NFS/iSCSI/SMB sockets
   (including outside the Talos subnet), before and after making the peer
   eligible and after transfer. These samples do not prevent new connections.
   After approval and clean detach, the role flushes the owner's kernel NFS
   export cache (`exportfs -f`) if populated. This is host-wide, not an
   unexport or NFSD restart. All configured exports must stay unchanged
   until transfer. Before and after eligibility, the kernel cache must be
   empty and EL9 `fuser -vmM` must show only the mounts, not `knfsd` or
   local processes, on every ZFS filesystem. A blocked NFSD thread stops
   handoff even with an incident exception. Do not retry a failed pool stop.
   Pacemaker moves service by putting the former active in standby.
   The new owner must match the pool GUID, VIP, exports, resources and LUN
   inventory captured before the outage. The role checks enabled LIO targets,
   real LUN 0 block mappings, SCSI serials, zvol paths, GUIDs, sizes and
   writable state. **Only after handoff succeeds**, resume clients on the
   recorded nodes, then restart applications in dependency order.
3. `just ansible nas-update verify` samples client recovery twice on the new
   active. Repeat if clients need more time. Never repeat the handoff just
   to retry verification. Confirm normal application reads, writes and SMB
   access through existing health checks. Only then set `workloads_healthy`
   to `true` in the review file. Server checks cannot see cached initiator
   geometry or prove application I/O. Never rescan or write to a production
   device just to pass this check.
4. `just ansible nas-update finish <finish-token>` requires separate approval.
   It requires the review refreshed after `verify`, repeats the server-side
   client checks and updates only the former active. Leave it
   in standby. Confirm the final report, retain the private evidence and
   restore suspended reconciliation and jobs, and arrange separately approved
   cleanup of that run's staged caches.

The gate requires the prior iSCSI target/initiator pairs and source IPs **per protocol**, not identical socket
counts or a connection to both protocols from every node. Established VIP
connections must match confirmed NFSv4 records or logged-in LIO dynamic
initiators. Extra confirmed clients are fine. A missing peer, empty protocol,
unconfirmed login or stale record without a connection cannot pass. For an
idle client, trigger normal access and rerun verification. If workloads moved,
reconcile the change explicitly with the operator and establish a new reviewed
baseline; do not edit the old journal to manufacture a pass. A successful
session is not proof of every application's I/O or lock recovery.

## Automatic execution after one approval

Do not use this mode for the first production update. It still requires
`prepare stage`, transaction review, a maintenance window and **one explicit
authorization for the entire run**. It is not an unattended schedule or a
live-failover mode. No production workload controller is supplied.

Before `prepare`, configure `nas_update.workload_controller` with the absolute
path and SHA-256 of a trusted executable on the Ansible controller. Rehearse it
with the intended clients. The role verifies the file before each invocation,
passes two arguments (`action`, `run-id`) without a shell, and requires exit
zero and a single JSON object on stdout, for example
`{"action":"preflight","run":"<run-id>","ok":true}`. Keep private diagnostic
logs locally. An action must finish within 900 seconds. A failed action stops
the run; do not assume clients were stopped or resumed completely.

| Action | Required behavior |
| --- | --- |
| `preflight` | Read-only: check readiness, access and the workload/volume baseline. |
| `quiesce` | Save restore state by run ID, suspend reconciliation, gracefully stop consumers and wait for clean detach. |
| `resume` | After verified transfer only, restore the same consumers and wait for mounts and workload readiness. Keep provisioning frozen. |
| `verify` | Read-only, repeatable: require correct client devices and successful application I/O. Called during verification and again before the second update. |

After reviewing the entire outage, set `automatic` to `true` alongside the
six review fields and run `just ansible nas-update standby <standby-token> --automatic`.
The controller advances through handoff, verify and finish without more
prompts. It never sets `workloads_healthy` on your behalf. The same server,
boot, ownership, transaction and fencing checks apply. Release the maintenance
freeze after the final report. An interrupted write still requires recovery.

## Interruption and rollback

- Before a write, a failed check can be retried after resolving the cause.
  A `busy` entry in `current.json` means a write may have started. Do not
  replay it. Inspect both guests, DNF history, boot IDs, GRUB, modules,
  reservations, cluster state and clients independently. Only after proving
  no operation remains in flight and agreeing a recovery plan, archive the
  interrupted journal intact and prepare a fresh run from the verified state.
- Automatic recovery is **one kernel fallback**, not package or data rollback.
  Leave `fallback_compatible: false` unless the retained kernel and updated
  userspace combination is independently proven. Even when enabled, the
  fallback requires unchanged ZFS packages, a reachable non-serving candidate,
  fresh ownership evidence and a working fallback build. A failed validation
  stops the run even if recovery succeeds. Never assume DNF history undo works.
- Failed installation, a hung boot, lost contact, split views or ambiguous
  ownership require manual isolation and independent console recovery. GRUB
  one-shot selection cannot reset a hung VM. Restore only an isolated
  non-owner's OS disks; never restore shared data or bring a stale CIB online.
  Verify identity, standby and exclusion before rejoining.
- If handoff stalls or clients regress, leave the previous system unchanged.
  Do not issue a second promotion. Verify exclusive release and fencing before
  any separately approved reverse transition. If the last update fails,
  keep the healthy active serving.

## One-time development rehearsal

Run offline checks first:

```sh
python3 -B -m unittest discover -s ansible/roles/nas_maintenance/files
cd ansible
ansible-playbook -i sample_inventory/nas.yaml playbooks/nas_maintenance.yaml --syntax-check
```

With separate approval for the named lab resources, reserve new VM IDs and
capacity on local Proxmox storage. Restore both OS backups **stopped**.
Before first boot remove PCI passthrough, production network and shared
mappings, HA and autostart. Audit isolation, prevent production fencing
access and protect restored credentials. Never attach the production SAS
shelf. Use a private bridge without an uplink, controlled package access,
disposable virtual disks and a lab-only SCSI target supporting persistent
reservations. Use isolated equivalents of cluster fencing, pool, VIP, NFS,
SMB, LIO and clients with private lab identities. Quarantine copied CIB and
generated ZFS export definitions before starting the lab services. Compare
the complete export list with mounted lab datasets, not just the test export.

Exercise both directions, including failed builds, one-shot fallback, a
lost guest, interrupted controller, failed transfer, delayed reconnects,
extra connections and missing peers. Verify console recovery and exact
package replay. Record actual service recovery and stop conditions. Lab
fencing cannot certify production reservations. Do not promote if a required
safety property remains unproven. Future maintenance does not require a lab.

## First production cycle only

For [#1202](https://github.com/mpeterson/homelab/issues/1202), confirm the
selected AlmaLinux kernel includes [ALSA-2025:20518](https://errata.almalinux.org/9/ALSA-2025-20518.html)
or a superseding fix. The RPM floor alone is not proof. Only after approval
of the incident release plan or a standby-only hold, `nas_update.callback_incident_boot` may name
the affected active boot ID from inspection. It permits only the known
`nfsd4_shutdown_callback` wait on that boot during standby maintenance,
never a handoff with a blocked owner or an arbitrary blocked thread.
Remove this exception after the run. Confirm nas-02 is standby before starting
and active at the end, with nas-01 in standby.

Use a disposable client with no other mounts to this server. Exercise repeated
final NFSv4.2 hard unmounts with `nconnect=16`, idle and with writes from a
different client. Verify client ID teardown, RPC progress, data integrity,
lock recovery and no lingering callback waits. Track ZFS sync stalls separately.
During a separately approved Talos window confirm normal pod termination and
worker drain without forced removal, then restore scheduling and verify health.
