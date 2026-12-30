"""Controller-side gates and private maintenance journal. No network access."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid


COMMON_REVIEW = ("fencing_and_reservations", "rolling_compatibility", "boot_and_import_safety", "maintenance_window")
REVIEW = (*COMMON_REVIEW, "backups_and_console", "incident_release_plan")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def connections(current, baseline):
    for protocol in ("nfs", "iscsi"):
        require(not current["unconfirmed_" + protocol],
                f"Unconfirmed {protocol} peers: {current['unconfirmed_' + protocol]}")
        missing = set(baseline[protocol]) - set(current[protocol])
        require(not missing, f"Awaiting {protocol} reconnection from {sorted(missing)}")
        require(current[protocol] and baseline[protocol], f"No confirmed {protocol} clients")
    require(baseline["attachments"] and set(baseline["attachments"]) <= set(current["attachments"]),
            "Awaiting original iSCSI target/initiator attachments")


def boot_ok(host):
    return host["built"] and host["loaded"] == host["module"] == host["zfs"].removesuffix(".el9")


def on_target(host, targets):
    return (host["kernel"] == targets["kernel-core"] + ".x86_64"
            and host["stack"] == {k: v for k, v in targets.items() if not k.startswith("kernel-")})


def assess(request):
    hosts = request["hosts"]
    phase = request["phase"]
    step = request["step"]
    run = request["run"]
    config = request["config"]
    require(len(hosts) == 2 and set(hosts) == {h["node"] for h in hosts.values()}
            and all(k == h["node"] for k, h in hosts.items()), "Inventory does not match NAS identities")
    a, b = hosts.values()
    view = a["view"]
    require(view == b["view"] and view["members"] == sorted(hosts), "Cluster views disagree")
    active = view["active"]
    standby, = set(hosts) - {active}
    require(view["standby"] == ([] if step == "eligible" else [standby]), "Unexpected standby state")
    owner, peer = hosts[active], hosts[standby]
    require(owner["guid"] and not peer["guid"] and owner["vip"] == peer["vip"], "Pool or VIP mismatch")
    require(owner["luns"] and not peer["luns"], "Missing or misplaced LUNs")
    identity = dict(guid=owner["guid"], vip=owner["vip"], luns=owner["luns"], resources=digest(view["resources"]),
                    exports=owner["exports"], policy=view["policy"], fence_devices=view["fence_devices"])
    summary = dict(active=active, standby=standby, clients=owner["clients"], identity=identity,
                   nodes={n: {k: h[k] for k in ("kernel", "default", "boot", "zfs", "loaded", "built",
                                                 "blocked", "free_mib", "stack")} for n, h in hosts.items()})
    if phase == "inspect":
        return summary
    swapped = phase in ("verify", "finish") or step == "transferred"
    if run:
        require(run["identity"] == identity, "Pool, VIP, exports, LUN mappings, policy or resources changed")
        require(active == run["standby" if swapped else "active"], "Unexpected change of active node")
        require(run["config"] == digest(config), "Maintenance configuration changed")
        for name, h in hosts.items():
            if name != standby or step not in ("candidate", "fallback", "recovered", "updated"):
                require(h["boot"] == run["nodes"][name]["boot"], f"Unexpected reboot: {name}")
    for name, h in hosts.items():
        if h["blocked"]:
            require(name == (run["active"] if run else active)
                    and config.get("callback_incident_boot") == h["boot"]
                    and set(h["blocked"]) == {"nfsd4_shutdown_callback"}, f"Blocked NFSD threads on {name}")
        if name == standby and step in ("installed", "candidate", "fallback"):
            require(h["default"] == run["nodes"][name]["kernel"], "Fallback default changed")
        else:
            require(boot_ok(h) and h["kernel"] == h["default"], f"Unverified boot or ZFS on {name}")
        if run and "targets" in run and (name == run["standby"] and phase in ("handoff", "verify", "finish")
                                         or name == standby and step == "updated"):
            require(on_target(h, run["targets"]), f"Approved stack not running on {name}")
    if phase == "handoff" and step != "serving":
        require(not any(h["clients"]["busy"] for h in hosts.values()),
                "Keep workloads stopped: NFS, iSCSI or SMB clients remain")
        require(not owner["blocked"], "Resolve the NFSD incident before releasing storage")
        if step in ("released", "eligible", "transferred"):
            require(not any(h["clients"]["cached_exports"] for h in hosts.values()),
                    "Kernel NFS exports remain or were repopulated during handoff")
    else:
        connections(owner["clients"], run["clients"] if run else owner["clients"])
    if step == "recovered":
        require(peer["kernel"] == run["nodes"][standby]["kernel"], "Fallback kernel did not boot")
    if step == "candidate":
        require(peer["boot"] != run["nodes"][standby]["boot"], "Candidate did not reboot")
        require(boot_ok(peer) and on_target(peer, run["targets"]), "Candidate stack failed validation")
    if step == "fallback":
        old = run["nodes"][standby]
        require(not boot_ok(peer) and peer["boot"] != old["boot"] and peer["kernel"] != old["kernel"]
                and on_target(peer, run["targets"])
                and peer["zfs"] == old["zfs"] == run["targets"]["zfs"]
                and config.get("fallback_compatible") is True,
                "No proven automatic kernel fallback; use isolated OS recovery")
    return summary


def prepare_result(run, staged):
    require(set(staged) == set(run["nodes"]), "Missing package plan")
    a, b = staged.values()
    require(a["plan"]["targets"] == b["plan"]["targets"], "Different target stacks")
    common = a["plan"]["install"].keys() & b["plan"]["install"].keys()
    require(all(a["plan"]["install"][p] == b["plan"]["install"][p] for p in common),
            "Different package sources or checksums")
    require(all(digest(v["plan"]) == v["digest"] for v in staged.values()), "Invalid transaction digest")
    run["targets"] = a["plan"]["targets"]
    run["digests"] = {n: v["digest"] for n, v in staged.items()}
    return any(v["plan"]["install"] for v in staged.values())


def journal(root, request):
    phase = request["phase"]
    current = root / "current.json"
    run = json.loads(current.read_text()) if current.exists() else {}
    if request["action"] in ("begin", "claim"):
        require(not run.get("busy"), "Interrupted or concurrent operation; inspect private journal before recovery")
        require(phase == run.get("next", "prepare"), "Unexpected phase; inspect current.json")
        require(request["approval"] == run.get("approval", "stage"), "Expected explicit phase approval")
        if phase == "prepare":
            run = dict(id=uuid.uuid4().hex, config=digest(request["config"]), **request["snapshot"])
        else:
            require(run["config"] == digest(request["config"]), "Configuration changed since prepare")
            if request["action"] == "begin" and not request.get("automatic"):
                return run
            if request["action"] == "claim":
                require(phase in ("standby", "handoff", "finish") and request["run"] == run, "Stale approval")
            review = root / (run["id"] + ".review.json")
            require(0 <= time.time() - review.stat().st_mtime <= 86400, "Refresh maintenance window evidence")
            evidence = json.loads(review.read_text())
            required = REVIEW
            if "standby_only" in evidence:
                require(phase == "standby" and not request.get("automatic") and evidence.get("automatic") is False
                        and evidence["standby_only"] == run["id"], "Standby-only review requires this manual run")
                required = (*COMMON_REVIEW, "os_backups_and_console", "accept_unprotected_shared_data",
                            "keep_active_serving")
                run["standby_only"] = True
            for key in required:
                require(evidence.get(key) is True, f"Review required: {key}")
            if request.get("automatic"):
                require(evidence.get("automatic") is True, "Automatic execution was not approved")
            elif phase == "finish":
                require(evidence.get("workloads_healthy") is True and review.stat().st_mtime >= run["verified_at"],
                        "Confirm application recovery after verification before updating the former active")
            if request["action"] == "begin":
                return run
        run["busy"] = phase
    else:
        require(run["id"] == request["run"]["id"] and run.get("busy", run.get("next")) == phase,
                "Stale run or out-of-order completion")
        snapshot = request["snapshot"]
        if phase == "prepare":
            changed = prepare_result(run, request["staged"])
            (root / (run["id"] + ".packages.json")).write_text(json.dumps(request["staged"], indent=2))
            if changed:
                review = dict.fromkeys((*REVIEW, "workloads_healthy", "automatic"), False)
                (root / (run["id"] + ".review.json")).write_text(json.dumps(review, indent=2))
            following = "standby" if changed else "done"
        else:
            following = {"standby": "handoff", "handoff": "verify", "verify": "finish", "finish": "done"}[phase]
        run["nodes"] = snapshot["nodes"]
        if phase == "standby":
            run["clients"] = snapshot["clients"]
            if run.get("standby_only"):
                following = "done"
        if phase == "verify":
            run["verified_at"] = time.time()
        run.pop("busy", None)
        run["next"] = following
        run["approval"] = "" if following in ("verify", "done") else f"{following}-{run['id']}"
    tmp = root / "pending.json"
    tmp.write_text(json.dumps(run, indent=2))
    tmp.replace(current)
    if run.get("next") == "done":
        current.replace(root / (run["id"] + ".json"))
    return run


def main(request):
    if request["action"] == "assess":
        return assess(request)
    root = Path.home() / ".local/state/homelab/nas-update"
    os.umask(0o077)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return journal(root, request)


if __name__ == "__main__":
    print(json.dumps(main(json.load(sys.stdin))))
