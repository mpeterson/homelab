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

## ZVOL latency

The [cross-pool I/O experiment](docs/zvol-latency.md) includes a temporary,
single-host diagnostic playbook. Normal setup does not change ZFS dispatch.
