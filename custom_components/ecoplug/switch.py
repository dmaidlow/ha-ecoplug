"""Switch platform for EcoPlug outlets."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL, SIGNAL_NEW_PLUG
from .coordinator import EcoPlugCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EcoPlug switches for a config entry."""
    coordinator: EcoPlugCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    known: set[str] = set()

    @callback
    def _add_plug(plug) -> None:
        if plug.mac in known:
            return
        known.add(plug.mac)
        async_add_entities([EcoPlugSwitch(coordinator, plug)])

    # Subscribe BEFORE adding the existing plugs so a plug discovered during
    # setup can't slip through the gap between the snapshot and the subscription.
    entry.async_on_unload(
        async_dispatcher_connect(
            hass, SIGNAL_NEW_PLUG.format(entry.entry_id), _add_plug
        )
    )
    for plug in list(coordinator.plugs.values()):
        _add_plug(plug)


class EcoPlugSwitch(CoordinatorEntity[EcoPlugCoordinator], SwitchEntity):
    """Representation of an EcoPlug outlet as an on/off switch."""

    _attr_has_entity_name = True
    _attr_name = None  # entity inherits the device (plug) name

    def __init__(self, coordinator: EcoPlugCoordinator, plug) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self._mac = plug.mac
        self._attr_unique_id = plug.mac
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, plug.mac)},
            name=plug.name,
            manufacturer=MANUFACTURER,
            model=MODEL,
            sw_version=plug.fw_build,
        )

    @property
    def _plug(self):
        """Return the current plug object from the registry.

        Resolved dynamically rather than captured: discovery replaces the plug
        object (and its socket) when a plug is pruned and rediscovered.
        """
        return self.coordinator.plugs.get(self._mac)

    @property
    def available(self) -> bool:
        """Return True only while discovery still considers the plug present."""
        return super().available and self._mac in self.coordinator.live_macs

    @property
    def is_on(self) -> bool | None:
        """Return the cached on/off state, or None if unknown."""
        return self.coordinator.data.get(self._mac)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the outlet on."""
        plug = self._plug
        if plug is None:
            return
        await self.hass.async_add_executor_job(plug.turn_on)
        self._set_optimistic_state(True)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the outlet off."""
        plug = self._plug
        if plug is None:
            return
        await self.hass.async_add_executor_job(plug.turn_off)
        self._set_optimistic_state(False)
        await self.coordinator.async_request_refresh()

    @callback
    def _set_optimistic_state(self, state: bool) -> None:
        """Reflect a just-issued command immediately.

        ``async_request_refresh`` is debounced (~10s), so without this the UI
        could show stale state after a toggle. The next poll reconciles.
        """
        if self.coordinator.data is not None:
            self.coordinator.data[self._mac] = state
        self.async_write_ha_state()
