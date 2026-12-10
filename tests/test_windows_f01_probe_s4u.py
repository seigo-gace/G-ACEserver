import unittest
from pathlib import Path
BODY=(Path(__file__).resolve().parents[1]/"scripts/windows_f01_probe_s4u.ps1").read_text()
class S4UProbeContract(unittest.TestCase):
    def test_own_account_limited_no_boot_trigger(self):
        for s in ("-UserId $owner -LogonType S4U -RunLevel Limited","@($task.Triggers | Where-Object {$null -ne $_}).Count -ne 0","PRODUCTION_TASK_EXISTS_NO_PROBE","PROBE_TASK_READBACK_MISMATCH","-ObserveOnly","cold_boot_verified=$false","external_network_verified=$false","production_task_registered=$false"):
            self.assertIn(s,BODY)
        for s in ("-AtStartup","-Password","Get-Credential","--exec","--shutdown","--terminate","-RunLevel Highest","-ExecutionPolicy Bypass","Stop-ScheduledTask"):
            self.assertNotIn(s,BODY)
    def test_cleanup_exact_owned_test_only(self):
        self.assertIn("$registered -and $verifiedTask",BODY)
        self.assertIn("Unregister-ScheduledTask -TaskName $name",BODY)
        self.assertIn("S4U_PROBE_CLEANUP=PASS",BODY)
