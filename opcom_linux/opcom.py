"""Direct Linux OP-COM USB V2 (FT232R + PIC18F458 FW 1.95) CAN / ISO-TP transport.

Zero external dependencies (stdlib termios/fcntl/select only).
Wire protocol:
  Serial: 500000 bps, 8N1, DTR=1, RTS=1
  Frame:  [len_lo, len_hi] [payload (len bytes)] [checksum = sum(all preceding) & 0xFF]
  Reply:  cmd_reply = cmd_req | 0x40
  TX CAN: 90 <id_le32> <dlc> <8 data bytes>  -> ACK: d0 <id_lo> 00
  RX CAN: 91 <id_be32> <dlc> <8 data bytes>
"""
from __future__ import annotations

import fcntl
import os
import select
import struct
import termios
import time


def decode_stmin(stmin_byte: int) -> float:
    """Decode ISO 15765-2 Flow Control STmin byte to seconds."""
    if 0x00 <= stmin_byte <= 0x7F:
        return stmin_byte / 1000.0
    if 0xF1 <= stmin_byte <= 0xF9:
        return (stmin_byte - 0xF0) * 0.0001
    return 0.020




def build_isotp_tx_frames(
    tx_id: int,
    payload: bytes,
    pad_byte: int = 0x00,
    sf_pad_byte: int = 0x55,
    cf_opcode: int = 0x9F,
) -> list[dict]:
    """
    Segment a KWP2000/GMLAN payload into 8-byte ISO-TP CAN frames + OP-COM TX packets.
    Matches VAUX-COM capture in traces/opcom/2026-11-23_07_opera_program_audio_index_02104.txt:
      - First Frame uses OP-COM opcode 0x90 (reply 0xD0)
      - Consecutive Frames use OP-COM opcode 0x9F (reply 0xDF) and 0x00 trailing padding
    """
    n = len(payload)
    if n == 0 or n > 4095:
        raise ValueError(f"ISO-TP payload length must be 1..4095 bytes (got {n})")

    frames: list[dict] = []
    if n <= 7:
        data = bytes([n]) + payload + bytes([sf_pad_byte]) * (7 - n)
        opcom_payload = bytes([0x90]) + struct.pack("<I", tx_id) + b"\x08" + data
        frames.append(
            {
                "index": 0,
                "type": "SF",
                "seq": 0,
                "can_id": tx_id,
                "can_id_hex": f"0x{tx_id:03X}",
                "opcode": 0x90,
                "opcode_hex": "0x90",
                "dlc": 8,
                "data": data,
                "data_hex": data.hex(" "),
                "opcom_payload": opcom_payload,
                "opcom_payload_hex": opcom_payload.hex(" "),
            }
        )
        return frames

    # First Frame (FF): 1<len_hi_nibble> <len_lo> + first 6 bytes
    ff_data = bytes([0x10 | ((n >> 8) & 0x0F), n & 0xFF]) + payload[:6]
    ff_opcom = bytes([0x90]) + struct.pack("<I", tx_id) + b"\x08" + ff_data
    frames.append(
        {
            "index": 0,
            "type": "FF",
            "seq": 0,
            "can_id": tx_id,
            "can_id_hex": f"0x{tx_id:03X}",
            "opcode": 0x90,
            "opcode_hex": "0x90",
            "dlc": 8,
            "data": ff_data,
            "data_hex": ff_data.hex(" "),
            "opcom_payload": ff_opcom,
            "opcom_payload_hex": ff_opcom.hex(" "),
        }
    )

    # Consecutive Frames (CF): 21..2f, 20..2f, ...
    seq = 1
    idx = 1
    for off in range(6, n, 7):
        chunk = payload[off : off + 7]
        cf_data = bytes([0x20 | seq]) + chunk + bytes([pad_byte]) * (7 - len(chunk))
        cf_opcom = bytes([cf_opcode]) + struct.pack("<I", tx_id) + b"\x08" + cf_data
        frames.append(
            {
                "index": idx,
                "type": "CF",
                "seq": seq,
                "can_id": tx_id,
                "can_id_hex": f"0x{tx_id:03X}",
                "opcode": cf_opcode,
                "opcode_hex": f"0x{cf_opcode:02X}",
                "dlc": 8,
                "data": cf_data,
                "data_hex": cf_data.hex(" "),
                "opcom_payload": cf_opcom,
                "opcom_payload_hex": cf_opcom.hex(" "),
            }
        )
        seq = (seq + 1) & 0x0F
        idx += 1
    return frames



class OpCom:
    def __init__(self, port="/dev/ttyUSB0", byte_delay=0.002):
        self.port = port
        self.byte_delay = byte_delay
        self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self._configure_serial()
        self._rxbuf = bytearray()
        # How long send_can waits for the OP-COM's TX acknowledgement. Now and then the PIC drops
        # a command while it is busy with bus traffic and never answers; the DAB modes lower this
        # so a lost frame costs one ring turn instead of a 0.5 s stall (2026-12-05).
        self.tx_timeout = 0.5
        # Optional passive capture: when capturing is True, read_frame appends every CAN RX frame
        # it returns as (t_monotonic, can_id, data) to rx_capture. Lets a theft op double as a
        # bus sniff on the single OP-COM port (see tools for the PIN->ID experiment).
        self.capturing = False
        self.rx_capture: list = []

    def _configure_serial(self):
        attrs = termios.tcgetattr(self.fd)
        # Raw 8N1 @ 500000 bps
        attrs[0] = 0  # iflag
        attrs[1] = 0  # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # cflag
        attrs[3] = 0  # lflag
        attrs[4] = termios.B500000  # ispeed
        attrs[5] = termios.B500000  # ospeed
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)

        # Pulse DTR & RTS low then high to cleanly reset PIC18F458 every time
        modem_bits = struct.pack("I", termios.TIOCM_DTR | termios.TIOCM_RTS)
        fcntl.ioctl(self.fd, termios.TIOCMBIC, modem_bits)
        time.sleep(0.15)
        fcntl.ioctl(self.fd, termios.TIOCMBIS, modem_bits)
        termios.tcflush(self.fd, termios.TCIOFLUSH)
        time.sleep(1.0)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def close(self):
        if self.fd is not None:
            try:
                self.cmd(b"\x82\x02", expect_reply=False)
                self.cmd(b"\x8e\x02", expect_reply=False)
            except Exception:
                pass
            os.close(self.fd)
            self.fd = None

    @staticmethod
    def encode_frame(payload: bytes) -> bytes:
        hdr = struct.pack("<H", len(payload))
        body = hdr + payload
        chk = sum(body) & 0xFF
        return body + bytes([chk])

    def write_frame(self, payload: bytes):
        raw = self.encode_frame(payload)
        if self.byte_delay > 0:
            for b in raw:
                os.write(self.fd, bytes([b]))
                time.sleep(self.byte_delay)
        else:
            os.write(self.fd, raw)

    def _fill_rx(self, timeout: float):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if r:
            try:
                chunk = os.read(self.fd, 4096)
                if chunk:
                    self._rxbuf.extend(chunk)
            except BlockingIOError:
                pass

    def read_frame(self, timeout: float = 0.5):
        deadline = time.monotonic() + timeout
        while True:
            if len(self._rxbuf) >= 3:
                plen = self._rxbuf[0] | (self._rxbuf[1] << 8)
                if plen == 0 or plen > 512:
                    # Resync on invalid length
                    del self._rxbuf[0]
                    continue
                if len(self._rxbuf) >= plen + 3:
                    pkt = bytes(self._rxbuf[: plen + 3])
                    del self._rxbuf[: plen + 3]
                    if (sum(pkt[:-1]) & 0xFF) == pkt[-1]:
                        frame = pkt[2:-1]
                        if self.capturing and len(frame) >= 6 and frame[0] == 0x91:
                            cid, data = self.parse_can_rx(frame)
                            self.rx_capture.append((time.monotonic(), cid, bytes(data)))
                        return frame
                    # Bad checksum; keep looking
                    continue
            rem = deadline - time.monotonic()
            if rem <= 0:
                return None
            self._fill_rx(min(rem, 0.05))

    def cmd(self, payload: bytes, timeout: float = 0.5, expect_reply: bool = True):
        self.write_frame(payload)
        if not expect_reply:
            return None
        want = (payload[0] + 0x40) & 0xFF
        deadline = time.monotonic() + timeout
        rx_can = []
        while time.monotonic() < deadline:
            f = self.read_frame(max(0.01, deadline - time.monotonic()))
            if f is None:
                break
            if f[0] == want:
                return f, rx_can
            if f[0] == 0x91 and len(f) >= 6:
                rx_can.append(self.parse_can_rx(f))
        return None, rx_can

    @staticmethod
    def parse_can_rx(frame: bytes):
        # 91 <id_be32> <dlc> <8 bytes>
        can_id = struct.unpack_from(">I", frame, 1)[0]
        dlc = frame[5]
        data = frame[6 : 6 + min(dlc, 8)]
        return can_id, data

    def init_interface(self, retries: int = 2):
        for attempt in range(retries + 1):
            id_resp, _ = self.cmd(b"\xab", timeout=1.0)
            fw_resp, _ = self.cmd(b"\xaa", timeout=1.0)
            if id_resp and fw_resp:
                iface_id = id_resp[1:].decode("ascii", errors="replace")
                fw_ver = f"{fw_resp[1]:x}.{fw_resp[2]:02x}"
                return iface_id, fw_ver
            if attempt < retries:
                # Safely reset PIC18F458 via DTR/RTS pulse and retry
                self._rxbuf.clear()
                self._configure_serial()
        raise RuntimeError("No response from OP-COM after reset retries (check USB/OBD cable)")

    def open_mscan(self, filters=None, promiscuous=False):
        # Exact MS-CAN (Pins 3/11, 95.238 kbps) setup sequence from VAUX-COM capture
        for seq in [
            b"\xac\x01",
            b"\x74",
            b"\x73\x01\x00\xfb",
            b"\x73\x02\x30\xec",
            b"\x73\x03",
            b"\x8e\x02",
            b"\x84\x02",
            b"\x20\x22",
            b"\x20\x24",
            b"\x8e\x01",
            b"\x81\x06",  # 95.238 kbps MS-CAN
        ]:
            resp, _ = self.cmd(seq, timeout=0.5)
            if resp is None:
                raise RuntimeError(f"OP-COM init step {seq.hex()} timed out")

        if promiscuous:
            masks = [0x00000000, 0x00000000]
            flt = [0, 0, 0, 0, 0, 0]
        else:
            masks = [0xFFFFFFFF, 0xFFFFFFFF]
            flt = list(filters or [])
            while len(flt) < 6:
                flt.append(0x00000000)

        self.cmd(b"\x83\x01" + struct.pack("<I", masks[0]))
        self.cmd(b"\x83\x02" + struct.pack("<I", masks[1]))
        for idx, cid in enumerate(flt[:6], start=3):
            self.cmd(bytes([0x83, idx]) + struct.pack("<I", cid))

        self.cmd(b"\x82\x03")
        self.cmd(b"\x82\x01")

    def open_lscan(self, filters=None, promiscuous=False):
        """Single-wire LS-CAN (OBD pin 1, 33.3 kbps). Relay/bitrate sequence from OPCOM_PROTOCOL.md.

        Verified live on the car 2026-12-13 (traces/2026-12-13_ecu/ls_sniff_keyon.log).
        """
        for seq in [
            b"\xac\x01",
            b"\x74",
            b"\x73\x01\x00\xfb",
            b"\x73\x02\x30\xec",
            b"\x73\x03",
            b"\x8e\x02",
            b"\x84\x02",
            b"\x20\x21",
            b"\x84\x03",
            b"\x81\x08\x04\x3c\x03\x03\x03",  # 33.3 kbps SW-CAN
        ]:
            resp, _ = self.cmd(seq, timeout=0.5)
            if resp is None:
                raise RuntimeError(f"OP-COM LS-CAN init step {seq.hex()} timed out")
        masks = [0x00000000, 0x00000000] if promiscuous else [0xFFFFFFFF, 0xFFFFFFFF]
        flt = [0] * 6 if promiscuous else (list(filters or []) + [0] * 6)[:6]
        self.cmd(b"\x83\x01" + struct.pack("<I", masks[0]))
        self.cmd(b"\x83\x02" + struct.pack("<I", masks[1]))
        for idx, cid in enumerate(flt, start=3):
            self.cmd(bytes([0x83, idx]) + struct.pack("<I", cid))
        self.cmd(b"\x82\x03")
        self.cmd(b"\x82\x01")

    def send_can(self, can_id: int, data: bytes, opcode: int = 0x90):
        padded = (data + b"\x00" * 8)[:8]
        pkt = bytes([opcode]) + struct.pack("<I", can_id) + bytes([len(data)]) + padded
        return self.cmd(pkt, timeout=self.tx_timeout)

    def read_can_for(self, duration: float):
        out = []
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            f = self.read_frame(max(0.01, deadline - time.monotonic()))
            if f is None:
                break
            if f[0] == 0x91 and len(f) >= 6:
                out.append(self.parse_can_rx(f))
        return out

    def kwp_request(self, tx_id: int, rx_id: int, payload: bytes, timeout: float = 0.8):
        # Single-frame ISO-TP request
        assert len(payload) <= 7
        frame = bytes([len(payload)]) + payload + b"\x55" * (7 - len(payload))
        _, buffered = self.send_can(tx_id, frame)
        deadline = time.monotonic() + timeout
        result = bytearray()
        expected_len = None

        def handle(cid, d):
            nonlocal expected_len
            if cid != rx_id or not d:
                return False
            pci = d[0] >> 4
            if pci == 0:  # Single frame
                n = d[0] & 0x0F
                result.extend(d[1 : 1 + n])
                return True
            elif pci == 1:  # First frame
                expected_len = ((d[0] & 0x0F) << 8) | d[1]
                result.extend(d[2:8])
                # Send Flow Control (CTS) and process any CFs received before the TX ACK
                _, fc_buffered = self.send_can(tx_id, b"\x30\x00\x00\x00\x00\x00\x00\x00")
                for bcid, bd in fc_buffered:
                    if handle(bcid, bd):
                        return True
                return False
            elif pci == 2:  # Consecutive frame
                result.extend(d[1:8])
                if expected_len is not None and len(result) >= expected_len:
                    del result[expected_len:]
                    return True
            return False

        for cid, d in buffered:
            if handle(cid, d):
                return bytes(result)

        while time.monotonic() < deadline:
            f = self.read_frame(max(0.01, deadline - time.monotonic()))
            if f is None:
                continue
            if f[0] == 0x91 and len(f) >= 6:
                cid, d = self.parse_can_rx(f)
                if handle(cid, d):
                    return bytes(result)
        return bytes(result) if result else None

    def kwp_request_pending(self, tx_id: int, rx_id: int, payload: bytes, timeout: float = 3.0):
        """Single-frame KWP request (0x55 padding, like VAUX-COM) that tolerates 0x7F <sid> 0x78 ResponsePending."""
        assert len(payload) <= 7
        frame = bytes([len(payload)]) + payload + b"\x55" * (7 - len(payload))
        _, buffered = self.send_can(tx_id, frame)
        return self._recv_isotp_response(tx_id, rx_id, buffered, timeout=timeout, req_sid=payload[0])

    def read_dpid(self, tx_id: int, dpid_rx_id: int, dpids: list[int], wait: float = 0.6):
        # Service 0xAA 0x01 (sendOneResponse) or 0xAA 0x03 (slow rate)
        # Try 0xAA 0x01 first (single shot, clean!)
        req = bytes([0xAA, 0x01]) + bytes(dpids[:5])
        frame = bytes([len(req)]) + req + b"\x00" * (7 - len(req))
        _, buffered = self.send_can(tx_id, frame)
        found = {}
        for cid, d in buffered:
            if cid == dpid_rx_id and d:
                found[d[0]] = d[1:]
        for cid, d in self.read_can_for(wait):
            if cid == dpid_rx_id and d:
                found[d[0]] = d[1:]
        return found

    def _recv_isotp_response(
        self,
        tx_id: int,
        rx_id: int,
        buffered: list[tuple[int, bytes]],
        timeout: float = 2.0,
        req_sid: int | None = None,
    ) -> bytes | None:
        """Receive a single-frame or multi-frame ISO-TP KWP response, handling 0x7F <sid> 0x78 ResponsePending."""
        deadline = time.monotonic() + timeout
        result = bytearray()
        expected_len = None

        def handle(cid: int, d: bytes) -> bool:
            nonlocal expected_len, deadline
            if cid != rx_id or not d:
                return False
            pci = d[0] >> 4
            if pci == 0:  # Single frame
                n = d[0] & 0x0F
                sf = d[1 : 1 + n]
                # KWP ResponsePending (0x7F <sid> 0x78): extend deadline and wait for final reply
                if len(sf) >= 3 and sf[0] == 0x7F and sf[2] == 0x78 and (req_sid is None or sf[1] == req_sid):
                    deadline = max(deadline, time.monotonic() + 5.0)
                    return False
                result.clear()
                result.extend(sf)
                return True
            elif pci == 1:  # First frame
                expected_len = ((d[0] & 0x0F) << 8) | d[1]
                result.clear()
                result.extend(d[2:8])
                _, fc_buffered = self.send_can(tx_id, b"\x30\x00\x00\x00\x00\x00\x00\x00")
                for bcid, bd in fc_buffered:
                    if handle(bcid, bd):
                        return True
                return False
            elif pci == 2:  # Consecutive frame
                result.extend(d[1:8])
                if expected_len is not None and len(result) >= expected_len:
                    del result[expected_len:]
                    return True
            return False

        for cid, d in buffered:
            if handle(cid, d):
                return bytes(result)

        while time.monotonic() < deadline:
            f = self.read_frame(max(0.01, deadline - time.monotonic()))
            if f is None:
                continue
            if f[0] == 0x91 and len(f) >= 6:
                cid, d = self.parse_can_rx(f)
                if handle(cid, d):
                    return bytes(result)
        return bytes(result) if result else None

    def _wait_flow_control(
        self,
        rx_id: int,
        buffered: list[tuple[int, bytes]],
        fc_timeout: float = 1.0,
    ) -> tuple[int, int, list[tuple[int, bytes]]]:
        """Wait for ISO-TP Flow Control (30 <bs> <stmin>) from rx_id. Returns (block_size, stmin, leftover_rx)."""
        leftover: list[tuple[int, bytes]] = []
        waits = 0

        def check_fc(cid: int, d: bytes):
            nonlocal waits
            if cid != rx_id or len(d) < 3 or (d[0] >> 4) != 0x3:
                leftover.append((cid, d))
                return None
            fs = d[0] & 0x0F
            if fs == 0x0:  # CTS
                return (d[1], d[2])
            if fs == 0x1:  # WAIT
                waits += 1
                if waits > 10:
                    raise RuntimeError("ISO-TP Flow Control WAIT limit exceeded")
                return "WAIT"
            if fs == 0x2:  # OVERFLOW
                raise RuntimeError("ISO-TP Flow Control OVERFLOW from ECU")
            raise RuntimeError(f"Unknown ISO-TP Flow Control status 0x{fs:X}")

        for idx, (cid, d) in enumerate(buffered):
            res = check_fc(cid, d)
            if isinstance(res, tuple):
                leftover.extend(buffered[idx + 1 :])
                return res[0], res[1], leftover

        deadline = time.monotonic() + fc_timeout
        while time.monotonic() < deadline:
            f = self.read_frame(max(0.01, deadline - time.monotonic()))
            if f is None:
                continue
            if f[0] == 0x91 and len(f) >= 6:
                cid, d = self.parse_can_rx(f)
                res = check_fc(cid, d)
                if isinstance(res, tuple):
                    return res[0], res[1], leftover
                if res == "WAIT":
                    deadline = time.monotonic() + fc_timeout
        raise TimeoutError(f"Timed out waiting for ISO-TP Flow Control from 0x{rx_id:03X}")

    def kwp_send_multiframe(
        self,
        tx_id: int,
        rx_id: int,
        payload: bytes,
        timeout: float = 2.5,
        fc_timeout: float = 1.0,
        min_cf_delay: float = 0.015,
        cf_opcode: int = 0x9F,
        pad_byte: int = 0x00,
    ) -> bytes | None:
        """
        ISO-TP multi-frame TX (and single-frame fallback for <= 7 bytes).
        Sends First Frame with opcode 0x90, waits for Flow Control (30 <bs> <stmin>) from rx_id,
        then sends Consecutive Frames (21..2f, 20..) with opcode 0x9F respecting STmin & BS,
        and returns the ECU's KWP response.
        """
        if not payload or len(payload) > 4095:
            raise ValueError(f"ISO-TP payload length must be 1..4095 bytes (got {len(payload)})")
        if len(payload) <= 7:
            return self.kwp_request(tx_id, rx_id, payload, timeout=timeout)

        frames = build_isotp_tx_frames(tx_id, payload, pad_byte=pad_byte, cf_opcode=cf_opcode)
        ff = frames[0]
        cfs = frames[1:]

        ack, buffered = self.send_can(tx_id, ff["data"], opcode=ff["opcode"])
        if ack is None:
            raise RuntimeError("OP-COM did not ACK ISO-TP First Frame")

        block_size, stmin_byte, rx_extra = self._wait_flow_control(rx_id, buffered, fc_timeout=fc_timeout)
        cf_delay = max(decode_stmin(stmin_byte), min_cf_delay)

        sent_in_block = 0
        for i, cf in enumerate(cfs):
            if cf_delay > 0:
                time.sleep(cf_delay)
            ack, cf_buf = self.send_can(tx_id, cf["data"], opcode=cf["opcode"])
            if ack is None:
                raise RuntimeError(f"OP-COM did not ACK ISO-TP Consecutive Frame #{cf['index']} (seq=0x{cf['seq']:X})")
            rx_extra.extend(cf_buf)
            sent_in_block += 1

            # Respect non-zero Block Size if more consecutive frames remain
            if block_size > 0 and sent_in_block >= block_size and (i + 1) < len(cfs):
                block_size, stmin_byte, rx_extra = self._wait_flow_control(rx_id, rx_extra, fc_timeout=fc_timeout)
                cf_delay = max(decode_stmin(stmin_byte), min_cf_delay)
                sent_in_block = 0

        return self._recv_isotp_response(tx_id, rx_id, rx_extra, timeout=timeout, req_sid=payload[0])
