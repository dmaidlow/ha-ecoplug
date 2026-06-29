import socket
from datetime import datetime
import struct, time
from threading import Thread
from .plug import EcoPlug

def normalize_string(x):
    if type(x) == bytes:
        return x.rstrip(b' \t\r\n\0')
    return x

class EcoDiscovery(object):
    UDP_PORT = 8900

    def __init__(self, on_add, on_remove, source_ip='0.0.0.0',
                 broadcast_address='255.255.255.255'):
        self.on_add = on_add
        self.on_remove = on_remove
        self.discovered = {}

        # source_ip binds the discovery socket to a specific local interface so the
        # broadcast leaves via the right NIC (e.g. a VLAN leg). Default '0.0.0.0'
        # preserves the original bind-any behavior. broadcast_address allows a
        # directed broadcast (e.g. 10.30.0.255) when limited broadcast is not
        # routed onto the plugs' subnet. Neither changes any packet bytes.
        self.source_ip = source_ip or '0.0.0.0'
        self.broadcast_address = broadcast_address or '255.255.255.255'

        self.running = False
        self._started = False

    def iterate(self):
        for m, p in self.discovered.items():
            yield p[1]

    def start(self):
        self.running = True
        self.thread = Thread(target=self.poll_discovery)

        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind((self.source_ip, self.UDP_PORT))
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self.socket.settimeout(0.5)
        except OSError:
            # e.g. bad source_ip or the port is held. Close the fd we just
            # opened so a retry doesn't leak it, then surface the error.
            self.socket.close()
            self.running = False
            raise

        self._started = True
        self.thread.start()

    def stop(self):
        # Idempotent and safe to call even if start() never ran or already failed.
        if not self._started:
            return
        self._started = False
        self.running = False
        self.thread.join()
        for m, p in self.discovered.items():
            self.on_remove(p[1])
            p[1].stop()
        self.discovered.clear()
        self.socket.close()

    def process_packet(self, pkt):
        now = time.time()
        mac_addr = pkt[-3]
        if not mac_addr in self.discovered:
            plug = EcoPlug(pkt)
            self.on_add(plug)
            self.discovered[mac_addr] = (now, plug)
        else:
            plug = self.discovered[mac_addr][1]
            plug.plug_data = pkt
            self.discovered[mac_addr] = (now, plug)

    def prune_stale(self):
        now = time.time()
        to_remove = []
        for mac, p in self.discovered.items():
            if now - p[0] >= 30:
                to_remove.append(mac)
        for mac in to_remove:
            plug = self.discovered[mac][1]
            self.on_remove(plug)
            plug.stop()
            del(self.discovered[mac])

    def poll_discovery(self):
        broadcast = True
        while self.running:
            if broadcast:
                last_broadcast = time.time()

                now = datetime.now()
                packet = bytearray(b'\x00' * 128)
                struct.pack_into('<HBBL', packet, 24, now.year, now.month, now.day, now.hour * 3600 + now.minute * 60 + now.second)
                bcast = self.broadcast_address
                self.socket.sendto(packet, (bcast, 5888))
                self.socket.sendto(packet, (bcast, 5888))
                self.socket.sendto(packet, (bcast, 5888))
                self.socket.sendto(packet, (bcast, 25))
                self.socket.sendto(packet, (bcast, 25))
                self.socket.sendto(packet, (bcast, 25))

                broadcast = False

            elif time.time() - last_broadcast >= 10:
                broadcast = True

            else:
                try:
                    data, _ = self.socket.recvfrom(408)
                    pkt = list(struct.unpack('<L6s32s32s32sHHBBLl64s64sH10s12s16s16s16sLLLLH30s18s18sL', data))
                    pkt = tuple([normalize_string(x) for x in pkt])
                    self.process_packet(pkt)

                except socket.timeout:
                    continue
                except struct.error:
                    # Reply was not a well-formed 408-byte legacy beacon (e.g. a
                    # different/newer protocol). Ignore it rather than letting the
                    # poll thread die.
                    continue
                finally:
                    self.prune_stale()


if __name__ == '__main__':
    def on_add(pkt):
        print('Add:', repr(pkt))
        pkt.turn_on()
        print(pkt.is_on())
    def on_remove(pkt):
        print('Remove:', repr(pkt))

    try:
        e = EcoDiscovery(on_add, on_remove)
        e.start()
        time.sleep(180)
    finally:
        for plug in e.iterate():
            plug.turn_off()
        e.stop()


