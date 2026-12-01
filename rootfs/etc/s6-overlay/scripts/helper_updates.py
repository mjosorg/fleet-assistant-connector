import time
import requests
import logging
from typing import Optional
from helper_backup import _auth_headers, SUPERVISOR_BASE_URL

logger = logging.getLogger(__name__)


def get_available_updates() -> list:
    """Returns list of available updates from the Supervisor API."""
    response = requests.get(
        f"{SUPERVISOR_BASE_URL}/available_updates",
        headers=_auth_headers(),
        timeout=10
    )
    response.raise_for_status()
    return response.json().get("data", {}).get("available_updates", [])


# The Supervisor blocks on update calls until the operation completes, which can
# take several minutes on slow hardware. Use a generous timeout for all of them.
_UPDATE_TIMEOUT = 600  # 10 minutes


def update_core(version: Optional[str] = None) -> None:
    """Triggers a Home Assistant Core update."""
    payload = {"version": version} if version else {}
    response = requests.post(
        f"{SUPERVISOR_BASE_URL}/core/update",
        headers=_auth_headers(content_type=bool(payload)),
        json=payload or None,
        timeout=_UPDATE_TIMEOUT,
    )
    response.raise_for_status()


def update_os(version: Optional[str] = None) -> None:
    """Triggers a Home Assistant OS update."""
    payload = {"version": version} if version else {}
    response = requests.post(
        f"{SUPERVISOR_BASE_URL}/os/update",
        headers=_auth_headers(content_type=bool(payload)),
        json=payload or None,
        timeout=_UPDATE_TIMEOUT,
    )
    response.raise_for_status()


def update_supervisor(version: Optional[str] = None) -> None:
    """Triggers a Supervisor update.

    The Supervisor kills its own process during the update, so the HTTP
    connection will die before a response is received. Treat ReadTimeout
    and ConnectionError as expected success rather than failures.
    """
    payload = {"version": version} if version else {}
    try:
        response = requests.post(
            f"{SUPERVISOR_BASE_URL}/supervisor/update",
            headers=_auth_headers(content_type=bool(payload)),
            json=payload or None,
            timeout=_UPDATE_TIMEOUT,
        )
        response.raise_for_status()
    except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
        # Supervisor restarted itself — connection drop is expected, not an error.
        logger.info("Supervisor update triggered; connection closed (Supervisor restarted)")


def get_self_slug() -> Optional[str]:
    """Returns this add-on's own slug (e.g. 'a1b2c3d4_fleet_assistant_connector_dev'), or None."""
    try:
        response = requests.get(
            f"{SUPERVISOR_BASE_URL}/addons/self/info",
            headers=_auth_headers(),
            timeout=10,
        )
        response.raise_for_status()
        return response.json().get("data", {}).get("slug")
    except requests.RequestException as e:
        logger.warning("Could not look up this add-on's own slug: %s", e)
        return None


def wait_for_supervisor(timeout: int = 300, interval: int = 5) -> bool:
    """Polls the Supervisor until it answers again (after it restarted itself). Returns True if it did."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(interval)
        try:
            response = requests.get(
                f"{SUPERVISOR_BASE_URL}/supervisor/ping",
                headers=_auth_headers(),
                timeout=5,
            )
            if response.ok:
                return True
        except requests.RequestException:
            pass
    return False


def update_addon(slug: str) -> None:
    """Triggers an update for a specific add-on."""
    response = requests.post(
        f"{SUPERVISOR_BASE_URL}/addons/{slug}/update",
        headers=_auth_headers(),
        timeout=_UPDATE_TIMEOUT,
    )
    response.raise_for_status()
