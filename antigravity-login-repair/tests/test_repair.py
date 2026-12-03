"""Isolated behavior tests: never connect to user hosts or change real profiles."""
import argparse
import http.server
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import doctor
import install_proxy


class ProxyTests(unittest.TestCase):
    def test_proxy_validation_prevents_credentials_and_shell_injection(self):
        for value in ("http://user:password@localhost:9000", "http://localhost:9000?token=secret",
                      "http://localhost:9000/path", "http://local host:9000",
                      "http://localhost:9000\nx", "file:///etc/hosts"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                doctor.proxy_url(value)
        self.assertEqual(doctor.proxy_url("http://[::1]:9000"), "http://[::1]:9000")
        with self.assertRaises(ValueError):
            doctor.proxy_url("socks5://localhost:9000", http_only=True)

    def test_system_proxy_has_priority_over_stale_shell(self):
        output = "HTTPSEnable : 1\nHTTPSProxy : 127.0.0.1\nHTTPSPort : 9000\n"
        result = subprocess.CompletedProcess([], 0, output, "")
        with mock.patch("doctor.platform.system", return_value="Darwin"), \
                mock.patch("doctor.capture", return_value=result):
            url, source = doctor.discover_proxy(env={"HTTPS_PROXY": "http://localhost:9999"})
        self.assertEqual((url, source), ("http://127.0.0.1:9000", "macOS"))

    def test_bypass_report_and_preservation(self):
        env = {"NO_PROXY": "corp.example,localhost", "no_proxy": ".googleapis.com"}
        merged = doctor.merge_no_proxy(env)
        self.assertEqual(merged.count("localhost"), 1)
        self.assertIn("corp.example", merged)
        self.assertEqual(len(doctor.env_report(env)["google_bypassed"]), 3)
        self.assertNotIn("corp.example", json.dumps(doctor.env_report(env)))

    def test_empty_credential_probe_distinguishes_transport_from_eligibility(self):
        result = subprocess.CompletedProcess([], 0, "400 0.123", "")
        with mock.patch("doctor.shutil.which", return_value="/usr/bin/curl"), \
                mock.patch("doctor.capture", return_value=result) as call:
            report = doctor.network_probes("http://127.0.0.1:9000")
        self.assertTrue(report["token_exchange_transport"]["transport_ok"])
        self.assertFalse(report["token_exchange_transport"]["proves_account_eligibility"])
        all_args = repr(call.call_args_list)
        self.assertNotIn("Authorization", all_args)
        self.assertIn("--noproxy", all_args)
        self.assertNotIn("--insecure", all_args)


class TimelineTests(unittest.TestCase):
    def test_browser_failure_can_precede_real_success(self):
        log = "\n".join([
            "[2026-01-01 12:00:15.000] Could not pass the sign-in callback on (TimeoutError).",
            "I0101 04:00:21.000 [auth-login] attempt=1 step=code_exchanged ms_code_exchanged=31000",
            "I0101 04:01:13.000 [auth-login] attempt=1 done outcome=success last_step=validated ms_total=83000",
        ])
        result = doctor.timeline(log)
        self.assertEqual(result["classification"], "last_logged_attempt_succeeded_verify_current_status")
        self.assertEqual(result["events"][0]["event"], "callback_forward_timeout")
        self.assertTrue(result["timestamps_require_clock_and_timezone_alignment"])

    def test_new_failed_attempt_is_not_overruled_by_historical_success(self):
        log = ("[auth-login] attempt=1 done outcome=success\n"
               "[auth-login] attempt=2 step=started\n"
               "[auth-login] attempt=2 done outcome=error failure_kind=ineligible\n")
        self.assertEqual(doctor.timeline(log)["classification"], "last_logged_attempt_ineligible")

    def test_report_does_not_reproduce_secrets_or_arbitrary_fields(self):
        secrets = ("SECRET_CODE_abcdef", "SECRET_TOKEN_abcdef", "private@example.test")
        log = ("http://localhost/auth/callback?code=" + secrets[0] + "&state=PRIVATE_STATE\n"
               "ANTIGRAVITY_OPEN_URL: https://accounts.example/?token=" + secrets[1] + "\n"
               "[auth-login] attempt=1 step=started email=" + secrets[2] +
               " reason=" + secrets[1] + " access_token=" + secrets[1])
        report = json.dumps(doctor.timeline(log))
        for secret in secrets + ("PRIVATE_STATE",):
            self.assertNotIn(secret, report)


@unittest.skipUnless(os.name == "posix", "Discovery ownership check")
class StateProbeTests(unittest.TestCase):
    def test_final_auth_state_is_selected_and_redirect_is_not_followed(self):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            redirect = False

            def do_POST(self):
                requests.append(self.path)
                if self.redirect:
                    self.send_response(302)
                    self.send_header("Location", "/must-not-follow")
                    self.end_headers()
                    return
                body = json.dumps({"authResult": {
                    "hasValidAuth": True, "email": "private@example.test",
                    "accessToken": "DUMMY_OAUTH_VALUE_NOT_FOR_REPORT",
                }}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                folder = home / ".gemini/antigravity/daemon"
                folder.mkdir(parents=True)
                (folder / "ls_fixture.json").write_text(json.dumps({
                    "pid": os.getpid(), "httpPort": server.server_port,
                    "csrfToken": "DUMMY_RUNTIME_CSRF",
                }))
                with mock.patch("doctor.Path.home", return_value=home):
                    self.assertEqual(doctor.auth_status([]), [])
                    report = doctor.auth_status([{"pid": os.getpid()}])
                    self.assertTrue(report[0]["has_valid_auth"])
                    self.assertNotIn("private@example.test", json.dumps(report))
                    self.assertNotIn("DUMMY", json.dumps(report))
                    Handler.redirect = True
                    redirected = doctor.auth_status([{"pid": os.getpid()}])
                    self.assertEqual(redirected[0]["status"], "state_probe_unavailable_use_ui")
                self.assertNotIn("/must-not-follow", requests)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agy-test-")
        self.root = Path(self.temp.name) / "home with spaces"
        self.root.mkdir()
        self.profile = self.root / ".bash_profile"
        self.original = "export USER_EXISTING_SETTING=preserve\n"
        self.profile.write_text(self.original)
        self.asar = Path(self.temp.name) / "app.asar"
        self.asar.write_bytes(b"ANTIGRAVITY_RESOLVING_ENVIRONMENT ANTIGRAVITY_SSH_BIN")

    def tearDown(self):
        self.temp.cleanup()

    def args(self, **changes):
        values = dict(home=self.root, shell="/bin/bash", profile=None, uninstall=False,
                      remote_port=17897, proxy="http://127.0.0.1:9000", ssh_bin="ssh",
                      app_asar=self.asar, apply=False)
        values.update(changes)
        return argparse.Namespace(**values)

    def test_preview_does_not_mutate(self):
        before = sorted(p.relative_to(self.root) for p in self.root.rglob("*"))
        plan = install_proxy.install(self.args())
        self.assertFalse(plan["applied"])
        self.assertEqual(before, sorted(p.relative_to(self.root) for p in self.root.rglob("*")))
        self.assertEqual(self.profile.read_text(), self.original)

    def test_apply_is_idempotent_scoped_and_reversible(self):
        plan = install_proxy.install(self.args(apply=True))
        first = self.profile.read_bytes()
        backups = list(self.root.glob(".*.agy-backup-*"))
        install_proxy.install(self.args(apply=True))
        self.assertEqual(first, self.profile.read_bytes())
        self.assertEqual(backups, list(self.root.glob(".*.agy-backup-*")))
        command = '. "$1"; printf "%s|%s|%s" "${HTTPS_PROXY-}" "${ANTIGRAVITY_SSH_BIN-}" "$USER_EXISTING_SETTING"'
        env = dict(os.environ)
        for key in doctor.PROXY_NAMES + ("ANTIGRAVITY_SSH_BIN", "ANTIGRAVITY_RESOLVING_ENVIRONMENT"):
            env.pop(key, None)
        env["HTTPS_PROXY"] = "http://existing.example:9999"
        normal = subprocess.run(["/bin/bash", "-c", command, "test", str(self.profile)],
                                env=env, capture_output=True, text=True, check=True)
        self.assertEqual(normal.stdout, "http://existing.example:9999||preserve")
        env["ANTIGRAVITY_RESOLVING_ENVIRONMENT"] = "1"
        application = subprocess.run(["/bin/bash", "-c", command, "test", str(self.profile)],
                                     env=env, capture_output=True, text=True, check=True)
        self.assertTrue(application.stdout.startswith("http://127.0.0.1:9000|"))
        self.assertIn(str(Path(plan["directory"]) / "ssh-with-proxy"), application.stdout)
        install_proxy.install(self.args(apply=True, uninstall=True))
        self.assertEqual(self.profile.read_text(), self.original)
        self.assertTrue(backups[0].exists())

    def test_malformed_block_and_symlink_are_preserved(self):
        self.profile.write_text(self.original + install_proxy.START + "\n")
        with self.assertRaises(ValueError):
            install_proxy.install(self.args(apply=True))
        self.assertTrue(self.profile.read_text().endswith(install_proxy.START + "\n"))
        self.profile.unlink()
        target = self.root / "real-profile"
        target.write_text(self.original)
        self.profile.symlink_to(target)
        with self.assertRaises(ValueError):
            install_proxy.install(self.args(apply=True))
        self.assertTrue(self.profile.is_symlink())
        self.assertEqual(target.read_text(), self.original)

    def test_unknown_application_capability_stops_install(self):
        self.asar.write_bytes(b"unknown app version")
        with self.assertRaises(ValueError):
            install_proxy.install(self.args(apply=True))
        self.assertEqual(self.profile.read_text(), self.original)


FAKE_SSH = r'''
import json,os,signal,subprocess,sys,time
from pathlib import Path
args=sys.argv[1:]
if "-G" in args:
    print("hostname isolated.example\nuser isolated\nport 22\nidentityfile /nonexistent/test-key")
    sys.exit(0)
if "-V" in args:
    print("OpenSSH isolated fixture",file=sys.stderr)
    sys.exit(0)
if "-O" in args:
    sys.exit(1)
with open(os.environ["AGY_TEST_TRACE"],"a") as stream:
    stream.write(json.dumps(args)+"\n")
if os.environ.get("AGY_TEST_HOLD_PIPES"):
    helper=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"])
    Path(os.environ["AGY_TEST_HELPER_PID"]).write_text(str(helper.pid))
if os.environ.get("AGY_TEST_WAIT"):
    Path(os.environ["AGY_TEST_READY"]).write_text(str(os.getpid()))
    while True:time.sleep(0.1)
sys.stdout.buffer.write(sys.stdin.buffer.read())
sys.stdout.buffer.flush()
'''


@unittest.skipUnless(os.name == "posix", "POSIX wrapper")
class WrapperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agy-wrapper-", dir="/tmp")
        self.root = Path(self.temp.name)
        for name in ("doctor.py", "ssh_with_proxy.py"):
            shutil.copy2(SCRIPTS / name, self.root / name)
        self.fake = self.root / "fake-ssh"
        self.fake.write_text("#!" + sys.executable + "\n" + FAKE_SSH)
        self.fake.chmod(0o700)
        (self.root / "proxy-settings.json").write_text(json.dumps({
            "ssh_bin": str(self.fake), "proxy": "http://127.0.0.1:9000",
            "remote_port": 17897, "cache_dir": str(self.root / "sockets"),
        }))
        self.env = dict(os.environ, AGY_TEST_TRACE=str(self.root / "trace"),
                        AGY_TEST_HELPER_PID=str(self.root / "helper"),
                        AGY_TEST_READY=str(self.root / "ready"))
        self.args = [sys.executable, str(self.root / "ssh_with_proxy.py"),
                     "-T", "-D", "127.0.0.1:45678", "-F", "/nonexistent/custom-config",
                     "-o", "ControlPath=none", "--", "new-host-alias", "sh", "-s"]

    def tearDown(self):
        helper = self.root / "helper"
        if helper.exists():
            try:
                os.kill(int(helper.read_text()), signal.SIGTERM)
            except ProcessLookupError:
                pass
        self.temp.cleanup()

    def test_binary_stdin_and_ssh_options_are_preserved(self):
        payload = bytes(range(256)) * 1024
        result = subprocess.run(self.args, input=payload, capture_output=True, env=self.env, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, payload)
        arguments = json.loads((self.root / "trace").read_text().splitlines()[0])
        self.assertIn("/nonexistent/custom-config", arguments)
        self.assertIn("new-host-alias", arguments)
        self.assertIn("127.0.0.1:17897:127.0.0.1:9000", arguments)
        self.assertIn("ANTIGRAVITY_REMOTE_PROXY_URL", arguments[-1])
        for path in (self.root / "sockets").glob("*.log"):
            self.assertNotIn("new-host-alias", path.read_text())

    def test_non_bootstrap_calls_delegate_without_proxy(self):
        args = [sys.executable, str(self.root / "ssh_with_proxy.py"), "another-host", "cat"]
        result = subprocess.run(args, input=b"ordinary-call", capture_output=True,
                                env=self.env, timeout=5)
        self.assertEqual(result.stdout, b"ordinary-call")
        arguments = json.loads((self.root / "trace").read_text().splitlines()[0])
        self.assertEqual(arguments, ["another-host", "cat"])
        self.assertFalse((self.root / "sockets").exists())

    def test_persistent_proxy_pipes_do_not_hold_completed_session_open(self):
        env = dict(self.env, AGY_TEST_HOLD_PIPES="1")
        result = subprocess.run(self.args, input=b"complete", capture_output=True, env=env, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"complete")
        helper = int((self.root / "helper").read_text())
        os.kill(helper, 0)

    def test_application_group_cancel_preserves_nested_persistent_process(self):
        env = dict(self.env, AGY_TEST_HOLD_PIPES="1", AGY_TEST_WAIT="1")
        process = subprocess.Popen(self.args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=env, start_new_session=True)
        try:
            deadline = time.monotonic() + 8
            while (not (self.root / "ready").exists() and process.poll() is None
                   and time.monotonic() < deadline):
                time.sleep(0.02)
            self.assertTrue((self.root / "ready").exists())
            helper = int((self.root / "helper").read_text())
            os.killpg(process.pid, signal.SIGTERM)
            process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0)
            os.kill(helper, 0)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate(timeout=2)


if __name__ == "__main__":
    unittest.main()
