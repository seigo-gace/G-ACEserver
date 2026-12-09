import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import gserver_host_adapter as adapter


class GserverHostAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "test@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "test"], check=True)
        (self.root / "marker.txt").write_text("ok")
        subprocess.run(["git", "-C", str(self.root), "add", "marker.txt"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", "fixture"], check=True)
        self.sha = subprocess.check_output(["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True).strip()
        command = "printf adapter-pass"
        self.request = {
            "schema": "gace.servercore-bounded-host.request/v1", "id": "req_" + "a" * 24,
            "command_id": "host.command", "expected_sha": "b" * 40,
            "repository": adapter.REPOSITORY, "repo_sha": self.sha,
            "command": command, "command_sha256": hashlib.sha256(command.encode()).hexdigest(),
            "host_target": adapter.TARGET,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_execute_returns_target_and_hash_correlated_result(self):
        result = adapter.execute_request(self.request, self.root)
        self.assertEqual(result["state"], "PASS")
        self.assertEqual(result["host_sha"], self.sha)
        self.assertEqual(result["stdout_sha256"], hashlib.sha256(b"adapter-pass").hexdigest())
        self.assertEqual(result["stderr_sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(result["dispatcher_sha"], self.request["expected_sha"])
        self.assertEqual(result["command_sha256"], self.request["command_sha256"])

    def test_normal_development_write_git_and_home_are_available(self):
        command = "printf changed > generated.txt; git add generated.txt; printf %s \"$HOME\""
        value = dict(self.request, command=command,
                     command_sha256=hashlib.sha256(command.encode()).hexdigest())
        result = adapter.execute_request(value, self.root)
        self.assertEqual(result["state"], "PASS")
        self.assertEqual(result["stdout"], os.path.expanduser("~"))
        self.assertEqual((self.root / "generated.txt").read_text(), "changed")
        staged = subprocess.check_output(
            ["git", "-C", str(self.root), "diff", "--cached", "--name-only"], text=True)
        self.assertEqual(staged.strip(), "generated.txt")

    def test_timeout_is_configurable_for_long_development_jobs(self):
        self.assertEqual(adapter.command_timeout({}), 3600)
        self.assertEqual(adapter.command_timeout({"GSERVER_TERMINAL_COMMAND_TIMEOUT_SECONDS": "7200"}), 7200)
        for invalid in ("0", "21601", "bad"):
            with self.assertRaisesRegex(adapter.HostAdapterError, "TIMEOUT_INVALID"):
                adapter.command_timeout({"GSERVER_TERMINAL_COMMAND_TIMEOUT_SECONDS": invalid})

    def test_unknown_schema_rejected_before_execution(self):
        with self.assertRaisesRegex(adapter.HostAdapterError, "SCHEMA_INVALID"):
            adapter.execute_request(dict(self.request, schema="other/v1"), self.root)

    def test_non_utf8_output_hash_matches_returned_text(self):
        command = "printf '\\377'"
        value = dict(self.request, command=command,
                     command_sha256=hashlib.sha256(command.encode()).hexdigest())
        result = adapter.execute_request(value, self.root)
        self.assertEqual(result["stdout"], "\ufffd")
        self.assertEqual(result["stdout_sha256"], hashlib.sha256(result["stdout"].encode()).hexdigest())

    def test_stale_repo_sha_does_not_block_free_command_but_changed_command_is_rejected(self):
        stale = adapter.execute_request(dict(self.request, repo_sha="c" * 40), self.root)
        self.assertEqual(stale["state"], "PASS")
        self.assertEqual(stale["host_sha"], self.sha)
        self.assertEqual(stale["repo_sha"], self.sha)
        with self.assertRaisesRegex(adapter.HostAdapterError, "TRANSPORT_CHANGED"):
            adapter.execute_request(dict(self.request, command="printf changed"), self.root)

    def test_full_unicode_fixture_both_streams(self):
        command = """python3 -B - <<'GACE_CU40_OUTPUT'
import sys
for name, stream in (("stdout",sys.stdout.buffer),("stderr",sys.stderr.buffer)):
    for i in range(65536):
        stream.write((f"CU40 {name} {i:06d} 日本語 漢字 🙂 あいうえお\n").encode("utf-8"))
    stream.write((f"CU40 {name} END\n").encode("utf-8"))
    stream.flush()
GACE_CU40_OUTPUT
""".replace('お\n','お\\n').replace('END\n','END\\n')
        value = dict(self.request, command=command,
                     command_sha256=hashlib.sha256(command.encode()).hexdigest())
        result = adapter.execute_request(value, self.root)
        self.assertEqual(result["state"], "PASS")
        for name, digest in (("stdout", "5d588bdd36d68d8d0f329c0da56b3ad3ba974cb8e4872a35089a7f7aaae507e5"),
                             ("stderr", "d37a78ee76c16a4cf4c40b3d3dd5d57e33dd09cc44616bafac2e9fef1325749f")):
            raw = result[name].encode("utf-8")
            self.assertEqual(len(raw), 3735568)
            self.assertEqual(len(result[name]), 2228240)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
            self.assertEqual(result[name + "_sha256"], digest)
            self.assertTrue(result[name].endswith(f"CU40 {name} END\n"))
            self.assertEqual(result["output_capture"][name],
                             {"source_bytes": len(raw), "source_sha256": digest, "source_truncated": False})

    def test_timeout_keeps_actual_stderr_and_stdout(self):
        from unittest.mock import patch
        with patch.object(adapter.subprocess, "run", side_effect=[
            subprocess.TimeoutExpired("cmd", 1, output=b"partial out", stderr=b"partial err"),
            subprocess.CompletedProcess([], 0, stdout=self.sha + "\n", stderr=""),
        ]):
            result = adapter.execute_request(self.request, self.root)
        self.assertEqual(result["exit_code"], 124)
        self.assertEqual(result["stdout"], "partial out")
        self.assertEqual(result["stderr"], "partial err")
        self.assertTrue(result["output_capture"]["stdout"]["source_truncated"])
        self.assertTrue(result["output_capture"]["stderr"]["source_truncated"])

    def test_invalid_utf8_and_resource_limit_never_claim_complete(self):
        import base64
        from unittest.mock import patch
        text, evidence = adapter.capture_stream(b"\xff")
        self.assertEqual(text, "\ufffd")
        self.assertTrue(evidence["source_truncated"])
        self.assertEqual(base64.b64decode(evidence["raw_base64"]), b"\xff")
        with patch.object(adapter, "MAX_STORED_STREAM_BYTES", 8), patch.object(adapter, "MAX_OUTPUT", 4):
            text, evidence = adapter.capture_stream(b"0123456789")
        self.assertEqual(text, "0123")
        self.assertEqual(evidence["source_bytes"], 10)
        self.assertTrue(evidence["source_truncated"])

    def test_no_docker_or_fixed_command_surface(self):
        source = (ROOT / "scripts/gserver_host_adapter.py").read_text()
        self.assertNotIn("docker.sock", source)
        self.assertNotIn("listen(", source)
        self.assertNotIn("allowed_commands", source)


if __name__ == "__main__":
    unittest.main()
