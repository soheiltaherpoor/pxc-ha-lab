"""Cross-file invariants: things that break silently when one file changes and another does not."""
import os
import re
import subprocess
import unittest

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
NODES = ("pxc1", "pxc2", "pxc3")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


def load(*parts):
    return yaml.safe_load(read(*parts))


class ComposeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = load("compose.yaml")
        cls.boot = load("compose.bootstrap.yaml")

    def test_node_images_are_pinned_and_identical(self):
        images = {self.base["services"][n]["image"] for n in NODES}
        self.assertEqual(len(images), 1)
        image = images.pop()
        self.assertRegex(image, r"percona-xtradb-cluster:\d+\.\d+\.\d+-\d+\.\d+\}?$")
        self.assertNotIn("latest", image)
        self.assertEqual(self.base["services"]["client"]["image"], image)

    def test_default_image_matches_lib(self):
        m = re.search(r"\$\{PXC_IMAGE:-([^}]+)\}", read("compose.yaml"))
        lib = re.search(r"PXC_IMAGE=\$\{PXC_IMAGE:-([^}]+)\}", read("scripts", "lib.sh"))
        self.assertTrue(m and lib)
        self.assertEqual(m.group(1), lib.group(1))

    def test_normal_definition_never_bootstraps(self):
        for name, svc in self.base["services"].items():
            command = svc.get("command") or []
            self.assertNotIn("--wsrep-new-cluster", " ".join(map(str, command)), name)
        self.assertNotIn("--wsrep-new-cluster", read("conf", "zz-lab.cnf"))

    def test_cluster_traffic_encryption_is_off_because_nodes_do_not_share_a_ca(self):
        # Each node generates its own CA, so the PXC 8 default (ON) stops joins.
        self.assertRegex(read("conf", "zz-lab.cnf"), r"(?m)^pxc_encrypt_cluster_traffic=OFF$")

    def test_first_node_is_healthy_before_anything_joins_it(self):
        # The entrypoint's temporary init server already answers as a Synced Galera node.
        lib = read("scripts", "lib.sh")
        start = lib.index("lab_up()")
        body = lib[start:lib.index("log \"creating the lab database")]
        self.assertLess(body.index("container_healthy pxc1"), body.index("node_synced pxc1"))

    def test_dump_has_no_table_locks_that_strict_mode_refuses_on_restore(self):
        self.assertIn("--skip-add-locks", read("scripts", "backup.sh"))

    def test_network_has_a_fixed_subnet_for_the_partition_drill(self):
        ipam = self.base["networks"]["lab"]["ipam"]["config"][0]["subnet"]
        self.assertRegex(ipam, r"^\$\{LAB_SUBNET:-\d+\.\d+\.\d+\.\d+/\d+\}$")
        self.assertIn("network connect --ip", read("tests", "drills.sh"))

    def test_node_loss_never_runs_two_nodes_down_at_once(self):
        drill = read("tests", "drills.sh")
        body = drill[drill.index("drill_node_loss()"):drill.index("drill_partition()")]
        self.assertLess(body.index("dc start pxc3"), body.index("dc kill pxc1"))

    def test_full_crash_forgets_the_last_primary_component(self):
        self.assertIn("gvwstate.dat", read("tests", "drills.sh"))

    def test_client_queries_are_bounded(self):
        lib = read("scripts", "lib.sh")
        self.assertIn("bounded docker compose exec", lib)
        self.assertIn("--connect-timeout=5", lib)

    def test_bootstrap_layer_covers_every_node_and_nothing_else(self):
        self.assertEqual(set(self.boot["services"]), set(NODES))
        for n in NODES:
            self.assertEqual(self.boot["services"][n]["command"], ["--wsrep-new-cluster"])

    def test_only_pxc1_lacks_cluster_join(self):
        for n in NODES:
            env = self.base["services"][n]["environment"]
            if n == "pxc1":
                self.assertNotIn("CLUSTER_JOIN", env)
            else:
                self.assertEqual(env["CLUSTER_JOIN"], "pxc1")

    def test_each_node_has_its_own_volume(self):
        mounts = []
        for n in NODES:
            vols = [v for v in self.base["services"][n]["volumes"] if v.endswith(":/var/lib/mysql")]
            self.assertEqual(len(vols), 1, n)
            mounts.append(vols[0])
            self.assertIn(vols[0].split(":")[0], self.base["volumes"])
        self.assertEqual(len(set(mounts)), 3)

    def test_nodes_get_a_grace_period_for_clean_shutdown(self):
        for n in NODES:
            self.assertEqual(self.base["services"][n]["stop_grace_period"], "60s")

    def test_cluster_address_lists_every_node(self):
        cnf = read("conf", "zz-lab.cnf")
        m = re.search(r"^wsrep_cluster_address=gcomm://(\S+)$", cnf, re.M)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1).split(","), list(NODES))
        self.assertIn("pxc_strict_mode=ENFORCING", cnf)

    def test_all_nodes_mount_the_override_config(self):
        for n in NODES:
            vols = self.base["services"][n]["volumes"]
            self.assertTrue(any("zz-lab.cnf" in v for v in vols), n)


class HaproxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = read("haproxy", "haproxy.cfg")
        cls.compose = load("compose.yaml")

    def sections(self):
        out, current = {}, None
        for line in self.cfg.splitlines():
            m = re.match(r"^(listen|frontend|defaults|global|resolvers)\s*(\S*)", line)
            if m:
                current = m.group(2) or m.group(1)
                out[current] = []
            elif current:
                out[current].append(line.strip())
        return out

    def servers(self, section):
        found = {}
        for line in self.sections()[section]:
            m = re.match(r"server (\S+) (\S+):3306 check addr checker port (\d+)(.*)", line)
            if m:
                found[m.group(1)] = (m.group(2), int(m.group(3)), "backup" in m.group(4))
        return found

    def test_checker_ports_match_the_checker_service(self):
        spec = self.compose["services"]["checker"]["environment"]["NODES"]
        expected = {h: int(p) for h, p in (item.split(":") for item in spec.split(","))}
        self.assertEqual(set(expected), set(NODES))
        for section in ("writer", "readers"):
            servers = self.servers(section)
            self.assertEqual(set(servers), set(NODES), section)
            for name, (host, port, _) in servers.items():
                self.assertEqual(host, name)
                self.assertEqual(port, expected[name], "%s/%s" % (section, name))

    def test_writer_has_exactly_one_active_node(self):
        backups = [n for n, (_, _, b) in self.servers("writer").items() if b]
        self.assertEqual(sorted(backups), ["pxc2", "pxc3"])

    def test_readers_use_every_node(self):
        self.assertFalse(any(b for _, _, b in self.servers("readers").values()))

    def test_published_ports_match_binds(self):
        ports = self.compose["services"]["haproxy"]["ports"]
        targets = {p.split(":")[-1] for p in ports}
        self.assertEqual(targets, {"3306", "3307", "8404"})
        for bind in (":3306", ":3307", ":8404"):
            self.assertIn("bind " + bind, self.cfg)

    def test_servers_tolerate_missing_dns_names(self):
        self.assertEqual(self.cfg.count("init-addr last,libc,none"), 2)

    def test_checks_use_http_status(self):
        self.assertEqual(self.cfg.count("http-check expect status 200"), 2)


class WorkflowAndMakefileTests(unittest.TestCase):
    def drills_in_script(self):
        m = re.search(r'^DRILLS="([^"]+)"', read("tests", "drills.sh"), re.M)
        self.assertIsNotNone(m)
        return m.group(1).split()

    def test_ci_matrix_runs_every_drill(self):
        wf = load(".github", "workflows", "ci.yml")
        matrix = wf["jobs"]["drill"]["strategy"]["matrix"]["drill"]
        self.assertEqual(sorted(matrix), sorted(self.drills_in_script()))

    def test_script_dispatches_every_drill(self):
        body = read("tests", "drills.sh")
        for drill in self.drills_in_script():
            self.assertRegex(body, r"(?m)^\s+%s\) drill_" % re.escape(drill), drill)

    def test_runner_is_pinned_and_python_matrix_includes_oldest(self):
        wf = load(".github", "workflows", "ci.yml")
        for name, job in wf["jobs"].items():
            self.assertEqual(job["runs-on"], "ubuntu-24.04", name)
        self.assertIn("3.9", wf["jobs"]["test"]["strategy"]["matrix"]["python-version"])

    def test_makefile_documents_every_drill(self):
        mk = read("Makefile")
        for drill in self.drills_in_script():
            self.assertIn(drill, mk)


class ScriptTests(unittest.TestCase):
    SCRIPTS = ["scripts/lib.sh", "scripts/recover.sh", "scripts/backup.sh", "tests/drills.sh"]

    def test_scripts_parse_and_are_strict(self):
        for rel in self.SCRIPTS:
            path = os.path.join(ROOT, rel)
            res = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, "%s: %s" % (rel, res.stderr))
            self.assertIn("set -euo pipefail", read(rel), rel)

    def test_recovery_never_auto_selects_without_the_chooser(self):
        body = read("scripts", "recover.sh")
        self.assertIn("pxclab.py choose", body)
        self.assertIn("pxclab.py set-safe", body)

    def test_bootstrap_node_is_recreated_without_the_flag(self):
        lib = read("scripts", "lib.sh")
        self.assertEqual(lib.count("--force-recreate"), 2)  # bootstrap_from and lab_up

    def test_python_sources_compile_for_oldest_supported_version(self):
        for rel in ("tools/pxclab.py", "checker/pxc_check.py"):
            compile(read(rel), rel, "exec", dont_inherit=True)
            self.assertNotRegex(read(rel), r"^\s*match .*:$", rel)


if __name__ == "__main__":
    unittest.main()
