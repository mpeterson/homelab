import json
import os
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from guard import REVIEW, assess, connections, digest, journal, prepare_result
from packages import local_standby, replacements
from probe import clients, cluster


def sample():
    hosts = {}
    for name in ("a", "b"):
        hosts[name] = dict(
            node=name, view=dict(active="a", standby=["b"], members=["a", "b"], resources={}, policy="ignore",
                                 fence_devices="devices"),
            guid="42" if name == "a" else None, vip="vip", exports="exports", blocked=[],
            kernel="old", default="old", boot=name, zfs="2.3.0-1.el9", built=True, loaded="2.3.0-1",
            module="2.3.0-1", stack={"zfs": "2.3.0-1.el9"}, free_mib={}, clients=dict(nfs=["10.3.0.34"], iscsi=["10.3.0.35"],
                                                       unconfirmed_nfs=[], unconfirmed_iscsi=[]))
    return dict(hosts=hosts, phase="prepare", step="initial", run={}, config={})


class MaintenanceTests(unittest.TestCase):
    def test_renames_require_inventory_approval_and_a_matching_rpm_obsoletes(self):
        old = SimpleNamespace(name="samba-common-libs", arch="x86_64", provides=[])
        new = SimpleNamespace(name="samba-ndr-libs", arch="x86_64")
        approved = {old.name: new.name}
        query = Mock()
        match = query.filter.return_value.filter
        match.return_value = [new]
        with self.assertRaisesRegex(ValueError, "Unapproved"):
            replacements(query, [new], [old], [], {})
        self.assertEqual(replacements(query, [new], [old], [], approved), {str(old): str(new)})
        for matches in ([], [new, new]):
            match.return_value = matches
            with self.assertRaisesRegex(ValueError, "Unapproved"):
                replacements(query, [new], [old], [], approved)
        old.provides = ["installonlypkg(kernel)"]
        with self.assertRaisesRegex(ValueError, "pruning"):
            replacements(query, [new], [old], ["installonlypkg(kernel)"], approved)

    def test_finish_needs_fresh_storage_review_even_with_reconnected_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshot = assess(sample())
            run = dict(snapshot, id="lab", next="verify", config=digest({}))
            (root / "current.json").write_text(json.dumps(run))
            review = root / "lab.review.json"
            evidence = dict.fromkeys(REVIEW, True)
            review.write_text(json.dumps(dict(evidence, client_storage=True)))
            now = int(time.time())
            os.utime(review, (now - 2, now - 2))
            with patch("guard.time.time", return_value=now - 1):
                run = journal(root, dict(action="end", phase="verify", run=run, snapshot=snapshot))
            claim = dict(action="claim", phase="finish", approval=run["approval"], config={}, run=run)
            with self.assertRaisesRegex(ValueError, "client-visible"):
                journal(root, claim)
            review.write_text(json.dumps(evidence))
            with self.assertRaisesRegex(ValueError, "client-visible"):
                journal(root, claim)
            review.write_text(json.dumps(dict(evidence, client_storage=True)))
            journal(root, claim)

    def test_connections_require_both_protocol_evidence_and_vip(self):
        sockets = """0 0 10.3.0.9:2049 10.3.0.34:1
0 0 10.3.0.9:2049 10.3.0.34:2
0 0 10.3.0.9:3260 10.3.0.35:3
0 0 10.3.0.8:3260 10.3.0.36:4
0 0 10.3.0.9:2049 10.4.0.7:5"""
        peers = clients("10.3.0.9", sockets, ['address: "[::ffff:10.3.0.34]:1"\nstatus: confirmed'],
                        ["iqn.other\n\0iqn.worker\n\0"], {"10.3.0.35": "iqn.worker"})
        self.assertEqual(peers["nfs"], ["10.3.0.34"])
        self.assertEqual(peers["iscsi"], ["10.3.0.35"])
        connections(dict(peers, nfs=peers["nfs"] + ["10.3.0.36"]), peers)
        with self.assertRaisesRegex(ValueError, "Awaiting iscsi"):
            connections(dict(peers, iscsi=["10.3.0.34"]), peers)
        with self.assertRaisesRegex(ValueError, "Unconfirmed"):
            connections(clients("10.3.0.9", sockets, [], [], {}), peers)
        with self.assertRaisesRegex(ValueError, "No confirmed"):
            connections(peers, dict(peers, nfs=[]))

    def test_disagreement_or_second_import_blocks(self):
        request = sample()
        request["hosts"]["a"]["view"]["active"] = "b"
        with self.assertRaisesRegex(ValueError, "disagree"):
            assess(request)
        request = sample()
        request["hosts"]["b"]["guid"] = "42"
        with self.assertRaisesRegex(ValueError, "Pool"):
            assess(request)

    def test_resource_placement_not_dc(self):
        agents = {"nibbler": "ocf:heartbeat:ZFS", "nas-ip": "ocf:heartbeat:IPaddr2",
                  "fence-nibbler": "stonith:fence_scsi", "smb": "systemd:smb",
                  "lun": "ocf:heartbeat:iSCSILogicalUnit", "target": "ocf:heartbeat:iSCSITarget"}
        root = ET.fromstring("""<crm_mon><summary><current_dc name="b" with_quorum="true"/>
          <resources_configured number="6"/><cluster_options stonith-enabled="true"
          maintenance-mode="false" stop-all-resources="false" no-quorum-policy="ignore"/>
          </summary><nodes/><resources/></crm_mon>""")
        for name in ("a", "b"):
            ET.SubElement(root.find("nodes"), "node", name=name, online="true", pending="false", unclean="false",
                          maintenance="false", shutdown="false", standby_onfail="false",
                          standby="true" if name == "b" else "false")
        for name, agent in agents.items():
            resource = ET.SubElement(root.find("resources"), "resource", id=name, resource_agent=agent,
                                     role="Started", managed="true", blocked="false", failed="false",
                                     maintenance="false", orphaned="false")
            ET.SubElement(resource, "node", name="a")
        self.assertEqual(cluster(root)["active"], "a")
        resource.find("node").set("name", "b")
        with self.assertRaisesRegex(ValueError, "placement"):
            cluster(root)
        with patch("packages.read", side_effect=[ET.tostring(root), "a"]):
            with self.assertRaisesRegex(ValueError, "standby"):
                local_standby("a", "b")

    def test_failed_candidate_only_allows_proven_fallback(self):
        req = sample()
        req["config"]["fallback_compatible"] = True
        req["run"] = dict(assess(req), targets={"kernel-core": "new", "zfs": "2.3.0-1.el9"},
                          config=digest(req["config"]))
        req.update(phase="standby", step="candidate")
        req["hosts"]["b"].update(kernel="new.x86_64", boot="changed", built=False)
        with self.assertRaisesRegex(ValueError, "Candidate"):
            assess(req)
        req["step"] = "fallback"
        assess(req)
        req["run"]["targets"]["zfs"] = "2.3.10-1.el9"
        with self.assertRaisesRegex(ValueError, "fallback"):
            assess(req)

    def test_handoff_revalidates_client_ips_before_second_update(self):
        req = sample()
        req["run"] = dict(assess(req), targets={"kernel-core": "new", "zfs": "2.3.0-1.el9"}, config=digest({}))
        req.update(phase="finish", step="before_update")
        for h in req["hosts"].values():
            h["view"].update(active="b", standby=["a"])
        req["hosts"]["a"]["guid"] = None
        req["hosts"]["b"].update(guid="42", kernel="new.x86_64", default="new.x86_64")
        req["hosts"]["b"]["clients"]["nfs"] = ["10.3.0.35"]
        with self.assertRaisesRegex(ValueError, "Awaiting nfs"):
            assess(req)
        req["hosts"]["b"]["clients"]["nfs"].append("10.3.0.34")
        self.assertEqual(assess(req)["standby"], "a")

    def test_no_op_and_interrupted_or_replayed_phase(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            req = dict(action="begin", phase="prepare", approval="stage", config={}, snapshot=assess(sample()))
            run = journal(root, req)
            with self.assertRaisesRegex(ValueError, "Interrupted"):
                journal(root, req)
            plan = dict(install={}, targets={})
            staged = {name: dict(plan=plan, digest=digest(plan)) for name in ("a", "b")}
            result = journal(root, dict(req, action="end", run=run, staged=staged))
            self.assertEqual(result["next"], "done")
            with self.assertRaisesRegex(ValueError, "Unexpected phase"):
                journal(root, dict(req, phase="finish"))
            staged["b"]["digest"] = "changed"
            with self.assertRaisesRegex(ValueError, "digest"):
                prepare_result(run, staged)

    def test_review_and_approval_are_required_before_claiming_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            req = dict(action="begin", phase="prepare", approval="stage", config={}, snapshot=assess(sample()))
            run = journal(root, req)
            plan = dict(install={"kernel": "rpm"}, targets={})
            staged = {name: dict(plan=plan, digest=digest(plan)) for name in ("a", "b")}
            run = journal(root, dict(req, action="end", run=run, staged=staged))
            claim = dict(action="claim", phase="standby", approval=run["approval"], config={}, run=run)
            with self.assertRaisesRegex(ValueError, "approval"):
                journal(root, dict(claim, approval="another-run"))
            with self.assertRaisesRegex(ValueError, "Review"):
                journal(root, claim)
            review = root / (run["id"] + ".review.json")
            review.write_text(json.dumps(dict.fromkeys(json.loads(review.read_text()), True)))
            with patch("guard.time.time", return_value=review.stat().st_mtime + 86401):
                with self.assertRaisesRegex(ValueError, "Refresh"):
                    journal(root, claim)
            journal(root, claim)
            with self.assertRaisesRegex(ValueError, "Interrupted"):
                journal(root, claim)
