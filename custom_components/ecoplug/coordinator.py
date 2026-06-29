"""DataUpdateCoordinator for the EcoPlug integration.

Bridges the embedded pyecoplug discovery thread (which pushes plug add/remove
callbacks from a non-event-loop thread) to Home Assistant:

* maintains a registry of every plug ever seen, keyed by its MAC,
* tracks which plugs are currently "live" (seen by discovery recently),
* polls each live plug's on/off state on an interval, off the event loop.

State is acquired by polling; the plug never pushes changes (iot_class
``local_polling``).
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, SIGNAL_NEW_PLUG

if TYPE_CHECKING:
    from .pyecoplug import EcoPlug

_LOGGER = logging.getLogger(__name__)


class EcoPlugCoordinator(DataUpdateCoordinator[dict[str, bool | None]]):
    """Coordinate discovery and state polling for all EcoPlug devices."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        # Every plug ever discovered, keyed by MAC. Entities persist across
        # dropouts, so plugs are never removed from here.
        self.plugs: dict[str, EcoPlug] = {}
        # MACs that discovery currently considers present. Drives availability.
        self.live_macs: set[str] = set()

    async def _async_update_data(self) -> dict[str, bool | None]:
        """Poll the on/off state of every live plug, off the event loop."""
        # Snapshot under the loop, then poll in the executor. Only poll plugs
        # discovery currently considers live to bound worst-case time (is_on()
        # can block several seconds per offline plug).
        snapshot = {
            mac: self.plugs[mac] for mac in self.live_macs if mac in self.plugs
        }
        return await self.hass.async_add_executor_job(self._poll, snapshot)

    @staticmethod
    def _poll(snapshot: dict[str, EcoPlug]) -> dict[str, bool | None]:
        """Blocking poll of each plug; runs in an executor thread."""
        result: dict[str, bool | None] = {}
        for mac, plug in snapshot.items():
            try:
                result[mac] = plug.is_on()
            except Exception:  # noqa: BLE0001 - one bad plug must not fail the rest
                _LOGGER.debug("Failed to poll plug %s", mac, exc_info=True)
                result[mac] = None
        return result

    @callback
    def handle_discovered(self, plug: EcoPlug) -> None:
        """Register a plug reported by the discovery thread (runs on the loop)."""
        mac = plug.mac
        if not mac:
            _LOGGER.debug("Ignoring discovered plug with empty MAC: %s", plug.name)
            return

        is_new = mac not in self.plugs
        self.plugs[mac] = plug
        self.live_macs.add(mac)

        if is_new:
            _LOGGER.debug("Discovered new EcoPlug %s (%s)", plug.name, mac)
            async_dispatcher_send(
                self.hass,
                SIGNAL_NEW_PLUG.format(self.config_entry.entry_id),
                plug,
            )

        # Refresh so the (possibly new) plug's state and availability populate.
        self.config_entry.async_create_task(
            self.hass, self.async_request_refresh()
        )

    @callback
    def handle_removed(self, mac: str) -> None:
        """Mark a pruned plug offline (runs on the loop)."""
        if mac in self.live_macs:
            _LOGGER.debug("EcoPlug %s pruned (offline)", mac)
            self.live_macs.discard(mac)
            # Entities read availability from live_macs; notify them to re-render.
            self.async_update_listeners()
