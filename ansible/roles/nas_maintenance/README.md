# Rolling NAS maintenance

`just ansible nas-update` **inspects only**. `just ansible nas` configures Samba;
it is not an update command. This workflow targets the two AlmaLinux 9 guests
sharing the `nibbler` pool, not arbitrary Pacemaker clusters.

**Production rollout blocked.** The [isolated rehearsal](https://github.com/mpeterson/homelab/issues/1202)
found a client-visible iSCSI capacity change and a failed reverse ZFS stop
followed by fencing. Do not approve production writes until these are resolved
and recovery is demonstrated. Expect a pause during the approved handoff. SMB sessions may disconnect.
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

## Run one phase at a time

```sh
just ansible nas-update
just ansible nas-update prepare stage
```

Inspection compares both cluster views, local pool and VIP placement, SCSI
device visibility, exports, boot state, blocked NFSD threads and connected
clients. Missing or ambiguous evidence is not success. Inspect reports
unconfirmed clients even without the private IQN map; prepare requires it.
Pacemaker's designated controller is not proof of storage ownership.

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
each item**. Leave `client_storage` false until after `verify`.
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

Use each phase's **own** printed approval value, after obtaining approval
for that specific operation. The value identifies the run; it is not a secret
or authorization by itself. Do not chain the commands.

1. `just ansible nas-update standby <standby-token>` rechecks both transactions,
   installs only on the empty persistent standby, verifies DKMS for both
   kernels and uses a one-shot boot. When packages change, a reboot is
   intentional even for userspace updates. Commit the default only after
   the new boot, membership, standby isolation and peer service pass.
2. `just ansible nas-update handoff <handoff-token>` requires separate
   approval. Check client readiness and quiesce writers as agreed. The
   workflow captures current clients, makes the new peer eligible, verifies
   placement has not changed, then places the old active in standby. It
   checks the full resource set, pool GUID, VIP and exports. NFS runs outside
   Pacemaker; ZFS generates the exports. A moved VIP is not sufficient.
3. `just ansible nas-update verify` samples client recovery twice on the new
   active. Repeat if clients need more time. Never repeat the handoff just
   to retry verification. Check SMB reconnects and application health. Confirm
   NFS I/O and client-visible iSCSI identities, capacities, expected access mode
   and data against the pre-handoff devices. Only then set `client_storage`
   to `true` in the review file. A logged-in session exposed a read-only 32 KiB
   placeholder instead of the 256 MiB lab LUN until a targeted client rescan.
   Never rescan or write to a production device just to pass this check.
4. `just ansible nas-update finish <finish-token>` requires separate approval.
   It requires the review refreshed after `verify`, repeats the server-side
   client checks and updates only the former active. Leave it
   in standby. Confirm the final report, retain the private evidence and
   arrange separately approved cleanup of that run's staged caches.

The gate requires prior source IPs **per protocol**, not identical socket
counts or a connection to both protocols from every node. Established VIP
connections must match confirmed NFSv4 records or logged-in LIO dynamic
initiators. Extra confirmed clients are fine. A missing peer, empty protocol,
unconfirmed login or stale record without a connection cannot pass. For an
idle client, trigger normal access and rerun verification. If workloads moved,
reconcile the change explicitly with the operator and establish a new reviewed
baseline; do not edit the old journal to manufacture a pass. A successful
session is not proof of every application's I/O or lock recovery.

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
of the incident release plan, `nas_update.callback_incident_boot` may name
the affected active boot ID from inspection. It permits only the known
`nfsd4_shutdown_callback` wait on that boot, never an arbitrary blocked thread.
Remove this exception after the run. Confirm nas-02 is standby before starting
and active at the end, with nas-01 in standby.

Use a disposable client with no other mounts to this server. Exercise repeated
final NFSv4.2 hard unmounts with `nconnect=16`, idle and with writes from a
different client. Verify client ID teardown, RPC progress, data integrity,
lock recovery and no lingering callback waits. Track ZFS sync stalls separately.
During a separately approved Talos window confirm normal pod termination and
worker drain without forced removal, then restore scheduling and verify health.
