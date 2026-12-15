# Fleet Assistant Connector

Home Assistant add-on that connects an installation to the Fleet Assistant server over WireGuard and
exposes a small API on port 8321. Keep it lightweight and robust: it is often the only way in to the
installation.

This repository is **public**. Never commit customer names, real addresses, keys or details about the
server's internals.

## Layout

- `config.yaml`: add-on manifest, options and version
- `rootfs/etc/s6-overlay/scripts/webserver_handler.py`: the API; `helper_backup.py` and
  `helper_updates.py` call the Supervisor
- `rootfs/etc/s6-overlay/scripts/startupscript`, `startwireguard`: WireGuard setup and start
- `API.md`: the contract with the server

## Branches and versions

- Work on `dev`. `main` is what stable installations get.
- `config.yaml` differs on purpose: `slug` and `description` have a dev variant on `dev`. Do not
  overwrite them when releasing to `main`.
- A new version needs `version` in `config.yaml` and an entry in `CHANGELOG.md`.

## Rules

- The server depends on the API and the add-on options. Read `API.md` before changing
  `webserver_handler.py` or the options in `config.yaml`, and update it in the same commit.
- Changes must work with a server that has not been updated yet.
- Do not loosen the access control (tunnel address only, port not published on the host).
- A mistake in the WireGuard setup can cut off an installation. Test on the dev add-on first.
