"""Tests for the F01 before/after reboot evidence contract."""
import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import f01_reboot_acceptance as reboot


def snapshot(windows="win-a", wsl="wsl-a", ready=True):
    boot = "2026-11-05T00:00:00+00:00" if windows == "win-a" else "2026-11-05T01:00:00+00:00"
    return {
        "schema": reboot.SCHEMA,
        "captured_at_utc": "2026-11-05T00:10:00+00:00" if windows == "win-a" else "2026-11-05T01:10:00+00:00",
        "windows_boot_id": boot,
        "wsl_boot_id": wsl,
        "wsl_audit": {
            "wsl_systemd_boot_configured": True,
            "docker_stack_running": ready,
            "f01_partial_wsl_layer": "PASS" if ready else "NOT_VERIFIED",
        },
        "core_container": {
            "present": ready,
            "state": "running" if ready else "exited",
            "health": "healthy" if ready else "unhealthy",
        },
        "core_health": {"reachable": ready, "http_status": 200 if ready else 503},
        "core_storage_recovery": {"verified": ready},
        "containers": {reboot.CORE_CONTAINER: {"image": "sha256:fixture", "state": "running" if ready else "exited", "health": "healthy" if ready else "unhealthy", "restart": "unless-stopped"}},
    }


class F01RebootAcceptanceTests(unittest.TestCase):
    def test_local_recovery_never_claims_unattended_full_recovery(self):
        result = reboot.compare(snapshot(), snapshot("win-b", "wsl-b"))
        self.assertEqual(result["windows_wsl_core_recovery"], "PASS")
        self.assertEqual(result["local_reboot_recovery"], "PASS")
        self.assertEqual(result["windows_reboot_recovery"], "NOT_VERIFIED")
        self.assertEqual(result["windows_autostart_to_wsl"], "NOT_VERIFIED")
        self.assertEqual(result["external_service_recovery"], "NOT_VERIFIED")
        self.assertEqual(result["verify"], "FAIL")

    def test_missing_or_failed_storage_is_not_local_recovery(self):
        for storage in (None, {"verified": False}):
            after = snapshot("win-b", "wsl-b")
            if storage is None:
                del after["core_storage_recovery"]
            else:
                after["core_storage_recovery"] = storage
            result = reboot.compare(snapshot(), after)
            self.assertEqual(result["windows_wsl_core_recovery"], "PASS")
            self.assertEqual(result["local_reboot_recovery"], "NOT_VERIFIED")
            self.assertEqual(result["verify"], "FAIL")

    def test_storage_probe_requires_authenticated_and_sqlite_success(self):
        import subprocess
        payload = {"current_recovery_checks": "PASS", "owner_storage": "PASS", "sqlite_quick_check": "PASS"}
        for exit_code, value, expected in (
            (0, payload, True),
            (1, payload, False),
            (0, {"current_recovery_checks": "PASS"}, False),
            (0, [], False),
        ):
            with patch.object(reboot, "_run", return_value=subprocess.CompletedProcess([], exit_code, json.dumps(value), "")) as run:
                self.assertEqual(reboot.core_storage_recovery()["verified"], expected)
                self.assertTrue(run.call_args.args[0][-1].endswith("gserver_recovery_check.py"))

    def test_storage_probe_timeout_fails_closed(self):
        import subprocess
        with patch.object(reboot, "_run", side_effect=subprocess.TimeoutExpired([], 45)):
            self.assertFalse(reboot.core_storage_recovery()["verified"])

    def test_compare_rejects_same_windows_boot(self):
        result = reboot.compare(snapshot(), snapshot("win-a", "wsl-b"))
        self.assertEqual(result["windows_reboot_recovery"], "NOT_VERIFIED")
        self.assertEqual(result["verify"], "FAIL")

    def test_compare_rejects_runtime_failure(self):
        result = reboot.compare(snapshot(), snapshot("win-b", "wsl-b", ready=False))
        self.assertEqual(result["windows_reboot_recovery"], "NOT_VERIFIED")
        self.assertFalse(result["docker_stack_recovered"])

    def test_private_atomic_evidence_round_trip(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "private" / "before.json"
            reboot.write_private_json(path, snapshot())
            loaded = reboot.load_evidence(path)
            mode = stat.S_IMODE(path.stat().st_mode)
        self.assertEqual(loaded["schema"], reboot.SCHEMA)
        self.assertEqual(mode, 0o600)

    def test_load_rejects_wrong_schema(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "before.json"
            path.write_text(json.dumps({"schema": "wrong"}), encoding="utf-8")
            with self.assertRaisesRegex(reboot.EvidenceError, "SCHEMA_MISMATCH"):
                reboot.load_evidence(path)

    def test_capture_command_does_not_claim_reboot_acceptance(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "before.json"
            with patch.object(reboot, "capture_snapshot", return_value=snapshot()):
                code = reboot.main(["capture", "--evidence", str(path)])
            payload = reboot.load_evidence(path)
        self.assertEqual(code, 0)
        self.assertEqual(payload["windows_boot_id"], snapshot()["windows_boot_id"])

    def test_invalid_baseline_does_not_overwrite_previous_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "private" / "before.json"
            reboot.write_private_json(path, snapshot())
            original = path.read_bytes()
            with patch.object(reboot, "capture_snapshot", return_value=snapshot(ready=False)):
                self.assertEqual(reboot.main(["capture", "--evidence", str(path)]), 1)
            self.assertEqual(path.read_bytes(), original)

    def test_stale_or_reversed_boot_chronology_rejected(self):
        after = snapshot("win-b", "wsl-b")
        after["captured_at_utc"] = "2026-11-05T00:05:00+00:00"
        result = reboot.compare(snapshot(), after)
        self.assertFalse(result["boot_chronology_valid"])
        self.assertEqual(result["local_reboot_recovery"], "NOT_VERIFIED")

    def test_inventory_detects_missing_app_and_unexpected_start(self):
        before, after = snapshot(), snapshot("win-b", "wsl-b")
        before["containers"]["app"] = {"state": "running", "image": "app-image", "health": "none"}
        before["containers"]["maintenance"] = {"state": "exited", "image": "tool-image", "health": "none"}
        after["containers"]["maintenance"] = {"state": "running", "image": "tool-image", "health": "none"}
        result = reboot.compare(before, after)
        self.assertFalse(result["inventory_complete"])
        self.assertFalse(result["running_recovered"])
        self.assertFalse(result["stopped_preserved"])
        self.assertFalse(result["all_docker_healthchecks_pass"])
        self.assertEqual(result["local_reboot_recovery"], "NOT_VERIFIED")

    def test_no_healthcheck_is_not_health_pass(self):
        before, after = snapshot(), snapshot("win-b", "wsl-b")
        for row in (before, after):
            row["containers"]["app"] = {"state": "running", "image": "app-image", "health": "none"}
        result = reboot.compare(before, after)
        self.assertTrue(result["running_recovered"])
        self.assertEqual(result["healthchecks_missing"], ["app"])
        self.assertFalse(result["all_docker_healthchecks_pass"])
        self.assertEqual(result["local_reboot_recovery"], "NOT_VERIFIED")

    def test_malformed_inventory_cannot_pass_or_crash(self):
        before, after = snapshot(), snapshot("win-b", "wsl-b")
        before["containers"][reboot.CORE_CONTAINER] = None
        self.assertFalse(reboot.baseline_ready(before))
        result = reboot.compare(before, after)
        self.assertEqual(result["local_reboot_recovery"], "NOT_VERIFIED")

    def test_offline_full_gate_never_confuses_late_capture_with_deadline(self):
        from test_f01_windows_boot_gate import fixture
        a,b,c=fixture()
        before,after=snapshot(),snapshot("win-b","wsl-b")
        before["windows_boot_id"]="2026-01-01T00:00:00Z"
        before["captured_at_utc"]="2026-01-01T00:01:00Z"
        after["windows_boot_id"]="2026-01-02T00:00:00Z"
        after["captured_at_utc"]="2026-01-02T00:04:00Z"
        for snap in (before,after):
            snap["g_drive"]={"host_mount":True,"container_bind":True,"volume_fingerprint":"a"*64}
            snap["core_storage_recovery"].update(owner_storage=True,sqlite_quick_check=True)
            snap["terminal"]={"gserver-terminal-host.service":True,"gserver-terminal-cloudflared.service":True,"terminal_health":True}
        confirmed=dict(b,observed_at="2026-01-02T00:02:05Z")
        native={"before_launch":a,"first_ready":b,"confirmed_ready":confirmed,"independent":c}
        with patch.object(reboot,"_run",side_effect=AssertionError("offline must not execute")):
            self.assertTrue(reboot.full_baseline_ready(before))
            self.assertFalse(reboot.full_baseline_ready(snapshot()))
            verdict=reboot.evaluate_full(before,after,native,unattended_attested=True)
            self.assertEqual(verdict["unattended_local_f01"],"PASS")
            self.assertEqual(verdict["windows_reboot_recovery"],"NOT_VERIFIED")
            for field in ("owner_storage","sqlite_quick_check"):
                after["core_storage_recovery"][field]=False
                self.assertNotEqual(reboot.evaluate_full(before,after,native,unattended_attested=True)["unattended_local_f01"],"PASS")
                after["core_storage_recovery"][field]=True
            after["g_drive"]["volume_fingerprint"]="b"*64
            self.assertFalse(reboot.evaluate_full(before,after,native,unattended_attested=True)["g_drive_identity_and_bind"])
            after["g_drive"]["volume_fingerprint"]="a"*64
            after["captured_at_utc"]="2026-01-02T00:05:01Z"
            self.assertFalse(reboot.evaluate_full(before,after,native,unattended_attested=True)["all_local_checks_within_deadline"])
            after["captured_at_utc"]="2026-01-02T00:02:59Z"
            self.assertFalse(reboot.evaluate_full(before,after,native,unattended_attested=True)["windows_observation_precedes_local"])

    def test_starting_health_not_a_healthy_baseline(self):
        before = snapshot()
        before["containers"]["app"] = {"state": "running", "image": "app-image", "health": "starting"}
        self.assertFalse(reboot.baseline_ready(before))


if __name__ == "__main__":
    unittest.main()
