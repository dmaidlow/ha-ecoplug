"""Factory for building the discovery driver(s) for a chosen protocol."""

from __future__ import annotations

from collections.abc import Callable

from .const import PROTOCOL_AUTO, PROTOCOL_KAB, PROTOCOL_LEGACY
from .pyecoplug import EcoDiscovery, KabDiscovery


def build_discoveries(
    protocol: str,
    on_add: Callable,
    on_remove: Callable,
    source_ip: str = "0.0.0.0",
    broadcast: str = "255.255.255.255",
) -> list:
    """Return the discovery objects to run for the selected protocol.

    ``auto`` runs both KAB and legacy discovery; they feed the same callbacks and
    their plugs never collide (KAB keys by device id, legacy by MAC).
    """
    discos: list = []
    if protocol in (PROTOCOL_AUTO, PROTOCOL_KAB):
        discos.append(
            KabDiscovery(on_add, on_remove, source_ip=source_ip, broadcast_address=broadcast)
        )
    if protocol in (PROTOCOL_AUTO, PROTOCOL_LEGACY):
        discos.append(
            EcoDiscovery(on_add, on_remove, source_ip=source_ip, broadcast_address=broadcast)
        )
    return discos
