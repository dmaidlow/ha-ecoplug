"""Config flow for the EcoPlug integration."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback

from .const import (
    CONF_BROADCAST_ADDRESS,
    CONF_PROTOCOL,
    CONF_SOURCE_IP,
    DEFAULT_PROTOCOL,
    DISCOVERY_PROBE_TIMEOUT,
    DOMAIN,
    PROTOCOL_AUTO,
    PROTOCOL_KAB,
    PROTOCOL_LEGACY,
)
from .protocol import build_discoveries

_LOGGER = logging.getLogger(__name__)


def _options_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Build the protocol/source_ip/broadcast schema with the given defaults."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_PROTOCOL,
                default=defaults.get(CONF_PROTOCOL, DEFAULT_PROTOCOL),
            ): vol.In([PROTOCOL_AUTO, PROTOCOL_KAB, PROTOCOL_LEGACY]),
            vol.Optional(
                CONF_SOURCE_IP, default=defaults.get(CONF_SOURCE_IP, "")
            ): str,
            vol.Optional(
                CONF_BROADCAST_ADDRESS,
                default=defaults.get(CONF_BROADCAST_ADDRESS, ""),
            ): str,
        }
    )


async def _async_probe(hass, protocol: str, source_ip: str, broadcast: str) -> str | None:
    """Run a bounded discovery probe for the chosen protocol.

    Returns ``None`` if at least one plug answered, otherwise an error key
    ("cannot_bind" or "no_plugs_found").
    """
    found = threading.Event()
    discos = build_discoveries(
        protocol or DEFAULT_PROTOCOL,
        lambda _plug: found.set(),
        lambda _plug: None,
        source_ip=source_ip or "0.0.0.0",
        broadcast=broadcast or "255.255.255.255",
    )
    started = []
    try:
        for disco in discos:
            try:
                await hass.async_add_executor_job(disco.start)
                started.append(disco)
            except OSError:
                _LOGGER.warning(
                    "EcoPlug discovery could not bind (source IP %r)", source_ip,
                    exc_info=True,
                )
        if not started:
            return "cannot_bind"
        for _ in range(DISCOVERY_PROBE_TIMEOUT * 2):
            if found.is_set():
                break
            await asyncio.sleep(0.5)
    finally:
        for disco in started:
            await hass.async_add_executor_job(disco.stop)
    return None if found.is_set() else "no_plugs_found"


class EcoPlugConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for EcoPlug."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        # Only one discovery hub makes sense (it manages all plugs on the network).
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        errors: dict[str, str] = {}
        if user_input is not None:
            protocol = user_input.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)
            source_ip = user_input.get(CONF_SOURCE_IP, "").strip()
            broadcast = user_input.get(CONF_BROADCAST_ADDRESS, "").strip()
            error = await _async_probe(self.hass, protocol, source_ip, broadcast)
            if error is None:
                return self.async_create_entry(
                    title="EcoPlug",
                    data={
                        CONF_PROTOCOL: protocol,
                        CONF_SOURCE_IP: source_ip,
                        CONF_BROADCAST_ADDRESS: broadcast,
                    },
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=_options_schema(user_input or {}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Get the options flow for this handler."""
        return EcoPlugOptionsFlow()


class EcoPlugOptionsFlow(OptionsFlow):
    """Allow retuning the discovery interface without re-adding the integration."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        defaults = {
            CONF_PROTOCOL: self.config_entry.options.get(
                CONF_PROTOCOL,
                self.config_entry.data.get(CONF_PROTOCOL, DEFAULT_PROTOCOL),
            ),
            CONF_SOURCE_IP: self.config_entry.options.get(
                CONF_SOURCE_IP, self.config_entry.data.get(CONF_SOURCE_IP, "")
            ),
            CONF_BROADCAST_ADDRESS: self.config_entry.options.get(
                CONF_BROADCAST_ADDRESS,
                self.config_entry.data.get(CONF_BROADCAST_ADDRESS, ""),
            ),
        }
        return self.async_show_form(
            step_id="init", data_schema=_options_schema(defaults)
        )
