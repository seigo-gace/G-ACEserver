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
