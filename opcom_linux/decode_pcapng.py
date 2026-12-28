#!/usr/bin/env python3
"""
Decode Linux usbmon pcapng captures of an OP-COM USB V2 (FT232R, 0403:6001)
into reassembled OP-COM binary frames and annotated MS-CAN / GMLAN traffic.

Usage:
  python3 tools/decode_opcom_pcapng.py capture.pcapng [output.txt]
"""

import gzip
import struct
import sys


def load_pcapng_bytes(path: str) -> bytes:
    if path.endswith(".gz"):
        with gzip.open(path, "rb") as f:
            buf = f.read()
    else:
        with open(path, "rb") as f:
            buf = f.read()
    idx = buf.find(b"\x0a\x0d\x0d\x0a")
    if idx < 0:
        raise ValueError(f"No pcapng Section Header Block found in {path}")
    return buf[idx:]


def decode_opcom_frames(buf: bytes):
    chunks = []
    pos = 0
    t0 = None
    while pos + 8 <= len(buf):
        btype, blen = struct.unpack_from("<II", buf, pos)
        if blen < 12 or pos + blen > len(buf):
            break
        if btype == 0x00000006:  # Enhanced Packet Block
            _, _, _, cap_len, _ = struct.unpack_from("<IIIII", buf, pos + 8)
            pkt = buf[pos + 28 : pos + 28 + cap_len]
            if len(pkt) >= 64:
                (
                    _urb_id, utype, xfer, ep, _dev, _bus,
                    _fsetup, _fdata, ts_s, ts_us, _status, _length, len_cap
                ) = struct.unpack_from("<QBBBBHbbqiiII", pkt, 0)
                data = pkt[64 : 64 + len_cap]
                if xfer == 3 and data and ep in (0x02, 0x81):
                    ts = ts_s + ts_us * 1e-6
                    if t0 is None:
                        t0 = ts
                    dt = ts - t0
                    if ep == 0x02 and utype == ord("S"):
                        chunks.append((dt, "TX", data))
                    elif ep == 0x81 and utype == ord("C"):
                        payload = bytearray()
                        for off in range(0, len(data), 64):
                            c = data[off : off + 64]
                            if len(c) > 2:
                                payload.extend(c[2:])
                        if payload:
                            chunks.append((dt, "RX", bytes(payload)))
        pos += blen

    state = {"TX": bytearray(), "RX": bytearray()}
    start_t = {"TX": None, "RX": None}
    frames = []
    for dt, d, data in chunks:
        for b in data:
            if not state[d]:
                start_t[d] = dt
            state[d].append(b)
            if len(state[d]) >= 2:
                plen = state[d][0] | (state[d][1] << 8)
                if plen == 0 or plen > 512:
                    state[d].clear()
                    continue
                if len(state[d]) == plen + 3:
                    pkt = bytes(state[d])
                    if (sum(pkt[:-1]) & 0xFF) == pkt[-1]:
                        frames.append((start_t[d], d, pkt[2:-1]))
                    state[d].clear()
    return frames


def format_frame(idx: int, dt: float, direction: str, pay: bytes) -> str:
    asc = "".join(chr(c) if 32 <= c < 127 else "." for c in pay)
    note = ""
    if direction == "TX" and len(pay) == 14 and pay[0] in (0x90, 0x9F):
        cid = struct.unpack_from("<I", pay, 1)[0]
        note = f"  ; CAN TX 0x{cid:03X} [{pay[5]}] {pay[6:14].hex(' ')}"
    elif direction == "RX" and len(pay) == 14 and pay[0] == 0x91:
        cid = struct.unpack_from(">I", pay, 1)[0]
        note = f"  ; CAN RX 0x{cid:03X} [{pay[5]}] {pay[6:14].hex(' ')}"
    return f"{idx:4d} {dt:7.3f} {direction} [{len(pay):2d}]: {pay.hex(' ')}  |{asc}|{note}"


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <capture.pcapng[.gz]> [output.txt]", file=sys.stderr)
        sys.exit(1)
    buf = load_pcapng_bytes(sys.argv[1])
    frames = decode_opcom_frames(buf)
    lines = [format_frame(i, dt, d, p) for i, (dt, d, p) in enumerate(frames)]
    if len(sys.argv) >= 3:
        with open(sys.argv[2], "w") as f:
            f.write("\n".join(lines) + "\n")
        print(f"Wrote {len(lines)} decoded frames to {sys.argv[2]}")
    else:
        print("\n".join(lines))


if __name__ == "__main__":
    main()
