#!/usr/bin/env python3
"""Quick operational gate for the shared Gserver ServerTerminal (no secrets printed)."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
import subprocess
import stat
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("GSERVER_TERMINAL_STATE", "/home/gace/.local/state/gserver-terminal"))
PUBLIC_HEALTH = os.environ.get("GSERVER_TERMINAL_PUBLIC_HEALTH", "https://gserver-terminal.asterav8.jp/healthz")
LOCAL_HEALTH = "http://127.0.0.1:8790/healthz"
SERVICES = ("gserver-terminal-host.service", "gserver-terminal-cloudflared.service")


def shlex_quote(value):
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def run(argv, timeout=30):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def health_observation(url, *, local=False, timeout=10):
    """Observe HTTP transport/readiness without exposing body or credentials."""
    argv = ["curl", "-sS", "--max-time", str(timeout), "--max-filesize", "4096",
            "--write-out", "\\n%{http_code}"]
    if local:
        argv += ["--noproxy", "*"]
    try:
        proc = run([*argv, url], timeout=timeout + 0.2)
    except (OSError, subprocess.TimeoutExpired):
        return {"state": "UNKNOWN", "http_status": None}
    body, sep, status = proc.stdout.rpartition("\n")
    code = int(status) if sep and len(status) == 3 and status.isascii() and status.isdigit() else None
    if proc.returncode:
        return {"state": "UNKNOWN", "http_status": code if code and code <= 599 else None}
    if code != 200:
        return {"state": "UNAVAILABLE", "http_status": code}
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError):
        return {"state": "INVALID", "http_status": code}
    ready = isinstance(value, dict) and value.get("ok") is True and value.get("service") == "gserver-terminal-host"
    return {"state": "READY" if ready else "INVALID", "http_status": code}


def health(url):
    """Compatibility boolean for existing operational-check imports."""
    return health_observation(url, local=url == LOCAL_HEALTH)["state"] == "READY"


def classify_observations(services, local, public):
    host, tunnel = (services.get(unit) for unit in SERVICES)
    if host != "active" or local["state"] != "READY":
        return "HOST_NOT_READY_OWNER_CHECK_REQUIRED"
    if tunnel in ("inactive", "failed") and public["state"] != "READY":
        return "TUNNEL_INACTIVE_OWNER_START_ELIGIBILITY_REQUIRED"
    if tunnel != "active":
        return "TUNNEL_STATE_UNVERIFIED"
    if public["state"] != "READY":
        return "PUBLIC_TRANSPORT_UNVERIFIED"
    return "LOCAL_AND_PUBLIC_READY"


def observe():
    services = {}
    for unit in SERVICES:
        try:
            state = run(["systemctl", "--user", "is-active", unit]).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            state = ""
        services[unit] = state if state in ("active", "inactive", "failed", "activating", "deactivating", "reloading") else "unknown"
    local = health_observation(LOCAL_HEALTH, local=True)
    public = health_observation(PUBLIC_HEALTH)
    return {"services": services, "health_local_observation": local,
            "health_public_observation": public,
            "classification": classify_observations(services, local, public)}



class PairRecoveryError(RuntimeError):
    pass


# Exact existing writer lock; unlike routine diagnostic STATE, recovery must
# never accept a caller-selected path or create a new lock.
OWNER_WRITER_LOCK = Path("/home/gace/.local/state/gserver-terminal/writer.lock")


@contextmanager
def owner_writer_exclusion():
    """Use the same global flock as servercore_terminal_parallel_scope."""
    path = OWNER_WRITER_LOCK
    fd = None
    try:
        try:
            before = path.lstat()
            if (os.geteuid() == 0 or before.st_uid != os.geteuid()
                    or not stat.S_ISREG(before.st_mode)):
                raise PairRecoveryError("OWNER_WRITER_LOCK_UNVERIFIED")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise PairRecoveryError("OWNER_WRITER_LOCK_CHANGED")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PairRecoveryError("OWNER_WRITER_BUSY") from None
            current = path.lstat()
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise PairRecoveryError("OWNER_WRITER_LOCK_CHANGED")
        except OSError:
            raise PairRecoveryError("OWNER_WRITER_LOCK_UNAVAILABLE") from None
        yield
    finally:
        if fd is not None:
            os.close(fd)


def _restore_ready_pair(verify_source_backup, *, timeout=45):
    """Existing Owner-local recovery after verified source switch/rollback.

    The callback belongs to the existing approved maintenance caller; it must
    independently verify the exact current source, preserved rollback backup,
    and that both units are the prior intended active pair. No CLI flag or
    request-body authority is accepted. This helper only starts missing units;
    it never changes source, stops/restarts a healthy or unknown service, or
    dispatches a Gateway request.
    """
    if not callable(verify_source_backup) or verify_source_backup() is not True:
        raise PairRecoveryError("OWNER_SOURCE_BACKUP_UNVERIFIED")
    with owner_writer_exclusion():
        if verify_source_backup() is not True:
            raise PairRecoveryError("OWNER_SOURCE_BACKUP_CHANGED")
        deadline = time.monotonic() + timeout
        host, tunnel = SERVICES
        started = []

        def unit_state(unit, *, waiting=False):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PairRecoveryError("OWNER_PAIR_DEADLINE")
            try:
                state = run(["systemctl", "--user", "is-active", unit],
                            timeout=min(2, remaining)).stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                raise PairRecoveryError("OWNER_UNIT_STATE_UNVERIFIED") from None
            if state not in ("active", "inactive", "failed") and not (waiting and state == "activating"):
                raise PairRecoveryError("OWNER_UNIT_STATE_UNVERIFIED")
            return state

        def start_missing(unit):
            if verify_source_backup() is not True:
                raise PairRecoveryError("OWNER_SOURCE_BACKUP_CHANGED")
            state = unit_state(unit)
            if state == "active":
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PairRecoveryError("OWNER_PAIR_DEADLINE")
            try:
                proc = run(["systemctl", "--user", "start", unit],
                           timeout=min(15, remaining))
            except (OSError, subprocess.TimeoutExpired):
                raise PairRecoveryError("OWNER_UNIT_START_OUTCOME_UNKNOWN") from None
            if proc.returncode:
                raise PairRecoveryError("OWNER_UNIT_START_FAILED")
            started.append(unit)

        def checked_health(url, *, local=False):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PairRecoveryError("OWNER_PAIR_DEADLINE")
            return health_observation(url, local=local, timeout=min(10, remaining))

        def wait_ready(unit, url, *, local):
            while time.monotonic() < deadline:
                if (unit_state(unit, waiting=True) == "active"
                        and checked_health(url, local=local)["state"] == "READY"):
                    return True
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(1, remaining))
            return False

        try:
            hstate, tstate = unit_state(host), unit_state(tunnel)
            if hstate != "active" and tstate == "active":
                raise PairRecoveryError("OWNER_PAIR_DEPENDENCY_UNVERIFIED")
            start_missing(host)
            if not wait_ready(host, LOCAL_HEALTH, local=True):
                raise PairRecoveryError("OWNER_LOCAL_HEALTH_UNVERIFIED")
            # The tunnel Requires the Host. A successful host start alone
            # does not restore a tunnel stopped by an explicit rollback.
            if unit_state(tunnel) == "active":
                if checked_health(PUBLIC_HEALTH)["state"] != "READY":
                    raise PairRecoveryError("OWNER_PUBLIC_HEALTH_UNVERIFIED")
            else:
                start_missing(tunnel)
                if not wait_ready(tunnel, PUBLIC_HEALTH, local=False):
                    raise PairRecoveryError("OWNER_PUBLIC_HEALTH_UNVERIFIED")
            if verify_source_backup() is not True:
                raise PairRecoveryError("OWNER_SOURCE_BACKUP_CHANGED")
            if (unit_state(host) != "active" or unit_state(tunnel) != "active"
                    or checked_health(LOCAL_HEALTH, local=True)["state"] != "READY"
                    or checked_health(PUBLIC_HEALTH)["state"] != "READY"):
                raise PairRecoveryError("OWNER_PAIR_READBACK_UNVERIFIED")
        except PairRecoveryError as exc:
            # Never blindly undo a healthy local unit or stop a publisher
            # that may be recovering a durable result. Caller retains source
            # backup and receives explicit partial restoration, not success.
            return {"state": "PAIR_RESTORE_UNVERIFIED", "failure": str(exc),
                    "started_units": started, "source_mutation": False,
                    "gateway_dispatch": False}
        return {"state": "PAIR_LOCAL_PUBLIC_READY", "started_units": started,
                "source_mutation": False, "gateway_dispatch": False,
                "result_publication": "NOT_VERIFIED"}

def gateway_roundtrip():
    env_file = Path("/home/gace/.config/gserver-terminal-host/env")
    if not env_file.is_file():
        return "SKIP", "env missing"
    server_core = Path("/home/gace/server-core")
    send = server_core / "scripts/servercore_bounded_host_gateway_send.py"
    if not send.is_file():
        return "SKIP", "server-core send script missing"
    sc_sha = run(["git", "-C", str(server_core), "rev-parse", "HEAD"]).stdout.strip()
    gs_sha = run(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).stdout.strip()
    if len(sc_sha) != 40 or len(gs_sha) != 40:
        return "FAIL", "git head unavailable"
    cmd = "printf GSERVER_OPERATIONAL_GATEWAY_OK\\n"
    shell = (
        f"set -a && source {shlex_quote(env_file)} && set +a && "
        f"python3 {shlex_quote(send)} --command-id host.command "
        f"--expected-sha {sc_sha} --repository seigo-gace/G-ACEserver "
        f"--repo-sha {gs_sha} --host-target gserver "
        f"--host-command {shlex_quote(cmd)}"
    )
    proc = run(["bash", "-lc", shell], timeout=90)
    if proc.returncode:
        return "FAIL", (proc.stderr or proc.stdout or "gateway send failed").strip()[:120]
    tail = [ln for ln in (proc.stdout or "").splitlines() if ln.startswith("{")]
    try:
        rid = json.loads(tail[-1]).get("request_id")
    except (IndexError, json.JSONDecodeError):
        return "FAIL", "no request_id"
    if not isinstance(rid, str):
        return "FAIL", "request_id missing"
    result_path = STATE / "results" / f"{rid}.json"
    for _ in range(30):
        if result_path.is_file():
            record = json.loads(result_path.read_text(encoding="utf-8"))
            result = record.get("result") or {}
            if result.get("state") == "PASS" and result.get("exit_code") == 0:
                return "PASS", rid
            if record.get("state") == "COMPLETED":
                return "FAIL", f"{rid} exit={result.get('exit_code')}"
        time.sleep(1)
    return "FAIL", f"{rid} timeout"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-only", action="store_true",
                        help="Observe only; never dispatch a Gateway request.")
    args = parser.parse_args(argv)
    report = observe()
    report["service_observations"] = report["services"]
    report["services"] = {unit: state == "active" for unit, state in report["service_observations"].items()}
    report["health_local"] = report["health_local_observation"]["state"] == "READY"
    report["health_public"] = report["health_public_observation"]["state"] == "READY"
    ok = report["classification"] == "LOCAL_AND_PUBLIC_READY"
    report["gateway"] = "SKIP"
    if args.read_only:
        # Local/public readiness is not end-to-end execution or result publication.
        print("GSERVER_TERMINAL_READ_ONLY=" + ("READY" if ok else "NOT_READY"))
    elif ok:
        gw_state, gw_detail = gateway_roundtrip()
        report["gateway"] = gw_state
        report["gateway_detail"] = gw_detail
        ok = gw_state == "PASS"
        print("GSERVER_TERMINAL_OPERATIONAL=" + ("PASS" if ok else "FAIL"))
    else:
        print("GSERVER_TERMINAL_OPERATIONAL=FAIL")
    print(json.dumps(report, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
