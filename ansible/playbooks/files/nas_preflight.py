"""Read-only observations for the two-node AlmaLinux NAS pair."""

import json
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET


def read(*args):
    return subprocess.check_output(args, text=True, timeout=45, env={**os.environ, "LC_ALL": "C"}).strip()


def cluster(root, blockers):
    options = root.find("summary/cluster_options").attrib
    if (root.find("summary/current_dc").get("with_quorum") != "true"
            or options["stonith-enabled"] != "true" or options["maintenance-mode"] != "false"
            or options["stop-all-resources"] != "false"):
        blockers.append("Check quorum, fencing and cluster maintenance flags")
    nodes = root.findall("nodes/node")
    owners = [n.get("name") for n in nodes if n.get("standby") == "false"]
    peers = [n.get("name") for n in nodes if n.get("standby") == "true"]
    if len(nodes) != 2 or len(owners) != 1 or len(peers) != 1:
        raise ValueError("Expected one eligible owner and one explicit standby")
    for node in nodes:
        if node.get("online") != "true" or any(node.get(key) != "false" for key in
                ("unclean", "pending", "maintenance", "shutdown", "standby_onfail")):
            blockers.append(f"Unhealthy cluster member: {node.get('name')}")
    resources = root.findall("resources//resource")
    agents = {r.attrib["id"]: r.attrib["resource_agent"] for r in resources}
    if (len(agents) != int(root.find("summary/resources_configured").attrib["number"])
            or agents.get("nibbler") != "ocf:heartbeat:ZFS"
            or agents.get("fence-nibbler") != "stonith:fence_scsi"
            or agents.get("nas-ip") != "ocf:heartbeat:IPaddr2"):
        blockers.append("Missing or unexpected HA resources")
    for resource in resources:
        if (resource.get("role") != "Started" or resource.get("managed") != "true"
                or any(resource.get(key) != "false" for key in ("failed", "blocked", "orphaned", "maintenance"))
                or [n.get("name") for n in resource.findall("node")] != owners):
            blockers.append(f"Check resource placement/state: {resource.get('id')}")
    for event in root.findall("fence_history/fence_event"):
        if event.get("status") != "success":
            blockers.append(f"Review fencing: {event.get('target')} {event.get('status')} {event.get('completed')}")
    return owners + peers, agents


def candidates(blockers, installed):
    import rpm

    packages = {"kernel-core": "baseos", "kernel-devel": "appstream", "zfs": "zfs", "zfs-dkms": "zfs"}
    rows = read("dnf", "-C", "-q", "--disablerepo=*", "--enablerepo=baseos,appstream,zfs",
                "repoquery", "--available", "--latest-limit", "1", "--arch=x86_64,noarch",
                "--qf", "%{name} %{version}-%{release} %{repoid}", *packages)
    found = {}
    for row in rows.splitlines():
        name, version, repo = row.split()
        if name in found or repo != packages[name]:
            raise ValueError(f"Ambiguous package source for {name}")
        found[name] = version
    if set(found) != set(packages):
        blockers.append("Incomplete cached stable package set")
        return found

    def older(left, right):
        return rpm.labelCompare(("0", *left.split("-", 1)), ("0", *right.split("-", 1))) < 0

    if found["kernel-core"] != found["kernel-devel"] or older(found["kernel-core"], "5.14.0-611.5.1.el9_7"):
        blockers.append("Need matching kernel/devel at or above ALSA-2025:20518")
    if found["zfs"] != found["zfs-dkms"] or older(found["zfs"], installed):
        blockers.append("Stable ZFS/DKMS mismatch or downgrade; do not substitute testing packages")
    return found


def nfsd_stacks():
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            name = comm.read_text().strip()
        except (FileNotFoundError, ProcessLookupError):
            # Short-lived processes can exit between enumeration and read.
            continue
        if name == "nfsd":
            yield comm.with_name("stack").read_text()


def main():
    blockers = []
    node = read("hostname", "-s")
    root = ET.fromstring(read("crm_mon", "-1", "--output-as=xml"))
    placement, resources = cluster(root, blockers)
    pools = read("zpool", "list", "-H", "-o", "name,health")
    if pools != ("nibbler\tONLINE" if node == placement[0] else ""):
        blockers.append("Local pool health or ownership disagrees with Pacemaker")
    kernel = read("uname", "-r")
    default = read("grubby", "--default-kernel")
    if (default != f"/boot/vmlinuz-{kernel}" or not Path(default).is_file()
            or not Path(f"/boot/initramfs-{kernel}.img").is_file()
            or any(line.startswith("next_entry=") for line in read("grub2-editenv", "list").splitlines())):
        blockers.append("Check default kernel, initramfs and one-shot GRUB overrides")
    zfs, dkms = read("rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}\\n", "zfs", "zfs-dkms").splitlines()
    builds = read("dkms", "status", "-m", "zfs")
    loaded = Path("/sys/module/zfs/version").read_text().strip()
    if (zfs != dkms or loaded != zfs.removesuffix(".el9") or read("modinfo", "-F", "version", "zfs") != loaded
            or f"zfs/{zfs.split('-')[0]}, {kernel}, x86_64: installed" not in builds.splitlines()):
        blockers.append("Running ZFS, on-disk module, RPMs or DKMS build disagree")
    stacks = list(nfsd_stacks())
    waits = sum("nfsd4_shutdown_callback" in stack for stack in stacks)
    if waits or not stacks or len(stacks) != int(Path("/proc/fs/nfsd/threads").read_text()):
        blockers.append("Review NFSD thread count and callback waits before handoff")
    print(json.dumps(dict(node=node, placement=placement, resources=resources, pools=pools,
                          quorum_policy=root.find("summary/cluster_options").get("no-quorum-policy"),
                          os=read("cat", "/etc/almalinux-release"), kernel=kernel, default_kernel=default,
                          boot_space=read("df", "-h", "/", "/boot"), zfs=zfs, builds=builds,
                          nfsd_threads=len(stacks), callback_waits=waits,
                          candidates=candidates(blockers, zfs), blockers=blockers)))


if __name__ == "__main__":
    main()
