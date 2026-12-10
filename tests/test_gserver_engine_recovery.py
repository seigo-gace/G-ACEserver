import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import install_gserver_engine_recovery as boot


class EngineRecoveryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.calls = []
        self.reloaded = False
        self.reject_effective = False

    def runner(self, *args):
        self.calls.append(args)
        if args[:2] == ("systemctl", "daemon-reload"):
            self.reloaded = True
            return ""
        if args[:2] == ("systemd-analyze", "verify"):
            return ""
        if args[:2] != ("systemctl", "show"):
            raise AssertionError(args)
        unit = args[2]
        current = (self.root / (unit + ".d") / boot.NAME).is_file() and self.reloaded and not self.reject_effective
        values = {
            "LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": "active", "User": "",
            "Restart": "always", "RestartUSec": "5s" if unit == "containerd.service" else "2s",
            "StartLimitIntervalUSec": "0" if current else "10s",
            "TimeoutStartUSec": "5min" if unit == "containerd.service" else "10min" if current else "infinity",
            "ExecStartPre": boot.RPC + " " + boot.PLUGIN if current else "",
        }
        return "\n".join(key + "=" + value for key, value in values.items())

    def test_existing_daemons_not_restarted_and_idempotent(self):
        result = boot.apply(self.root, self.runner)
        self.assertEqual(result, {"changed": 1, "effective": True, "services_restarted": False})
        self.assertEqual(boot.apply(self.root, self.runner)["changed"], 0)
        for unit, body in boot.POLICIES.items():
            self.assertEqual((self.root / (unit + ".d") / boot.NAME).read_bytes(), body)
        self.assertFalse(any("restart" in args or "stop" in args for args in self.calls))

    def test_conflicting_existing_file_is_never_overwritten(self):
        p = self.root / "docker.service.d"
        p.mkdir()
        target = p / boot.NAME
        target.write_text("existing administrator setting")
        with self.assertRaisesRegex(boot.PolicyError, "EXISTING_DROPIN_CONFLICT"):
            boot.apply(self.root, self.runner)
        self.assertEqual(target.read_text(), "existing administrator setting")
        self.assertFalse((self.root / "containerd.service.d").exists())

    def test_failed_readback_rolls_back_only_new_files(self):
        self.reject_effective = True
        with self.assertRaisesRegex(boot.PolicyError, "EFFECTIVE_POLICY_MISMATCH"):
            boot.apply(self.root, self.runner)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.calls.count(("systemctl", "daemon-reload")), 2)

    def test_existing_containerd_cold_start_dropin_is_preserved(self):
        p = self.root / "containerd.service.d"
        p.mkdir()
        old = p / "zz-gserver-cold-start.conf"
        old.write_text("[Service]\nTimeoutStartSec=300s\n")
        self.assertEqual(boot.apply(self.root, self.runner)["changed"], 1)
        self.assertEqual(old.read_text(), "[Service]\nTimeoutStartSec=300s\n")
        self.assertFalse((p / boot.NAME).exists())

    def test_bolt_candidate_changes_only_exact_keys(self):
        import tomllib
        before='version = 4\nrequired_plugins = ["existing"]\n[timeouts]\n"other" = "7s"\n[plugins."some.plugin"]\nno_sync = false\n'
        after=boot.bolt_candidate(before)
        v=tomllib.loads(after)
        self.assertEqual(v["required_plugins"],["existing",boot.BOLT_PLUGIN])
        self.assertEqual(v["timeouts"],{"other":"7s",boot.BOLT_TIMEOUT_KEY:"30s"})
        self.assertFalse(v["plugins"]["some.plugin"]["no_sync"])
        self.assertTrue(boot.validate_effective_bolt_diff(before,after))
        self.assertEqual(boot.bolt_candidate(after),after)
        self.assertTrue(boot.validate_effective_bolt_diff("",boot.bolt_candidate("")))

    def test_bolt_plan_rejects_conflicts_and_extra_effective_change(self):
        for old in ('imports = ["other.toml"]\n',
                    '[timeouts]\n"io.containerd.timeout.bolt.open" = "90s"\n',
                    'required_plugins = [\n "one"\n]\n'):
            with self.assertRaises(boot.PolicyError):
                boot.bolt_candidate(old)
        before='version = 4\n'
        after=boot.bolt_candidate(before).replace("version = 4","version = 3")
        with self.assertRaisesRegex(boot.PolicyError,"EFFECTIVE_CONFIG_CHANGED_BEYOND_TWO_KEYS"):
            boot.validate_effective_bolt_diff(before,after)

    def test_bolt_next_boot_private_backup_and_exact_rollback(self):
        import hashlib, stat
        path=self.root/"config.toml"
        original=b'version = 4\n[timeouts]\n"io.containerd.timeout.bolt.open" = "0s"\n'
        path.write_bytes(original)
        path.chmod(0o640)
        calls=[]
        def runner(*args):
            calls.append(args)
            if args[0]=="systemctl":
                return "argv[]=/usr/bin/containerd ;"
            return pathlib.Path(args[2]).read_text()
        outcome=boot.apply_bolt_next_boot(path,runner=runner)
        self.assertTrue(outcome["changed"])
        self.assertTrue(outcome["next_boot_config_verified"])
        self.assertFalse(outcome["services_restarted"])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o640)
        backup=self.root/".gserver-f01-recovery"/(outcome["backup_sha256"]+".toml")
        self.assertEqual(backup.read_bytes(),original)
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode),0o600)
        self.assertFalse(boot.apply_bolt_next_boot(path,runner=runner)["changed"])
        with self.assertRaisesRegex(boot.PolicyError,"ROLLBACK_CURRENT_CONFIG_MISMATCH"):
            boot.rollback_bolt_next_boot(outcome["backup_sha256"],"0"*64,path,runner)
        self.assertTrue(boot.rollback_bolt_next_boot(outcome["backup_sha256"],outcome["candidate_sha256"],path,runner)["restored"])
        self.assertEqual(path.read_bytes(),original)
        self.assertTrue(all("restart" not in c and "stop" not in c for c in calls))

    def test_bolt_next_boot_failed_effective_readback_rolls_back(self):
        path=self.root/"config.toml"
        original=b'version = 4\n'
        path.write_bytes(original)
        def runner(*args):
            if args[0]=="systemctl":
                return "argv[]=/usr/bin/containerd ;"
            p=pathlib.Path(args[2])
            if p==path and p.read_bytes()!=original:
                return 'version = 3\n'
            return p.read_text()
        with self.assertRaisesRegex(boot.PolicyError,"EFFECTIVE_CONFIG_CHANGED_BEYOND_TWO_KEYS"):
            boot.apply_bolt_next_boot(path,runner=runner)
        self.assertEqual(path.read_bytes(),original)

    def test_bolt_next_boot_rejects_symlink(self):
        path=self.root/"config.toml"
        target=self.root/"other.toml"
        target.write_text("version = 4\n")
        path.symlink_to(target)
        with self.assertRaises(boot.PolicyError):
            boot.apply_bolt_next_boot(path,runner=lambda *args:"")
        self.assertEqual(target.read_text(),"version = 4\n")

    def test_docker_has_actual_containerd_rpc_probe_no_db_operations(self):
        policy = boot.POLICIES["docker.service"].decode()
        self.assertIn("ctr --address /run/containerd/containerd.sock version", policy)
        self.assertIn("TimeoutStartSec=600s", policy)
        self.assertNotIn("containerd.service", boot.POLICIES)
        self.assertNotIn("RestartSec", policy)
        self.assertIn("plugins ls", policy)
        self.assertIn("pipefail", policy)
        self.assertIn("io[.]containerd[.]metadata[.]v1", policy)
        self.assertNotIn("rm ", policy)


if __name__ == "__main__":
    unittest.main()
