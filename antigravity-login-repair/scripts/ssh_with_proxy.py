#!/usr/bin/env python3
"""Antigravity-only SSH entry point. Bootstrap stdin is never read."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import sys

from doctor import discover_proxy, proxy_url


def config():
    path = Path(__file__).resolve().with_name("proxy-settings.json")
    return json.loads(path.read_text()) if path.exists() else {}


def run_isolated_ssh(ssh, args):
    """Protect a persistent jump process from the app's group cancellation."""
    child = None
    pending = []

    def forward(sig, _frame):
        if child is None:
            pending.append(sig)
        elif child.poll() is None:
            try:
                child.send_signal(sig)
            except ProcessLookupError:
                pass

    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, forward)
    child = subprocess.Popen([ssh, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True)
    for sig in pending:
        forward(sig, None)
    selector = selectors.DefaultSelector()
    selector.register(child.stdout, selectors.EVENT_READ, sys.stdout.fileno())
    selector.register(child.stderr, selectors.EVENT_READ, sys.stderr.fileno())
    try:
        while selector.get_map():
            events = selector.select(0.1)
            if not events and child.poll() is not None:
                break
            for key, _ in events:
                data = os.read(key.fd, 65536)
                if not data:
                    selector.unregister(key.fileobj)
                    continue
                while data:
                    count = os.write(key.data, data)
                    data = data[count:]
    except BrokenPipeError:
        forward(signal.SIGTERM, None)
    finally:
        selector.close()
        child.stdout.close()
        child.stderr.close()
    code = child.wait()
    return code if code >= 0 else 128 - code


def private_cache(settings):
    if sys.platform == "darwin":
        default = Path.home() / "Library/Caches/Antigravity/ssh-proxy"
    else:
        default = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "antigravity/ssh-proxy"
    cache = Path(settings.get("cache_dir", default))
    # OpenSSH adds a dot and random suffix; choose a short private fallback.
    if len(os.fsencode(cache / ("0" * 20 + ".sock"))) >= 86:
        cache = Path("/tmp") / ("agy-ssh-" + str(os.getuid()))
    if cache.is_symlink():
        raise RuntimeError("Refusing a symlink for the SSH control directory")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache.stat().st_uid != os.getuid():
        raise RuntimeError("SSH control directory is not owned by this user")
    os.chmod(cache, 0o700)
    return cache


def control(ssh, socket, destination, action, port, endpoint=None):
    args = [ssh, "-S", str(socket), "-O", action]
    if endpoint:
        args += ["-R", "127.0.0.1:{}:{}".format(port, endpoint)]
    args += ["--", destination]
    return subprocess.run(args, capture_output=True, timeout=5).returncode == 0


def log_event(cache, event, route):
    # No argv, stdin, URLs, credentials or proxy endpoint in the log.
    try:
        path = cache / "connections.log"
        if path.exists() and path.stat().st_size > 262144:
            path.replace(cache / "connections.log.1")
        with path.open("a") as stream:
            stream.write("{} {} route={}\n".format(
                datetime.datetime.now(datetime.timezone.utc).isoformat(), event, route))
    except OSError:
        pass


def main():
    settings = config()
    ssh = settings.get("ssh_bin", "/usr/bin/ssh")
    args = sys.argv[1:]
    if "-G" in args or "-V" in args or "-D" not in args or "--" not in args:
        os.execv(ssh, [ssh, *args])
    end = args.index("--")
    if len(args) != end + 4 or args[end + 2:] != ["sh", "-s"]:
        os.execv(ssh, [ssh, *args])
    selected, _ = discover_proxy(settings.get("proxy", "auto"))
    if not selected:
        os.execv(ssh, [ssh, *args])
    selected = proxy_url(selected, http_only=True)
    endpoint = selected[len("http://"):]
    port = int(settings.get("remote_port", 17897))
    if not 0 < port < 65536:
        raise ValueError("Invalid remote port")
    destination = args[end + 1]
    result = subprocess.run([ssh, "-G", *args], capture_output=True, text=True, timeout=10)
    if result.returncode:
        os.execv(ssh, [ssh, *args])
    keys = {"hostname", "user", "port", "proxycommand", "proxyjump", "identityfile",
            "certificatefile", "identitiesonly", "hostkeyalias", "identityagent",
            "bindaddress", "addressfamily"}
    effective = "\n".join(line for line in result.stdout.splitlines()
                          if line.partition(" ")[0] in keys)
    route = hashlib.sha256((effective + "\nremote_port=" + str(port)).encode()).hexdigest()[:20]
    os.umask(0o077)
    cache = private_cache(settings)
    socket = cache / (route + ".sock")
    state = cache / (route + ".json")
    try:
        old_endpoint = json.loads(state.read_text()).get("endpoint")
    except (OSError, ValueError):
        old_endpoint = None
    if old_endpoint and old_endpoint != endpoint and control(
            ssh, socket, destination, "check", port):
        if not control(ssh, socket, destination, "cancel", port, old_endpoint):
            raise RuntimeError("Could not refresh the previous proxy forward")
        if not control(ssh, socket, destination, "forward", port, endpoint):
            control(ssh, socket, destination, "forward", port, old_endpoint)
            raise RuntimeError("Could not establish the updated proxy forward")
        log_event(cache, "refreshed", route)
    temporary = state.with_name(state.name + "." + str(os.getpid()) + ".tmp")
    temporary.write_text(json.dumps({"endpoint": endpoint, "remote_port": port}) + "\n")
    temporary.replace(state)
    remote_proxy = "http://127.0.0.1:{}".format(port)
    prelude = (
        "export ANTIGRAVITY_REMOTE_PROXY_URL={p}; "
        "export HTTP_PROXY={p} HTTPS_PROXY={p} ALL_PROXY={p} "
        "http_proxy={p} https_proxy={p} all_proxy={p}; "
        'export NO_PROXY="localhost,127.0.0.1,::1${{NO_PROXY:+,$NO_PROXY}}" '
        'no_proxy="localhost,127.0.0.1,::1${{no_proxy:+,$no_proxy}}"; '
        "exec sh -s"
    ).format(p=shlex.quote(remote_proxy))
    # OpenSSH uses the first value for each option, ahead of app ControlPath=none.
    wrapped = ["-o", "ControlMaster=auto", "-o", "ControlPath=" + str(socket),
               "-o", "ControlPersist=90", "-o", "ExitOnForwardFailure=yes",
               "-R", "127.0.0.1:{}:{}".format(port, endpoint),
               *args[:end + 2], "sh", "-c", shlex.quote(prelude)]
    log_event(cache, "connect", route)
    return run_isolated_ssh(ssh, wrapped)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        # Exception text could contain a URL or SSH arguments.
        print("Antigravity proxy wrapper failed; check proxy, SSH route and remote forwarding permissions.",
              file=sys.stderr)
        sys.exit(255)
