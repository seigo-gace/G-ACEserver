from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/windows_f01_boot_keepalive.ps1"


class WindowsKeepaliveContract(unittest.TestCase):
    def test_uses_explicit_registered_owner_distribution(self):
        body = SCRIPT.read_text()
        self.assertIn("DistributionName -ceq $Distribution", body)
        self.assertIn("DISTRIBUTION_NOT_REGISTERED_TO_TASK_ACCOUNT", body)
        self.assertIn("if ($AuditOnly)", body)
        self.assertIn("WSL_STARTED=NO", body)

    def test_foreground_bounded_retry_not_another_task_or_shutdown(self):
        body = SCRIPT.read_text()
        self.assertIn("--exec /bin/sleep infinity", body)
        self.assertIn("Save-Observation 'before_launch'", body)
        self.assertIn("Save-Observation 'after_launch'", body)
        self.assertIn('$lastStopped -ge 2', body)
        self.assertIn("Save-Observation 'before_client_retry'", body)
        self.assertIn('$readySamples -ge 2', body)
        self.assertIn("Start-Sleep -Seconds $delay", body)
        self.assertIn("[Math]::Min(120", body)
        for forbidden in ("Register-ScheduledTask", "Set-ScheduledTask", "--shutdown", "--terminate", "sudo", "Stop-Process"):
            self.assertNotIn(forbidden, body)
