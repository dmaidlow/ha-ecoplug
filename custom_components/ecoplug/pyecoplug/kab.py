"""KAB protocol driver for ECO Plugs / Dewenwils devices (e.g. TM-050B).

Newer ECO Plugs firmware speaks the "KAB" (KABNetManager) protocol rather than
the legacy FtNetManager protocol in :mod:`.discovery` / :mod:`.plug`. KAB devices
broadcast encrypted ~272-byte beacons on UDP 10228 and accept encrypted 152-byte
commands on UDP 1022 (the controller sends from source port 9090).

Encryption is a custom 4-lane XOR stream cipher (NOT AES); the per-packet seed
travels in the clear inside each packet. The beacon decode here is verified
byte-for-byte against real TM-050B captures (magic + name + checksum + every
field matches the device). The command/write path follows the reverse-engineered
homebridge-ecoplugs implementation.

This module exposes :class:`KabPlug` / :class:`KabDiscovery` mirroring the
``EcoPlug`` / ``EcoDiscovery`` API so it drops into the Home Assistant
coordinator unchanged: a plug exposes ``mac``, ``name``, ``fw_build``,
``is_on()``, ``turn_on()``, ``turn_off()``, ``stop()``; discovery exposes
``start()`` / ``stop()`` with ``on_add`` / ``on_remove`` callbacks.
"""

import socket
import struct
import time
from threading import Thread, Lock

BEACON_PORT = 10228      # device broadcasts encrypted beacons here
COMMAND_SRC_PORT = 9090  # controller binds/sends from here; device replies here
DEFAULT_DEVICE_PORT = 1022  # device command listen port (also advertised in beacon)

STALE_SECONDS = 30

# ---------------------------------------------------------------------------
# Cipher / packet helpers (pure functions, verified against real captures)
# ---------------------------------------------------------------------------


def decrypt_beacon(raw):
    """Decrypt a raw 272-byte KAB beacon. Returns a decrypted bytearray.

    The 4-byte seed lives at raw[236:240]; bytes [20:268] are encrypted with a
    4-lane XOR, skipping the group at offset 236-239 (which IS the seed). Bytes
    [0:20] and [268:] are plaintext.
    """
    d = bytearray(raw)
    k0, k1, k2, k3 = raw[236], raw[237], raw[238], raw[239]
    cl = al = bpl = 0
    for rdx in range(0, 248, 4):
        base = rdx + 20
        if rdx != 0xD8:  # 0xD8 -> base 236-239, the seed; never XOR it
            d[base] ^= (cl ^ k0) & 0xFF
            d[base + 1] ^= ((rdx & 0xFF) ^ k1) & 0xFF
            d[base + 2] ^= (al ^ k2) & 0xFF
            d[base + 3] ^= (bpl ^ k3) & 0xFF
        cl = (cl + 2) & 0xFF
        al = (al + 3) & 0xFF
        bpl = (bpl + 1) & 0xFF
    return d


def beacon_checksum(decrypted):
    """KAB beacon checksum: 32-bit sum of decrypted bytes [20:268]."""
    return sum(decrypted[20:268]) & 0xFFFFFFFF


def _cstr(buf, off, length):
    return bytes(buf[off:off + length]).split(b"\x00", 1)[0].decode("ascii", "ignore").strip()


def parse_beacon(raw):
    """Validate and parse a raw beacon. Returns a dict, or None if invalid."""
    if len(raw) < 272:
        return None
    d = decrypt_beacon(raw)
    # magic + model name live in the plaintext header
    if bytes(d[5:9]) != b"\x55\xaa\x55\xaa":
        return None
    name = _cstr(d, 10, 9) or _cstr(d, 9, 9)
    if name != "ECO Plugs":
        return None
    if struct.unpack_from("<I", d, 268)[0] != beacon_checksum(d):
        return None
    return {
        "device_id": _cstr(d, 44, 16),            # e.g. 'ECO-780D0A3B'
        "device_id_int": struct.unpack_from("<I", d, 36)[0],
        "ip": _cstr(d, 60, 16),
        "command_port": struct.unpack_from("<I", d, 76)[0],
        "kab_key": _cstr(d, 152, 12),
        "kab_pass": _cstr(d, 164, 32),
        "friendly_name": _cstr(d, 196, 24),
        "power": struct.unpack_from("<I", d, 240)[0],
        "offset264": struct.unpack_from("<I", d, 264)[0],
    }


def _encrypt_command(buf):
    """Encrypt command bytes [16:72] in place (4-lane XOR, seed = buf[0:4])."""
    k0, k1, k2, k3 = buf[0], buf[1], buf[2], buf[3]
    c0 = c1 = c2 = c3 = 0
    for i in range(14):
        base = 16 + i * 4
        buf[base] ^= (c0 ^ k0) & 0xFF
        buf[base + 1] ^= (c1 ^ k1) & 0xFF
        buf[base + 2] ^= (c2 ^ k2) & 0xFF
        buf[base + 3] ^= (c3 ^ k3) & 0xFF
        c0 = (c0 + 9) & 0xFF
        c1 = (c1 + 13) & 0xFF
        c2 = (c2 + 17) & 0xFF
        c3 = (c3 + 19) & 0xFF


def build_command(info, cmd_code, subtype=106, power=None):
    """Build a 152-byte KAB command for the given parsed beacon ``info``.

    cmd_code 23 = set, 22 = query. ``power`` (bool) is written for set commands.
    The auth block (kabKey/kabPass) plus field-m/seq are encrypted; the subtype
    and power payload after offset 76 are sent in the clear.
    """
    buf = bytearray(152)
    timemark = int(time.time()) & 0xFFFFFFFF  # also the cipher seed
    struct.pack_into("<I", buf, 0, timemark)
    struct.pack_into("<I", buf, 4, cmd_code)
    struct.pack_into("<I", buf, 12, info["device_id_int"])
    kk = info["kab_key"].encode("ascii", "ignore")[:12]
    buf[16:16 + len(kk)] = kk
    kp = info["kab_pass"].encode("ascii", "ignore")[:32]
    buf[36:36 + len(kp)] = kp
    struct.pack_into("<I", buf, 64, info["offset264"])  # field m
    struct.pack_into("<I", buf, 68, 0x12345678)          # seq
    _encrypt_command(buf)
    struct.pack_into("<I", buf, 76, subtype)
    if power is not None:
        struct.pack_into("<I", buf, 80, 1 if power else 0)
        struct.pack_into("<I", buf, 84, 0)  # dimmable
    return bytes(buf)


# ---------------------------------------------------------------------------
# Plug + discovery
# ---------------------------------------------------------------------------


class KabPlug(object):
    """A single KAB plug. State is read passively from beacons."""

    def __init__(self, info, send_sock, send_lock):
        self._send_sock = send_sock
        self._send_lock = send_lock
        self.update_from_beacon(info)
        # Stable identity for Home Assistant.
        self.ident = self.device_id
        self.mac = self.device_id            # no raw MAC in beacon; id is stable
        self.fw_build = None

    def update_from_beacon(self, info):
        self.device_id = info["device_id"]
        self.device_id_int = info["device_id_int"]
        self.host = info["ip"]
        port = info["command_port"]
        self.command_port = port if 0 < port < 65536 else DEFAULT_DEVICE_PORT
        self.kab_key = info["kab_key"]
        self.kab_pass = info["kab_pass"]
        self.offset264 = info["offset264"]
        self._power = bool(info["power"])
        # Prefer the user's friendly name; fall back to the device id if the
        # field instead carries an IP (seen on some firmware).
        friendly = info.get("friendly_name") or ""
        self.name = friendly if friendly and not friendly[0].isdigit() else self.device_id
        self._info = info

    def _info_dict(self):
        return {
            "device_id": self.device_id,
            "device_id_int": self.device_id_int,
            "ip": self.host,
            "command_port": self.command_port,
            "kab_key": self.kab_key,
            "kab_pass": self.kab_pass,
            "offset264": self.offset264,
            "power": 1 if self._power else 0,
        }

    def is_on(self):
        """Return the last power state seen in a beacon (passive, no I/O)."""
        return self._power

    def _send(self, packet):
        with self._send_lock:
            for _ in range(3):  # UDP, no device-side retransmit
                self._send_sock.sendto(packet, (self.host, self.command_port))

    def _set_power(self, on):
        packet = build_command(self._info_dict(), 23, subtype=106, power=on)
        self._send(packet)
        self._power = on  # optimistic; the next beacon confirms

    def turn_on(self):
        self._set_power(True)

    def turn_off(self):
        self._set_power(False)

    # NOTE: there is intentionally no active "query" command. On this firmware a
    # query frame is interpreted as a power-set (its zero power field switches the
    # relay off), so state is read ONLY from beacons via is_on(), which is passive
    # and updated every ~2s.

    def stop(self):
        # Sockets are owned by KabDiscovery; nothing per-plug to close.
        pass

    def __repr__(self):
        return "KabPlug(%r, %s)" % (self.name, self.device_id)


class KabDiscovery(object):
    """Discover KAB plugs by listening for their encrypted beacons on UDP 10228.

    Signature mirrors :class:`EcoDiscovery` for drop-in use. ``broadcast_address``
    is accepted for API compatibility but unused (beacons arrive unsolicited).
    """

    def __init__(self, on_add, on_remove, source_ip="0.0.0.0",
                 broadcast_address="255.255.255.255"):
        self.on_add = on_add
        self.on_remove = on_remove
        self.source_ip = source_ip or "0.0.0.0"
        self.discovered = {}        # device_id -> (last_seen, KabPlug)
        self.running = False
        self._started = False
        self._send_lock = Lock()

    def iterate(self):
        for _id, (_ts, plug) in self.discovered.items():
            yield plug

    def start(self):
        self.running = True
        self.thread = Thread(target=self._poll)

        # Beacon receive socket. MUST bind INADDR_ANY ('') -- broadcast packets
        # are not delivered to a socket bound to a specific unicast address.
        # Binding 0.0.0.0 still receives beacons arriving on any interface
        # (incl. a VLAN leg on a multi-homed host).
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind(("", BEACON_PORT))
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self.socket.settimeout(0.5)
        except OSError:
            self.socket.close()
            self.running = False
            raise

        # Shared command send/reply socket (must originate from port 9090).
        self.send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.send_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    self.send_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            self.send_sock.bind((self.source_ip, COMMAND_SRC_PORT))
        except OSError:
            # If 9090 is unavailable, fall back to ephemeral (device may not
            # reply, but commands can still be sent).
            self.send_sock.bind((self.source_ip, 0))

        self._started = True
        self.thread.start()

    def stop(self):
        if not self._started:
            return
        self._started = False
        self.running = False
        self.thread.join()
        for _id, (_ts, plug) in list(self.discovered.items()):
            self.on_remove(plug)
            plug.stop()
        self.discovered.clear()
        self.socket.close()
        self.send_sock.close()

    def _process(self, raw):
        info = parse_beacon(raw)
        if not info:
            return
        now = time.time()
        device_id = info["device_id"]
        if device_id not in self.discovered:
            plug = KabPlug(info, self.send_sock, self._send_lock)
            self.discovered[device_id] = (now, plug)
            self.on_add(plug)
        else:
            _ts, plug = self.discovered[device_id]
            plug.update_from_beacon(info)
            self.discovered[device_id] = (now, plug)

    def _prune_stale(self):
        now = time.time()
        stale = [d for d, (ts, _p) in self.discovered.items()
                 if now - ts >= STALE_SECONDS]
        for device_id in stale:
            _ts, plug = self.discovered.pop(device_id)
            self.on_remove(plug)
            plug.stop()

    def _poll(self):
        while self.running:
            try:
                data, _ = self.socket.recvfrom(2048)
                self._process(data)
            except socket.timeout:
                pass
            except OSError:
                break
            finally:
                self._prune_stale()
