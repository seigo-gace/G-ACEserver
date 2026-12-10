import unittest
import sys
from pathlib import Path
from copy import deepcopy
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from f01_windows_boot_gate import evaluate as raw_evaluate, SCHEMA

def evaluate(*args, **kwargs):
    from datetime import timedelta
    first = args[2]
    from f01_windows_boot_gate import stamp
    confirmed = deepcopy(first)
    confirmed["observed_at"] = (stamp(first["observed_at"])+timedelta(seconds=5)).isoformat()
    return raw_evaluate(*args, unattended_attested=True, confirmed_ready=confirmed, **kwargs)

BOOT = "2026-01-02T00:00:00Z"
OLD = "2026-01-01T00:00:00Z"

def row(at, running, phase=None):
    return dict(schema=SCHEMA, boot_id=BOOT, observed_at=at,
                probe_mode="windows_native_no_distro_launch",
                development_tools_present=False, wsl_running=running,
                health_ok=running, phase=phase)

def fixture():
    pre = row("2026-01-02T00:00:10Z",False,"before_launch")
    ready = row("2026-01-02T00:02:00Z",True,"after_launch")
    observer = row("2026-01-02T00:03:00Z",True)
    observer.update(history_readable=True,task_events=[
        dict(id=i,instance="same-instance",at="2026-01-02T00:00:05Z") for i in (118,100,200)])
    return pre,ready,observer

class WindowsBootGateTest(unittest.TestCase):
    def test_valid_windows_only(self):
        result=evaluate(OLD,*fixture())
        self.assertEqual(result["windows_native_evidence"],"PASS")
        self.assertEqual(result["elapsed_seconds"],125)
        self.assertEqual(result["first_health_seconds"],120)
        self.assertNotIn("windows_reboot_recovery",result)
    def test_prior_running_and_ide_and_unknown(self):
        for key,value in (("wsl_running",True),("wsl_running",None),("health_ok",True),("development_tools_present",True)):
            a,b,c=fixture();a[key]=value
            self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_no_attestation_or_task_self_observation(self):
        a,b,c=fixture()
        self.assertNotEqual(raw_evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
        c["phase"]="after_launch"
        self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_stale_boot(self):
        self.assertNotEqual(evaluate(BOOT,*fixture())["windows_native_evidence"],"PASS")
    def test_manual_trigger(self):
        a,b,c=fixture();c["task_events"].append(dict(id=110,instance="other",at=c["observed_at"]))
        self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_history_missing_or_wrong_instance(self):
        a,b,c=fixture();c["history_readable"]=False
        self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
        a,b,c=fixture();c["task_events"][1]["instance"]="other"
        self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_timeout(self):
        a,b,c=fixture();b["observed_at"]="2026-01-02T00:05:01Z";c["observed_at"]="2026-01-02T00:06:00Z"
        self.assertEqual(evaluate(OLD,a,b,c)["windows_health_within_deadline"],"FAIL")
    def test_missing_independent_observer_and_health(self):
        a,b,c=fixture()
        self.assertNotEqual(evaluate(OLD,a,b,None)["windows_native_evidence"],"PASS")
        c["health_ok"]=False
        self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_missing_second_confirmation_fails(self):
        a,b,c=fixture()
        self.assertNotEqual(raw_evaluate(OLD,a,b,c,unattended_attested=True)["windows_native_evidence"],"PASS")
        same=deepcopy(b)
        self.assertNotEqual(raw_evaluate(OLD,a,b,c,unattended_attested=True,confirmed_ready=same)["windows_native_evidence"],"PASS")
    def test_task_failure_or_exit_before_ready(self):
        for code in (101, 102, 111, 201, 202, 203):
            a,b,c=fixture()
            c["task_events"].append(dict(id=code,instance="same-instance",at="2026-01-02T00:01:00Z"))
            self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_action_cannot_precede_task_start(self):
        a,b,c=fixture()
        c["task_events"][1]["at"]="2026-01-02T00:00:09Z"
        self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_malformed_evidence(self):
        a,b,c=fixture();c["task_events"][0]["at"]="invalid"
        self.assertNotEqual(evaluate(OLD,a,b,c)["windows_native_evidence"],"PASS")
    def test_readonly_native_probe_contract(self):
        body=(Path(__file__).resolve().parents[1]/"scripts/windows_f01_boot_readonly.ps1").read_text()
        self.assertIn("--list --running --quiet",body)
        self.assertIn("windows_native_no_distro_launch",body)
        self.assertIn("AllowAutoRedirect = $false",body)
        self.assertNotIn("--exec",body)
        self.assertNotIn("Register-ScheduledTask",body)
