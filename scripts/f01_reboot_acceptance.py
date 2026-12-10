#!/usr/bin/env python3
"""Capture and compare read-only F01 Windows/WSL reboot evidence.

The command never reboots Windows, starts/stops a service, or changes Docker.
It writes only an owner-private evidence snapshot when ``capture`` is selected.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import audit_f01_wsl_boot
from gserverctl import prepare_storage
from f01_windows_boot_gate import evaluate as evaluate_windows
import hashlib


SCHEMA = "gserver.f01-reboot-evidence.v3"
DEFAULT_EVIDENCE = (
    Path.home() / ".local" / "state" / "gserver" / "verification" / "f01-reboot-before.json"
)
WSL_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
CORE_HEALTH_URL = "http://127.0.0.1:18765/health"
CORE_CONTAINER = "gace-gserver-gserver-1"


class EvidenceError(RuntimeError):
    """The evidence cannot support an acceptance decision."""


def _run(command: list[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


def windows_boot_id() -> str:
    native = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    command = [
        str(native) if native.is_file() else "powershell.exe",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')",
    ]
    try:
        proc = _run(command, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EvidenceError("WINDOWS_BOOT_ID_UNAVAILABLE") from exc
    value = proc.stdout.strip()
    if proc.returncode != 0 or not value:
        raise EvidenceError("WINDOWS_BOOT_ID_UNAVAILABLE")
    return value


def wsl_boot_id() -> str:
    try:
        value = WSL_BOOT_ID.read_text(encoding="ascii").strip()
    except OSError as exc:
        raise EvidenceError("WSL_BOOT_ID_UNAVAILABLE") from exc
    if not value:
        raise EvidenceError("WSL_BOOT_ID_UNAVAILABLE")
    return value


def core_container() -> dict:
    command = audit_f01_wsl_boot.docker_cmd() + [
        "inspect",
        "--format",
        "{{.Id}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
        CORE_CONTAINER,
    ]
    try:
        proc = _run(command)
    except (OSError, subprocess.TimeoutExpired):
        return {"present": False, "state": "UNAVAILABLE", "health": "UNAVAILABLE"}
    parts = proc.stdout.strip().split("|", 2)
    if proc.returncode != 0 or len(parts) != 3:
        return {"present": False, "state": "UNAVAILABLE", "health": "UNAVAILABLE"}
    return {"present": True, "id": parts[0], "state": parts[1], "health": parts[2]}


def core_health() -> dict:
    request = urllib.request.Request(CORE_HEALTH_URL, headers={"User-Agent": "gserver-f01-audit/1"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=5) as response:
            body = response.read(4096).decode("utf-8", errors="replace")
            status = response.status
    except Exception as exc:  # urllib exposes several transport exception types
        return {"reachable": False, "error": type(exc).__name__}
    try:
        value = json.loads(body)
    except ValueError:
        value = None
    valid = status == 200 and isinstance(value, dict) and value.get("status") == "ok"
    return {"reachable": valid, "http_status": status}


def core_storage_recovery() -> dict:
    """Reuse the existing authenticated Storage/SQLite read-only check."""
    try:
        proc = _run([sys.executable, "-B", str(Path(__file__).with_name("gserver_recovery_check.py"))], timeout=45)
        result = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {"verified": False}
    if not isinstance(result, dict):
        return {"verified": False}
    storage_ok = result.get("owner_storage") == "PASS"
    sqlite_ok = result.get("sqlite_quick_check") == "PASS"
    return {"verified": (proc.returncode == 0
                         and result.get("current_recovery_checks") == "PASS"
                         and storage_ok and sqlite_ok),
            "owner_storage": storage_ok, "sqlite_quick_check": sqlite_ok}


def g_drive_evidence() -> dict:
    """Read-only source, physical-volume fingerprint and actual Core bind check.
    Fingerprint remains owner-local and is never emitted in the public verdict.
    The drive letter alone is not physical-volume identity.
    """
    result = {"host_mount": False, "container_bind": False, "volume_fingerprint": None}
    try:
        prepare_storage(create=False)
        result["host_mount"] = True
        native = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        command = ("$v=@(Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='G:'\"); "
                   "if($v.Count -ne 1 -or -not $v[0].VolumeSerialNumber){exit 1}; "
                   "$v[0].VolumeSerialNumber")
        proc = _run([native, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command], timeout=12)
        serial = proc.stdout.strip()
        if proc.returncode == 0 and serial and len(serial) <= 64 and serial.isalnum():
            result["volume_fingerprint"] = hashlib.sha256(("gserver-g-volume:" + serial.upper()).encode()).hexdigest()
        docker = audit_f01_wsl_boot.docker_cmd()
        proc = _run(docker + ["inspect", "--format", "{{json .Mounts}}", CORE_CONTAINER], timeout=10)
        mounts = json.loads(proc.stdout)
        if proc.returncode or not isinstance(mounts, list):
            return result
        target = [m for m in mounts if isinstance(m, dict) and m.get("Destination") == "/mnt/g"]
        if len(target) != 1 or not all(target[0].get(key) == value for key,value in
             (("Type","bind"),("Source","/mnt/g/GserverStorage"),("RW",False))):
            return result
        # Independently validate the actual container's mount, not only its config.
        command = ("from pathlib import Path; "
                   "print('\\n'.join(l for l in Path('/proc/self/mountinfo').read_text().splitlines() "
                   "if len(l.split())>5 and l.split()[4]=='/mnt/g'))")
        proc = _run(docker + ["exec", CORE_CONTAINER, "python3", "-c", command], timeout=10)
        lines = proc.stdout.splitlines()
        if proc.returncode or len(lines) != 1:
            return result
        row = lines[0].split()
        sep = row.index("-")
        source = row[sep+2].replace(r"\134","\\").replace("\\","/").rstrip("/").casefold()
        result["container_bind"] = (row[3] == "/GserverStorage" and row[4] == "/mnt/g"
             and "ro" in row[5].split(",") and row[sep+1] in ("9p","drvfs") and source == "g:")
    except (OSError, ValueError, IndexError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return result


def terminal_evidence() -> dict:
    result = {}
    for unit in ("gserver-terminal-host.service", "gserver-terminal-cloudflared.service"):
        try:
            proc = _run(["systemctl", "--user", "is-active", unit], timeout=5)
            result[unit] = proc.returncode == 0 and proc.stdout.strip() == "active"
        except (OSError, subprocess.SubprocessError):
            result[unit] = False
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:8790/healthz", timeout=4) as response:
            result["terminal_health"] = response.status == 200
    except (OSError, ValueError):
        result["terminal_health"] = False
    return result


def container_inventory() -> dict:
    """Private, read-only inventory; never collect environment or credentials."""
    command = audit_f01_wsl_boot.docker_cmd()
    try:
        result = _run(command + ["ps", "-a", "--format", "{{.Names}}"], timeout=10)
        names = result.stdout.splitlines()
        if result.returncode or not names or len(names) != len(set(names)):
            return {}
        template = '{{.Name}}|{{.Image}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.HostConfig.RestartPolicy.Name}}'
        result = _run(command + ["inspect", "--format", template, *names], timeout=15)
        if result.returncode:
            return {}
        out = {}
        for line in result.stdout.splitlines():
            name, image, state, health, policy = line.split("|")
            name = name.removeprefix("/")
            if name in out or name not in names:
                return {}
            out[name] = {"image": image, "state": state, "health": health, "restart": policy}
        return out if set(out) == set(names) else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}


def valid_inventory(inventory) -> bool:
    return (isinstance(inventory, dict) and bool(inventory)
            and all(isinstance(name, str) and bool(name)
                    and isinstance(row, dict) and isinstance(row.get("image"), str)
                    and bool(row["image"]) and row.get("state") in
                    ("running", "exited", "created", "restarting", "paused", "dead", "removing")
                    and row.get("health") in ("none", "healthy", "unhealthy", "starting")
                    for name, row in inventory.items()))


def baseline_ready(snapshot: dict) -> bool:
    if not isinstance(snapshot, dict) or any(not isinstance(snapshot.get(key), dict)
            for key in ("core_container", "core_health", "core_storage_recovery", "wsl_audit")):
        return False
    inventory = snapshot.get("containers")
    core = snapshot.get("core_container", {})
    return (
        valid_inventory(inventory)
        and CORE_CONTAINER in inventory
        and inventory[CORE_CONTAINER].get("state") == "running"
        and core.get("present") is True and core.get("state") == "running"
        and core.get("health") == "healthy"
        and snapshot.get("core_health", {}).get("reachable") is True
        and snapshot.get("core_storage_recovery", {}).get("verified") is True
        and snapshot.get("wsl_audit", {}).get("f01_partial_wsl_layer") == "PASS"
        and all(row.get("state") in ("running", "exited", "created")
                and row.get("health") not in ("unhealthy", "starting") for row in inventory.values())
    )


def evidence_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed
    except (AttributeError, TypeError, ValueError) as exc:
        raise EvidenceError("EVIDENCE_TIMESTAMP_INVALID") from exc


def compare_inventory(before: dict, after: dict) -> dict:
    old, new = before.get("containers", {}), after.get("containers", {})
    if not valid_inventory(old) or not valid_inventory(new):
        return {"inventory_complete": False, "running_recovered": False,
                "stopped_preserved": False, "images_preserved": False,
                "healthchecks_missing": [], "all_docker_healthchecks_pass": False}
    complete = set(old) == set(new)
    running = [name for name, row in old.items() if row.get("state") == "running"]
    stopped = [name for name in old if name not in running]
    missing = sorted(name for name in running if new.get(name, {}).get("health") == "none")
    return {
        "inventory_complete": complete,
        "running_recovered": bool(running) and all(new.get(n, {}).get("state") == "running" for n in running),
        "stopped_preserved": all(new.get(n, {}).get("state") == old[n].get("state") for n in stopped),
        "images_preserved": complete and all(new[n].get("image") == old[n].get("image") for n in old),
        "healthchecks_missing": missing,
        "all_docker_healthchecks_pass": bool(running) and all(new.get(n, {}).get("health") == "healthy" for n in running),
    }


def capture_snapshot() -> dict:
    win_before, wsl_before = windows_boot_id(), wsl_boot_id()
    audit = audit_f01_wsl_boot.audit()
    container = core_container()
    health = core_health()
    storage = {"verified": False}
    if (audit["f01_partial_wsl_layer"] == "PASS"
            and container.get("state") == "running"
            and container.get("health") == "healthy"
            and health.get("reachable") is True):
        storage = core_storage_recovery()
    inventory = container_inventory()
    drive = g_drive_evidence()
    terminal = terminal_evidence()
    if win_before != windows_boot_id() or wsl_before != wsl_boot_id():
        raise EvidenceError("BOOT_CHANGED_DURING_OBSERVATION")
    return {
        "schema": SCHEMA,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "windows_boot_id": win_before,
        "wsl_boot_id": wsl_before,
        "wsl_audit": {
            "wsl_systemd_boot_configured": audit["wsl_systemd_boot_configured"],
            "docker_stack_running": audit["docker_stack_running"],
            "f01_partial_wsl_layer": audit["f01_partial_wsl_layer"],
        },
        "core_container": container,
        "core_health": health,
        "core_storage_recovery": storage,
        "containers": inventory,
        "g_drive": drive,
        "terminal": terminal,
    }


def write_private_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".f01-reboot-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if temporary.exists():
            temporary.unlink()


def load_evidence(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            raise EvidenceError("BEFORE_EVIDENCE_NOT_REGULAR")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError("BEFORE_EVIDENCE_INVALID") from exc
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise EvidenceError("BEFORE_EVIDENCE_SCHEMA_MISMATCH")
    for key in ("windows_boot_id", "wsl_boot_id", "captured_at_utc"):
        if not isinstance(payload.get(key), str) or not payload[key]:
            raise EvidenceError("BEFORE_EVIDENCE_INCOMPLETE")
    if not baseline_ready(payload):
        raise EvidenceError("BEFORE_BASELINE_NOT_READY")
    evidence_time(payload["captured_at_utc"])
    evidence_time(payload["windows_boot_id"])
    return payload


def compare(before: dict, after: dict) -> dict:
    old_boot = evidence_time(before["windows_boot_id"])
    new_boot = evidence_time(after["windows_boot_id"])
    before_time = evidence_time(before["captured_at_utc"])
    after_time = evidence_time(after["captured_at_utc"])
    chronological = old_boot <= before_time < new_boot <= after_time
    windows_changed = old_boot != new_boot
    wsl_changed = before["wsl_boot_id"] != after["wsl_boot_id"]
    stack_running = after["wsl_audit"]["f01_partial_wsl_layer"] == "PASS"
    container_ready = (
        after["core_container"].get("state") == "running"
        and after["core_container"].get("health") == "healthy"
    )
    health_ready = after["core_health"].get("reachable") is True
    baseline = baseline_ready(before)
    inventory = compare_inventory(before, after)
    partial = baseline and chronological and windows_changed and wsl_changed and stack_running and container_ready and health_ready
    storage_ready = after.get("core_storage_recovery", {}).get("verified") is True
    local_ready = partial and storage_ready and all(inventory[key] for key in (
        "inventory_complete", "running_recovered", "stopped_preserved", "images_preserved",
        "all_docker_healthchecks_pass"))
    return {
        "baseline_ready": baseline,
        "boot_chronology_valid": chronological,
        **inventory,
        "windows_boot_changed": windows_changed,
        "wsl_boot_changed": wsl_changed,
        "docker_stack_recovered": stack_running,
        "gserver_container_recovered": container_ready,
        "gserver_health_recovered": health_ready,
        "authenticated_storage_recovered": storage_ready,
        "windows_wsl_core_recovery": "PASS" if partial else "NOT_VERIFIED",
        "local_reboot_recovery": "PASS" if local_ready else "NOT_VERIFIED",
        # This WSL-side command can itself cause WSL launch. It cannot prove an
        # unattended Windows boot, external ingress or the complete service set.
        "windows_autostart_to_wsl": "NOT_VERIFIED",
        "external_service_recovery": "NOT_VERIFIED",
        "windows_reboot_recovery": "NOT_VERIFIED",
        "verify": "FAIL",
    }


def full_baseline_ready(snapshot):
    if not baseline_ready(snapshot) or snapshot.get("schema") != SCHEMA:
        return False
    drive = snapshot.get("g_drive",{})
    storage = snapshot.get("core_storage_recovery",{})
    terminal = snapshot.get("terminal",{})
    fingerprint=drive.get("volume_fingerprint")
    return (isinstance(fingerprint,str) and len(fingerprint)==64
            and all(c in "0123456789abcdef" for c in fingerprint)
            and drive.get("host_mount") is True and drive.get("container_bind") is True
            and storage.get("owner_storage") is True and storage.get("sqlite_quick_check") is True
            and all(terminal.get(k) is True for k in ("gserver-terminal-host.service",
                    "gserver-terminal-cloudflared.service","terminal_health")))


def evaluate_full(before, after, native, *, unattended_attested=False, limit_seconds=300):
    """Offline decision: all evidence must refer to a single actual Windows boot.
    No subprocess is run by this function. Never use a caller-chosen later limit
    to disguise a missed approved target; CLI fixes it at 300 seconds.
    """
    try:
        local = compare(before, after)
        windows = evaluate_windows(before["windows_boot_id"], native["before_launch"],
                                   native["first_ready"], native["independent"],
                                   unattended_attested=unattended_attested, limit_seconds=limit_seconds,
                                   confirmed_ready=native["confirmed_ready"])
        after_time = evidence_time(after["captured_at_utc"])
        boot = evidence_time(after["windows_boot_id"])
        independent = evidence_time(native["independent"]["observed_at"])
        native_same_boot = evidence_time(native["independent"]["boot_id"]) == boot
        # Independent Windows observation must precede any WSL-side capture.
        order_ok = native_same_boot and independent <= after_time
        # Conservatively prove all local functional checks within the deadline;
        # a late manual capture is NOT evidence of timely full readiness.
        deadline_ok = order_ok and 0 <= (after_time - boot).total_seconds() <= limit_seconds
        old_drive, new_drive = before.get("g_drive",{}), after.get("g_drive",{})
        fingerprint = old_drive.get("volume_fingerprint")
        g_ok = (isinstance(fingerprint,str) and len(fingerprint)==64
                and all(c in "0123456789abcdef" for c in fingerprint)
                and fingerprint == new_drive.get("volume_fingerprint")
                and all(d.get("host_mount") is True and d.get("container_bind") is True
                        for d in (old_drive,new_drive)))
        storage = after.get("core_storage_recovery",{})
        storage_ok = storage.get("owner_storage") is True
        sqlite_ok = storage.get("sqlite_quick_check") is True
        terminal_keys = ("gserver-terminal-host.service","gserver-terminal-cloudflared.service","terminal_health")
        terminal_ok = all(after.get("terminal",{}).get(k) is True for k in terminal_keys)
        # Tunnel process and local Terminal health do NOT prove external reachability.
        # The complete verdict remains fail-closed until external evidence is
        # correlated and all app-specific required probes are implemented.
        local_full = (full_baseline_ready(before) and after.get('schema') == SCHEMA
                      and local.get("local_reboot_recovery") == "PASS"
                      and windows.get("windows_native_evidence") == "PASS"
                      and order_ok and deadline_ok and g_ok and storage_ok and sqlite_ok and terminal_ok)
        return {**local, **windows, "windows_observation_precedes_local": order_ok,
                "all_local_checks_within_deadline": deadline_ok, "g_drive_identity_and_bind": g_ok,
                "authenticated_storage_recovered": storage_ok, "sqlite_integrity_recovered": sqlite_ok,
                "terminal_local_recovered": terminal_ok,
                "unattended_local_f01": "PASS" if local_full else "NOT_VERIFIED",
                "external_service_recovery": "NOT_VERIFIED",
                "windows_reboot_recovery": "NOT_VERIFIED", "verify": "FAIL"}
    except (EvidenceError, KeyError, TypeError, AttributeError, ValueError):
        return {"unattended_local_f01":"NOT_VERIFIED","windows_reboot_recovery":"NOT_VERIFIED","verify":"FAIL"}


def load_private_json(path):
    # Refuse non-regular and symbolic-link evidence; no uncontrolled huge input.
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2*1024*1024:
        raise EvidenceError("PRIVATE_EVIDENCE_INVALID")
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise EvidenceError("PRIVATE_EVIDENCE_INVALID") from exc
    if not isinstance(value, dict):
        raise EvidenceError("PRIVATE_EVIDENCE_INVALID")
    return value


def emit(payload: dict, action: str) -> int:
    print("========== GACE_RESULT_BEGIN ==========")
    print("PROJECT=Gserver")
    print(f"ACTION={action}")
    for key, value in payload.items():
        if isinstance(value, (dict, list)):
            continue
        print(f"{key.upper()}={value}")
    print("EVIDENCE_JSON=" + json.dumps(payload, separators=(",", ":"), sort_keys=True))
    print("CHANGES=PRIVATE_EVIDENCE_ONLY" if action.endswith("CAPTURE") else "CHANGES=NONE")
    print("PROJECT_END=Gserver")
    print("========== GACE_RESULT_END ==========")
    return 0 if payload.get("verify") == "PASS" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "capture-full", "compare", "capture-after", "evaluate-offline"))
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--native", type=Path)
    parser.add_argument("--attest-unattended", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "evaluate-offline":
            if not args.after or not args.native:
                raise EvidenceError("AFTER_AND_NATIVE_REQUIRED")
            return emit(evaluate_full(load_evidence(args.evidence), load_private_json(args.after),
                       load_private_json(args.native), unattended_attested=args.attest_unattended),
                       "F01_REBOOT_EVALUATE_OFFLINE")
        if args.action == "capture-after":
            if not args.after or args.after.resolve() == args.evidence.resolve() or args.after.exists():
                raise EvidenceError("NEW_AFTER_EVIDENCE_PATH_REQUIRED")
            before = load_evidence(args.evidence)
            after = capture_snapshot()
            if evidence_time(after["windows_boot_id"]) <= evidence_time(before["captured_at_utc"]):
                raise EvidenceError("AFTER_NOT_NEW_WINDOWS_BOOT")
            write_private_json(args.after, after)
            return emit({"after_captured": True, "windows_reboot_recovery": "NOT_VERIFIED", "verify": "PASS"}, "F01_REBOOT_AFTER_CAPTURE")
        if args.action in ("capture", "capture-full"):
            snapshot = capture_snapshot()
            if args.action == "capture-full" and not full_baseline_ready(snapshot):
                raise EvidenceError("FULL_BEFORE_BASELINE_NOT_READY")
            if not baseline_ready(snapshot):
                raise EvidenceError("BEFORE_BASELINE_NOT_READY")
            if evidence_time(snapshot["windows_boot_id"]) > evidence_time(snapshot["captured_at_utc"]):
                raise EvidenceError("EVIDENCE_TIMESTAMP_INVALID")
            write_private_json(args.evidence, snapshot)
            return emit(
                {
                    "evidence_path": str(args.evidence),
                    "snapshot_ready": True,
                    "windows_reboot_recovery": "NOT_VERIFIED",
                    "windows_autostart_to_wsl": "NOT_VERIFIED",
                    "verify": "PASS",
                },
                "F01_REBOOT_EVIDENCE_CAPTURE",
            )
        before = load_evidence(args.evidence)
        after = capture_snapshot()
        return emit(compare(before, after), "F01_REBOOT_RECOVERY_COMPARE")
    except EvidenceError as exc:
        return emit(
            {
                "error": str(exc),
                "windows_reboot_recovery": "NOT_VERIFIED",
                "windows_autostart_to_wsl": "NOT_VERIFIED",
                "verify": "FAIL",
            },
            "F01_REBOOT_" + args.action.upper(),
        )


if __name__ == "__main__":
    raise SystemExit(main())
