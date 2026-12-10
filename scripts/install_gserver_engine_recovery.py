#!/usr/bin/env python3
"""Owner-local, non-disruptive systemd startup policy correction for WSL Gserver."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

ROOT = Path("/etc/systemd/system")
NAME = "zz-gserver-boot-recovery.conf"
# Preserve the existing containerd policy (including the measured 5s retry
# and 300s timeout). Do not stack another containerd drop-in on top of it.
UNITS = ("containerd.service", "docker.service")
RPC = "/usr/bin/timeout 15s /usr/bin/ctr --address /run/containerd/containerd.sock version"
PLUGIN = ("/usr/bin/timeout 15s /bin/bash -o pipefail -ec "
          "\"/usr/bin/ctr --address /run/containerd/containerd.sock plugins ls | "
          "/usr/bin/grep -Ex 'io[.]containerd[.]metadata[.]v1[[:space:]]+bolt[[:space:]]+.*[[:space:]]+ok[[:space:]]*'\"")
POLICIES = {
    "docker.service": ("[Unit]\nStartLimitIntervalSec=0\n\n[Service]\n"
                       "ExecStartPre=" + RPC + "\nExecStartPre=" + PLUGIN + "\n"
                       "TimeoutStartSec=600s\n").encode(),
}
PROPERTIES = ("LoadState", "UnitFileState", "ActiveState", "User", "Restart",
              "RestartUSec", "StartLimitIntervalUSec", "TimeoutStartUSec", "ExecStartPre")


class PolicyError(RuntimeError):
    pass


def run(*args):
    proc = subprocess.run(list(args), capture_output=True, text=True, timeout=30)
    if proc.returncode:
        raise PolicyError("SYSTEMD_COMMAND_FAILED")
    return proc.stdout


def show(unit, runner=run):
    raw = runner("systemctl", "show", unit, *("-p" + key for key in PROPERTIES))
    return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)


def safe_dir(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise PolicyError("UNSAFE_SYSTEMD_DIRECTORY")


def safe_existing(path, expected):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o022 or path.read_bytes() != expected):
        raise PolicyError("EXISTING_DROPIN_CONFLICT")


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create_exclusive(path, value):
    fd, temp = tempfile.mkstemp(prefix=".gserver-boot-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o644)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, path, follow_symlinks=False)
        try:
            sync_dir(path.parent)
        except OSError:
            # Exclusive link is ours; never leave an untracked partial install.
            path.unlink()
            raise
    finally:
        os.unlink(temp)


def eligible(state):
    return (state.get("LoadState") == "loaded"
            and state.get("UnitFileState") == "enabled"
            and state.get("ActiveState") == "active"
            and state.get("User") in ("", "root"))


def effective(unit, state):
    if not eligible(state) or state.get("Restart") != "always":
        return False
    if unit == "containerd.service":
        return True  # Existing policy is preserved, not certified as cold-boot ready.
    pre = state.get("ExecStartPre", "")
    return (state.get("StartLimitIntervalUSec") in ("0", "0us", "0s")
            and state.get("TimeoutStartUSec") in ("10min", "600s")
            and RPC in pre and "plugins ls" in pre
            and "io[.]containerd[.]metadata[.]v1" in pre
            and "pipefail" in pre)


def inspect(runner=run):
    result = {}
    for unit in UNITS:
        state = show(unit, runner)
        result[unit] = {
            "eligible": eligible(state), "effective": effective(unit, state) if unit == "docker.service" else None,
            "policy_preserved": unit == "containerd.service",
            "restart": state.get("Restart"), "restart_delay": state.get("RestartUSec"),
            "start_limit": state.get("StartLimitIntervalUSec"),
            "startup_timeout": state.get("TimeoutStartUSec"),
        }
    return result


def apply(root=ROOT, runner=run):
    """Never overwrite pre-existing files, never stop/restart daemons, rollback own additions."""
    safe_dir(root)
    created = []
    directories = []
    before = {unit: show(unit, runner) for unit in UNITS}
    if not all(eligible(state) and state.get('Restart') == 'always' for state in before.values()):
        raise PolicyError("EXISTING_ACTIVE_ENABLED_ENGINE_REQUIRED")
    try:
        # Preflight all conflicts before writing any file.
        for unit, body in POLICIES.items():
            directory = root / (unit + ".d")
            if directory.exists() or directory.is_symlink():
                safe_dir(directory)
                target = directory / NAME
                if target.exists() or target.is_symlink():
                    safe_existing(target, body)
        for unit, body in POLICIES.items():
            directory = root / (unit + ".d")
            if not directory.exists():
                directory.mkdir(mode=0o755)
                directories.append(directory)
                sync_dir(root)
            safe_dir(directory)
            target = directory / NAME
            if target.exists() or target.is_symlink():
                safe_existing(target, body)
                continue
            create_exclusive(target, body)
            created.append(target)
        if created:
            runner("systemd-analyze", "verify", *POLICIES)
            runner("systemctl", "daemon-reload")
        after = {unit: show(unit, runner) for unit in UNITS}
        if not all(effective(unit, after[unit]) for unit in POLICIES):
            raise PolicyError("EFFECTIVE_POLICY_MISMATCH")
        # Neither engine's existing retry interval may be made slower.
        for unit in UNITS:
            for key in ("Restart", "RestartUSec"):
                if after[unit].get(key) != before[unit].get(key):
                    raise PolicyError("EXISTING_RETRY_POLICY_CHANGED")
        for key in ("TimeoutStartUSec", "StartLimitIntervalUSec", "ExecStartPre"):
            if after["containerd.service"].get(key) != before["containerd.service"].get(key):
                raise PolicyError("CONTAINERD_POLICY_CHANGED")
        return {"changed": len(created), "effective": True, "services_restarted": False}
    except (OSError, PolicyError, subprocess.SubprocessError):
        for target in reversed(created):
            safe_existing(target, POLICIES[target.parent.name[:-2]])
            target.unlink()
            sync_dir(target.parent)
        for directory in reversed(directories):
            try:
                directory.rmdir()
                sync_dir(root)
            except OSError:
                pass
        if created:
            runner("systemctl", "daemon-reload")
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="owner-local privileged application; otherwise audit only")
    args = parser.parse_args(argv)
    try:
        if "microsoft" not in Path("/proc/sys/kernel/osrelease").read_text().lower():
            raise PolicyError("NOT_WSL")
        if args.apply:
            if os.geteuid() != 0:
                raise PolicyError("OWNER_ROOT_AUTH_REQUIRED")
            for path in ("/usr/bin/ctr", "/usr/bin/timeout", "/bin/bash", "/usr/bin/grep"):
                if not os.access(path, os.X_OK):
                    raise PolicyError("ENGINE_PREREQUISITE_MISSING")
            result = apply()
        else:
            result = {"scope": "read_only", "units": inspect(), "services_restarted": False}
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, PolicyError, subprocess.SubprocessError) as exc:
        print(json.dumps({"effective": False, "error": str(exc) if isinstance(exc, PolicyError) else type(exc).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
