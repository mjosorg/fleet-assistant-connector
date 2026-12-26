import os
import re
import copy
import json
import asyncio
import logging
import ipaddress
import requests
import websockets
from fastapi import FastAPI, HTTPException, BackgroundTasks, Request
from fastapi.responses import JSONResponse, StreamingResponse
from typing import List, Optional
from pydantic import BaseModel, Field
import uvicorn
import uvicorn.config

from helper_backup import (
    create_partial_backup_supervisor,
    start_partial_backup_supervisor,
    get_job,
    get_job_errors,
    get_backup_stream,
    delete_backup_from_supervisor,
    get_installed_addons,
    get_backup_info
)
from helper_updates import (
    get_available_updates,
    update_core,
    update_os,
    update_supervisor,
    update_addon,
    get_self_slug,
    wait_for_supervisor,
)

# Maps the add-on's `log_level` option (bashio's convention) to Python's levels.
_LOG_LEVELS = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "notice": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "fatal": logging.CRITICAL,
}
# Same date/time/timezone format as the shell scripts' log lines (LOG_TIMESTAMP in the Dockerfile).
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S UTC%z"

_log_level = _LOG_LEVELS.get(os.environ.get("LOG_LEVEL", "warning").lower(), logging.WARNING)

logging.basicConfig(
    level=_log_level,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    datefmt=LOG_DATEFMT,
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Fleet Assistant Supervisor Proxy")


# --- Access control ---
# The API can download and delete backups and trigger updates, and has no login
# of its own. Only the Fleet Assistant server may call it, and it always comes in
# over the WireGuard tunnel from its tunnel address (WireGuard's AllowedIPs only
# lets that one source address through). Anything else — another add-on on the
# Supervisor network, for example — gets a 403.
def _parse_ip(value: str):
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


_FLEET_SERVER_IP = _parse_ip(os.environ.get("FLEET_SERVER_IP", ""))
if _FLEET_SERVER_IP is None:
    logger.error(
        "server.fleet_assistant_server_ip is not a valid IP address (%r) — all API requests will be refused",
        os.environ.get("FLEET_SERVER_IP", ""),
    )


@app.middleware("http")
async def only_allow_fleet_server(request: Request, call_next):
    client_ip = _parse_ip(request.client.host) if request.client else None
    if _FLEET_SERVER_IP is None or client_ip != _FLEET_SERVER_IP:
        logger.warning(
            "Refused %s %s from %s (only %s is allowed)",
            request.method, request.url.path, client_ip, _FLEET_SERVER_IP,
        )
        return JSONResponse(status_code=403, content={"detail": "Forbidden"})
    return await call_next(request)


# --- Supervisor errors ---
def _supervisor_error(e: requests.HTTPError) -> str:
    """Status code plus the Supervisor's own error message, for the log.

    The Supervisor answers errors with {"result": "error", "message": ...};
    the status code alone (often a bare 400) does not say what went wrong.
    """
    response = e.response
    if response is None:
        return str(e)
    try:
        message = response.json().get("message")
    except ValueError:
        message = None
    if not message:
        message = (response.text or "").strip()
    message = " ".join(str(message).split())[:300]
    return f"{response.status_code}: {message}" if message else str(response.status_code)


# --- Supervisor resolution-center issue enrichment ---
# The Supervisor's /resolution/info only gives back machine slugs (type, context,
# reference) — no severity or human-readable text. This maps each known issue
# type (see home-assistant/supervisor supervisor/resolution/const.py) to a
# title/description/severity so API consumers don't need Supervisor-specific knowledge.
ISSUE_TYPE_INFO = {
    "app_port_conflict": ("Port conflict", "An add-on's configured port conflicts with another add-on or Home Assistant Core.", "warning"),
    "boot_fail": ("Boot failure", "The system failed to boot correctly.", "critical"),
    "corrupt_docker": ("Corrupt Docker installation", "The Docker installation is corrupt and needs to be repaired.", "critical"),
    "corrupt_repository": ("Corrupt add-on repository", "An add-on repository is corrupt and could not be loaded.", "warning"),
    "corrupt_filesystem": ("Corrupt filesystem", "A filesystem on this system is corrupt.", "critical"),
    "deprecated_app": ("Deprecated add-on", "An installed add-on is deprecated and should be removed or replaced.", "warning"),
    "deprecated_arch_app": ("Unsupported add-on architecture", "An installed add-on no longer supports this system's architecture.", "warning"),
    "detached_app_missing": ("Add-on repository missing", "An installed add-on's repository is no longer available.", "warning"),
    "detached_app_removed": ("Add-on removed from repository", "An installed add-on was removed from its repository.", "warning"),
    "device_access_missing": ("Device access missing", "An add-on is missing access to a required device.", "error"),
    "disabled_data_disk": ("Data disk disabled", "The external data disk is disabled.", "error"),
    "disk_lifetime": ("Disk nearing end of life", "The system disk is reporting it is nearing the end of its lifetime.", "warning"),
    "dns_loop": ("DNS loop detected", "A DNS loop was detected, which can cause connectivity issues.", "warning"),
    "duplicate_os_installation": ("Duplicate OS installation detected", "Another Home Assistant OS installation was detected on this system.", "warning"),
    "dns_server_failed": ("DNS server failed", "The internal DNS server failed to start or is not responding.", "error"),
    "dns_server_ipv6_error": ("DNS server IPv6 error", "The internal DNS server had an IPv6-related error.", "warning"),
    "docker_config": ("Docker configuration issue", "The Docker daemon configuration is not set up as expected.", "warning"),
    "docker_ratelimit": ("Docker Hub rate limit", "Docker Hub's pull rate limit was hit, which can block updates.", "warning"),
    "fatal_error": ("Fatal error", "A fatal error occurred that needs manual attention.", "critical"),
    "free_space": ("Low disk space", "The system is running low on free disk space.", "error"),
    "ipv4_connection_problem": ("IPv4 connectivity problem", "The system cannot reach the internet over IPv4.", "warning"),
    "missing_image": ("Missing container image", "A required container image is missing.", "error"),
    "mount_failed": ("Mount failed", "A configured network/disk mount failed.", "error"),
    "multiple_data_disks": ("Multiple data disks detected", "More than one external data disk was detected.", "warning"),
    "no_current_backup": ("No recent backup", "There is no recent backup of this installation.", "warning"),
    "ntp_sync_failed": ("Time sync failed", "The system clock could not be synchronized over NTP.", "warning"),
    "pwned": ("Compromised add-on/version", "An installed add-on or version was flagged as compromised.", "critical"),
    "reboot_required": ("Restart required", "Home Assistant needs to be restarted for a recent change to take effect.", "warning"),
    "rpi_firmware_update_blocked": ("Raspberry Pi firmware update blocked", "A Raspberry Pi firmware update is blocked.", "warning"),
    "security": ("Security issue", "A security issue was detected on this system.", "critical"),
    "systemd_unit_failed": ("System service failed", "A system service (systemd unit) failed to start.", "error"),
    "update_failed": ("Update failed", "A recent update failed to install.", "error"),
    "update_rollback": ("Update rolled back", "A recent update failed and was automatically rolled back.", "error"),
}

CONTEXT_LABELS = {
    "addon": "Add-on",
    "core": "Core",
    "dns_server": "DNS",
    "mount": "Mount",
    "os": "OS",
    "plugin": "Plugin",
    "supervisor": "Supervisor",
    "store": "Store",
    "system": "System",
}


def _describe_issue(issue: dict) -> dict:
    """Adds a human-readable title/description/severity to a raw Supervisor resolution issue."""
    issue_type = issue.get("type") or ""
    title, description, severity = ISSUE_TYPE_INFO.get(
        issue_type,
        (issue_type.replace("_", " ").capitalize() or "Unknown issue", "No further details are available for this issue type.", "warning"),
    )
    reference = issue.get("reference")
    if reference:
        description = f"{description} ({reference})"
    context = issue.get("context") or ""
    return {
        **issue,
        "title": title,
        "description": description,
        "severity": severity,
        "context_label": CONTEXT_LABELS.get(context, context),
    }


# --- Slug validation ---
SLUG_PATTERN = re.compile(r'^[a-f0-9]{8}$')
JOB_ID_PATTERN = re.compile(r'^[a-f0-9]{32}$')
ADDON_SLUG_PATTERN = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')

def validate_slug(slug: str) -> str:
    if not SLUG_PATTERN.match(slug):
        raise HTTPException(status_code=400, detail="Invalid backup slug format")
    return slug

def validate_job_id(job_id: str) -> str:
    if not JOB_ID_PATTERN.match(job_id):
        raise HTTPException(status_code=400, detail="Invalid job id format")
    return job_id

def validate_addon_slug(slug: str) -> str:
    if not ADDON_SLUG_PATTERN.match(slug):
        raise HTTPException(status_code=400, detail="Invalid addon slug format")
    return slug

# --- Models ---
class BackupRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    addons: List[str]
    folders: Optional[List[str]] = None
    homeassistant: Optional[bool] = True
    homeassistant_exclude_database: Optional[bool] = False
    background: Optional[bool] = False

# --- Routes ---

@app.get("/health")
async def health_check():
    return {"status": "online"}


def _proc_memory() -> tuple:
    """Read memory used/total (MB) from /proc/meminfo."""
    try:
        fields = {}
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, val = line.partition(":")
                fields[key.strip()] = int(val.strip().split()[0])  # kB
        total_mb = fields["MemTotal"] // 1024
        used_mb = (fields["MemTotal"] - fields["MemAvailable"]) // 1024
        return used_mb, total_mb
    except Exception:
        return None, None


def _proc_cpu_percent() -> float | None:
    """Estimate CPU usage (%) from 1-minute load average vs CPU count."""
    try:
        with open("/proc/loadavg") as f:
            load = float(f.read().split()[0])
        cpu_count = os.cpu_count() or 1
        return round(min(load / cpu_count * 100, 100.0), 1)
    except Exception:
        return None


@app.get("/system")
def system_health():
    """Returns host system metrics: CPU, memory, disk, OS info."""
    from helper_backup import SUPERVISOR_BASE_URL, _auth_headers
    try:
        response = requests.get(
            f"{SUPERVISOR_BASE_URL}/host/info",
            headers=_auth_headers(),
            timeout=10,
        )
        response.raise_for_status()
        d = response.json().get("data", {})
    except requests.HTTPError as e:
        logger.error("Failed to fetch host info from Supervisor: HTTP %s", _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {e.response.status_code}")
    except requests.RequestException as e:
        logger.error("Failed to reach Supervisor for host info: %s", e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")

    # cpu_percent and memory fields are optional in the Supervisor API (absent on HAOS 18+)
    # fall back to reading host procfs which is accessible from inside the addon container
    cpu_percent = d.get("cpu_percent")
    memory_used = d.get("memory_used")
    memory_total = d.get("memory_total")

    if cpu_percent is None:
        cpu_percent = _proc_cpu_percent()

    if memory_used is None or memory_total is None:
        memory_used, memory_total = _proc_memory()

    # /host/info's own "operating_system" field is just a display string (e.g.
    # "Home Assistant OS") and has no "board"/"version" — those live on /os/info,
    # which is HAOS-only and absent (or empty) on Supervised/generic installs.
    board = None
    os_version = None
    try:
        os_response = requests.get(
            f"{SUPERVISOR_BASE_URL}/os/info",
            headers=_auth_headers(),
            timeout=10,
        )
        os_response.raise_for_status()
        os_data = os_response.json().get("data", {})
        board = os_data.get("board")
        os_version = os_data.get("version")
    except requests.RequestException as e:
        logger.warning("Failed to fetch OS info from Supervisor: %s", e)

    return {
        "cpu_percent": cpu_percent,
        "memory_used": memory_used,
        "memory_total": memory_total,
        "disk_used": d.get("disk_used"),
        "disk_total": d.get("disk_total"),
        "board": board or d.get("machine"),
        "os_version": os_version,
        "hostname": d.get("hostname"),
    }


@app.get("/apps")
def fetch_addons():
    """Returns the list of installed Home Assistant add-ons."""
    try:
        apps = get_installed_addons()
        return {
            "status": "success",
            "count": len(apps),
            "apps": apps
        }
    except requests.HTTPError as e:
        logger.error("Failed to fetch add-on list from Supervisor: HTTP %s", _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {e.response.status_code}")
    except requests.RequestException as e:
        logger.error("Failed to reach Supervisor for add-on list: %s", e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")
    except EnvironmentError as e:
        logger.error("Cannot fetch add-on list: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/backup/create")
def create_partial_backup(request: BackupRequest):
    """Makes a partial backup via the Supervisor.

    Waits until it is done, or with `background` only starts it: the caller
    then follows it with /backup/job/{job_id}.
    """
    try:
        if request.background:
            return _start_background_backup(request)
        backup_slug = create_partial_backup_supervisor(
            name=request.name,
            selected_slugs=request.addons,
            folders=request.folders,
            include_ha=request.homeassistant,
            exclude_database=request.homeassistant_exclude_database,
        )
        logger.info("Partial backup '%s' created (slug=%s)", request.name, backup_slug)
        return {
            "status": "success",
            "slug": backup_slug,
            "message": f"Partial backup '{request.name}' started"
        }
    except requests.HTTPError as e:
        logger.error("Backup '%s' failed: Supervisor API error %s", request.name, _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {e.response.status_code}")
    except requests.RequestException as e:
        logger.error("Backup '%s' failed: Supervisor connection error: %s", request.name, e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")
    except ValueError as e:
        logger.error("Backup '%s' failed: %s", request.name, e)
        raise HTTPException(status_code=502, detail=str(e))
    except EnvironmentError as e:
        logger.error("Backup '%s' failed: %s", request.name, e)
        raise HTTPException(status_code=500, detail=str(e))


def _start_background_backup(request: BackupRequest) -> dict:
    job_id = start_partial_backup_supervisor(
        name=request.name,
        selected_slugs=request.addons,
        folders=request.folders,
        include_ha=request.homeassistant,
        exclude_database=request.homeassistant_exclude_database,
    )
    # The job already knows the slug. It's only a convenience here (so the caller
    # can find the backup even if the job is lost), so never fail the start on it.
    slug = None
    try:
        slug = (get_job(job_id) or {}).get("reference")
    except (requests.RequestException, ValueError) as e:
        logger.warning("Could not look up the slug for backup job %s: %s", job_id, e)
    logger.info("Partial backup '%s' started in the background (job=%s, slug=%s)", request.name, job_id, slug)
    return {
        "status": "started",
        "job_id": job_id,
        "slug": slug,
        "message": f"Partial backup '{request.name}' started",
    }


@app.get("/backup/job/{job_id}")
def backup_job_endpoint(job_id: str):
    """Returns how a backup started with `background` is doing: running, success or failed."""
    validate_job_id(job_id)
    try:
        job = get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Backup job {job_id} not found")
        slug = job.get("reference")
        if not job.get("done"):
            return {"status": "running", "slug": slug, "errors": []}
        # A single add-on or folder can fail without the backup being discarded,
        # so errors alone don't mean failure; whether the backup exists does.
        errors = get_job_errors(job)
        if slug and get_backup_info(slug):
            return {"status": "success", "slug": slug, "errors": errors}
    except requests.HTTPError as e:
        logger.error("Failed to follow backup job '%s': Supervisor API error %s", job_id, _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {e.response.status_code}")
    except requests.RequestException as e:
        logger.error("Failed to follow backup job '%s': %s", job_id, e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")
    logger.error("Backup job '%s' failed: %s", job_id, "; ".join(errors) or "no reason given")
    return {"status": "failed", "slug": slug, "errors": errors}


@app.get("/backup/info/{slug}")
def backup_info_endpoint(slug: str):
    """Returns metadata for a specific backup. Returns 202 if not ready yet."""
    validate_slug(slug)
    try:
        info = get_backup_info(slug)
    except requests.HTTPError as e:
        logger.error("Failed to fetch backup info for '%s': Supervisor API error %s", slug, _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {e.response.status_code}")
    except requests.RequestException as e:
        logger.error("Failed to fetch backup info for '%s': %s", slug, e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")
    if not info:
        raise HTTPException(status_code=202, detail="Backup not ready yet, try again shortly")
    return {
        "status": "ready",
        "size": info.get("size"),
        "name": info.get("name")
    }


@app.get("/backup/download/{slug}")
def download_backup_endpoint(slug: str, background_tasks: BackgroundTasks):
    """Streams a backup file directly from the Supervisor."""
    validate_slug(slug)
    try:
        supervisor_response = get_backup_stream(slug)
        background_tasks.add_task(supervisor_response.close)

        headers = {"Content-Disposition": f"attachment; filename=backup_{slug}.tar"}
        # Only pass the size on when the Supervisor sent one — an empty
        # Content-Length header is invalid HTTP.
        content_length = supervisor_response.headers.get("Content-Length")
        if content_length:
            headers["Content-Length"] = content_length

        return StreamingResponse(
            supervisor_response.iter_content(chunk_size=8192),
            media_type="application/x-tar",
            headers=headers,
        )
    except requests.HTTPError as e:
        logger.error("Failed to download backup '%s': Supervisor API error %s", slug, _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {e.response.status_code}")
    except requests.RequestException as e:
        logger.error("Failed to download backup '%s': %s", slug, e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")


@app.delete("/backup/delete/{slug}")
def delete_backup_endpoint(slug: str):
    """Permanently deletes a backup from Home Assistant."""
    validate_slug(slug)
    try:
        delete_backup_from_supervisor(slug)
        logger.info("Backup '%s' deleted", slug)
        return {
            "status": "success",
            "slug": slug,
            "message": "Backup successfully removed from storage."
        }
    except requests.HTTPError as e:
        status_code = e.response.status_code
        if status_code == 404:
            raise HTTPException(status_code=404, detail=f"Backup {slug} not found")
        logger.error("Failed to delete backup '%s': Supervisor API error %s", slug, _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {status_code}")
    except requests.RequestException as e:
        logger.error("Failed to delete backup '%s': %s", slug, e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")


async def _fetch_core_repair_issues() -> list:
    """Fetches active repair issues from HA Core's issue registry.

    Core has no REST endpoint for this (only the `repairs/list_issues`
    websocket command), so this speaks the websocket API directly through the
    Supervisor's proxy at ws://supervisor/core/websocket. Requires
    `homeassistant_api: true` in config.yaml.
    """
    from helper_backup import _get_token

    async with websockets.connect(
        "ws://supervisor/core/websocket", open_timeout=10, close_timeout=5
    ) as ws:
        hello = json.loads(await ws.recv())
        if hello.get("type") != "auth_required":
            raise RuntimeError(f"Unexpected handshake message: {hello}")

        await ws.send(json.dumps({"type": "auth", "access_token": _get_token()}))
        auth_result = json.loads(await ws.recv())
        if auth_result.get("type") != "auth_ok":
            raise RuntimeError(f"WebSocket auth failed: {auth_result}")

        await ws.send(json.dumps({"id": 1, "type": "repairs/list_issues"}))
        response = json.loads(await ws.recv())
        if not response.get("success"):
            raise RuntimeError(f"repairs/list_issues failed: {response.get('error')}")

        return response.get("result", {}).get("issues", [])


def _fetch_supervisor_repair_issues() -> list:
    """Fetches the Supervisor resolution-center issues (blocking; run in a thread)."""
    from helper_backup import SUPERVISOR_BASE_URL, _auth_headers

    issues = []
    try:
        resp = requests.get(
            f"{SUPERVISOR_BASE_URL}/resolution/info",
            headers=_auth_headers(),
            timeout=10,
        )
        resp.raise_for_status()
        raw_issues = resp.json().get("data", {}).get("issues", [])
        for issue in raw_issues:
            if issue.get("type") == "no_current_backup":
                continue  # fleet-assistant manages backups externally; HA has none by design
            described = _describe_issue(issue)
            issues.append({
                "title": described["title"],
                "description": described["description"],
                "domain": described.get("context_label", "Supervisor"),
                "severity": described["severity"],
                "source": "supervisor",
            })
    except requests.HTTPError as e:
        logger.error("Failed to fetch repairs from Supervisor: HTTP %s", _supervisor_error(e))
    except requests.RequestException as e:
        logger.error("Failed to reach Supervisor for repairs: %s", e)
    return issues


@app.get("/repairs")
async def get_repairs():
    """Returns active repair issues from both the Supervisor resolution center
    and HA Core's issue registry (auth expired, YAML errors, HACS, etc.)."""
    # The Supervisor call uses blocking `requests`, so it runs in a thread to
    # keep the event loop free for other requests.
    issues = await asyncio.to_thread(_fetch_supervisor_repair_issues)

    try:
        core_issues = await asyncio.wait_for(_fetch_core_repair_issues(), timeout=10)
        for issue in core_issues:
            if issue.get("dismissed_version") or issue.get("ignored"):
                continue  # user already dismissed this
            domain = issue.get("domain", "")
            key = issue.get("translation_key") or "issue"
            issues.append({
                "title": key.replace("_", " ").capitalize(),
                "description": f"{domain}: {key}".strip(": "),
                "domain": domain,
                "severity": issue.get("severity", "warning"),
                "source": "ha_core",
            })
    except Exception as e:
        logger.warning("Failed to fetch HA Core repairs via websocket: %s", e)

    return {"issues": issues}


def _install_percentage(attributes: dict) -> int | None:
    """Returns the install progress (1-100) from an update entity's attributes, or None.

    Home Assistant reports it in `update_percentage`, with `in_progress` as a
    plain bool. Older versions put the number in `in_progress` itself.
    """
    in_progress = attributes.get("in_progress")
    if not in_progress:
        return None
    for value in (attributes.get("update_percentage"), in_progress):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 1:
            return int(value)
    return None


@app.get("/updates/progress")
def get_update_progress():
    """Returns numeric install progress (1-100) for any update entity currently installing, or null."""
    from helper_backup import SUPERVISOR_BASE_URL, _auth_headers
    try:
        response = requests.get(
            f"{SUPERVISOR_BASE_URL}/core/api/states",
            headers=_auth_headers(),
            timeout=8,
        )
        response.raise_for_status()
        for state in response.json():
            if not state.get("entity_id", "").startswith("update."):
                continue
            percentage = _install_percentage(state.get("attributes", {}))
            if percentage is not None:
                return {"in_progress": percentage, "entity_id": state["entity_id"]}
    except requests.RequestException:
        pass
    return {"in_progress": None}


@app.get("/updates")
def fetch_available_updates():
    """Returns all available updates: OS, Core, Supervisor, and add-ons."""
    try:
        updates = get_available_updates()
        return {"status": "success", "updates": updates}
    except requests.HTTPError as e:
        logger.error("Failed to fetch available updates: Supervisor API error %s", _supervisor_error(e))
        raise HTTPException(status_code=502, detail=f"Supervisor API error: {e.response.status_code}")
    except requests.RequestException as e:
        logger.error("Failed to reach Supervisor for available updates: %s", e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")
    except EnvironmentError as e:
        logger.error("Cannot fetch available updates: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


def _run_update(label, fn, *args):
    """Runs an update function and logs any error (used as a BackgroundTask)."""
    try:
        fn(*args)
        logger.info("%s update completed", label)
    except requests.HTTPError as e:
        logger.error("%s update failed: Supervisor API error %s", label, _supervisor_error(e))
    except Exception as e:
        logger.error("%s update failed: %s", label, e)


@app.post("/updates/core")
async def trigger_core_update(background_tasks: BackgroundTasks):
    """Triggers a Home Assistant Core update (fire-and-forget)."""
    logger.info("Home Assistant Core update triggered")
    background_tasks.add_task(_run_update, "Home Assistant Core", update_core)
    return {"status": "triggered", "message": "Home Assistant Core update started"}


@app.post("/updates/os")
async def trigger_os_update(background_tasks: BackgroundTasks):
    """Triggers a Home Assistant OS update (fire-and-forget)."""
    logger.info("Home Assistant OS update triggered")
    background_tasks.add_task(_run_update, "Home Assistant OS", update_os)
    return {"status": "triggered", "message": "Home Assistant OS update started"}


@app.post("/updates/supervisor")
async def trigger_supervisor_update(background_tasks: BackgroundTasks):
    """Triggers a Home Assistant Supervisor update (fire-and-forget)."""
    logger.info("Supervisor update triggered")
    background_tasks.add_task(_run_update, "Supervisor", update_supervisor)
    return {"status": "triggered", "message": "Supervisor update started"}


@app.post("/updates/addon/{slug}")
async def trigger_addon_update(slug: str, background_tasks: BackgroundTasks):
    """Triggers an update for a specific add-on by slug (fire-and-forget)."""
    validate_addon_slug(slug)
    logger.info("Add-on '%s' update triggered", slug)
    background_tasks.add_task(_run_update, f"Add-on '{slug}'", update_addon, slug)
    return {"status": "triggered", "message": f"Update started for add-on '{slug}'"}


@app.post("/updates/all")
def trigger_all_updates(background_tasks: BackgroundTasks):
    """Triggers updates for all available components (fire-and-forget).

    The updates run one after another, in an order chosen so that nothing
    restarts underneath the ones still queued:
      1. other add-ons
      2. Home Assistant Core
      3. Supervisor (restarts itself; we wait until it answers again)
      4. Home Assistant OS (reboots the host)
      5. this connector (restarts this process)
    Whatever comes after a reboot or a self-restart doesn't run; it stays in
    the available-updates list for the next run.
    """
    try:
        updates = get_available_updates()
    except EnvironmentError as e:
        logger.error("Cannot trigger updates: %s", e)
        raise HTTPException(status_code=500, detail=str(e))
    except requests.RequestException as e:
        logger.error("Failed to reach Supervisor for available updates: %s", e)
        raise HTTPException(status_code=502, detail=f"Supervisor connection error: {str(e)}")

    available_types = {item.get("update_type") for item in updates}

    addon_slugs = []
    for item in updates:
        if item.get("update_type") == "addon":
            addon_slug = item.get("panel_path", "").rstrip("/").split("/")[-1]
            if ADDON_SLUG_PATTERN.match(addon_slug):
                addon_slugs.append(addon_slug)

    self_slug = get_self_slug()
    if self_slug is None:
        # Couldn't ask the Supervisor — recognise ourselves by name instead
        # (slugs are "<repository hash>_fleet_assistant_connector[_dev]").
        self_slug = next(
            (s for s in addon_slugs if s.endswith(("_fleet_assistant_connector", "_fleet_assistant_connector_dev"))),
            None,
        )
    other_addons = [s for s in addon_slugs if s != self_slug]

    plan = [(f"Add-on '{s}'", update_addon, (s,), s) for s in other_addons]
    if "core" in available_types:
        plan.append(("Home Assistant Core", update_core, (), "core"))
    if "supervisor" in available_types:
        plan.append(("Supervisor", _update_supervisor_and_wait, (), "supervisor"))
    if "os" in available_types:
        plan.append(("Home Assistant OS", update_os, (), "os"))
    if self_slug and self_slug in addon_slugs:
        plan.append((f"Add-on '{self_slug}' (this connector)", update_addon, (self_slug,), self_slug))

    queued = []
    for label, fn, args, name in plan:
        background_tasks.add_task(_run_update, label, fn, *args)
        queued.append(name)

    logger.info("Bulk update triggered: %s", queued if queued else "nothing to update")
    return {"status": "triggered", "queued": queued}


def _update_supervisor_and_wait() -> None:
    """Updates the Supervisor, then waits for it to come back so the next queued update can reach it."""
    update_supervisor()
    if not wait_for_supervisor():
        raise RuntimeError("Supervisor did not come back within 5 minutes after its update")


def _uvicorn_log_config():
    """Uvicorn's default log config has no timestamp; prefix one to match our own logger format."""
    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    for formatter in log_config["formatters"].values():
        formatter["fmt"] = "%(asctime)s " + formatter["fmt"]
        formatter["datefmt"] = LOG_DATEFMT
    return log_config


if __name__ == "__main__":
    logger.info("Fleet Assistant Supervisor Proxy listening on port 8321")
    uvicorn.run(app, host="0.0.0.0", port=8321, log_level="warning", log_config=_uvicorn_log_config())