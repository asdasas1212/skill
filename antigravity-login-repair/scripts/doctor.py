#!/usr/bin/env python3
"""Read-only Antigravity diagnostics, Python 3.9+ and the standard library."""
import argparse
import collections
import concurrent.futures
import datetime
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

PROXY_NAMES = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "all_proxy",
)
GOOGLE_HOSTS = (
    "oauth2.googleapis.com", "daily-cloudcode-pa.googleapis.com",
    "aicode.googleapis.com",
)
SETTINGS_NAME = "proxy-settings.json"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def proxy_url(value, http_only=False):
    """Validate without retaining credentials, paths, or query parameters."""
    parsed = urllib.parse.urlsplit(value)
    schemes = {"http"} if http_only else {"http", "https", "socks5", "socks5h"}
    if (parsed.scheme not in schemes or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or re.search(r"[\s\x00-\x1f\x7f]", value)
            or not re.fullmatch(r"[A-Za-z0-9_.:%-]+", parsed.hostname)):
        raise ValueError("Expected a proxy URL without credentials, path, or query")
    port = parsed.port or (443 if parsed.scheme == "https" else 1080
                           if parsed.scheme.startswith("socks") else 80)
    if not 0 < port < 65536:
        raise ValueError("Invalid proxy port")
    host = "[{}]".format(parsed.hostname) if ":" in parsed.hostname else parsed.hostname
    return "{}://{}:{}".format(parsed.scheme, host, port)


def safe_proxy(value):
    if not value:
        return None
    try:
        return proxy_url(value)
    except ValueError:
        return "<unsupported-or-credentialed-proxy>"


def capture(args, timeout=4):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def discover_proxy(value="auto", env=None):
    env = os.environ if env is None else env
    if value != "auto":
        return proxy_url(value), "explicit"
    system = platform.system()
    if system == "Darwin":
        result = capture(["/usr/sbin/scutil", "--proxy"])
        data = dict(re.findall(r"^\s*(\w+)\s*:\s*(\S+)\s*$",
                               result.stdout if result else "", re.M))
        if data.get("HTTPSEnable") == "1":
            host = data.get("HTTPSProxy", "")
            host = "[{}]".format(host) if ":" in host and not host.startswith("[") else host
            return proxy_url("http://{}:{}".format(host, data.get("HTTPSPort", ""))), "macOS"
    elif system == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                               r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
                enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
                servers = winreg.QueryValueEx(key, "ProxyServer")[0]
            if enabled:
                pairs = dict(x.split("=", 1) for x in servers.split(";") if "=" in x)
                server = pairs.get("https") or pairs.get("http") or (
                    servers if "=" not in servers else "")
                if server:
                    return proxy_url(server if "://" in server else "http://" + server), "Windows"
        except OSError:
            pass
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY",
                "all_proxy", "ALL_PROXY"):
        if env.get(key):
            return proxy_url(env[key]), "environment:" + key
    if system == "Linux" and shutil.which("gsettings"):
        mode = capture(["gsettings", "get", "org.gnome.system.proxy", "mode"])
        if mode and mode.stdout.strip().strip("'") == "manual":
            values = {}
            for key in ("host", "port"):
                result = capture(["gsettings", "get", "org.gnome.system.proxy.https", key])
                values[key] = result.stdout.strip().strip("'") if result else ""
            if values["host"] and values["port"]:
                return proxy_url("http://{}:{}".format(values["host"], values["port"])), "GNOME"
    return None, "none-detected"


def merge_no_proxy(env):
    values = ["localhost", "127.0.0.1", "::1"]
    for key in ("NO_PROXY", "no_proxy"):
        values.extend(x.strip() for x in env.get(key, "").split(",") if x.strip())
    return ",".join(dict.fromkeys(values))


def bypasses(host, value):
    for raw in value.split(","):
        rule = raw.strip().lower()
        if not rule:
            continue
        if rule == "*":
            return True
        if rule.startswith("["):
            rule = rule.split("]", 1)[0][1:]
        elif rule.count(":") == 1:
            rule = rule.rsplit(":", 1)[0]
        if rule.startswith("*."):
            rule = rule[1:]
        if host == rule.lstrip(".") or host.endswith("." + rule.lstrip(".")):
            return True
    return False


def env_report(env):
    bypass = ",".join(env.get(k, "") for k in ("NO_PROXY", "no_proxy"))
    return {
        "proxies": {key: safe_proxy(env[key]) for key in PROXY_NAMES if env.get(key)},
        "google_bypassed": [host for host in GOOGLE_HOSTS if bypasses(host, bypass)],
        "loopback_bypassed": all(bypasses(host, bypass) for host in ("localhost", "127.0.0.1")),
    }


def run_bounded(args, stdin=None, timeout=30, env=None):
    """Bound nested ProxyCommand too; never kill any pre-existing session."""
    kwargs = {"start_new_session": True} if os.name == "posix" else {}
    child = subprocess.Popen(args, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=env, **kwargs)
    try:
        out, err = child.communicate(stdin, timeout=timeout)
        return child.returncode, out, err
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(child.pid, signal.SIGTERM)
        else:
            child.terminate()
        try:
            child.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
            child.communicate()
        return 124, "", ""


def network_probes(proxy):
    if not shutil.which("curl"):
        return {"unavailable": "curl"}
    targets = [
        ("token_exchange_transport", "https://oauth2.googleapis.com/token", True),
        ("code_assist_transport",
         "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist", True),
        ("ai_config_transport", "https://aicode.googleapis.com/v1alpha:fetchConfig", False),
    ]

    def one(target):
        label, url, post = target
        args = ["curl", "--silent", "--show-error", "--connect-timeout", "4",
                "--max-time", "10", "--output", os.devnull,
                "--write-out", "%{http_code} %{time_total}", "--proxy", proxy or "",
                "--noproxy", ""]
        if post:
            args.extend(["--request", "POST", "--header", "Content-Type: application/json",
                         "--data", "{}"])
        args.append(url)
        result = capture(args, timeout=12)
        if result is None:
            return label, {"transport_ok": False, "error": "probe_unavailable_or_timeout"}
        parts = result.stdout.split()
        code = int(parts[0]) if parts and parts[0].isdigit() else 0
        errors = {5: "proxy_dns", 6: "dns", 7: "connect", 28: "timeout",
                  35: "tls_handshake", 60: "certificate"}
        return label, {
            "http_status": code,
            "seconds": float(parts[1]) if len(parts) == 2 else None,
            "transport_ok": result.returncode == 0 and code > 0,
            "curl_exit": result.returncode,
            "error": errors.get(result.returncode, "other") if result.returncode else None,
            "proves_account_eligibility": False,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        return dict(pool.map(one, targets))


def timeline(text):
    """Whitelist structured values; raw log lines/URLs never enter the report."""
    events = []
    counters = collections.Counter()
    last_login = None
    fields = {"attempt", "step", "outcome", "failure_kind", "last_step", "reason",
              "has_token", "valid", "ms_to_callback", "ms_code_exchanged",
              "ms_validated", "ms_total"}
    for number, line in enumerate(text.splitlines(), 1):
        timestamp = re.match(r"^\[([0-9-]+ [0-9:.]+)\]", line)
        go_stamp = re.search(r"\b[IWEF]([0-9]{4} [0-9:.]+)\s", line)
        record = {"line": number}
        if timestamp or go_stamp:
            record["timestamp_without_timezone"] = (timestamp or go_stamp)[1]
        if "[auth-login]" in line or "[auth-status]" in line:
            record["event"] = "auth_login" if "[auth-login]" in line else "auth_status"
            enums = {
                "step": {"started", "listener_bound", "browser_open_requested",
                         "callback_received", "code_exchanged", "validated"},
                "last_step": {"started", "listener_bound", "browser_open_requested",
                              "callback_received", "code_exchanged", "validated"},
                "outcome": {"success", "error", "cancelled"},
                "failure_kind": {"ineligible", "timeout", "network", "token_exchange",
                                 "code_exchange", "cancelled", "internal"},
                "reason": {"ineligible", "missing_token", "no_token", "expired",
                           "unauthenticated", "valid", "unknown"},
                "has_token": {"true", "false"},
                "valid": {"true", "false"},
            }
            for key, value in re.findall(r"([a-z_]+)=([a-zA-Z0-9_]+)", line):
                if key not in fields:
                    continue
                if key in enums:
                    record[key] = value if value in enums[key] else "other"
                elif value.isdigit() and len(value) <= 12:
                    record[key] = int(value)
            if record["event"] == "auth_login":
                # Older successful logins do not override a newer started/failed attempt.
                last_login = record
            events.append(record)
        elif "Could not pass the sign-in callback" in line:
            record["event"] = "callback_forward_timeout" if "TimeoutError" in line else "callback_forward_error"
            events.append(record)
        elif "Passed the sign-in callback" in line:
            record["event"] = "callback_forward_response"
            match = re.search(r"HTTP ([0-9]{3})", line)
            if match:
                record["http_status"] = int(match[1])
            events.append(record)
        for label, condition in (
            ("token_transport_error", "oauth2.googleapis.com/token" in line and
             any(x in line for x in ("deadline exceeded", "proxyconnect", "connection refused"))),
            ("proxy_connection_refused", "proxyconnect" in line and "connection refused" in line),
            ("certificate_time_error", any(x in line.lower() for x in
                                          ("not yet valid", "certificate has expired"))),
            ("ineligible", "ineligible" in line),
            ("ai_config_timeout", "aicode.googleapis.com" in line and "deadline exceeded" in line),
            ("profile_picture_timeout", "profile picture" in line and "deadline exceeded" in line),
        ):
            if condition:
                counters[label] += 1
    classification = "needs_current_ui_or_auth_status"
    if last_login and last_login.get("outcome") == "success":
        classification = "last_logged_attempt_succeeded_verify_current_status"
    elif last_login and last_login.get("failure_kind") == "ineligible":
        classification = "last_logged_attempt_ineligible"
    return {"events": events[-100:], "error_counts": dict(counters),
            "classification": classification,
            "timestamps_require_clock_and_timezone_alignment": True}


def read_tail(path, limit=2 * 1024 * 1024):
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(max(0, size - limit))
        data = stream.read()
    if size > limit:
        data = data.partition(b"\n")[2]
    return data.decode(errors="replace")


def linux_backends():
    found = []
    if platform.system() != "Linux":
        return found
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            exe = argv[0].decode(errors="replace")
            if (Path(exe).name != "language_server" or "antigravity" not in exe.lower()
                    or b"--stamp" in argv):
                continue
            env = {}
            for pair in (proc / "environ").read_bytes().split(b"\0"):
                key, _, value = pair.partition(b"=")
                name = key.decode(errors="replace")
                if name in PROXY_NAMES + ("NO_PROXY", "no_proxy"):
                    env[name] = value.decode(errors="replace")
            found.append({"pid": int(proc.name), "executable": exe,
                          "proxy_environment": env_report(env),
                          "_probe_proxy": env.get("HTTPS_PROXY") or env.get("https_proxy")})
        except (OSError, IndexError):
            continue
    return found


def auth_status(backends):
    results = []
    trusted_pids = {item["pid"] for item in backends}
    for path in (Path.home() / ".gemini/antigravity/daemon").glob("ls_*.json"):
        try:
            if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_size > 65536:
                continue
            info = json.loads(path.read_text())
            pid, port = info.get("pid"), info.get("httpPort")
            if pid not in trusted_pids or not isinstance(port, int) or not 0 < port < 65536:
                continue
            if not isinstance(info.get("csrfToken"), str):
                continue
            request = urllib.request.Request(
                "http://127.0.0.1:{}/exa.language_server_pb.LanguageServerService/GetAuthStatus".format(port),
                data=b"{}", headers={"content-type": "application/json",
                                    "connect-protocol-version": "1",
                                    "x-codeium-csrf-token": info["csrfToken"]})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(request, timeout=8) as response:
                body = json.loads(response.read(1024 * 1024))
                result = body.get("authResult", {})
                results.append({"pid": pid, "http_status": response.status,
                                "has_valid_auth": result.get("hasValidAuth"),
                                "ineligible": "ineligible" in result,
                                "location_rejection": "not currently available in your location"
                                in result.get("uiMessage", "")})
        except (OSError, ValueError, TypeError, AttributeError, urllib.error.URLError):
            results.append({"status": "state_probe_unavailable_use_ui"})
    return results


def local_log():
    home = Path.home()
    if platform.system() == "Darwin":
        return home / "Library/Logs/Antigravity/main.log"
    if platform.system() == "Windows":
        return Path(os.environ.get("APPDATA", home)) / "Antigravity/logs/main.log"
    return Path(os.environ.get("XDG_STATE_HOME", home / ".local/state")) / "Antigravity/main.log"


def diagnose(probe=False, status=False, proxy="auto", remote=False):
    report = {"utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "platform": platform.system(), "python": platform.python_version(),
              "scope": "remote" if remote else "local",
              "shell_environment_is_not_gui_process_evidence": True,
              "environment": env_report(os.environ)}
    try:
        selected, source = discover_proxy(proxy)
        report["selected_proxy"] = {"url": selected, "source": source}
    except ValueError:
        selected = None
        report["selected_proxy"] = {"error": "unsupported_or_credentialed_proxy"}
    backends = linux_backends()
    for backend in backends:
        actual = backend.pop("_probe_proxy", None)
        if probe and (actual is None or safe_proxy(actual) != "<unsupported-or-credentialed-proxy>"):
            backend["network_probes"] = network_probes(proxy_url(actual) if actual else None)
    report["linux_backends"] = backends
    if probe:
        if "error" not in report["selected_proxy"]:
            report["shell_or_system_proxy_probes"] = network_probes(selected)
    paths = sorted((Path.home() / ".antigravity-hub-server/data").glob("ls-*.log"),
                   key=lambda p: p.stat().st_mtime, reverse=True)[:1] if remote else [local_log()]
    report["logs"] = [{"name": p.name, "timeline": timeline(read_tail(p))}
                      for p in paths if p.is_file()]
    if status:
        report["current_auth_status"] = auth_status(backends) if platform.system() == "Linux" else {
            "status": "use_ui_or_verified_platform_process_inspection"}
    return report


def remote_report(args):
    command = ["ssh", "-o", "BatchMode=yes", "-o", "NumberOfPasswordPrompts=0",
               "-o", "ConnectTimeout=8"]
    if args.ssh_config:
        command.extend(["-F", args.ssh_config])
    if args.control_socket:
        command.extend(["-S", args.control_socket, "-o", "ControlMaster=no"])
    request = json.dumps({"probe": args.probe, "status": args.auth_status, "remote": True})
    command.extend(["--", args.host, "python3 - _remote " + shlex.quote(request)])
    env = dict(os.environ, SSH_ASKPASS_REQUIRE="never")
    env.pop("DISPLAY", None)
    code, out, err = run_bounded(command, Path(__file__).read_text(), timeout=40, env=env)
    # Login banners and shell diagnostics are untrusted; decode only our framed JSON.
    marker = "__ANTIGRAVITY_DIAG_JSON__"
    if code == 0 and marker in out:
        try:
            return json.loads(out.rsplit(marker, 1)[1].splitlines()[0])
        except (ValueError, IndexError):
            pass
    return {"remote_diagnosis_failed": True, "exit_code": code,
            "category": "timeout" if code == 124 else "authentication_or_route"
            if any(x in err for x in ("Permission denied", "Connection closed", "publickey"))
            else "remote_python_or_transport",
            "raw_ssh_output_omitted": True}


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_remote":
        request = json.loads(sys.argv[2])
        print("__ANTIGRAVITY_DIAG_JSON__" + json.dumps(diagnose(**request), ensure_ascii=False))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("local", "remote"):
        sub = commands.add_parser(name)
        if name == "remote":
            sub.add_argument("host")
            sub.add_argument("--ssh-config")
            sub.add_argument("--control-socket")
        else:
            sub.add_argument("--proxy", default="auto")
        sub.add_argument("--probe", action="store_true")
        sub.add_argument("--auth-status", action="store_true")
    sub = commands.add_parser("timeline")
    sub.add_argument("logfile", type=Path)
    args = parser.parse_args()
    if args.command == "timeline":
        result = timeline(read_tail(args.logfile))
    elif args.command == "remote":
        result = remote_report(args)
    else:
        result = diagnose(args.probe, args.auth_status, args.proxy)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
