import unittest
import xml.etree.ElementTree as ET

from nas_preflight import cluster


class ClusterTest(unittest.TestCase):
    def setUp(self):
        self.root = ET.fromstring("""
            <pacemaker-result>
              <summary>
                <current_dc with_quorum="true"/>
                <cluster_options stonith-enabled="true" maintenance-mode="false" stop-all-resources="false"/>
                <resources_configured number="3"/>
              </summary>
              <nodes/>
              <resources><group id="group-nas"/></resources>
            </pacemaker-result>
        """)
        for name, standby in [("first", "true"), ("second", "false")]:
            ET.SubElement(self.root.find("nodes"), "node", name=name, online="true", standby=standby,
                          unclean="false", pending="false", maintenance="false", shutdown="false",
                          standby_onfail="false")
        for name, agent in [("nibbler", "ocf:heartbeat:ZFS"), ("nas-ip", "ocf:heartbeat:IPaddr2"),
                            ("fence-nibbler", "stonith:fence_scsi")]:
            parent = self.root.find("resources" if name == "fence-nibbler" else "resources/group")
            resource = ET.SubElement(parent, "resource", id=name, resource_agent=agent, role="Started",
                                     managed="true", failed="false", blocked="false", orphaned="false",
                                     maintenance="false")
            ET.SubElement(resource, "node", name="second")
        self.blockers = []

    def test_owner_is_not_inventory_order(self):
        placement, _ = cluster(self.root, self.blockers)
        self.assertEqual(placement, ["second", "first"])
        self.assertEqual(self.blockers, [])

    def test_dual_pool_ownership_blocks(self):
        ET.SubElement(self.root.find("resources/group/resource"), "node", name="first")
        cluster(self.root, self.blockers)
        self.assertTrue(any("nibbler" in reason for reason in self.blockers))

    def test_no_explicit_standby(self):
        self.root.find("nodes/node").set("standby", "false")
        with self.assertRaises(ValueError):
            cluster(self.root, self.blockers)

    def test_successful_retry_does_not_hide_failed_fencing(self):
        history = ET.SubElement(self.root, "fence_history")
        for status in ("success", "failed"):
            ET.SubElement(history, "fence_event", target="first", status=status)
        cluster(self.root, self.blockers)
        self.assertTrue(any("fencing" in reason for reason in self.blockers))
