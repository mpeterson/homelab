# Proxmox PVE

Based on [ansible-proxmox](https://github.com/robert-sandor/ansible-proxmox/), originally by [Robert Sandor](https://github.com/robert-sandor).
Modified by [Michel Peterson](https://github.com/mpeterson).

## Host CPU power policy

Proxmox setup sets energy performance bias to `0` (performance) on CPUs that
expose the sysfs attribute. Systemd-tmpfiles applies the setting when the rule
changes and at boot. This can increase power use. Use `--tags pve_cpu_bias`
to install the rule without running VM updates or restarting guests.

## VM CPU model

VMs and newly created templates default to `Haswell-noTSX-IBRS`, a common CPU
model for the cluster's Haswell and Broadwell Intel hosts. It retains AVX2, FMA
and AES-NI without requiring TSX or Broadwell-only instructions. Verify model
support on every migration destination before adding different host CPUs.

Set `cpu: host` explicitly on individual VM definitions that should retain host
CPU features, such as NAS VMs with SAS-controller passthrough, GPU workers and
USB-attached VMs. Changing their CPU model alone does not remove passthrough
migration restrictions.

CPU model changes require a full VM shutdown/start. A direct `qm set <vmid>
--cpu Haswell-noTSX-IBRS` on a running VM stages the change without restarting
it; a guest OS reboot alone does not apply it. The role's existing VM update
tasks automatically reboot VMs with pending changes, so do not run the full
playbook to stage changes during a no-restart maintenance window.

## Weekly ZFS TRIM

Run `just ansible playbook proxmox_pve/setup.yaml --tags pve_zfs_trim` to
install only the TRIM schedule, without starting a TRIM or restarting guests.
Debian's first-Sunday TRIM covers that week. In other weeks, the role's
`/etc/cron.d/pve-zfs-trim` runs at 04:30 host local time on Tuesday for
`pve-01` and Wednesday for `pve-02`, away from scheduled backups and scrubs.

ZFS copy-on-write can leave freed blocks mapped on the SSD until the next
pool TRIM. Weekly runs shorten that interval without enabling `autotrim`.
The role leaves `/etc/cron.d/zfsutils-linux` untouched.
The packaged `/usr/lib/zfs-linux/trim` helper discovers online pools at each
run and honors `org.debian:periodic-trim`. By default it selects NVMe-only
pools. No pool list or property changes are needed. Scrubs and guest discard
settings are unchanged.

Check progress with `zpool status -t`. To return to monthly runs, remove
the host from `pve_zfs_trim_weekdays` and remove `/etc/cron.d/pve-zfs-trim`
on that host.

## ZFS capacity notifications

Run `just ansible playbook proxmox_pve/setup.yaml --tags pve_zfs_capacity`
to install the five-minute check on hosts in `pve_zfs_capacity_hosts`.
Each run discovers all locally imported pools with `zpool list`. Newly
imported pools are included without redeployment. Failed or empty discovery
triggers an error; a single exported pool is no longer monitored.
The check uses root dataset usage and available space, not the virtual
disk size or SSD allocation. It reports snapshot space across descendants.

At 70% the existing PVE warning matcher sends to `pushover-normal`.
At 80% (critical) and 90% (emergency), PVE errors go to `pushover-high`.
An unreadable pool also triggers an error. These are PVE severities, not
Pushover emergency retries. PVE also delivers to other matching targets.
The check notifies on state changes, repeats active alerts every six hours
and sends recovery at normal priority. Each host tracks state independently
per pool in `/run`, which resets on reboot.

Check `zfs list -r -o name,used,avail,usedbysnapshots <pool>` and
`pvesr status` when alerted. A failed replication can retain old blocks.
The alarm never deletes snapshots or stops writes. It relies on the host,
cron and notification delivery remaining operational.

## ZFS emergency space

Each local pool on `pve-01` and `pve-02` (`rpool`, `workloads`, and
`quicksilver`) has its own emergency reserve. A pool with the same name on
the other host has a separate reserve. New pools are monitored automatically
but require explicit reservation. Use the exact Ansible inventory hostname.

```sh
# Create or restore the default 64 GiB on one pool
just ansible zfs-reserve pve-01 quicksilver
# Set a different total in whole GiB (not an increment)
just ansible zfs-reserve pve-01 quicksilver 32
# Release the reserve in an emergency without deleting the dataset
just ansible zfs-unreserve pve-01 quicksilver
```

The dedicated `<pool>/.reserved-space` filesystem has `mountpoint=none`
and `canmount=off`. Its `reservation` reduces available space and counts
toward alert thresholds, without writing filler data or changing VM
`refreservation` settings. It provides recovery space, not a guarantee
against failed writes. Neither routine setup nor the alarm reclaims released
space.

When alerted, check the reported reserve on the affected host with
`zfs get reservation <pool>/.reserved-space`. If space is exhausted, release
the reserve, verify `zfs list <pool>` and address the source of growth.
Restore the reserve only after sufficient space is free, specifying the
original size if nondefault. A released reservation shows as `none`.
