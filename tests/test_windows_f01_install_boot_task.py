import unittest
from pathlib import Path

BODY=(Path(__file__).resolve().parents[1]/"scripts/windows_f01_install_boot_task.ps1").read_text()

class BootTaskInstallerContract(unittest.TestCase):
    def test_apply_boundary_and_owner(self):
        self.assertLess(BODY.index("if (-not $Apply) { return }"),BODY.index("Register-ScheduledTask"))
        for text in ("OWNER_DISTRIBUTION_NOT_UNIQUE","OWNER_CREDENTIAL_MISMATCH","-AtStartup","-RunLevel Limited","-Password $password","IgnoreNew","ExecutionTimeLimit","TASK_READBACK_MISMATCH"):
            self.assertIn(text,BODY)
    def test_no_restart_or_overwrite_or_policy_bypass(self):
        for text in ("Start-ScheduledTask","Stop-ScheduledTask","Restart-Computer","--shutdown","--terminate","-ExecutionPolicy Bypass","Register-ScheduledTask -Force"):
            self.assertNotIn(text,BODY)
        self.assertIn("EXISTING_STARTUP_TASK_REVIEW_REQUIRED",BODY)
        self.assertIn("EXISTING_INSTALL_DIRECTORY_REVIEW_REQUIRED",BODY)
        self.assertIn("WINDOWS_REBOOT_RECOVERY=NOT_VERIFIED",BODY)
