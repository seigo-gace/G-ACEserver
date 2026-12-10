import unittest
from pathlib import Path
BODY=(Path(__file__).resolve().parents[1]/"scripts/windows_f01_owner_setup.ps1").read_text()
class OwnerSetupContract(unittest.TestCase):
    def test_actual_local_windows_authority_precedes_engine(self):
        self.assertIn("ORIGINAL_WINDOWS_OWNER_REQUIRED",BODY)
        self.assertIn("INTERACTIVE_WINDOWS_OWNER_REQUIRED",BODY)
        self.assertIn("-Verb RunAs",BODY)
        self.assertLess(BODY.index("WINDOWS_OWNER_ELEVATION_REQUIRED"),BODY.index("--user root"))
        self.assertIn("ENGINE_HASH_MISMATCH",BODY)
        self.assertIn("-LogonMode S4U -Apply",BODY)
        for bad in ("Get-Credential","passwd ","--shutdown","--terminate","Restart-Computer","-ExecutionPolicy Bypass","sudoers"):
            self.assertNotIn(bad,BODY)
        self.assertIn("REBOOT=NOT_VERIFIED",BODY)
