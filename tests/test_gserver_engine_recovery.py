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
            "Restart": "always", "RestartUSec": "15s" if current else "5s",
            "StartLimitIntervalUSec": "0" if current else "10s",
            "TimeoutStartUSec": "5min" if unit == "containerd.service" else "10min" if current else "infinity",
            "ExecStartPre": "/usr/bin/timeout 15s /usr/bin/ctr --address /run/containerd/containerd.sock version" if current else "",
        }
        return "\n".join(key + "=" + value for key, value in values.items())

    def test_existing_daemons_not_restarted_and_idempotent(self):
        result = boot.apply(self.root, self.runner)
        self.assertEqual(result, {"changed": 2, "effective": True, "services_restarted": False})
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

    def test_docker_has_actual_containerd_rpc_probe_no_db_operations(self):
        policy = boot.POLICIES["docker.service"].decode()
        self.assertIn("ctr --address /run/containerd/containerd.sock version", policy)
        self.assertIn("TimeoutStartSec=600s", policy)
        self.assertNotIn("TimeoutStartSec", boot.POLICIES["containerd.service"].decode())
        self.assertNotIn("rm ", policy)


if __name__ == "__main__":
    unittest.main()
