"""Supervisor API client for managing the Snapserver addon.

Goes through Home Assistant's own Supervisor client instead of calling the API
with SUPERVISOR_TOKEN. Since HA 2026.12, Core reaches the Supervisor over a
Unix socket where the Supervisor identifies the caller by the socket itself;
Core's token over TCP still works but raises a "Deprecated use of the
Supervisor API token" repair and is slated for removal in 2027.6.0.

Verified against:
- core homeassistant/components/hassio/handler.py @ 2026.12.0
  (SupervisorConnection.auth_headers, get_supervisor_connection,
  get_supervisor_client)
- supervisor supervisor/api/middleware/security.py @ 2026.12.0
  (token_validation -> _report_tcp_api_request)
- aiohasupervisor addons.py @ 0.11.0 (addon_info raises
  SupervisorNotFoundError when not installed; set_addon_options; restart_addon)
The add-on calls used here exist from HA 2024.11.0 (aiohasupervisor 0.2.1) on;
aiohasupervisor 0.1.0 (HA 2024.10) has no set_addon_options.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import AddonsOptions

from homeassistant.components.hassio import get_supervisor_client
from homeassistant.core import HomeAssistant

from .const import ADDON_SLUG, LOGGER

# A restart normally takes a few seconds; never hang a service call on it.
RESTART_TIMEOUT_SECONDS = 60


class SupervisorApiError(Exception):
    """Error communicating with Supervisor API."""


class SupervisorClient:
    """Read, write and restart the Snapserver addon through the Supervisor."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the client."""
        self._client = get_supervisor_client(hass)

    async def get_addon_options(self) -> dict[str, Any]:
        """Get current addon options."""
        try:
            info = await self._client.addons.addon_info(ADDON_SLUG)
        except SupervisorError as err:
            raise SupervisorApiError(f"Failed to get addon info: {err}") from err
        return dict(info.options)

    async def set_addon_options(self, options: dict[str, Any]) -> None:
        """Update addon options."""
        try:
            await self._client.addons.set_addon_options(
                ADDON_SLUG, AddonsOptions(config=options)
            )
        except SupervisorError as err:
            raise SupervisorApiError(f"Failed to set addon options: {err}") from err
        LOGGER.info("Updated Snapserver addon options: %s", options)

    async def restart_addon(self) -> None:
        """Restart the Snapserver addon."""
        LOGGER.info("Restarting Snapserver addon...")
        try:
            async with asyncio.timeout(RESTART_TIMEOUT_SECONDS):
                await self._client.addons.restart_addon(ADDON_SLUG)
        except (SupervisorError, TimeoutError) as err:
            raise SupervisorApiError(f"Failed to restart addon: {err!r}") from err
        LOGGER.info("Snapserver addon restarted")

    async def is_addon_installed(self) -> bool:
        """Check if the Snapserver addon is installed.

        addon_info raises SupervisorNotFoundError (a SupervisorError) for an
        addon that is not installed, so that lands here as False too.
        """
        try:
            await self.get_addon_options()
        except SupervisorApiError:
            return False
        return True
