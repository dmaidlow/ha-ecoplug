"""Constants for the EcoPlug integration."""

from __future__ import annotations

DOMAIN = "ecoplug"

MANUFACTURER = "ECO Plugs"
MODEL = "TM-050B"

# Coordinator poll interval (seconds). The plug never pushes state changes, so a
# physical button press is only reflected after the next poll.
DEFAULT_SCAN_INTERVAL = 30

# Plugs that have not been seen by discovery for this many seconds are considered
# offline. Mirrors the prune window in the embedded pyecoplug discovery thread.
STALE_SECONDS = 30

# Dispatcher signal fired (per config entry) when discovery finds a new plug.
SIGNAL_NEW_PLUG = "ecoplug_new_plug_{}"

# Config entry option: local source IP to bind the discovery socket to, pinning
# the broadcast egress to a specific interface/VLAN. Empty = bind 0.0.0.0 (any).
CONF_SOURCE_IP = "source_ip"

# Config entry option: broadcast address for discovery. Empty = 255.255.255.255.
# Allows a directed broadcast (e.g. 10.30.0.255) when limited broadcast is not
# routed onto the plugs' subnet.
CONF_BROADCAST_ADDRESS = "broadcast_address"

# Config entry option: which device protocol to use.
# - kab    : newer KAB devices (encrypted beacons on UDP 10228, e.g. TM-050B)
# - legacy : older FtNetManager devices (UDP broadcast 5888/25, reply 8900)
# - auto   : run both discoveries simultaneously
CONF_PROTOCOL = "protocol"
PROTOCOL_AUTO = "auto"
PROTOCOL_KAB = "kab"
PROTOCOL_LEGACY = "legacy"
DEFAULT_PROTOCOL = PROTOCOL_AUTO

# Seconds the config-flow probe waits for at least one plug to answer.
DISCOVERY_PROBE_TIMEOUT = 12
