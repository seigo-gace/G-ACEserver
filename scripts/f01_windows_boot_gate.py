"""Pure F01 Windows boot gate: no WSL launch, no I/O or configuration change."""
from datetime import datetime, timezone

SCHEMA = "gserver.windows-native-observation.v1"


def stamp(value):
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    # .NET round-trip timestamps can have seven fractional digits.
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timezone missing")
    return parsed.astimezone(timezone.utc)


def evaluate(before_boot, prelaunch, first_ready, independent, *, limit_seconds=300, unattended_attested=False, confirmed_ready=None):
    """Validate independent Windows evidence, never infer other layer acceptance.

    The caller must supply actual owner-local evidence and explicit no-intervention
    attestation, not fixtures. The first
    independent observation must precede any post-boot Linux command. A pass
    here is Windows-only; authenticated Storage/SQLite and inventory are separate.
    """
    failed = {"windows_autostart_to_wsl": "NOT_VERIFIED",
              "windows_health_within_deadline": "NOT_VERIFIED",
              "windows_native_evidence": "NOT_VERIFIED"}
    try:
        records = (prelaunch, first_ready, confirmed_ready, independent)
        if unattended_attested is not True or type(limit_seconds) is not int or limit_seconds <= 0:
            return failed
        if not all(isinstance(row, dict) and row.get("schema") == SCHEMA
                   and row.get("probe_mode") == "windows_native_no_distro_launch"
                   and row.get("development_tools_present") is False for row in records):
            return failed
        boot = stamp(independent["boot_id"])
        if stamp(before_boot) >= boot or any(stamp(row["boot_id"]) != boot for row in records):
            return failed
        pre, ready, confirmed, observed = (stamp(row["observed_at"]) for row in records)
        if not boot <= pre < ready < confirmed <= observed:
            return failed
        if (prelaunch.get("phase") != "before_launch" or first_ready.get("phase") != "after_launch"
                or confirmed_ready.get("phase") != "after_launch"
                or independent.get("phase") is not None or independent is first_ready):
            return failed
        if prelaunch.get("wsl_running") is not False or prelaunch.get("health_ok") is not False:
            return failed
        if not all(row.get("wsl_running") is True and row.get("health_ok") is True
                   for row in (first_ready, confirmed_ready, independent)):
            return failed
        if independent.get("history_readable") is not True:
            return failed
        events = independent["task_events"]
        if not isinstance(events, list) or any(not isinstance(e, dict) for e in events):
            return failed
        if any(e.get("id") in (110, 101, 111, 202, 203) for e in events):
            return failed
        launches = [e for e in events if e.get("id") == 118
                    and isinstance(e.get("instance"), str) and e["instance"]
                    and boot <= stamp(e["at"]) <= pre]
        if len(launches) != 1:
            return failed
        instance = launches[0]["instance"]
        starts = []
        for code in (100, 200):
            matching = [e for e in events if e.get("id") == code and e.get("instance") == instance]
            if len(matching) != 1:
                return failed
            starts.append(stamp(matching[0]["at"]))
        if not stamp(launches[0]["at"]) <= starts[0] <= starts[1] <= pre:
            return failed
        if any(e.get("id") in (102, 201) and e.get("instance") == instance
               and stamp(e["at"]) <= confirmed for e in events):
            return failed
        elapsed = (confirmed - boot).total_seconds()
        return {"windows_autostart_to_wsl": "PASS",
                "windows_health_within_deadline": "PASS" if elapsed <= limit_seconds else "FAIL",
                "windows_native_evidence": "PASS" if elapsed <= limit_seconds else "FAIL",
                "elapsed_seconds": elapsed,
                "first_health_seconds": (ready - boot).total_seconds()}
    except (KeyError, TypeError, ValueError, OverflowError):
        return failed
