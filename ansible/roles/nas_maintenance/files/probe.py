"""Read-only EL9 observations. Do not emit CIB, export ACLs or initiator names."""

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET


def read(*args):
    return subprocess.check_output(args, text=True, timeout=45, env={**os.environ, "LC_ALL": "C"}).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def cluster(root, offline=None):
    options = root.find("summary/cluster_options")
    require(root.find("summary/current_dc").get("with_quorum") == "true"
            and options.get("stonith-enabled") == "true"
            and options.get("maintenance-mode") == options.get("stop-all-resources") == "false",
            "Check quorum, fencing and maintenance flags")
    nodes = root.findall("nodes/node")
    require(len(nodes) == 2 and all(
        n.get("online") == ("false" if n.get("name") == offline else "true")
        and n.get("standby") in ("true", "false")
        and all(n.get(k) == "false" for k in ("pending", "unclean", "standby_onfail", "maintenance", "shutdown"))
        for n in nodes), "Unexpected membership or unclean node")
    standby = sorted(n.attrib["name"] for n in nodes if n.get("standby") == "true")
    if offline:
        require(standby == [offline] and all(n.get("resources_running") == "0" for n in nodes
                                             if n.get("name") == offline), "Offline peer must be in standby")
    resources = root.findall("resources//resource")
    agents = {r.attrib["id"]: r.attrib["resource_agent"] for r in resources}
    require(len(agents) == len(resources) == int(root.find("summary/resources_configured").attrib["number"])
            and agents.get("nibbler") == "ocf:heartbeat:ZFS"
            and agents.get("nas-ip") == "ocf:heartbeat:IPaddr2"
            and agents.get("fence-nibbler") == "stonith:fence_scsi"
            and {"systemd:smb", "ocf:heartbeat:iSCSITarget", "ocf:heartbeat:iSCSILogicalUnit"} <= set(agents.values()),
            "Missing expected HA resources")
    owner = root.find("resources//resource[@id='nibbler']/node").attrib["name"]
    for r in resources:
        require(r.get("role") == "Started" and r.get("managed") == "true"
                and all(r.get(k) == "false" for k in ("failed", "blocked", "maintenance", "orphaned"))
                and [n.get("name") for n in r.findall("node")] == [owner],
                "Unexpected resource placement or state")
    require(not root.findall("failures/*"), "Review unresolved resource failures")
    # crm_mon lists newest events first. An older failed attempt may have been retried.
    latest = {}
    for event in root.findall("fence_history/fence_event"):
        latest.setdefault((event.attrib["target"], event.attrib["action"]), event.get("status"))
    require(all(status == "success" for status in latest.values()), "Review incomplete or failed fencing")
    return dict(active=owner, standby=standby, members=sorted(n.attrib["name"] for n in nodes),
                policy=options.attrib["no-quorum-policy"], resources=agents)


def address(endpoint):
    host, port = endpoint.rsplit(":", 1)
    ip = ipaddress.ip_address(host.strip("[]"))
    return str(getattr(ip, "ipv4_mapped", None) or ip), int(port)


def clients(vip, sockets, infos, sessions, initiators):
    peers = {2049: set(), 3260: set()}
    for line in sockets.splitlines():
        local, port = address(line.split()[2])
        peer, _ = address(line.split()[3])
        if port in peers and local == vip and ipaddress.ip_address(peer) in ipaddress.ip_network("10.3.0.0/24"):
            peers[port].add(peer)
    confirmed = set()
    for info in infos:
        fields = dict(line.split(": ", 1) for line in info.splitlines() if ": " in line)
        if fields.get("status") == "confirmed":
            confirmed.add(address(fields["address"].strip('"'))[0])
    logged_in = {s for text in sessions for s in text.replace("\0", "\n").splitlines() if s}
    require(len(set(initiators.values())) == len(initiators), "Duplicate initiator identity")
    return dict(nfs=sorted(peers[2049] & confirmed),
                iscsi=sorted(ip for ip in peers[3260] if initiators.get(ip) in logged_in),
                unconfirmed_nfs=sorted(peers[2049] - confirmed),
                unconfirmed_iscsi=sorted(ip for ip in peers[3260] if initiators.get(ip) not in logged_in))


def lun_inventory(resources, groups, volumes):
    expected = {name for name, agent in resources.items() if agent == "ocf:heartbeat:iSCSILogicalUnit"}
    targets = sum(agent == "ocf:heartbeat:iSCSITarget" for agent in resources.values())
    require(len(groups) == targets == len(expected) > 0, "Incomplete LIO target set")
    zvols = {name: (guid, int(size), ro) for name, guid, size, ro in
             (line.split("\t") for line in volumes.splitlines())}
    mappings = {}
    serials = set()
    for group in groups:
        require(group.name == "tpgt_1" and (group / "enable").read_text().strip() == "1"
                and (group / "attrib/demo_mode_write_protect").read_text().strip() == "0"
                and (group / "attrib/generate_node_acls").read_text().strip() == "1"
                and any((group / "np").iterdir()), "Inactive or protected LIO target")
        lun = group / "lun/lun_0"
        require(list((group / "lun").iterdir()) == [lun], "Expected exactly one real LUN 0 per target")
        links = [link for link in lun.iterdir() if link.is_symlink()]
        require(len(links) == 1, "LUN 0 must map to exactly one backstore")
        back = links[0].resolve(strict=True)
        require(back.parent.name.startswith("iblock_") and back.name in expected
                and (back / "enable").read_text().strip() == "1", "Missing or unexpected LUN 0 backstore")
        expected.remove(back.name)
        device = Path((back / "udev_path").read_text().strip())
        require(device.is_block_device() and device.is_relative_to("/dev/zvol/nibbler"), "Not a pool zvol")
        guid, size, ro = zvols[str(device.relative_to("/dev/zvol"))]
        block = Path("/sys/class/block") / device.resolve(strict=True).name
        info = (back / "info").read_text()
        number = device.stat().st_rdev
        serial = (back / "wwn/vpd_unit_serial").read_text().partition(":")[2].strip()
        require(serial and serial not in serials and ro == "off" and size > 0
                and int((block / "size").read_text()) * 512 == size and (block / "ro").read_text().strip() == "0"
                and f"Major: {os.major(number)} Minor: {os.minor(number)} " in info
                and "readonly: 0" in info, "Check LUN serial, backing device, size and write access")
        serials.add(serial)
        mappings[group.parent.name] = (back.name, str(device), guid, size, serial,
                                       (group / "attrib/authentication").read_text().strip())
    return hashlib.sha256(json.dumps(mappings, sort_keys=True).encode()).hexdigest()


def check_mounts():
    filesystems = json.loads(read("findmnt", "-Jl", "-t", "zfs", "-o", "TARGET"))["filesystems"]
    mounts = [fs["target"] for fs in filesystems]
    # EL9 fuser writes one "kernel" per mount to stdout, plus any knfsd references or PIDs.
    require(mounts and read("fuser", "-vmM", *mounts) == "kernel" * len(mounts),
            "ZFS mount references remain; inspect fuser -vmM before handoff")


def cib_info(cib):
    configuration = cib.find("configuration")
    require(configuration is not None, "Missing Pacemaker configuration")
    names = configuration.findall("crm_config//nvpair[@name='cluster-name']")
    require(len(names) == 1 and names[0].get("value"), "Missing cluster identity")
    return dict(feature=cib.attrib["crm_feature_set"], cluster=names[0].attrib["value"],
                generation=[int(cib.attrib[k]) for k in ("admin_epoch", "epoch")],
                config=hashlib.sha256(ET.tostring(configuration)).hexdigest())


def simulate_join(cib, node):
    # Keep the private CIB and transition graph in memory; never inject into the live cluster.
    with os.fdopen(os.memfd_create("transition"), "w+b") as graph:
        subprocess.run(["crm_simulate", "--xml-pipe", "--run", "--node-up", node,
                        "--save-graph", f"/proc/self/fd/{graph.fileno()}"], input=ET.tostring(cib),
                       pass_fds=(graph.fileno(),), capture_output=True, check=True, timeout=45)
        graph.seek(0)
        actions = ET.parse(graph).findall(".//action_set/*")
    require(all(a.get("on_node") == node and
                ((a.tag == "rsc_op" and a.get("operation") == "monitor")
                 or (a.tag == "crm_event" and a.get("operation") == "stonith"
                     and a.find("attributes").get("CRM_meta_stonith_action") == "on"))
                for a in actions), "Standby join would trigger unexpected cluster actions")


def generated_exports(standby):
    path = Path("/etc/exports.d/zfs.exports")
    if standby:
        require(not Path("/etc/exports").read_text().strip()
                and not set(path.parent.glob("*.exports")) - {path}, "Unexpected export sources")
        if not os.path.lexists(path):
            return None
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o022, "Unsafe generated exports file")
    data = path.read_bytes()
    if standby and not data:
        return None
    lines = data.decode().splitlines()
    require(lines and lines[0] == "# !!! DO NOT EDIT THIS FILE MANUALLY !!!", "Unknown ZFS exports header")
    entries = sorted(line.strip() for line in lines if line.strip() and not line.startswith("#"))
    paths = {line.split()[0] for line in entries}
    require(paths and all(p.startswith("/nibbler/") and ".." not in Path(p).parts for p in paths),
            "Unexpected export outside the pool")
    if standby:
        require(all(not os.path.lexists(p) for p in paths), "Local export paths remain")
    else:
        datasets = read("zfs", "list", "-H", "-t", "filesystem", "-o", "mountpoint,sharenfs,mounted", "-r", "nibbler")
        require(paths == {p for p, share, mounted in (line.split("\t") for line in datasets.splitlines())
                          if share != "off" and mounted == "yes"}, "Exports differ from mounted shared datasets")
    return dict(rules=hashlib.sha256("\n".join(entries).encode()).hexdigest(),
                sha256=hashlib.sha256(data).hexdigest())


def observe(config):
    node = read("hostname", "-s")
    require(read("cat", "/etc/almalinux-release").startswith("AlmaLinux release 9."), "Expected AlmaLinux 9")
    supported = re.search(r"Supporting v(\d+\.\d+\.\d+):", read("pacemakerd", "--features"))[1]
    offline = config.get("offline")
    if node == offline:
        return isolated(node, config["vip"], supported)
    read("pcs", "status", "wait", "15")
    xml = ET.fromstring(read("cibadmin", "--query"))
    cib = cib_info(xml)
    require(tuple(map(int, supported.split("."))) >= tuple(map(int, cib["feature"].split("."))),
            "Pacemaker cannot accept this CIB feature set; isolate the standby")
    view = cluster(ET.fromstring(read("crm_mon", "-1", "--output-as=xml")), offline)
    view["cib"] = cib
    active = node == view["active"]
    if offline or node in view["standby"]:
        require("standby=on" in read("pcs", "node", "attribute", offline or node).split(),
                "Standby is not recorded in persistent node attributes")
    if offline:
        simulate_join(xml, offline)
    fence = read("pcs", "stonith", "config", "fence-nibbler")
    devices = re.search(r"^\s*devices=(\S+)", fence, re.M)
    require(devices and "provides=unfencing" in fence, "Verify SCSI fencing and unfencing")
    paths = devices[1].split(",")
    require(all(Path(p).is_block_device() for p in paths), "Missing SCSI fencing devices")
    view["fence_devices"] = hashlib.sha256("\n".join(sorted(paths)).encode()).hexdigest()
    pools = read("zpool", "list", "-Hp", "-o", "name,guid,health").splitlines()
    require(len(pools) == int(active), "Unexpected local pool ownership")
    guid = None
    if active:
        pool, guid, health = pools[0].split()
        require(pool == "nibbler" and health == "ONLINE" and read("zpool", "status", "-x") == "all pools are healthy",
                "Check shared pool health")
        require(read("zpool", "get", "-H", "-o", "value", "cachefile", pool) == "none", "Pool cache enabled")
    cache = Path("/etc/zfs/zpool.cache")
    require(not cache.exists() or not cache.stat().st_size, "Nonempty pool import cache")
    require(read("systemctl", "show", "-p", "UnitFileState", "--value", "zfs-import-scan.service")
            in ("disabled", "masked"), "Check boot-time pool scan")
    vip = re.search(r"^\s*ip=(\S+)", read("pcs", "resource", "config", "nas-ip"), re.M)[1]
    addresses = json.loads(read("ip", "-j", "-4", "addr", "show"))
    require(sum(a["local"] == vip for dev in addresses for a in dev["addr_info"]) == int(active),
            "VIP placement disagrees with the cluster")
    exports = read("exportfs", "-v").splitlines()
    require(bool(exports) == active, "Unexpected NFS export placement")
    read("systemctl", "is-active", "nfs-server")
    if active:
        read("systemctl", "is-active", "smb")
    sockets = read("ss", "-Hnt", "state", "established",
                   "( sport = :2049 or sport = :3260 or sport = :445 or sport = :139 )")
    groups = sorted(Path("/sys/kernel/config/target/iscsi").glob("*/tpgt_*"))
    sessions = [(group / "dynamic_sessions").read_text() for group in groups]
    records = [p.read_text() for p in Path("/proc/fs/nfsd/clients").glob("*/info")]
    require(active or not (sockets or groups), "Standby serving clients or targets")
    peers = clients(vip, sockets, records, sessions, config.get("initiators", {}))
    peers["busy"] = bool(sockets or records or any(s.strip("\0\n") for s in sessions))
    cache = Path("/proc/fs/nfsd/exports").read_text().splitlines()
    require(cache and cache[0].startswith("# Version "), "Missing kernel NFS export view")
    peers["cached_exports"] = any(line and not line.startswith("#") for line in cache)
    if not active:
        require(not peers["busy"] and not peers["cached_exports"], "Standby retains NFS clients or exports")
    if active and config.get("check_release"):
        check_mounts()
    peers["attachments"] = sorted(hashlib.sha256(f"{group.parent.name}:{iqn}".encode()).hexdigest()
                                  for group, text in zip(groups, sessions)
                                  for iqn in text.replace("\0", "\n").splitlines() if iqn)
    luns = lun_inventory(view["resources"], groups, read("zfs", "list", "-Hpo", "name,guid,volsize,readonly",
                                                       "-t", "volume")) if active else None
    return dict(node=node, view=view, guid=guid, vip=vip, clients=peers, luns=luns, supported=supported,
                generated=generated_exports(False) if offline else None,
                exports=hashlib.sha256("\n".join(sorted(exports)).encode()).hexdigest(), **boot_state())


def isolated(node, vip, supported):
    for unit in ("pacemaker", "corosync"):
        require(read("systemctl", "show", "-p", "ActiveState", "--value", unit) == "inactive"
                and read("systemctl", "show", "-p", "UnitFileState", "--value", unit) == "disabled",
                "Stop and disable cluster services on the isolated peer")
    require(not read("zpool", "list", "-H") and " - zfs " not in Path("/proc/self/mountinfo").read_text(),
            "Pool or ZFS mounts on isolated peer")
    cache = Path("/etc/zfs/zpool.cache")
    require((not cache.exists() or not cache.stat().st_size)
            and read("systemctl", "show", "-p", "UnitFileState", "--value", "zfs-import-scan.service")
            in ("disabled", "masked"), "Unsafe boot import settings")
    require(not any(a["local"] == vip for dev in json.loads(read("ip", "-j", "-4", "addr", "show"))
                    for a in dev["addr_info"]), "VIP on isolated peer")
    read("systemctl", "is-active", "nfs-server")
    kernel = Path("/proc/fs/nfsd/exports").read_text().splitlines()
    require(kernel and kernel[0].startswith("# Version ")
            and read("systemctl", "show", "-p", "ActiveState", "--value", "smb") == "inactive"
            and not list(Path("/sys/kernel/config/target/iscsi").glob("*/tpgt_*"))
            and not list(Path("/proc/fs/nfsd/clients").glob("*/info"))
            and not read("ss", "-Hnt", "state", "established",
                         "( sport = :2049 or sport = :3260 or sport = :445 or sport = :139 )")
            and not any(line and not line.startswith("#") for line in kernel), "Storage still in use on isolated peer")
    exports = read("exportfs", "-v")
    return dict(node=node, supported=supported, vip=vip, guid=None, luns=None,
                local_cib=cib_info(ET.parse("/var/lib/pacemaker/cib/cib.xml").getroot()),
                generated=generated_exports(True),
                exports=hashlib.sha256("\n".join(sorted(exports.splitlines())).encode()).hexdigest() if exports else None,
                **boot_state())


def boot_state():
    threads = read("ps", "-C", "nfsd", "-o", "state=,wchan:48=").splitlines()
    require(len(threads) == int(Path("/proc/fs/nfsd/threads").read_text()) > 0, "Incomplete NFSD thread view")
    blocked = [s.split()[-1] for s in threads if s.strip().startswith("D")]
    kernel = os.uname().release
    default = read("grubby", "--default-kernel").removeprefix("/boot/vmlinuz-")
    require(not re.search(r"^next_entry=.+", read("grub2-editenv", "list"), re.M), "Pending GRUB one-shot")
    zfs, dkms = read("rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}\\n", "zfs", "zfs-dkms").splitlines()
    require(zfs == dkms, "Mismatched ZFS and DKMS packages")
    stack = {}
    for line in read("rpm", "-q", "--qf", "%{NAME} %{VERSION}-%{RELEASE}\\n", "zfs", "zfs-dkms",
                     "pacemaker", "corosync", "resource-agents", "pcs", "nfs-utils", "samba", "dkms",
                     "almalinux-release").splitlines():
        name, version = line.split()
        stack[name] = version
    loaded = Path("/sys/module/zfs/version").read_text().strip()
    builds = read("dkms", "status", "-m", "zfs").splitlines()
    require(all(Path(f"/boot/{name}").is_file() for name in (f"vmlinuz-{default}", f"initramfs-{default}.img")),
            "Missing default boot files")
    return dict(blocked=blocked, corosync=hashlib.sha256(Path("/etc/corosync/corosync.conf").read_bytes()).hexdigest(),
                kernel=kernel, default=default, boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                zfs=zfs, stack=stack, loaded=loaded, module=read("modinfo", "-k", kernel, "-F", "version", "zfs"),
                built=f"zfs/{zfs.split('-')[0]}, {kernel}, x86_64: installed" in builds,
                free_mib={p: os.statvfs(p).f_bavail * os.statvfs(p).f_frsize // 1048576 for p in ("/", "/boot")})


if __name__ == "__main__":
    print(json.dumps(observe(json.load(sys.stdin))))
