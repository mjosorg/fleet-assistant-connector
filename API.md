# Connector API

The contract between this add-on and the Fleet Assistant server. Source of truth is
`rootfs/etc/s6-overlay/scripts/webserver_handler.py`; update this file in the same commit as any
change to it. Describes version 2026.12.02.

## Access

- HTTP on port `8321`, meant to be reached only through the WireGuard tunnel. The port is not published
  on the host.
- No login. Only requests from `server.fleet_assistant_server_ip` are accepted; all others, such as
  another add-on on the same machine, get `403`.
- The API itself has no version number. The add-on version is the only version there is.

## Endpoints

| Method and path | Success response |
|---|---|
| `GET /health` | `{"status": "online"}` |
| `GET /system` | `cpu_percent`, `memory_used`, `memory_total` (MB), `disk_used`, `disk_total` (GB), `board`, `os_version`, `hostname`. Any value can be `null`. |
| `GET /apps` | `{"status", "count", "apps": [...]}`. Each app is passed through unchanged from the Supervisor's `/addons`. |
| `GET /repairs` | `{"issues": [{"title", "description", "domain", "severity", "source"}]}`. `source` is `supervisor` or `ha_core`. Dismissed issues and the Supervisor's `no_current_backup` are left out. If a source fails it is skipped and the answer is still `200`, so an empty list does not prove there are no issues. |
| `POST /backup/create` | `{"status": "success", "slug", "message"}`. Answers only when the backup is done, even though `message` says "started". After 10 minutes without an answer from the Supervisor it gives `502`; the backup may still finish. |
| `GET /backup/info/{slug}` | `{"status": "ready", "size", "name"}`, `size` in MB. `202` with `{"detail": ...}` when the Supervisor does not know the backup (yet). |
| `GET /backup/download/{slug}` | The backup as an `application/x-tar` stream. `Content-Length` is only sent when known. An unknown backup gives `502`, not `404`. |
| `DELETE /backup/delete/{slug}` | `{"status": "success", "slug", "message"}`. `404` if it does not exist. |
| `GET /updates` | `{"status", "updates": [...]}`, passed through from the Supervisor's `/available_updates`. `update_type` is `core`, `os`, `supervisor` or `addon`; an add-on's slug is the last part of `panel_path`. |
| `GET /updates/progress` | `{"in_progress": 1-100, "entity_id"}`, or `{"in_progress": null}` when nothing is installing, the state could not be read, or Home Assistant has not reported a percentage. So `null` does not prove that nothing is installing. Before 2026.12.02 the answer is always `null` on current Home Assistant versions. |
| `POST /updates/core`, `/updates/os`, `/updates/supervisor` | `{"status": "triggered", "message"}` |
| `POST /updates/addon/{slug}` | `{"status": "triggered", "message"}` |
| `POST /updates/all` | `{"status": "triggered", "queued": [...]}`. `queued` holds add-on slugs, `core`, `supervisor` and `os`, in the order they run. The connector itself is last. |

Body for `POST /backup/create`:

| Field | Type | Default |
|---|---|---|
| `name` | string, 1–100 characters | required |
| `addons` | list of add-on slugs | required |
| `folders` | list of folder names | `["ssl"]` |
| `homeassistant` | bool | `true` |
| `homeassistant_exclude_database` | bool | `false` |

Backup slugs are 8 lowercase hex characters. Add-on slugs are 1–64 of `a-z A-Z 0-9 _ -`.

## Behaviour callers must handle

- **Updates are fire-and-forget.** `triggered` does not mean the update succeeded; errors only show up
  in the add-on log. Poll `GET /updates` until the item is gone.
- **The connection can drop** during Core, OS, Supervisor and connector updates. That is expected.
- **Errors** use FastAPI's `{"detail": ...}`: `400` invalid slug, `403` wrong caller, `422` invalid
  body, `500` missing Supervisor token, `502` Supervisor error or no connection to it. Some endpoints
  answer a missing token with a plain-text `500` instead of JSON.

## Configuration options

The add-on options in `config.yaml` are also part of the contract, because the server generates them:
`log_level`, `server.host`, `server.port`, `server.publickey`, `server.tunnelip` and
`server.fleet_assistant_server_ip`. All are required except `log_level`.

Stable versions up to 2026.12.01 also require `server.installation_id`, although nothing reads it.
Keep sending it while such installations exist. From 2026.12.03 it is no longer an option, and a value
sent anyway is ignored with a warning in the Supervisor log.

## Changing the contract

Installations update at different times, so old and new connectors run side by side.

- Adding an endpoint, a response field or an optional request field is safe.
- Removing or renaming something, changing a type or meaning, or adding a required field or option is
  breaking. Add the new form first, move the server over, and remove the old form only when no
  installation needs it.
- Note every contract change in `CHANGELOG.md`.
