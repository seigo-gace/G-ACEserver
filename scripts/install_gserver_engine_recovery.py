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
import copy
import re
import tomllib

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



BOLT_TIMEOUT_KEY = "io.containerd.timeout.bolt.open"
BOLT_PLUGIN = "io.containerd.metadata.v1.bolt"
CONFIG = Path("/etc/containerd/config.toml")


def bolt_candidate(original, seconds=30):
    """Produce a minimal text diff, not an install. Reject ambiguous TOML."""
    if type(seconds) is not int or not 10 <= seconds <= 60:
        raise PolicyError("BOLT_TIMEOUT_OUTSIDE_REVIEW_RANGE")
    try:
        before = tomllib.loads(original)
    except (ValueError, TypeError) as exc:
        raise PolicyError("CONFIG_PARSE_FAILED") from exc
    if before.get("imports"):
        raise PolicyError("IMPORTED_CONFIG_REVIEW_REQUIRED")
    required = before.get("required_plugins", [])
    timeouts = before.get("timeouts", {})
    if (not isinstance(required, list) or any(not isinstance(v,str) for v in required)
            or not isinstance(timeouts,dict)):
        raise PolicyError("CONFIG_SHAPE_UNSUPPORTED")
    current = timeouts.get(BOLT_TIMEOUT_KEY)
    if current not in (None,"0s","0","0ms",f"{seconds}s"):
        raise PolicyError("EXISTING_BOLT_TIMEOUT_REVIEW_REQUIRED")
    expected = copy.deepcopy(before)
    required_new = list(required)
    if BOLT_PLUGIN not in required_new:
        required_new.append(BOLT_PLUGIN)
    expected["required_plugins"] = required_new
    expected.setdefault("timeouts",{})[BOLT_TIMEOUT_KEY] = f"{seconds}s"
    if expected == before:
        return original
    result = original
    # Only modify a canonical single-line root key. For absent keys insert
    # before any table; the semantic comparison below rejects ambiguous edits.
    if required != required_new:
        line = "required_plugins = " + json.dumps(required_new)
        if "required_plugins" in before:
            pattern = r"(?m)^[ \t]*required_plugins[ \t]*=[ \t]*\[[^\r\n]*\][ \t]*(?:#[^\r\n]*)?$"
            result, n = re.subn(pattern, lambda _:line, result)
            if n != 1:
                raise PolicyError("REQUIRED_PLUGIN_FORMAT_REVIEW_REQUIRED")
        else:
            first_table = re.search(r"(?m)^[ \t]*\[", result)
            position = first_table.start() if first_table else len(result)
            prefix = result[:position]
            result = prefix + ("" if not prefix or prefix.endswith("\n") else "\n") + line + "\n" + result[position:]
    if current != f"{seconds}s":
        line = json.dumps(BOLT_TIMEOUT_KEY) + " = " + json.dumps(f"{seconds}s")
        if current is not None:
            pattern = r'(?m)^[ \t]*["\']io\.containerd\.timeout\.bolt\.open["\'][ \t]*=[^\r\n]+$'
            result,n = re.subn(pattern,lambda _:line,result)
            if n != 1:
                raise PolicyError("BOLT_TIMEOUT_FORMAT_REVIEW_REQUIRED")
        elif "timeouts" in before:
            matches = list(re.finditer(r"(?m)^[ \t]*\[timeouts\][ \t]*(?:#[^\r\n]*)?(?:\r?\n|$)",result))
            if len(matches) != 1:
                raise PolicyError("TIMEOUT_TABLE_FORMAT_REVIEW_REQUIRED")
            position = matches[0].end()
            result = result[:position] + ("" if result[:position].endswith("\n") else "\n") + line + "\n" + result[position:]
        else:
            result = result.rstrip("\n") + "\n\n[timeouts]\n" + line + "\n"
    try:
        if tomllib.loads(result) != expected:
            raise PolicyError("UNEXPECTED_CONFIG_SEMANTIC_CHANGE")
    except ValueError as exc:
        raise PolicyError("CANDIDATE_PARSE_FAILED") from exc
    return result


def validate_effective_bolt_diff(before, after, seconds=30):
    """Compare containerd's own migrated/effective config, not just TOML text."""
    try:
        expected = copy.deepcopy(tomllib.loads(before))
        actual = tomllib.loads(after)
        required = expected.setdefault("required_plugins",[])
        if BOLT_PLUGIN not in required:
            required.append(BOLT_PLUGIN)
        expected.setdefault("timeouts",{})[BOLT_TIMEOUT_KEY] = f"{seconds}s"
        if expected != actual:
            raise PolicyError("EFFECTIVE_CONFIG_CHANGED_BEYOND_TWO_KEYS")
    except (ValueError,TypeError,AttributeError) as exc:
        raise PolicyError("EFFECTIVE_CONFIG_INVALID") from exc
    return True


def plan_bolt_timeout(path=CONFIG, seconds=30):
    """No live config write, no daemon start, no db open. Temporary candidate only."""
    if path.is_symlink():
        raise PolicyError("CONFIG_SYMLINK_REVIEW_REQUIRED")
    if path.exists():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1024*1024:
            raise PolicyError("CONFIG_NOT_SAFE_REGULAR_FILE")
        original = path.read_text()
    else:
        original = ""
    # A custom daemon command may not actually use the default path.
    unit = run("systemctl","show","containerd.service","-p","ExecStart","--value")
    if "argv[]=/usr/bin/containerd ;" not in unit:
        raise PolicyError("CUSTOM_CONTAINERD_EXECSTART_REVIEW_REQUIRED")
    candidate = bolt_candidate(original,seconds)
    with tempfile.TemporaryDirectory(prefix="gserver-bolt-plan-") as tmp:
        target = Path(tmp)/"config.toml"
        target.write_text(candidate)
        os.chmod(target,0o600)
        before = run("/usr/bin/containerd","config","dump")
        after = run("/usr/bin/containerd","--config",str(target),"config","dump")
        validate_effective_bolt_diff(before,after,seconds)
    return {"candidate_validated":True,"proposed_bolt_lock_timeout_seconds":seconds,
            "required_metadata_plugin":True,"effective_diff_only_two_keys":True,
            "live_config_changed":False,"services_restarted":False,
            "cold_boot_cause_proven":False,"runtime_acceptance":"NOT_VERIFIED"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="owner-local privileged application; otherwise audit only")
    mode.add_argument("--plan-bolt-timeout", action="store_true", help="validate temporary config candidate only, never install")
    parser.add_argument("--bolt-timeout-seconds", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        if "microsoft" not in Path("/proc/sys/kernel/osrelease").read_text().lower():
            raise PolicyError("NOT_WSL")
        if args.plan_bolt_timeout:
            result = plan_bolt_timeout(seconds=args.bolt_timeout_seconds)
        elif args.apply:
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
