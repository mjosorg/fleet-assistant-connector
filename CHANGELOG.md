## 2026.12.04
- `/backup/create` accepts `background: true`: it starts the backup and answers at once with a `job_id`, instead of waiting. The new `GET /backup/job/{job_id}` tells whether it is running, succeeded or failed. This removes the 10-minute limit, which large backups (e.g. with Home Assistant's database) could hit: the caller got an error while the finished backup was left behind on the installation. Without the field nothing changes.

## 2026.12.03
- When the Supervisor answers with an error, the log now shows its own message as well as the status code, e.g. `HTTP 400: System is not ready with state: setup` instead of only `HTTP 400`. This also applies to failed updates. The API's responses are unchanged.
- Removed the `server.installation_id` option from the stable add-on. Nothing has read it since 2026.07.00, and it made Home Assistant refuse a config without it. An existing value is ignored.

## 2026.12.02
- Fixed `/updates/progress` always answering `null` on current Home Assistant versions. The percentage is now read from the update entity's `update_percentage` attribute, with the number older versions put in `in_progress` as a fallback. The response format is unchanged.
- Added `API.md`, which documents the API and the add-on options the server depends on.

## 2026.12.01
- Log lines now show the date and timezone as well as the time (e.g. `2026-12-01 12:12:40 UTC+0100`, the offset from UTC), using Home Assistant's configured timezone. This applies to every log line: bashio's own lines, the startup banner, the log-level and WireGuard key lines, and the webserver's and uvicorn's logs.

## 2026.12.00
- **Security:** the API on port 8321 is no longer published on the Home Assistant host, and only answers requests from the Fleet Assistant server's tunnel address (`server.fleet_assistant_server_ip`). Before, anyone on the local network, and any other add-on, could download or delete backups and trigger updates. Other callers now get a 403, and the refusal is logged.
- The API no longer freezes while a slow request runs. Creating a backup (up to 10 minutes) used to block every other request, including `/health` and `/updates/progress`.
- `/updates/all` now runs updates in a safe order: other add-ons, then Core, then Supervisor (waiting until it is back), then OS, then this connector last. Before, an OS reboot, Supervisor restart or connector restart partway through dropped the remaining updates without an error.
- Backup downloads no longer send an empty `Content-Length` header when the Supervisor doesn't report a size.
- Removed the unused `background` field from `/backup/create` (it was accepted but never passed on to the Supervisor).
- Home Assistant's config folder is now mapped read-only with the current `homeassistant_config` mapping (mounted at `/homeassistant`) instead of the legacy read-write `config` mapping. It is only read at startup to check the reverse-proxy settings.
- Bumped the base image to `hassio-addons/base` 21.1.0 (Alpine 3.24.4, OpenSSL 3.5.9, bashio 0.20.0).
- Updated `fastapi` to 0.165.0 and `uvicorn` to 0.55.0.
- Smaller image (−13 MB): dropped the unused `coreutils` package and the duplicate `jq` (already in the base image), and `pip` is now removed after installing the Python packages.

## 2026.11.00
- Bumped the base image to `hassio-addons/base` 21.0.10 (Alpine 3.24, curl 8.23.0). It still ships s6-overlay 3.2.3.2, so the banner and log-level overrides under `/package/admin/s6-overlay-3.2.3.2/` keep applying.
- Updated Python dependencies: `requests` 2.34.2, `fastapi` 0.162.0, `uvicorn` 0.54.0, `websockets` 17.4.

## 2026.09.00
- `/repairs` now also returns HA Core repair issues (HACS restart required, integration errors, expired auth, etc.), fetched over the Core websocket API (`repairs/list_issues`) through the Supervisor proxy. Dismissed or ignored issues are skipped, and each issue has a `source` field. Supervisor and Core issues are fetched independently, so if one fails the other is still returned and the endpoint no longer returns a 502.
- `/system`: `board` now comes from `/os/info` (the top-level board field is always null on HAOS), falling back to the machine type on non-HAOS installs. `operating_system` was replaced by a plain `os_version` string.
- Added timestamps to the startup banner, the log-level message, the WireGuard public key line and uvicorn's own log output.
- Added `websockets` as a pinned dependency.
- Bumped the base image to `hassio-addons/base` 21.0.4.
- Added a `.gitignore` for Python bytecode.

## 2026.08.00
- Fixed startup INFO logs (reverse-proxy check, "Starting WireGuard...") sometimes printing even at `log_level: warning` — the `setup` service didn't declare a dependency on the base image's `base` bundle, so it could race ahead of `base-addon-log-level` and log before the configured level actually took effect.
- Trimmed the base image's startup banner: dropped the "You are running the latest version of this app." line, and replaced the generic "share this info on GitHub/forums/Discord" footer with a support-email pointer. This overrides `hassio-addons/app-base`'s own banner script by shadowing it at its exact path — version-pinned to the current base image, see the comment in that file for what to check when bumping `BUILD_FROM`.
- Removed `/repairs`' attempt to fetch HA Core's own issue registry via `core/api/repairs/issues` — that REST endpoint has never existed (the issue registry is websocket-only), so it failed with 401 on every call and logged a warning. `/repairs` now only reports Supervisor resolution-center issues, which is the data it can actually fetch, restoring the `description` field the merge had dropped.
- Fixed the "defining user bundles in /etc/s6-overlay/s6-rc.d is deprecated" warning by moving the `webserver_proxy` user-bundle membership marker to the new `/etc/s6-overlay/user-bundles.d/user/contents.d/` location.
- Added a `log_level` option (default `warning`) controlling both bashio's own logging and the webserver's — the webserver logged everything at `INFO` unconditionally before this, which is too noisy for normal operation.
- The WireGuard public key is now always logged on startup regardless of `log_level` (it moved to `info` when `log_level` was added, which would have hidden it by default — but it's needed every startup to pair with the server).
- Fixed WireGuard startup failing with "already exists" after an unclean restart, and fixed a regression where filtering `wg-quick`'s command-echo noise broke its own shutdown cleanup (it must stay the exec'd process so its cleanup traps fire).
- Reduced container log noise: `s6-rc` now only logs warnings/errors instead of every service start/stop, and `wg-quick`'s per-command `[#] ...` echo lines are filtered out.
- Enriched `/repairs` output with a human-readable `title`/`description`/`severity` per issue (Supervisor's `/resolution/info` only returns machine slugs), covering all known Supervisor resolution issue types with a safe fallback for unknown ones.
- Startup now checks whether Home Assistant trusts this add-on as a reverse proxy (reading the UI-managed `.storage/http`, or `configuration.yaml` as a fallback) and logs step-by-step setup instructions if it isn't configured.
- Overhauled logging: configured a proper formatter/level for the webserver so `INFO`-level messages are no longer silently dropped, fixed a startup message logged at the wrong severity, and added log lines for backup/update actions and Supervisor communication failures that previously failed silently.
- Pinned `requests`, `fastapi`, and `uvicorn` to compatible-release version ranges in the Dockerfile instead of installing unpinned latest.
- Removed the startup script that wrote `use_x_forwarded_for`/`trusted_proxies` into `configuration.yaml` — Home Assistant has deprecated `http:` YAML configuration in favor of the UI (Settings > System > Network > Reverse proxy). See README for manual setup steps.
- Fixed `/repairs` endpoint: it called `core/api/repairs/issues`, which was never a real Home Assistant REST endpoint (the issue registry is websocket-only). Now reads from the Supervisor's `/resolution/info` endpoint instead.
- Increased backup/update timeouts and treat Supervisor self-restart (connection drop) during a Supervisor update as expected success rather than a failure.
- Added `/system` endpoint returning host CPU, memory, disk, and OS info.
- Added fallback to `/proc/meminfo` and `/proc/loadavg` for CPU/memory reporting on HAOS 18+, where the Supervisor API no longer always returns these fields.
- Added `/repairs` endpoint (later fixed above).

## 2026.05.06
- Added Supervisor API update endpoints: `/updates`, `/updates/core`, `/updates/os`, `/updates/supervisor`, `/updates/addon/{slug}`, `/updates/all`
- Fixed critical bug where `EnvironmentError` caught all `requests` exceptions (timeouts, connection errors) before the intended handler, causing backup failures to return HTTP 500 instead of 502
- Increased backup creation timeout from 60 s to 180 s to handle slow Supervisors
- Fixed `/available_updates` response parsing — updates are nested under `data.available_updates`, not `data` directly
- Fixed addon slug extraction to use `panel_path` instead of non-existent `identifier` field
- Fixed core update type mapping (`"core"` not `"homeassistant"`)

## 2026.01.15
- Improved logging
- Improved loop handling
- Added available updates function

## 2025.10.0
- Added support for uploading backup via API instead of rsync

## 2025.08.0
- Updated build from argument to specify which version is used

## 2025.04.00
- Added webserver for request proxying.

## 2024.10.0
- Added nft package for managing network rules
- Changed wireguard PostUp and PostDown to use nftable instead of legacy iptables command.
