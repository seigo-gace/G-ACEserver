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

    def test_register_disabled_verify_then_enable(self):
        self.assertIn("New-ScheduledTaskSettingsSet -Disable",BODY)
        self.assertLess(BODY.index("TASK_READBACK_MISMATCH"),BODY.index("Enable-ScheduledTask"))
        self.assertIn("Resolve-AccountSid",BODY)
        self.assertIn("OWNER_REVIEW_REQUIRED_FOR_PARTIAL_TASK",BODY)
        self.assertIn("Unregister-ScheduledTask -TaskName $name",BODY)
        self.assertIn("[string]$candidate.State -ne 'Running'",BODY)

    def test_history_after_disabled_registration_and_before_enable(self):
        self.assertLess(BODY.index("TASK_READBACK_MISMATCH"),BODY.index("/e:true"))
        self.assertLess(BODY.index("/e:true"),BODY.index("Enable-ScheduledTask"))
        self.assertIn("TASK_HISTORY_READBACK_FAILED",BODY)
        self.assertIn("TASK_HISTORY_ROLLBACK_REVIEW_REQUIRED",BODY)

    def test_s4u_requires_elevated_same_owner_capability_probe(self):
        self.assertLess(BODY.index("OWNER_ELEVATION_REQUIRED"), BODY.index("S4U_CAPABILITY_NOT_ESTABLISHED"))
        self.assertLess(BODY.index("S4U_CAPABILITY_NOT_ESTABLISHED"), BODY.index("-LogonType S4U"))
        self.assertIn("-UserId $identity.User.Value -LogonType S4U -RunLevel Limited",BODY)
        self.assertIn("S4U_PROBE_CLEANUP=PASS",BODY)
        self.assertIn("COLD_BOOT=NOT_VERIFIED",BODY)
        self.assertIn("[string]$task.Principal.LogonType -ne $LogonMode",BODY)
