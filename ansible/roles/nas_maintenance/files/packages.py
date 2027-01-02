"""Prepare or replay a reviewed EL9 DNF transaction using a per-run cache."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(*args):
    return subprocess.check_output(args, text=True, timeout=300, env={**os.environ, "LC_ALL": "C"}).strip()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def local_standby(node, active, isolated_vip=None):
    import xml.etree.ElementTree as ET

    if isolated_vip:
        require(read("hostname", "-s") == node and node != active
                and all(read("systemctl", "show", "-p", "ActiveState", "--value", unit) == "inactive"
                        and read("systemctl", "show", "-p", "UnitFileState", "--value", unit) == "disabled"
                        for unit in ("pacemaker", "corosync"))
                and not read("zpool", "list", "-H") and not read("exportfs", "-v")
                and not any(a["local"] == isolated_vip for dev in json.loads(read("ip", "-j", "-4", "addr", "show"))
                            for a in dev["addr_info"])
                and not list(Path("/sys/kernel/config/target/iscsi").glob("*/tpgt_*"))
                and not read("ss", "-Hnt", "state", "established",
                             "( sport = :2049 or sport = :3260 or sport = :445 or sport = :139 )"),
                "Isolated standby is no longer offline and empty")
        return
    root = ET.fromstring(read("crm_mon", "-1", "--output-as=xml"))
    nodes = {n.attrib["name"]: n for n in root.findall("nodes/node")}
    require(read("hostname", "-s") == node and set(nodes) == {node, active}
            and nodes[node].get("standby") == "true" and nodes[node].get("resources_running") == "0"
            and nodes[active].get("standby") == "false" and nodes[active].get("online") == "true"
            and root.find("summary/current_dc").get("with_quorum") == "true"
            and root.find("summary/cluster_options").get("stonith-enabled") == "true"
            and root.find("resources//resource[@id='nibbler']/node").get("name") == active
            and not read("zpool", "list", "-H", "-o", "name") and not read("exportfs", "-v"),
            "Not an empty, fenced standby with a serving peer")


def boot_entry(kernel, zfs):
    image = f"/boot/vmlinuz-{kernel}"
    initrd = f"/boot/initramfs-{kernel}.img"
    entry = dict(line.split("=", 1) for line in read("grubby", "--info", image).splitlines())
    require(Path(image).is_file() and Path(initrd).stat().st_size > 0 and initrd in entry["initrd"]
            and entry["kernel"].strip('"') == image and entry["id"].strip('"'), "Incomplete boot entry")
    require(read("modinfo", "-k", kernel, "-F", "version", "zfs") == zfs.removesuffix(".el9")
            and f"zfs/{zfs.split('-')[0]}, {kernel}, x86_64: installed" in read("dkms", "status", "-m", "zfs").splitlines(),
            f"No matching ZFS build for {kernel}")
    return entry["id"].strip('"')


def set_default(kernel):
    image = f"/boot/vmlinuz-{kernel}"
    read("grubby", "--set-default", image)
    require(read("grubby", "--default-kernel") == image, "GRUB default did not persist")


def replacements(query, installs, removes, installonly, approved):
    new = {(p.name, p.arch): p for p in installs}
    obsoleted = {}
    for old in removes:
        require(old.name not in installonly and not any(str(p).split()[0] in installonly for p in old.provides),
                f"Kernel or install-only pruning: {old}")
        replacement = new.get((old.name, old.arch))
        if replacement is not None:
            require(replacement > old, f"Reinstall or downgrade: {old}")
            continue
        matches = list(query.filter(pkg=installs).filter(obsoletes=query.filter(pkg=[old])))
        require(len(matches) == 1 and approved.get(old.name) == matches[0].name
                and old.arch == matches[0].arch, f"Unapproved package removal: {old} -> {list(map(str, matches))}")
        obsoleted[str(old)] = str(matches[0])
    return obsoleted


def transaction(base, stage, config, prepare):
    import rpm

    base.conf.read()
    base.conf.cachedir = str(stage)
    base.conf.keepcache = True
    base.conf.installonly_limit = 0
    base.conf.best = True
    base.conf.cacheonly = not prepare
    base.read_all_repos()
    repos = set(config["repos"])
    for repo in list(base.repos.iter_enabled()):
        if repo.id not in repos:
            repo.disable()
        else:
            require(repo.gpgcheck, f"Package verification disabled for {repo.id}")
            repo.skip_if_unavailable = False
    require({r.id for r in base.repos.iter_enabled()} == repos, "Expected repositories not enabled")
    base.fill_sack()
    query = base.sack.query()
    zfs = config["zfs_release"]
    require(re.fullmatch(r"\d+\.\d+\.\d+-\d+\.el9", zfs), "Specify a reviewed final EL9 OpenZFS release")
    for repo in ("zfs-testing", "zfs"):
        excluded = [p for p in query.available().filter(reponame=repo)
                    if p.name != "zfs-release" and f"{p.version}-{p.release}" != zfs]
        base.sack.add_excludes(excluded)
    base.upgrade_all()
    changed = base.resolve()
    installs = sorted(base.transaction.install_set, key=str) if changed else []
    removes = sorted(base.transaction.remove_set, key=str) if changed else []
    obsoleted = replacements(query, installs, removes, base.conf.installonlypkgs, config.get("obsoletes", {}))
    installed = list(query.installed())
    targets = {}
    for name in ("kernel-core", "kernel-devel", "kernel-modules", "zfs", "zfs-dkms", "pacemaker",
                 "corosync", "resource-agents", "pcs", "nfs-utils", "samba", "dkms", "almalinux-release"):
        pkg = max(p for p in installed + installs if p.name == name)
        targets[name] = f"{pkg.version}-{pkg.release}"
    kernel = targets["kernel-core"]
    require(targets["almalinux-release"].startswith("9.") and targets["kernel-devel"] == targets["kernel-modules"] == kernel
            and targets["zfs"] == targets["zfs-dkms"] == zfs, "Check EL9 kernel, devel and ZFS targets")
    require(rpm.labelCompare(("0", *kernel.split("-", 1)), ("0", "5.14.0", "611.5.1.el9_7")) >= 0,
            "Candidate predates ALSA-2025:20518")
    require(all(p.reponame == "zfs-testing" for p in installs if p.name in ("zfs", "zfs-dkms")),
            "Unexpected ZFS package source")
    if installs:
        needed = sum(p.installsize + (p.downloadsize if prepare else 0) for p in installs)
        require(shutil.disk_usage(stage.parent).free > needed + 2 * 1024**3, "Insufficient staging and build space")
        require(shutil.disk_usage("/boot").free > 256 * 1024**2, "Insufficient boot space for a retained fallback")
    if prepare:
        if installs:
            base.download_packages(installs)
    files = {}
    for p in installs:
        path = Path(p.localPkg())
        require(path.resolve().is_relative_to(stage) and p.verifyLocalPkg()
                and base.package_signature_check(p)[0] == 0, f"Missing or unverified RPM: {p}")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1048576), b""):
                digest.update(chunk)
        files[str(p)] = [p.reponame, digest.hexdigest()]
    return dict(before=fingerprint(sorted(map(str, installed))), targets=targets,
                install=files, replace=list(map(str, removes)), obsoleted=obsoleted)


def execute(request):
    import dnf

    phase = request["operation"]
    node = request["node"]
    run = request["run"]
    require(re.fullmatch("[a-f0-9]{32}", run) and node == read("hostname", "-s"), "Invalid run or node")
    root = Path("/var/cache/nas-maintenance")
    root.mkdir(mode=0o700, exist_ok=True)
    stage = root / run
    old = request["old"]
    if phase in ("prepare", "check", "apply"):
        require(os.uname().release == old and read("grubby", "--default-kernel") == f"/boot/vmlinuz-{old}",
                "Unexpected running or default kernel")
        boot_entry(old, request["old_zfs"])
        require(stage.exists() == (phase != "prepare"), "Unexpected transaction cache state")
        with dnf.Base() as base:
            plan = transaction(base, stage, request["config"], phase == "prepare")
            if phase == "prepare":
                return dict(plan=plan, digest=fingerprint(plan))
            require(fingerprint(plan) == request["digest"], "Installed packages or approved transaction changed")
            if phase == "apply" and plan["install"]:
                local_standby(node, request["active"], request.get("isolated_vip"))
                try:
                    base.do_transaction()
                finally:
                    set_default(old)
                for kernel in {old, plan["targets"]["kernel-core"] + ".x86_64"}:
                    read("dkms", "autoinstall", "-k", kernel)
                    boot_entry(kernel, plan["targets"]["zfs"])
        return {"changed": bool(plan["install"]) and phase == "apply"}

    local_standby(node, request["active"], request.get("isolated_vip"))
    kernel = request["kernel"]
    entry = boot_entry(kernel, request["zfs"])
    if phase == "arm":
        require(os.uname().release == old and read("grubby", "--default-kernel") == f"/boot/vmlinuz-{old}",
                "Fallback is no longer the default")
        boot_entry(old, request["zfs"])
        read("grub2-reboot", entry)
        require(f"next_entry={entry}" in read("grub2-editenv", "list").splitlines(), "One-shot boot not armed")
    elif phase == "commit":
        require(os.uname().release == kernel, "Unexpected running kernel")
        set_default(kernel)
    elif phase == "fallback":
        require(kernel == old and request["old_zfs"] == request["zfs"], "Not a verified fallback")
        set_default(old)
    else:
        raise ValueError("Unknown boot operation")
    return {"changed": True}


if __name__ == "__main__":
    os.umask(0o077)
    with open("/run/nas-maintenance.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(execute(json.load(sys.stdin))))
