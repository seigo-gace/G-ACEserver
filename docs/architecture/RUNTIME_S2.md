# S2 runtime packaging and operations

> 2026-10-30: Existing Core/Owner authentication/G: Storage ready/files are owner-verified on the PC. Earlier pending-runtime statements below describe historical packaging gates. Current independent app work uses [APPS_RUNTIME](APPS_RUNTIME.md); Core redeployment and Gateway/TGS delivery are not prerequisites. Windows reboot recovery and full F01–F08 remain open.


Owner: Codex. Existing F01–F08 / 46 tasks remain unchanged.

## Source and boundary

`app/gserver.py` derives from the existing 109-line Python standard-library prototype (SHA256 `41e0df51db854fd562f748b4f8dbcc558d0052d2d52d2957f6d3a89b9f61e15c`). The original file, configuration, data and logs were not modified. No framework or duplicate KB/TGS implementation was introduced.

Dockerfile pins the official Python linux/amd64 manifest digest. Python standard library only; no pip dependencies. The Docker build allowlist includes only the application Python modules and UI assets. Host config, credentials, private logs and data cannot enter the image through this build context.

The packaged Compose base is deliberately isolated pending ingress/credential/mount approval: no network, no published ports, no G:/F: bind mounts, no Docker socket. Nonroot, read-only rootfs, bounded tmpfs, CPU/RAM/PID limits, healthcheck, restart policy. It is an executable packaging baseline, not a completed production integration. `/health` checks process liveness only; `/ready` requires authorization and a storage mount and explicitly reports KB/TGS as not integrated. The UI reports incomplete features.

## Persistence and operation

`/var/lib/gserver` is a named Docker volume on the Docker host filesystem. Image-created ownership is UID/GID 65534. File logs rotate at 1 MiB with four backups. Docker output uses the bounded local logging driver. The existing source staging tmpfs remains ephemeral and is not used as production log persistence.

`scripts/gserverctl.py` operates only project `gace-gserver` using local immutable image IDs (`sha256:…`). It never pulls, fetches, prunes, removes volumes, or modifies other services. `activate IMAGE_ID` waits for health and records current/previous versions; a failed update attempts the previously recorded image. `start`, `stop`, `status`, `logs`, `rollback` use the stored local release record. Concurrent operations are rejected by a local lock. An existing project without a release record is not automatically adopted. Release records live outside Git in the user's state directory.

Each image also owns a content-hashed, atomically saved Compose snapshot under the local state directory. Image substitution is literal before saving, so sudo's environment filtering cannot lose `GSERVER_IMAGE`. Later repository edits do not change an installed version's configuration. Corrupted snapshots are refused. Commands explicitly target the local Unix Docker socket, bypassing neither permissions nor sudo, and cannot follow a remote Docker context. Internal test callers may select only a random `gace-gserver-test-…` project; the normal CLI remains fixed to `gace-gserver`.

Operations use existing sudo authority; credentials are never read by this script. Invoke it as the normal user after terminal sudo authentication, keeping the release ledger under that user. Do not run the Python controller through sudo. First-install failure stops the test service but retains its volume for inspection. An atomic pending journal precedes activation. State-write failure or process interruption blocks subsequent operations until `recover` restores the committed release (or stops an uncommitted first installation). Failed recovery retains the journal. No automatic deletion/adoption is implemented.

Storage now includes read-only capacity, scoped directory listing and streamed downloads; see [S3 read contract](STORAGE_S3.md). Missing mounts or stat failures return 503 rather than reporting the host root disk as G:. This is not yet a complete USB identity/ACL implementation. Protected routes use an externally provisioned bearer credential file of at least 32 bytes; no fallback password/token is generated. Credential provisioning and ingress publication remain separate protected actions. No browser persistent storage is used for the credential. Production ingress must terminate TLS and enforce request limits before any non-loopback access is considered.

## Verification and rollback

`python3 -m unittest discover -s tests -v` covers live temporary loopback HTTP, authentication failures, missing/disappearing storage, secret-safe request logging, UI assets, and lifecycle failure/rollback with a mocked Docker boundary. Those tests are not Docker runtime evidence.

`bash scripts/verify_pc_runtime.sh` runs both isolation checks in one foreground command with a single result envelope. It never installs services or schedules jobs.

The wrapper additionally writes a bounded metadata receipt at the user's local state `gserver/verification/latest.json`. It includes start/end source SHA, final phase, exit code and timestamp, with final acceptance explicitly NOT_COMPLETE. It never stores raw logs or credentials. A changed HEAD/worktree cannot report PASS. Read this receipt before requesting a repeat test; an absent receipt is not evidence of success. Existing Node, when available, runs four UI behavior tests; no Node installation is performed or required by the Python runtime.

`bash scripts/smoke_gserver_staging.sh` verifies the original source in the existing isolated staging container. `bash scripts/smoke_gserver_runtime.sh` builds the packaged image, starts an isolated dedicated project, verifies persistent logs across container recreation, stops/starts it with no external network, checks existing services, and removes only the newly created test project's containers/volume. It refuses to reuse pre-existing test containers or volumes. Build images/cache are retained; there is no prune. This test does not deploy production or prove real backup restore.

For production rollback, the controller activates the previous local image against the same volume. No data migration is currently performed. Once mutable application schemas are added, a compatible snapshot/restore gate must precede update; image rollback alone is not data rollback.

The packaged smoke now invokes `smoke_gserver_controller.py` to exercise the actual controller's activation/update/rollback/stop-start using two distinct immutable image IDs and a random disposable Compose project. The second image differs only by a fixture label. A sentinel in the isolated volume must survive all operations. This proves version selection/persistence only when actually executed; it is not an application schema migration or backup restore test. All fixture volumes are removed, while images/cache remain. Docker execution is still pending local administrator authentication.

## Remaining acceptance

- S2-01/02: actual image build and volume ownership/readback, approved Linux source/config placement, existing runtime dependency exceptions.
- S2-03: ingress and pre-existing proxy integration, owner-provided credential and permitted bind, browser E2E.
- S2-04: existing Windows startup inventory, host/WSL startup configuration approval, actual reboot proof. `restart: unless-stopped` alone does not start WSL after Windows reboot or restart an unhealthy live process.
- S2-05: real previous-version rollback and interruption recovery; current mocked failure tests do not close this gate.
- S3–S7: authorized storage file operations and drive identity, existing KB migration, actual TGS contracts, backup/restore, Bot choice, monitoring and final PC E2E.

No Contabo changes, Windows settings, existing services, original drives or secrets were modified.

### Reboot acceptance distinction (2026-12-07 proposed source correction)

The existing WSL-side `f01_reboot_acceptance.py compare` can itself launch WSL. A changed Windows/WSL boot ID, healthy Docker/Core and local HTTP establish only `WINDOWS_WSL_CORE_RECOVERY`. The existing `gserver_recovery_check.py` authenticated Storage/SQLite read-only probe must additionally pass for `LOCAL_REBOOT_RECOVERY`. Missing/failed evidence is not a local recovery pass. The WSL-side comparison intentionally leaves `WINDOWS_REBOOT_RECOVERY`, unattended Windows-to-WSL launch and external services NOT_VERIFIED, with nonzero comparison exit, until independent Windows-side and external observations exist. Snapshot capture still reports its own successful capture, not recovery. No new startup service or privileged operation is installed by this change. Existing scheduled task, systemd and container startup ownership and real reboot tests remain S2-04/S7-02.

### Pre-reboot correction: baseline, inventory and existing lifecycle safety

The v2 baseline rejects an unhealthy Core/authenticated Storage or unavailable container inventory, and preserves the previous evidence if capture fails. Compare verifies chronological Windows boot timestamps, expected running and stopped containers, image identity and health status; a missing Docker healthcheck is not a successful functional probe. These are local observations only; authenticated independent Windows launch/external functional receipts and actual data preservation are still required for full PASS. Existing Core Compose start/recover/activation paths recheck the actual G: mount and existing subtree without creating directories; this protects controller-managed starts only, not automatic Docker daemon restoration, which still needs verified Host mount ordering and correct volume identity. Existing Terminal unit source matches the prior verified runtime restart policy (always, 15 seconds, no start-rate cutoff); no privileged Host settings or Windows tasks are installed by this source change. Windows read-only task audit records trigger/logon/retry/idle/battery/time-limit metadata without printing action arguments, and does not launch WSL. No new daemon, workflow or credential.

### Native engine/Windows startup correction candidates

Observed 2026-12-07 WSL monotonic boot: first containerd start timed out at ~411s, second BoltDB open finished at ~459s; Docker started at ~411s, container load finished ~509s and BuildKit finished ~615s. The current disk is ext4 with ample space; the underlying BoltDB stall cause is not yet proven. Do not delete metadata or prune. `install_gserver_engine_recovery.py` audits by default. Owner-local explicit --apply only on existing enabled active WSL services: adds non-overwriting drop-ins with effective readback and rollback, no daemon restart, no change to existing containerd 300s timeout. Docker uses real containerd RPC before starting and bounded 15s retry without rate cutoff. Proposed Docker 600s start timeout gives margin over observed 203s initialization; it is separate from the provisional 5-minute availability target and must be confirmed by cold-boot observations. The owner must inspect existing task and distro ownership before adopting the optional Windows `windows_f01_boot_keepalive.ps1` as the existing task action. The action validates the registered owner distribution and keeps a foreground WSL process; audit-only launches nothing. No task creation or credential changes. Neither candidate is an installed or verified boot repair until owner-local application/readback and real independent reboot acceptance.

The Core controller additionally verifies the observed WSL Windows G: mount source (9p/DrvFs) rather than accepting an arbitrary Linux mount. This is drive-letter verification, not a physical-volume serial check; Docker automatic restoration still needs separate mount-identity/late-arrival protection. The local reboot verdict now also requires matching full expected container inventory, images, maintained stopped state and all expected-running Docker healthchecks. Containers without healthchecks keep local complete recovery NOT_VERIFIED. Baseline capture rejects malformed/starting/unhealthy evidence and a boot changing during observation. This does not replace app-specific functional checks, independent Windows/external evidence, or preservation checks.
