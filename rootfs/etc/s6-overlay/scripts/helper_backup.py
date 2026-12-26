import requests
import os
from typing import Optional

# Base URL as a constant — easy to change or mock in tests
SUPERVISOR_BASE_URL = "http://supervisor"

def _get_token() -> str:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise EnvironmentError("SUPERVISOR_TOKEN environment variable not set")
    return token

def _auth_headers(content_type: bool = False) -> dict:
    """Build standard auth headers, optionally with Content-Type."""
    headers = {"Authorization": f"Bearer {_get_token()}"}
    if content_type:
        headers["Content-Type"] = "application/json"
    return headers

def _backup_payload(
    name: str,
    selected_slugs: list,
    folders: Optional[list],
    include_ha: bool,
    exclude_database: bool,
) -> dict:
    """Build the Supervisor's partial-backup request body."""
    return {
        "name": name,
        "addons": selected_slugs,
        "homeassistant": include_ha,
        "homeassistant_exclude_database": exclude_database,
        "folders": ["ssl"] if folders is None else folders,
    }

def create_partial_backup_supervisor(
    name: str,
    selected_slugs: list,
    folders: Optional[list] = None,
    include_ha: bool = True,
    exclude_database: bool = False,
) -> str:
    """Makes a partial backup via the Supervisor and waits until it is done. Returns its slug."""
    payload = _backup_payload(name, selected_slugs, folders, include_ha, exclude_database)

    response = requests.post(
        f"{SUPERVISOR_BASE_URL}/backups/new/partial",
        headers=_auth_headers(content_type=True),
        json=payload,
        timeout=600
    )
    response.raise_for_status()  # Raises HTTPError with status code automatically

    backup_slug = response.json().get("data", {}).get("slug")
    if not backup_slug:
        raise ValueError("Supervisor API did not return a backup slug")

    return backup_slug

def start_partial_backup_supervisor(
    name: str,
    selected_slugs: list,
    folders: Optional[list] = None,
    include_ha: bool = True,
    exclude_database: bool = False,
) -> str:
    """Starts a partial backup as a Supervisor job and returns the job id without waiting for it."""
    payload = _backup_payload(name, selected_slugs, folders, include_ha, exclude_database)
    payload["background"] = True

    # Answers as soon as the Supervisor has validated the request
    response = requests.post(
        f"{SUPERVISOR_BASE_URL}/backups/new/partial",
        headers=_auth_headers(content_type=True),
        json=payload,
        timeout=60
    )
    response.raise_for_status()

    job_id = response.json().get("data", {}).get("job_id")
    if not job_id:
        raise ValueError("Supervisor API did not return a job id")

    return job_id

def get_job(job_id: str) -> Optional[dict]:
    """Returns a Supervisor job, or None if the Supervisor doesn't know it (anymore)."""
    response = requests.get(
        f"{SUPERVISOR_BASE_URL}/jobs/{job_id}",
        headers=_auth_headers(),
        timeout=10
    )
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json().get("data")

def get_job_errors(job: dict) -> list:
    """Collects the error messages of a job and all its child jobs."""
    messages = [err.get("message") for err in job.get("errors") or [] if err.get("message")]
    for child in job.get("child_jobs") or []:
        messages.extend(m for m in get_job_errors(child) if m not in messages)
    return messages

def get_backup_stream(backup_slug: str):
    """
    Returns an open streaming response for the given backup.
    IMPORTANT: Caller is responsible for closing the response when done.
    """
    response = requests.get(
        f"{SUPERVISOR_BASE_URL}/backups/{backup_slug}/download",
        headers=_auth_headers(),
        stream=True,
        timeout=480
    )
    response.raise_for_status()
    return response

def get_backup_info(backup_slug: str) -> Optional[dict]:
    """Queries the Supervisor directly for backup metadata. Returns None if not found."""
    try:
        response = requests.get(
            f"{SUPERVISOR_BASE_URL}/backups/{backup_slug}/info",
            headers=_auth_headers(),
            timeout=10
        )
        response.raise_for_status()
        return response.json().get("data")

    except requests.HTTPError as e:
        if e.response.status_code == 404:
            return None
        raise  # Re-raise 5xx and other unexpected errors
        
def delete_backup_from_supervisor(backup_slug: str) -> None:
    """Permanently deletes a backup from Home Assistant."""
    response = requests.delete(
        f"{SUPERVISOR_BASE_URL}/backups/{backup_slug}",
        headers=_auth_headers(),
        timeout=20
    )
    response.raise_for_status()

def get_installed_addons() -> list:
    """Fetches the list of installed add-ons from the Home Assistant Supervisor API."""
    response = requests.get(
        f"{SUPERVISOR_BASE_URL}/addons",
        headers=_auth_headers(),
        timeout=30
    )
    response.raise_for_status()
    return response.json().get("data", {}).get("addons", [])
