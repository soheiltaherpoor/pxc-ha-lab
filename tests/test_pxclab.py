import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import pxclab  # noqa: E402

UUID_A = "11111111-2222-3333-4444-555555555555"
UUID_B = "99999999-2222-3333-4444-555555555555"
ZERO = pxclab.ZERO_UUID


def grastate(uuid=UUID_A, seqno=-1, safe=0):
    return (
        "# GALERA saved state\nversion: 2.1\nuuid:    %s\nseqno:   %d\nsafe_to_bootstrap: %d\n"
        % (uuid, seqno, safe)
    )


def node(text, recovered=None):
    return {"grastate": pxclab.parse_grastate(text), "recovered": recovered}


class ParseTests(unittest.TestCase):
    def test_parse_grastate(self):
        self.assertEqual(
            pxclab.parse_grastate(grastate(seqno=42, safe=1)),
            {"uuid": UUID_A, "seqno": 42, "safe_to_bootstrap": 1},
        )

    def test_parse_grastate_requires_uuid(self):
        with self.assertRaises(ValueError):
            pxclab.parse_grastate("seqno: 1\n")

    def test_parse_recovered_takes_last_match(self):
        text = "x\n[WSREP] Recovered position: %s:7\nmore\nRecovered position: %s:9\n" % (UUID_A, UUID_A)
        self.assertEqual(pxclab.parse_recovered(text), (UUID_A, 9))

    def test_parse_recovered_none(self):
        self.assertIsNone(pxclab.parse_recovered("nothing here"))
        self.assertIsNone(pxclab.parse_recovered(""))

    def test_set_safe_to_bootstrap(self):
        out = pxclab.set_safe_to_bootstrap(grastate(seqno=5, safe=0))
        self.assertEqual(pxclab.parse_grastate(out)["safe_to_bootstrap"], 1)
        self.assertEqual(pxclab.parse_grastate(out)["seqno"], 5)

    def test_set_safe_adds_missing_line(self):
        out = pxclab.set_safe_to_bootstrap("uuid: %s\nseqno: 3\n" % UUID_A)
        self.assertEqual(pxclab.parse_grastate(out)["safe_to_bootstrap"], 1)


class ChooseTests(unittest.TestCase):
    def test_clean_shutdown_flagged_node_wins(self):
        nodes = {
            "pxc1": node(grastate(seqno=10, safe=1)),
            "pxc2": node(grastate(seqno=10, safe=0)),
            "pxc3": node(grastate(seqno=10, safe=0)),
        }
        self.assertEqual(pxclab.choose_bootstrap(nodes)[0], "pxc1")

    def test_crash_uses_recovered_positions(self):
        nodes = {
            "pxc1": node(grastate(uuid=ZERO), (UUID_A, 100)),
            "pxc2": node(grastate(uuid=ZERO), (UUID_A, 103)),
            "pxc3": node(grastate(uuid=ZERO), (UUID_A, 101)),
        }
        name, reason = pxclab.choose_bootstrap(nodes)
        self.assertEqual(name, "pxc2")
        self.assertIn("103", reason)

    def test_tie_picks_lowest_name(self):
        nodes = {n: node(grastate(seqno=5)) for n in ("pxc3", "pxc1", "pxc2")}
        self.assertEqual(pxclab.choose_bootstrap(nodes)[0], "pxc1")

    def test_unknown_position_is_refused(self):
        nodes = {"pxc1": node(grastate()), "pxc2": node(grastate(seqno=4))}
        with self.assertRaises(ValueError) as ctx:
            pxclab.choose_bootstrap(nodes)
        self.assertIn("pxc1", str(ctx.exception))

    def test_different_clusters_are_refused(self):
        nodes = {"pxc1": node(grastate(UUID_A, 5)), "pxc2": node(grastate(UUID_B, 9))}
        with self.assertRaises(ValueError) as ctx:
            pxclab.choose_bootstrap(nodes)
        self.assertIn("different clusters", str(ctx.exception))

    def test_no_nodes_is_refused(self):
        with self.assertRaises(ValueError):
            pxclab.choose_bootstrap({})


class CliTests(unittest.TestCase):
    def run_cli(self, arg, stdin):
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "pxclab.py"), arg],
            input=stdin, capture_output=True, text=True,
        )

    def test_choose_via_cli(self):
        payload = {
            "pxc1": {"grastate": grastate(ZERO), "recovered": "Recovered position: %s:5" % UUID_A},
            "pxc2": {"grastate": grastate(ZERO), "recovered": "Recovered position: %s:8" % UUID_A},
        }
        res = self.run_cli("choose", json.dumps(payload))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "pxc2")

    def test_choose_failure_exits_1(self):
        res = self.run_cli("choose", json.dumps({"pxc1": {"grastate": grastate(), "recovered": ""}}))
        self.assertEqual(res.returncode, 1)
        self.assertIn("pxc1", res.stderr)

    def test_set_safe_via_cli(self):
        res = self.run_cli("set-safe", grastate(seqno=3))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(pxclab.parse_grastate(res.stdout)["safe_to_bootstrap"], 1)

    def test_unknown_command(self):
        self.assertEqual(self.run_cli("nope", "").returncode, 2)


if __name__ == "__main__":
    unittest.main()
