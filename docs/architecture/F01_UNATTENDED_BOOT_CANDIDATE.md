# F01 unattended boot candidate — not installed

Scope: Windows PC and existing Ubuntu only. No Contabo, other service,
Docker image, data, account or credential changes. No Windows restart
until the owner explicitly allows it.

The existing local WSL reboot verifier remains fail-closed. The native
Windows observer lists distributions without a Linux execution command,
checks the exact local Gserver health body and reads startup/manual task
events. The keepalive records a prelaunch observation and bounded
post-launch observations in a Windows-native, owner-private directory.
The pure gate rejects missing independent evidence, stale boot IDs,
already-running WSL, manual task launches, mismatched task instance,
development-tool presence, absent no-intervention attestation and late
health. This gate alone cannot pass overall reboot acceptance.

The installer is read-only unless explicitly invoked with Apply. It
requires the existing distribution owner, an elevated owner context,
no matching tasks or existing target folder, enabled task history,
compatible existing execution policy and a local Windows credential
prompt. No SYSTEM substitution, execution policy bypass, new AI,
second scheduler or manual task start. Successful registration must be
read back, but is not proof of operation before logon.

Before deployment, preserve local uncommitted changes and all existing
settings; inspect the actual Windows execution policy and account, and
review existing systemd drop-ins. Do not apply the old engine candidate
over an existing cold-start drop-in without a conflict audit. The
physical BoltDB stall cause, G: mount identity/late-arrival protection
and complete app-specific checks remain open. Never delete databases,
prune or migrate disks to hide the startup failure.

Rollback: disable/unregister only the newly approved task after
verifying its exact action and owner; never stop the live task or WSL
without separate approval. Retain the private evidence and scripts
until an explicit cleanup. Restore only the reviewed engine setting
diff if applied. No live restart as part of rollback without consent.

Real acceptance: preserve a healthy pre-reboot snapshot, reboot only
after explicit permission, first observe from native Windows (no
Linux command), retrieve independent task history and keepalive receipt,
compare same boot and deadline, then validate Docker, inventory,
authenticated Storage, SQLite, G: and relevant existing terminal
services separately. No source or fixture result may claim complete
Windows reboot recovery. 

## Second audit corrections
Production storage bundle opts into actual opened-directory mount-ID checking
against container mountinfo: exact read-only G: DrvFs bind and dedicated
subtree. Wrong ext4/drive/root/read-write binds fail closed for /files and
readiness. This requires a new reviewed local image/bundle; old immutable
bundles are not silently replaced. Volume-serial fingerprint in the private
reboot snapshot is a comparison signal, not a hardware-identity guarantee.
No disk, data or service changes during tests.

The keepalive records consecutive health samples and retries only its own
stalled Windows launch client if stopped status is positively confirmed;
unknown/running state must never be killed. Native evidence rejects startup
action failure or premature exit. Existing local compare remains partial.
The new offline evaluation correlates the independent native observation
with local snapshot chronology, distinct authenticated Storage and SQLite
checks, expected G: bind and volume serial fingerprint, inventory and
terminal service state. Capture-after requires a new file; offline verdict
does not launch WSL. Full local snapshot must be measured by the approved
deadline (not inferred from HTTP). External ingress remains an open gate.
No current reboot or service restart is approved.

## Engine candidate correction
The observed containerd cold-start drop-in already provides 300s; do not
stack a second containerd drop-in or change its current retry delay. The
revised owner-approved engine candidate adds only Docker's bounded actual
RPC and metadata-plugin readiness checks, plus a finite start timeout
and no premature rate cutoff. Existing retry delays and containerd
settings are verified unchanged. This affects the PC's shared local
engine, so application requires explicit owner approval and validation
against the existing workloads. The upstream v2.4.2 metadata plugin
supports io.containerd.timeout.bolt.open, default 0 (unbounded lock
wait). That does not prove lock contention caused the observed stall.
No lock-timeout, config schema, no_sync, database, or disk change is
applied on speculation. Capture a cold-start lock/I/O trace with owner
authorization before choosing that separate change.

Windows-native CollectBootEvidence now performs the independent observation before reading the unique same-boot keepalive receipt, rejects ambiguous records, and emits a bundle with two consecutive healthy samples. The offline gate measures the second sample, not a transient first HTTP response. The command must be executed from the installed Windows-native location; no WSL command is invoked. The owner-local baseline and after evidence remain separate.

The engine script --plan-bolt-timeout is a non-installing candidate generator. It validates both the original TOML semantic difference and the containerd CLI's migrated effective difference; only the proposed lock timeout (30s initial review value) and required metadata plugin may differ. Conflicts, imported config and custom daemon invocation are rejected. It uses a private temporary file, does not write /etc, and does not restart anything. A validated plan is not a measured cold-boot improvement; approval and cold-start lock/I/O observation remain mandatory.

Final self-audit: authenticated Storage and SQLite checks now continue independently even when one fails; only State is inspected from Docker, never full environment. A capture-full baseline explicitly requires healthy local Terminal, valid current G: source/bind/volume fingerprint, Storage and SQLite, in addition to existing inventory and Core checks. Partial capture remains separate and cannot be used to pass the integrated unattended gate.

## Delegated technical decision / no reboot
For the approved non-disruptive installation, task history is enabled only after the disabled owner task has registered and its contract has been checked, then read back before task enable. If registration is rolled back and no task remains, attempt to restore the original history state. No task is started manually; no shutdown, service restart or credential transfer is permitted. Owner-local Windows elevation and the actual Windows account credential are authentication, not technical decisions. 

The owner-root --apply-bolt-next-boot command now has an exact file/semantic transaction, private exclusive original backup, atomic replacement, readback, scoped automatic rollback and receipt-bound manual rollback. It refuses unsafe existing file ownership, permissions, symlinks, concurrent edits and custom daemon commands; it does not start or restart containerd. The currently running daemon is unchanged, and the next-boot runtime result remains NOT_VERIFIED. If the current config is missing or unreadable, stop that operation rather than inventing a live config.

## Password-free owner path
Gserver itself needs no new password. The regular Windows password mode remains available, but an optional S4U task registration uses the same owner and Limited run level, after standard local Windows elevation and successful temporary same-owner noninteractive capability probe. The probe has no startup trigger, reads current WSL/HTTP/G: only, cleans up its own task, and never changes logon rights. If Windows denies it, stop that route. S4U restricts Windows network and encrypted-file access; current local checks do not prove pre-login cold boot, WSL networking or tunnel recovery. Do not report final acceptance from registration or S4U probe alone. No credential reset or security policy changes.
