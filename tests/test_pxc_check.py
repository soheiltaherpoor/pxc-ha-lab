import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "checker"))
import pxc_check  # noqa: E402


def status(**over):
    base = {
        "wsrep_cluster_status": "Primary",
        "wsrep_ready": "ON",
        "wsrep_local_state": "4",
        "wsrep_local_state_comment": "Synced",
    }
    base.update(over)
    return base


class DecideTests(unittest.TestCase):
    def test_synced_primary_is_healthy(self):
        ok, reason = pxc_check.decide(status())
        self.assertTrue(ok)
        self.assertEqual(reason, "Synced")

    def test_non_primary_is_unhealthy(self):
        ok, reason = pxc_check.decide(status(wsrep_cluster_status="non-Primary"))
        self.assertFalse(ok)
        self.assertIn("non-Primary", reason)

    def test_not_ready_is_unhealthy(self):
        ok, _ = pxc_check.decide(status(wsrep_ready="OFF"))
        self.assertFalse(ok)

    def test_joiner_is_unhealthy(self):
        ok, reason = pxc_check.decide(status(wsrep_local_state="3", wsrep_local_state_comment="Joined"))
        self.assertFalse(ok)
        self.assertIn("Joined", reason)

    def test_donor_depends_on_setting(self):
        donor = status(wsrep_local_state="2", wsrep_local_state_comment="Donor/Desynced")
        self.assertTrue(pxc_check.decide(donor, allow_donor=True)[0])
        self.assertFalse(pxc_check.decide(donor, allow_donor=False)[0])

    def test_empty_status_is_unhealthy(self):
        self.assertFalse(pxc_check.decide({})[0])

    def test_garbage_state_is_unhealthy(self):
        ok, reason = pxc_check.decide(status(wsrep_local_state="abc"))
        self.assertFalse(ok)
        self.assertIn("missing", reason)


class ParseNodesTests(unittest.TestCase):
    def test_parses_list(self):
        self.assertEqual(pxc_check.parse_nodes("a:1, b:2"), [("a", 1), ("b", 2)])

    def test_rejects_bad_entries(self):
        for bad in ("", "a", "a:x", ":5"):
            with self.assertRaises(ValueError, msg=bad):
                pxc_check.parse_nodes(bad)


if __name__ == "__main__":
    unittest.main()
