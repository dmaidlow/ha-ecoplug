import socket
import struct, time
import pprint
from threading import Thread, Event, RLock
import random

class EcoPlug(object):
    CONNECTION_TIMEOUT = 60

    def __init__(self, data):
        self.plug_data = data
        # Name set for outlet in phone app
        self.name = data[3].decode('utf-8')
        # 'Manufacturer-partial MAC' as unique ID (e.g. 'ECO-123456')
        self.ident = data[2].decode('utf-8')

        # Read-only fields surfaced for Home Assistant device info. These DO NOT
        # alter the control protocol -- they only decode bytes already present in
        # the discovery beacon.
        #
        # data[25] (pkt[-3]) is the real 18-byte ASCII MAC -- also the discovery
        # dedup key (discovery.py). Used as the HA unique_id.
        self.mac = data[25].decode('ascii', 'ignore').strip().strip('\x00').strip()
        # data[1] (6 bytes) is the firmware/build id field. IMPORTANT: this same
        # field is echoed verbatim back into the control frame in send_payload()
        # (self.plug_data[1]); it is read here ONLY for display. Never change how
        # plug_data[1] is packed or on/off control breaks. Semantics unconfirmed on
        # TM-050B hardware, so it is surfaced as an opaque hex "fw/build id".
        self.fw_build = data[1].hex()

        # Serializes the blocking public ops (turn_on/turn_off/is_on/stop) so the
        # same plug is never driven from two threads at once -- Home Assistant
        # polls state and sends commands from separate executor workers, which
        # would otherwise race on the shared socket / _pending / recv thread.
        # Reentrant so is_on() can call stop() while holding it.
        self._lock = RLock()

        self._pending = {}

        self._connected = False
        self._connected_timeout = 0


    def __repr__(self):
        def class_decor(s):
            return '## %s ##' %s
        return pprint.pformat(
                (class_decor(self.__class__.__name__), self.plug_data[3])
                )

    def _connect(self):
        if self._connected:
            self._connected_timeout = time.time() + self.CONNECTION_TIMEOUT
            return

        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.connect((self.plug_data[-2], self.plug_data[-1]))

        self._connected = True
        self._connected_timeout = time.time() + self.CONNECTION_TIMEOUT

        self._start()

    def _timeout_connection(self, from_recv_thread=False):
        if not self._connected or time.time() < self._connected_timeout:
            return False

        # The timeout has occurred
        # stop the thread
        if not from_recv_thread:
            self._stop()
        else:
            self._running = False

        # close the connection
        self._socket.close()
        self._connected = False

        return True

    def _start(self):
        self._pending = {}
        self._running = True
        self._thread = Thread(target=self._recv_thread)
        self._thread.start()

    def _stop(self):
        self._running = False
        self._thread.join()

    def stop(self):
        with self._lock:
            if self._connected:
               self._connected = False
               self._stop()
               self._socket.close()

    def _recv_thread(self):
        while self._running:
            if self._timeout_connection(True):
                break

            try:
                self._socket.settimeout(0.1)
                data = self._socket.recv(1000)
                self._socket.settimeout(None)
                
                xid, payload_length = struct.unpack_from('<HH', data, 6)
                payload = bytearray(data[128: 128 + payload_length])
                data = bytearray(data[:128])

                if xid in self._pending:
                    _, _, cb = self._pending[xid]
                    del(self._pending[xid])
                    if cb: cb(data, payload)

            except socket.timeout:
                continue

    def xmit(self, data):
        self._socket.send(data)

    def send_payload(self, flags, command, data, cb = None):
        xid = random.randint(0, 65535)
        main_body = struct.pack('<HLHH6s32s32s32sLLLL',
                flags,
                command,
                xid,
                len(data),
                self.plug_data[1],
                self.plug_data[2],
                self.plug_data[3],
                self.plug_data[4],
                0,      # The plug returns data in this field
                int(time.time() * 1000) & 0xffffffff,
                0,
                0x0d5249ae)

        self._pending[xid] = (main_body, data, cb)
        self.xmit(main_body + data)
        self.xmit(main_body + data)
        self.xmit(main_body + data)

    def turn_on(self):
        with self._lock:
            self._connect()
            self.send_payload(0x16, 0x05, b'\x01\x01')

    def turn_off(self):
        with self._lock:
            self._connect()
            self.send_payload(0x16, 0x05, b'\x01\x00')

    def is_on(self):
        with self._lock:
            self._connect()

            # create an event which we can wait upon
            e = Event()
            state = [ False ]
            def cb(packet, payload):
                state[0] = payload[1] == 1
                e.set()
            for i in range(10):
                self.send_payload(0x17, 0x05, b'', cb)
                if e.wait(1):
                    break
                self.stop()
                self._connect()
            return state[0]
