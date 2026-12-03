#!/usr/bin/env python3
"""Preview/apply/reverse an application-scoped POSIX proxy setup."""
import argparse
import datetime
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import sys

from doctor import discover_proxy, merge_no_proxy, proxy_url

START = "# >>> antigravity-login-repair >>>"
END = "# <<< antigravity-login-repair <<<"


def replace_block(text, block):
    if text.count(START) != text.count(END) or text.count(START) > 1:
        raise ValueError("Managed block is malformed; preserve and inspect the file")
    if START in text:
        before, rest = text.split(START, 1)
        _, after = rest.split(END, 1)
        if after.startswith("\n"):
            after = after[1:]
        text = before + after
    if not block:
        return text
    return text + ("" if not text or text.endswith("\n") else "\n") + block


def select_profile(home, shell, explicit=None):
    name = Path(shell).name
    if name not in ("bash", "zsh"):
        raise ValueError("Automatic setup requires bash or zsh")
    if explicit:
        return Path(explicit).expanduser()
    if name == "zsh":
        return home / ".zshrc"
    return next((home / name for name in (".bash_profile", ".bash_login", ".profile")
                 if (home / name).exists()), home / ".bash_profile")


def candidate_asars(home):
    return [
        Path("/Applications/Antigravity.app/Contents/Resources/app.asar"),
        home / "Applications/Antigravity.app/Contents/Resources/app.asar",
        Path("/opt/Antigravity/resources/app.asar"),
        Path("/opt/antigravity/resources/app.asar"),
        Path("/usr/share/antigravity/resources/app.asar"),
    ]


def supports_entry(path):
    needles = (b"ANTIGRAVITY_RESOLVING_ENVIRONMENT", b"ANTIGRAVITY_SSH_BIN")
    found = set()
    tail = b""
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            text = tail + chunk
            found.update(item for item in needles if item in text)
            if len(found) == len(needles):
                return True
            tail = text[-64:]
    return False


def atomic_write(path, text, mode=0o600):
    temporary = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
        os.chmod(temporary, mode)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def shell_exports(settings):
    selected, _ = discover_proxy(settings.get("proxy", "auto"))
    if not selected:
        return ""
    selected = proxy_url(selected, http_only=True)
    values = {key: selected for key in
              ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")}
    values["NO_PROXY"] = values["no_proxy"] = merge_no_proxy(os.environ)
    return "\n".join("export {}={}".format(key, shlex.quote(value))
                     for key, value in values.items()) + "\n"


def install(args):
    if platform.system() not in ("Darwin", "Linux"):
        raise ValueError("Automatic installation supports macOS/Linux; use the Windows reference workflow")
    home = args.home.expanduser().resolve()
    shell = args.shell
    if not shell:
        import pwd
        shell = pwd.getpwuid(os.getuid()).pw_shell
    profile = select_profile(home, shell, args.profile)
    # Refuse a symlink rather than replacing a dotfile manager's link.
    if profile.is_symlink():
        raise ValueError("Profile is a symlink; choose and review its actual target using --profile")
    old = profile.read_text() if profile.exists() else ""
    if args.uninstall:
        new = replace_block(old, "")
        plan = {"mode": "uninstall", "profile": str(profile), "changed": new != old,
                "scripts_and_backups_retained": True, "applied": args.apply}
        if args.apply and new != old:
            backup(profile)
            atomic_write(profile, new, profile.stat().st_mode & 0o777)
        return plan
    if not 0 < args.remote_port < 65536:
        raise ValueError("Invalid remote port")
    proxy = "auto" if args.proxy == "auto" else proxy_url(args.proxy, http_only=True)
    selected, source = discover_proxy(proxy)
    if selected:
        proxy_url(selected, http_only=True)
    ssh = shutil.which(args.ssh_bin)
    if not ssh:
        raise ValueError("OpenSSH binary not found")
    asar = args.app_asar or next((p for p in candidate_asars(home) if p.exists()), None)
    if not asar or not supports_entry(asar):
        raise ValueError("Current app capability was not detected; inspect the installed version first")
    root = (home / "Library/Application Support/Antigravity/login-repair"
            if platform.system() == "Darwin" else home / ".config/antigravity/login-repair")
    launcher = root / "ssh-with-proxy"
    environment = root / "proxy-env.sh"
    settings = {"proxy": proxy, "remote_port": args.remote_port, "ssh_bin": str(Path(ssh).resolve())}
    block = START + "\n" + (
        'if [ "${{ANTIGRAVITY_RESOLVING_ENVIRONMENT:-}}" = "1" ]; then\n'
        "    . {}\nfi\n".format(shlex.quote(str(environment)))) + END + "\n"
    new = replace_block(old, block)
    plan = {"mode": "install", "profile": str(profile), "directory": str(root),
            "proxy_source": source, "selected_proxy": selected,
            "no_manual_proxy_found": selected is None,
            "remote_port": args.remote_port, "app_asar": str(asar),
            "requires_normal_launch_verification": True, "applied": args.apply}
    if not args.apply:
        return plan
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid():
        raise ValueError("Installation directory must belong to this user and not be a symlink")
    os.chmod(root, 0o700)
    for name in ("doctor.py", "ssh_with_proxy.py", "install_proxy.py"):
        target = root / name
        content = Path(__file__).with_name(name).read_text()
        write_with_backup(target, content)
    write_with_backup(root / "proxy-settings.json", json.dumps(settings, indent=2) + "\n")
    python = shlex.quote(sys.executable)
    write_with_backup(launcher, "#!/bin/sh\nexec {} {} \"$@\"\n".format(
        python, shlex.quote(str(root / "ssh_with_proxy.py"))), mode=0o700)
    env_script = (
        'if [ "${{ANTIGRAVITY_RESOLVING_ENVIRONMENT:-}}" = "1" ]; then\n'
        "    export ANTIGRAVITY_SSH_BIN={launcher}\n"
        "    _agy_proxy_exports=$({python} {installer} --emit-env {settings})\n"
        '    if [ "$?" -eq 0 ]; then eval "$_agy_proxy_exports"; fi\n'
        "    unset _agy_proxy_exports\nfi\n"
    ).format(launcher=shlex.quote(str(launcher)), python=python,
             installer=shlex.quote(str(root / "install_proxy.py")),
             settings=shlex.quote(str(root / "proxy-settings.json")))
    write_with_backup(environment, env_script)
    if new != old:
        if profile.exists():
            backup(profile)
        profile.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(profile, new, profile.stat().st_mode & 0o777 if profile.exists() else 0o600)
    return plan


def backup(path):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = path.with_name(path.name + ".agy-backup-" + stamp)
    shutil.copy2(path, target)
    os.chmod(target, 0o600)


def write_with_backup(path, text, mode=0o600):
    if path.is_symlink():
        raise ValueError("Refusing to replace a symlink")
    if path.exists() and path.read_text() == text:
        return
    if path.exists():
        backup(path)
    atomic_write(path, text, mode)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--emit-env":
        settings = json.loads(Path(sys.argv[2]).read_text())
        print(shell_exports(settings), end="")
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--proxy", default="auto")
    parser.add_argument("--remote-port", type=int, default=17897)
    parser.add_argument("--ssh-bin", default="ssh")
    parser.add_argument("--app-asar", type=Path)
    parser.add_argument("--shell", help="Override shell detection with bash or zsh path")
    parser.add_argument("--profile", help="Exact shell file to update, e.g. for ZDOTDIR")
    parser.add_argument("--home", type=Path, default=Path.home(), help="Alternate home for isolated validation")
    args = parser.parse_args()
    print(json.dumps(install(args), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError):
        print("Setup failed; check platform, app capabilities, proxy URL and shell/profile permissions. "
              "No exception details are printed to avoid exposing sensitive values.", file=sys.stderr)
        sys.exit(1)
