"""Decode VAUX-COM `DebugFiles` session logs (raw OP-COM serial traffic).

The files in `C:\\VAUX-COM_120309a+131223d\\DebugFiles\\` are zlib-compressed. Inside, each
record is `<len u16 LE> <len bytes> <1 checksum byte>`. The payload is an OP-COM packet
(see docs/OPCOM_PROTOCOL.md): `90`/`9f` = CAN TX (ID LE32), `91` = CAN RX (ID BE32),
anything else = an interface command or its ack.

Usage:
    python3 -m tools.vauxcom_log raw <file>   # one line per CAN frame / command
    python3 -m tools.vauxcom_log tp  <file>   # ISO-TP reassembled (diagnostic requests/replies)
"""
import struct
import sys
import zlib


def load(path: str) -> bytes:
    b = open(path, "rb").read()
    try:
        return zlib.decompress(b)
    except zlib.error:
        return b


def records(b: bytes):
    i = 0
    while i + 2 <= len(b):
        n = struct.unpack_from("<H", b, i)[0]
        yield b[i + 2:i + 2 + n]
        i += 3 + n


def frames(b: bytes):
    for p in records(b):
        if not p:
            continue
        if p[0] in (0x90, 0x9F) and len(p) >= 6:
            yield "TX", struct.unpack_from("<I", p, 1)[0], p[6:6 + p[5]]
        elif p[0] == 0x91 and len(p) >= 6:
            yield "RX", struct.unpack_from(">I", p, 1)[0], p[6:6 + p[5]]
        else:
            yield "CMD", None, p


def isotp(b: bytes):
    """Reassemble ISO-TP single/first/consecutive frames per (direction, CAN ID)."""
    buf = {}
    for d, cid, data in frames(b):
        if d == "CMD":
            yield d, None, data
            continue
        if not data:
            continue
        t, k = data[0] >> 4, (d, cid)
        if t == 0:
            yield d, cid, bytes(data[1:1 + (data[0] & 15)])
        elif t == 1:
            buf[k] = [((data[0] & 15) << 8) | data[1], bytearray(data[2:])]
        elif t == 2 and k in buf:
            buf[k][1] += data[1:]
            if len(buf[k][1]) >= buf[k][0]:
                yield d, cid, bytes(buf[k][1][:buf[k][0]])
                del buf[k]
        elif t == 3:
            continue
        else:
            yield d, cid, bytes(data)


def main():
    mode, path = sys.argv[1], sys.argv[2]
    b = load(path)
    for d, cid, data in (isotp(b) if mode == "tp" else frames(b)):
        print(d, "" if cid is None else f"{cid:03X}", data.hex(" "))


if __name__ == "__main__":
    main()
