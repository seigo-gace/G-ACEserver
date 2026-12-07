import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'scripts'))
TMP = tempfile.TemporaryDirectory()
os.environ["GSERVER_LOG_DIR"] = TMP.name
spec = importlib.util.spec_from_file_location("gserver", ROOT / "app/gserver.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
spec = importlib.util.spec_from_file_location("ctl", ROOT / "scripts/gserverctl.py")
ctl = importlib.util.module_from_spec(spec)
sys.modules["ctl"] = ctl  # unittest.mock.patch resolves this import name
spec.loader.exec_module(ctl)


class RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = app.Server(("127.0.0.1", 0), app.Handler)
        cls.server.start_ts = time.monotonic()
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.start()
        cls.url = 'http://127.0.0.1:' + str(cls.server.server_port)
        cls.credential = Path(TMP.name) / 'credential'
        cls.credential.write_text('x' * 32)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def post_json(self, path, data, token):
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(data).encode("utf-8"),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            method="POST")
        try:
            result = urllib.request.urlopen(request, timeout=3)
        except urllib.error.HTTPError as error:
            result = error
        with result:
            return result.status, json.loads(result.read())

    def test_bot_events_require_separate_token_and_spool(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_path = Path(tmp) / "bot-token"
            token_path.write_text("b" * 32)
            payload = {"bot": "profile-bot", "event_id": "u1",
                       "event": "bot.started", "level": "info", "outcome": "PASS"}
            with patch.object(app, "BOT_SPOOL_DIR", str(Path(tmp) / "spool")), \
                 patch.object(app, "BOT_AUTH_FILE", str(token_path)):
                status, body = self.post_json("/bot/events", payload, "x" * 32)
                self.assertEqual(status, 401)
                status, body = self.post_json("/bot/events", payload, "b" * 32)
                self.assertEqual(status, 202)
                self.assertEqual(body["status"], "queued")
                status, body = self.post_json("/bot/events", payload, "b" * 32)
                self.assertEqual(status, 202)
                self.assertEqual(body["status"], "duplicate")
                status, body = self.post_json("/bot/events", dict(payload, outcome="SKIP"), "b" * 32)
                self.assertEqual(status, 409)
                self.assertEqual(body["error"], "EVENT_ID_CONFLICT")
                status, body = self.post_json("/bot/events", dict(payload, event_id="u2", message="private"), "b" * 32)
                self.assertEqual(status, 400)
                self.assertEqual(body["error"], "INVALID_EVENT_SCHEMA")
                self.assertEqual(self.request("/bot/queue")[0], 401)
                with patch.object(app, "TOKEN_FILE", str(self.credential)):
                    st, raw = self.request("/bot/queue", "Bearer " + "x" * 32)
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(raw)["state"]["pending"], 1)

    def test_bot_events_disabled_by_default_without_secret(self):
        payload = {"bot": "profile-bot", "event_id": "u1", "event": "bot.started"}
        with patch.object(app, "BOT_SPOOL_DIR", ""), patch.object(app, "BOT_AUTH_FILE", ""):
            status, body = self.post_json("/bot/events", payload, "a" * 32)
            self.assertEqual(status, 503)
            self.assertEqual(body["error"], "bot_integration_not_configured")

    def request(self, path, auth=None, extra_headers=None):
        headers = {"Authorization": auth} if auth else {}
        headers.update(extra_headers or {})
        try:
            response = urllib.request.urlopen(urllib.request.Request(self.url + path, headers=headers), timeout=3)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.read()

    def test_kb_status_requires_auth_and_mount(self):
        self.assertEqual(self.request('/kb')[0], 401)
        with patch.object(app, 'TOKEN_FILE', str(self.credential)), patch.object(app, 'KB_ROOT', ''):
            status, body = self.request('/kb', 'Bearer ' + 'x' * 32)
            self.assertEqual(status, 503)
            self.assertEqual(json.loads(body)['error'], 'kb_mount_unavailable')

    def test_kb_status_is_only_an_observer_not_search_or_content(self):
        fixture = {'current': 'ACTIVE_AUTHORITY_CONSISTENT',
                   'historical_formal_corpus_present': True,
                   'existing_kb_source_present': True,
                   'search_corpus_present': True,
                   'kb_search_verified': False,
                   'catalog_commit': 'a' * 40,
                   'counts': {'knowledgeUnitCount': 8}}
        with patch.object(app, 'TOKEN_FILE', str(self.credential)), \
             patch.object(app, 'KB_ROOT', '/mnt/kb'), \
             patch.object(app.os.path, 'ismount', return_value=True), \
             patch.object(app, 'inspect_existing_kb', return_value=fixture) as observer:
            status, body = self.request('/kb', 'Bearer ' + 'x' * 32)
            self.assertEqual(status, 200)
            output = json.loads(body)
            self.assertEqual(output['current'], 'ACTIVE_AUTHORITY_CONSISTENT')
            self.assertFalse(output['kb_search_verified'])
            self.assertTrue(output['read_only'])
            self.assertNotIn('catalog_commit', output)
            self.assertNotIn('counts', output)
            observer.assert_called_once()
            self.assertEqual(observer.call_args.kwargs, {'enforce_mount': False})
            self.assertEqual(self.request('/kb?source=secret', 'Bearer ' + 'x' * 32)[0], 400)

    def test_kb_status_fail_closed_on_current_error(self):
        with patch.object(app, 'TOKEN_FILE', str(self.credential)), \
             patch.object(app, 'KB_ROOT', '/mnt/kb'), \
             patch.object(app.os.path, 'ismount', return_value=True), \
             patch.object(app, 'inspect_existing_kb', side_effect=app.KBSourceError('unknown')):
            status, body = self.request('/kb', 'Bearer ' + 'x' * 32)
            self.assertEqual(status, 503)
            self.assertEqual(json.loads(body)['error'], 'kb_current_unverified')

    def test_liveness_does_not_claim_integration(self):
        code, body = self.request('/health')
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {'status': 'ok', 'service': 'gserver'})

    def test_protected_routes_fail_closed(self):
        for path in ['/status', '/ready', '/storage', '/mounts']:
            self.assertEqual(self.request(path)[0], 401)
        with patch.object(app, 'TOKEN_FILE', str(self.credential)):
            self.assertEqual(self.request('/status', 'Bearer wrong')[0], 401)
            self.assertEqual(self.request('/status', 'Bearer ' + 'x' * 32)[0], 200)

    def test_missing_mount_is_503_not_host_disk(self):
        with patch.object(app, 'TOKEN_FILE', str(self.credential)), patch.object(app.os.path, 'ismount', return_value=False):
            for path in ['/storage', '/ready']:
                self.assertEqual(self.request(path, 'Bearer ' + 'x' * 32)[0], 503)

    def test_mount_disappears_during_stat(self):
        with patch.object(app, 'TOKEN_FILE', str(self.credential)), patch.object(app.os.path, 'ismount', return_value=True), patch.object(app.shutil, 'disk_usage', side_effect=OSError):
            self.assertEqual(self.request('/storage', 'Bearer ' + 'x' * 32)[0], 503)

    def test_credentials_and_query_not_logged(self):
        self.request('/health?password=private-test-value', 'Bearer private-test-value')
        self.assertNotIn('private-test-value', app.LOG_PATH.read_text())

    def test_rotating_log_bound(self):
        handler = app.logger.handlers[0]
        self.assertEqual(handler.maxBytes, 1048576)
        self.assertEqual(handler.backupCount, 4)

    def test_response_request_id_matches_safe_audit_event(self):
        with urllib.request.urlopen(self.url + '/health?private=not-for-log', timeout=3) as response:
            event_id = response.headers['X-Request-ID']
            self.assertEqual(len(event_id), 32)
            response.read()
        log = app.LOG_PATH.read_text()
        self.assertIn('"event_id":"' + event_id + '"', log)
        self.assertNotIn('not-for-log', log)

    def test_ui_and_navigation_available(self):
        self.assertEqual(self.request('/')[0], 200)
        self.assertEqual(self.request('/ui.js')[0], 200)

    def test_file_api_requires_authentication_and_explicit_root(self):
        self.assertEqual(self.request('/files')[0], 401)
        self.assertEqual(self.request('/download?path=sample')[0], 401)
        with patch.object(app, 'TOKEN_FILE', str(self.credential)), patch.object(app, 'FILES', None):
            self.assertEqual(self.request('/files', 'Bearer ' + 'x' * 32)[0], 503)

    def test_file_api_listing_download_range_and_traversal(self):
        root = Path(TMP.name) / 'files'
        root.mkdir(exist_ok=True)
        content = b'0123456789' * 10000
        (root / 'sample').write_bytes(content)
        with patch.object(app, 'TOKEN_FILE', str(self.credential)), patch.object(app, 'FILES', app.Storage(TMP.name, str(root))), patch('storage.os.path.ismount', return_value=True):
            auth = 'Bearer ' + 'x' * 32
            code, body = self.request('/files', auth)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)['entries'][0]['name'], 'sample')
            self.assertEqual(self.request('/download?path=sample', auth), (200, content))
            self.assertEqual(self.request('/download?path=sample', auth, {'Range': 'bytes=3-5'}), (206, b'345'))
            self.assertEqual(self.request('/download?path=sample', auth, {'Range': 'bytes=100000-'} )[0], 416)
            self.assertEqual(self.request('/download?path=../credential', auth)[0], 400)
            self.assertEqual(self.request('/files?path=a&path=b', auth)[0], 400)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.controller = ctl.Controller(Path(self.temp.name))
        self.old = 'sha256:' + 'a' * 64
        self.new = 'sha256:' + 'b' * 64
        self.controller.bundle(self.old, create=True)
        self.controller.bundle(self.new, create=True)

    def test_bot_init_is_explicit_and_does_not_print_secret(self):
        self.controller.save({"current": self.old})
        with patch.object(self.controller, "run", return_value=subprocess.CompletedProcess([], 0, stdout="")) as runner:
            self.controller.action("bot-init")
        args = runner.call_args.args[0]
        self.assertEqual(args[0:2], ["exec", "gace-gserver-gserver-1"])
        self.assertIn("O_EXCL", args[-1])
        self.assertIn("bot-auth-token", args[-1])
        self.assertNotIn("secrets.token_hex(32).encode()", str(runner.call_args.kwargs))

    def test_bot_smoke_reuses_running_container_not_fake_telegram(self):
        self.controller.save({"current": self.old})
        with patch.object(self.controller, "run", return_value=subprocess.CompletedProcess([], 0, stdout="BOT_EVENT_LOCAL_DURABLE_ACCEPT=PASS")) as runner:
            self.controller.action("bot-smoke")
        self.assertIn("/bot/events", runner.call_args.args[0][-1])
        self.assertNotIn("/ingest/bulk", runner.call_args.args[0][-1])

    def test_bot_gateway_setup_requires_private_input_and_https_before_docker(self):
        self.controller.save({"current": self.old})
        with patch("builtins.input", return_value="http://unsafe.example"), \
             patch.object(self.controller, "run") as runner:
            with self.assertRaises(ValueError):
                self.controller.action("bot-gateway-config")
            runner.assert_not_called()

    def test_gateway_preflight_executes_only_negative_validation_probe(self):
        payload = json.dumps({"url": "https://private.example", "token": "x" * 32})
        completed = subprocess.CompletedProcess([], 0, stdout="GATEWAY_AUTH_SCHEMA_PREFLIGHT=PASS\n")
        with patch("ctl.subprocess.run", return_value=completed) as runner:
            self.controller.bot_gateway_preflight(payload)
        self.assertEqual(runner.call_count, 1)
        arguments = runner.call_args.args[0]
        self.assertEqual(arguments[-2], "-c")
        probe = arguments[-1]
        compile(probe, "<gateway-negative-auth-preflight>", "exec")
        self.assertIn("data=b'{}'", probe)
        self.assertIn("answer.get('error')!='invalid internal event'", probe)
        self.assertIn("_NoGatewayRedirect", probe)
        self.assertIn("GATEWAY_USER_AGENT", probe)
        self.assertNotIn("x" * 32, str(arguments))
        self.assertEqual(runner.call_args.kwargs["input"], payload)

    def test_single_gateway_canary_never_saves_config_or_claims_queue(self):
        self.controller.save({"current": self.old})
        reference = "gserver:gserver-probe:probe-" + "a" * 32
        output = "PRODUCER_EVENT_ID=" + reference + "\nGATEWAY_CANARY_202=PASS\n"
        result = subprocess.CompletedProcess([], 0, stdout=output)
        with patch("builtins.input", return_value="https://private.example"), \
             patch("ctl.getpass.getpass", side_effect=["x" * 32, "cf-client-id-1234", "cf-secret-5678"]), \
             patch.object(self.controller, "bot_gateway_preflight") as preflight, \
             patch("ctl.subprocess.run", return_value=result) as runner:
            self.controller.action("bot-gateway-canary")
        preflight.assert_called_once()
        runner.assert_called_once()
        self.assertEqual(runner.call_args.kwargs["input"], preflight.call_args.args[0])
        command = runner.call_args.args[0]
        self.assertEqual(command[-2], "-c")
        compile(command[-1], "<single-gateway-canary>", "exec")
        self.assertIn("send_gateway", command[-1])
        self.assertNotIn("BotSpool", command[-1])
        self.assertNotIn("gateway-url", command[-1])
        self.assertNotIn("cf-secret-5678", str(command))

    def test_gateway_canary_preflight_failure_stops_before_event(self):
        self.controller.save({"current": self.old})
        with patch("builtins.input", return_value="https://private.example"), \
             patch("ctl.getpass.getpass", side_effect=["x" * 32, "cf-client-id-1234", "cf-secret-5678"]), \
             patch.object(self.controller, "bot_gateway_preflight", side_effect=ValueError("auth failure")), \
             patch("ctl.subprocess.run") as runner:
            with self.assertRaises(ValueError):
                self.controller.action("bot-gateway-canary")
            runner.assert_not_called()

    def test_gateway_preflight_passes_access_service_headers_separately(self):
        payload = json.dumps({
            "url": "https://private.example", "token": "z" * 32,
            "access_id": "cf-client-id-1234", "access_secret": "cf-secret-5678",
        })
        result = subprocess.CompletedProcess([], 0, stdout="GATEWAY_AUTH_SCHEMA_PREFLIGHT=PASS\n")
        with patch("ctl.subprocess.run", return_value=result) as runner:
            self.controller.bot_gateway_preflight(payload)
        script = runner.call_args.args[0][-1]
        compile(script, "<access-preflight>", "exec")
        self.assertIn("CF-Access-Client-Id", script)
        self.assertIn("CF-Access-Client-Secret", script)
        self.assertIn("Authorization", script)
        self.assertNotIn("cf-secret-5678", script)
        self.assertEqual(runner.call_args.kwargs["input"], payload)

    def test_gateway_config_accepts_optional_access_pair_without_cli_secret(self):
        self.controller.save({"current": self.old})
        with patch("builtins.input", return_value="https://private.example"), \
             patch("ctl.getpass.getpass", side_effect=["z" * 32, "cf-client-id-1234", "cf-secret-5678"]), \
             patch.object(self.controller, "bot_gateway_preflight") as preflight, \
             patch("ctl.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="GATEWAY_PRIVATE_CONFIG=SET\n")) as writer:
            self.controller.action("bot-gateway-config")
        self.assertEqual(preflight.call_count, 1)
        passed = json.loads(preflight.call_args.args[0])
        self.assertEqual(passed["access_id"], "cf-client-id-1234")
        self.assertEqual(passed["access_secret"], "cf-secret-5678")
        self.assertIn("gateway-access-client-id", writer.call_args.args[0][-1])
        self.assertIn("gateway-access-client-secret", writer.call_args.args[0][-1])
        self.assertNotIn("cf-secret-5678", str(writer.call_args.args[0]))
        self.assertEqual(writer.call_args.kwargs["input"], preflight.call_args.args[0])

    def test_gateway_config_preflight_failure_never_saves_or_sends_queue(self):
        self.controller.save({"current": self.old})
        with patch("builtins.input", return_value="https://private.example"), \
             patch("ctl.getpass.getpass", return_value="x" * 32), \
             patch.object(self.controller, "bot_gateway_preflight",
                          side_effect=ValueError("private gateway unavailable")) as probe, \
             patch("ctl.subprocess.run") as runner:
            with self.assertRaises(ValueError):
                self.controller.action("bot-gateway-config")
            probe.assert_called_once()
            runner.assert_not_called()

    def test_gateway_config_writer_uses_lock_and_incomplete_marker(self):
        self.controller.save({"current": self.old})
        result = subprocess.CompletedProcess([], 0, stdout="GATEWAY_PRIVATE_CONFIG=SET\n")
        with patch("builtins.input", return_value="https://private.example"), \
             patch("ctl.getpass.getpass", side_effect=["x" * 32, "",]), \
             patch.object(self.controller, "bot_gateway_preflight"), \
             patch("ctl.subprocess.run", return_value=result) as writer:
            self.controller.action("bot-gateway-config")
        script = writer.call_args.args[0][-1]
        compile(script, "<atomic-gateway-config>", "exec")
        self.assertIn("gateway_configuration_lock(shared=False)", script)
        self.assertIn("GATEWAY_CONFIG_INCOMPLETE", script)
        self.assertIn("os.O_NOFOLLOW", script)
        self.assertLess(script.index("os.open(marker"), script.index("for label,name"))
        self.assertLess(script.index("for label,name"), script.index("os.unlink(marker)"))
        self.assertNotIn("x" * 32, str(writer.call_args.args[0]))

    def test_gateway_worker_never_flushes_with_incomplete_config_marker(self):
        from contextlib import nullcontext
        class Once:
            done = False
            def is_set(self): return self.done
            def wait(self, _time): self.done = True
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / "gateway-config-incomplete"
            marker.write_text("")
            with patch.object(app, "BOT_SPOOL_DIR", str(Path(temp) / "spool")), \
                 patch.object(app, "GATEWAY_CONFIG_INCOMPLETE", str(marker)), \
                 patch.object(app, "gateway_configuration_lock", return_value=nullcontext()), \
                 patch.object(app, "flush_once") as deliver:
                app.bot_gateway_worker(Once())
                deliver.assert_not_called()

    def test_gateway_config_saves_only_after_preflight_passes(self):
        self.controller.save({"current": self.old})
        result = subprocess.CompletedProcess([], 0, stdout="GATEWAY_PRIVATE_CONFIG=SET\n")
        with patch("builtins.input", return_value="https://private.example"), \
             patch("ctl.getpass.getpass", return_value="x" * 32), \
             patch.object(self.controller, "bot_gateway_preflight") as probe, \
             patch("ctl.subprocess.run", return_value=result) as writer:
            self.controller.action("bot-gateway-config")
        probe.assert_called_once()
        writer.assert_called_once()
        self.assertNotIn("x" * 32, str(writer.call_args.args[0]))
        self.assertEqual(json.loads(writer.call_args.kwargs["input"])["url"],
                         "https://private.example")

    def test_update_and_rollback_persist_immutable_versions(self):
        self.controller.save({'current': self.old})
        with patch.object(self.controller, 'run'):
            self.controller.activate(self.new)
            self.assertEqual(self.controller.load(), {'current': self.new, 'previous': self.old})
            self.controller.action('rollback')
            self.assertEqual(self.controller.load(), {'current': self.old, 'previous': self.new})

    def test_failure_restores_old_release_without_advancing_record(self):
        self.controller.save({'current': self.old})
        with patch.object(self.controller, 'run'), patch.object(self.controller, 'compose', side_effect=[subprocess.CalledProcessError(1, 'up'), None]) as compose:
            with self.assertRaises(subprocess.CalledProcessError):
                self.controller.activate(self.new)
            self.assertEqual(compose.call_args_list[1].args[0], self.old)
            self.assertEqual(self.controller.load(), {'current': self.old})

    def test_refuses_existing_unowned_project(self):
        with patch.object(self.controller, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='existing')):
            with self.assertRaises(ValueError):
                self.controller.activate(self.new)
        self.assertFalse(self.controller.record.exists())

    def test_mutable_tags_rejected_without_docker(self):
        with patch.object(self.controller, 'run') as run:
            with self.assertRaises(ValueError):
                self.controller.activate('gserver:latest')
            run.assert_not_called()

    def test_stop_preserves_volumes(self):
        self.controller.save({'current': self.old})
        with patch.object(self.controller, 'compose') as compose:
            self.controller.action('stop')
            self.assertEqual(compose.call_args.args[1], ['stop', '--timeout', '10'])

    def test_interrupted_update_requires_recovery_to_committed_release(self):
        self.controller.save({'current': self.old})
        self.controller.write_atomic(self.controller.pending, {'target': self.new})
        with self.assertRaises(ValueError):
            self.controller.activate(self.new)
        with patch.object(self.controller, 'compose') as compose:
            self.controller.action('recover')
            self.assertEqual(compose.call_args.args[0], self.old)
        self.assertFalse(self.controller.pending.exists())

    def test_failed_recovery_retains_journal(self):
        self.controller.save({'current': self.old})
        self.controller.write_atomic(self.controller.pending, {'target': self.new})
        with patch.object(self.controller, 'compose', side_effect=subprocess.CalledProcessError(1, 'up')):
            with self.assertRaises(subprocess.CalledProcessError):
                self.controller.action('recover')
        self.assertTrue(self.controller.pending.exists())

    def test_record_write_failure_keeps_recovery_journal(self):
        self.controller.save({'current': self.old})
        with patch.object(self.controller, 'run'), patch.object(self.controller, 'save', side_effect=OSError):
            with self.assertRaises(OSError):
                self.controller.activate(self.new)
        self.assertTrue(self.controller.pending.exists())
        self.assertEqual(self.controller.load(), {'current': self.old})

    def test_saved_deployment_survives_source_change(self):
        snapshot = self.controller.bundle(self.old)
        original = snapshot.read_bytes()
        with patch.object(ctl, 'ROOT', Path('/does-not-exist')):
            self.controller.save({'current': self.old})
            with patch.object(self.controller, 'run') as run:
                self.controller.action('start')
                self.assertIn(str(snapshot), run.call_args.args[0])
            self.assertEqual(self.controller.bundle(self.old, create=True).read_bytes(), original)

    def test_snapshot_does_not_depend_on_sudo_environment(self):
        source = self.controller.bundle(self.old).read_text()
        self.assertIn(self.old, source)
        self.assertNotIn('${', source)
        self.assertIn('unix:///var/run/docker.sock', self.controller.docker)

    def test_changed_snapshot_refused_before_docker(self):
        self.controller.bundle(self.old).write_text('tampered')
        self.controller.save({'current': self.old})
        with patch.object(self.controller, 'run') as run:
            with self.assertRaises(ValueError):
                self.controller.action('start')
            run.assert_not_called()

    def test_loopback_profile_keeps_isolated_snapshot_and_limits_host_port(self):
        source = self.controller.bundle(self.old, create=True, access='loopback').read_text()
        self.assertIn('127.0.0.1:18765:8765', source)
        self.assertIn('driver: bridge', source)
        self.assertNotIn('internal: true', source)
        self.assertNotIn('network_mode: none', source)
        self.assertIn('network_mode: none', self.controller.bundle(self.old).read_text())

    def test_local_enable_disable_reuses_image_and_volume(self):
        self.controller.save({'current': self.old})
        # Test release transitions, not availability of the live server's host port.
        with patch.object(ctl.socket, 'socket'), patch.object(self.controller, 'run'):
            self.controller.action('enable-local')
            self.assertEqual(self.controller.load(), {'current': self.old, 'access': 'loopback'})
            self.controller.action('start')
            self.controller.action('disable-local')
            self.assertEqual(self.controller.load(), {'current': self.old})

    def test_local_failure_recovers_original_profile(self):
        self.controller.save({'current': self.old})
        with patch.object(ctl.socket, 'socket'), patch.object(self.controller, 'run'), patch.object(self.controller, 'compose',
            side_effect=[subprocess.CalledProcessError(1, 'up'), None]) as compose:
            with self.assertRaises(subprocess.CalledProcessError):
                self.controller.action('enable-local')
        self.assertEqual(compose.call_args_list[1].args[2], 'isolated')
        self.assertEqual(self.controller.load(), {'current': self.old})

    def test_local_port_conflict_fails_before_any_docker_change(self):
        self.controller.save({'current': self.old})
        with patch.object(ctl.socket, 'socket') as create_socket, patch.object(self.controller, 'run') as run:
            create_socket.return_value.__enter__.return_value.bind.side_effect = OSError(98, 'address in use')
            with self.assertRaises(OSError):
                self.controller.action('enable-local')
            run.assert_not_called()
            self.assertEqual(self.controller.load(), {'current': self.old})

    def test_enable_local_reconciles_existing_legacy_profile(self):
        self.controller.save({'current': self.old, 'access': 'loopback'})
        with patch.object(self.controller, 'run'), patch.object(self.controller, 'compose') as compose:
            self.controller.action('enable-local')
        self.assertEqual(self.controller.load(), {'current': self.old, 'access': 'loopback'})
        self.assertIn('--force-recreate', compose.call_args.args[1])
        self.assertIn('driver: bridge', self.controller.bundle(
            self.old, access='loopback').read_text())

    def test_switch_to_loopback_recreates_container_with_volume_preserved(self):
        self.controller.save({'current': self.old})
        with patch.object(ctl.socket, 'socket'), patch.object(self.controller, 'run'), patch.object(self.controller, 'compose') as compose:
            self.controller.action('enable-local')
        args = compose.call_args.args[1]
        self.assertIn('--force-recreate', args)
        self.assertNotIn('down', args)
        self.assertNotIn('--volumes', args)

    def test_loopback_profile_survives_image_update(self):
        self.controller.save({'current': self.old, 'access': 'loopback'})
        self.controller.bundle(self.old, create=True, access='loopback')
        with patch.object(self.controller, 'run'):
            self.controller.activate(self.new)
        self.assertEqual(self.controller.load(),
            {'current': self.new, 'previous': self.old, 'access': 'loopback'})

    def test_read_only_storage_snapshot_and_credential_not_in_source(self):
        snapshot = self.controller.bundle(self.old, create=True, access='loopback', storage=True)
        body = snapshot.read_text()
        self.assertIn('source: /mnt/g/GserverStorage', body)
        self.assertIn('read_only: true', body)
        self.assertIn('create_host_path: false', body)
        self.assertIn('GSERVER_FILES_ROOT: /mnt/g/files', body)
        self.assertIn('GSERVER_AUTH_FILE: /var/lib/gserver/auth-token', body)
        self.assertNotIn('Bearer ', body)
        self.controller.bundle(self.old, create=True, access='loopback')
        self.assertNotEqual(snapshot, self.controller.bundle(self.old, access='loopback'))

    def test_storage_activation_keeps_same_image_and_volume(self):
        self.controller.save({'current': self.old, 'access': 'loopback'})
        self.controller.bundle(self.old, create=True, access='loopback')
        with patch.object(ctl, 'prepare_storage'), patch.object(self.controller, 'ensure_token'), \
                patch.object(self.controller, 'run'), patch.object(self.controller, 'compose') as compose:
            self.controller.action('enable-storage')
            self.assertEqual(self.controller.load(), {'current': self.old, 'access': 'loopback', 'storage': True})
            self.assertEqual(compose.call_args.args[3], True)
            self.controller.action('start')
            self.controller.action('disable-storage')
            self.assertEqual(self.controller.load(), {'current': self.old, 'access': 'loopback'})

    def test_storage_start_checks_real_mount_before_docker(self):
        self.controller.bundle(self.old, create=True, access='loopback', storage=True)
        with patch.object(ctl, 'prepare_storage', side_effect=ValueError('mount missing')) as guard, \
                patch.object(self.controller, 'run') as run:
            for action in ('up', 'start', 'restart'):
                with self.assertRaises(ValueError):
                    self.controller.compose(self.old, [action], 'loopback', True)
            guard.assert_called_with(create=False)
            run.assert_not_called()
            self.controller.compose(self.old, ['stop'], 'loopback', True)
            run.assert_called_once()

    def test_g_drive_source_refuses_wrong_drive_or_fallback_filesystem(self):
        for source, fstype, expected in (
            ("G:\\", "9p", True), ("G:", "drvfs", True),
            ("F:\\", "9p", False), ("/dev/sdd", "ext4", False),
            ("G:\\[/other]", "9p", False),
        ):
            payload = {"filesystems": [{"target": "/mnt/g", "source": source, "fstype": fstype}]}
            with patch.object(ctl.subprocess, "run", return_value=ctl.subprocess.CompletedProcess([], 0, json.dumps(payload), "")):
                if expected:
                    ctl.require_g_drive_source(ctl.STORAGE_DRIVE)
                else:
                    with self.assertRaisesRegex(ValueError, "expected Windows G drive"):
                        ctl.require_g_drive_source(ctl.STORAGE_DRIVE)

    def test_storage_recovery_never_creates_missing_directories(self):
        root = Path(self.temp.name) / 'missing-subtree-drive'
        root.mkdir()
        with patch.object(ctl.os.path, 'ismount', return_value=True):
            with self.assertRaises(FileNotFoundError):
                ctl.prepare_storage(root, create=False)
        self.assertEqual(list(root.iterdir()), [])

    def test_storage_prevents_accidental_local_isolation(self):
        self.controller.save({'current': self.old, 'access': 'loopback', 'storage': True})
        with self.assertRaises(ValueError):
            self.controller.action('disable-local')

    def test_storage_requires_mount_and_rejects_symlink(self):
        root = Path(self.temp.name) / 'fake-drive'
        root.mkdir()
        with patch.object(ctl.os.path, 'ismount', return_value=False):
            with self.assertRaises(ValueError):
                ctl.prepare_storage(root)
        (root / 'GserverStorage').symlink_to(Path(self.temp.name), target_is_directory=True)
        with patch.object(ctl.os.path, 'ismount', return_value=True):
            with self.assertRaises(OSError):
                ctl.prepare_storage(root)

    def test_malformed_release_record_fails_closed(self):
        for data in ([], {'current': None}, {'previous': 42}):
            self.controller.save(data)
            with self.assertRaises(ValueError):
                self.controller.load()


if __name__ == '__main__':
    unittest.main()
