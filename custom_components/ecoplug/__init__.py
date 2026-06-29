"""The EcoPlug integration.

Owns one or more shared discovery threads (KAB and/or legacy) and a
:class:`EcoPlugCoordinator`. Discovery runs on background threads and pushes plug
add/remove callbacks; those are marshalled onto the event loop and handed to the
coordinator, which manages the plug registry and state polling.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_BROADCAST_ADDRESS,
    CONF_PROTOCOL,
    CONF_SOURCE_IP,
    DEFAULT_PROTOCOL,
    DOMAIN,
)
from .coordinator import EcoPlugCoordinator
from .protocol import build_discoveries

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SWITCH]


def _option(entry: ConfigEntry, key: str, default: str) -> str:
    """Read a setting from entry options, falling back to data then a default."""
    value = entry.options.get(key) or entry.data.get(key)
    return value or default


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up EcoPlug from a config entry."""
    coordinator = EcoPlugCoordinator(hass, entry)

    # These callbacks fire on a discovery thread; bounce them onto the loop.
    def _on_add(plug) -> None:
        hass.loop.call_soon_threadsafe(coordinator.handle_discovered, plug)

    def _on_remove(plug) -> None:
        hass.loop.call_soon_threadsafe(coordinator.handle_removed, plug.mac)

    discos = build_discoveries(
        _option(entry, CONF_PROTOCOL, DEFAULT_PROTOCOL),
        _on_add,
        _on_remove,
        source_ip=_option(entry, CONF_SOURCE_IP, "0.0.0.0"),
        broadcast=_option(entry, CONF_BROADCAST_ADDRESS, "255.255.255.255"),
    )

    # start() binds sockets and spawns a thread -> run off-loop. Tolerate one
    # driver failing (e.g. a port conflict) as long as another starts.
    started: list = []
    for disco in discos:
        try:
            await hass.async_add_executor_job(disco.start)
            started.append(disco)
        except OSError as err:
            _LOGGER.warning("EcoPlug: a discovery driver failed to start: %s", err)
    if not started:
        raise ConfigEntryNotReady(
            "No EcoPlug discovery could start (check the source IP and that ports "
            "10228/8900/9090 are free)"
        )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "discos": started,
        "coordinator": coordinator,
    }

    try:
        # No plugs are known yet (discovery has just started); an empty first
        # refresh is expected and fine. Entities populate as beacons arrive.
        await coordinator.async_config_entry_first_refresh()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        for disco in started:
            await hass.async_add_executor_job(disco.stop)
        raise

    async def _async_stop(_event: Event) -> None:
        for disco in started:
            await hass.async_add_executor_job(disco.stop)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )
    # Reload (re-bind discovery) when protocol / source IP / broadcast change.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry and stop the discovery threads."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        for disco in data["discos"]:
            # stop() joins the discovery thread and closes sockets -> off-loop.
            await hass.async_add_executor_job(disco.stop)
        if not hass.data[DOMAIN]:
            hass.data.pop(DOMAIN)
    return unloaded
