# OP-COM USB V2 Wire Protocol (Linux, FT232R + PIC18F458 FW 1.95)

Reverse-engineered from live Linux `usbmon` USB captures of VAUX-COM / OP-COM communicating with Opel Astra-H modules across HS-CAN, MS-CAN, and SW-CAN (LS-CAN).

## 1. Serial Framing

- **Port:** FTDI `FT232R` (`/dev/ttyUSB*`), `500000 bps`, `8N1`, raw mode.
- **Reset:** Pulse `DTR` + `RTS` low (`150 ms`) then high, flush, wait `1.0 s` to cleanly reset the `PIC18F458`.
- **Packet format:**
  ```text
  [len_lo, len_hi]  [payload (len bytes)]  [checksum = sum(all preceding bytes) & 0xFF]
  ```
- **Reply convention:** Every command `cmd` answers with `cmd | 0x40` (e.g., `0xAB → 0xEB`, `0x90 → 0xD0`, `0x9F → 0xDF`).
- **Unsolicited CAN RX:** `0x91 <id_be32> <dlc> <8 data bytes>` (note big-endian 32-bit CAN ID on RX!).
- **CAN TX:** `0x90 <id_le32> <dlc> <8 data bytes>` → ACK `0xD0 <id_lo> <status>` (note little-endian 32-bit CAN ID on TX!). Multi-frame ISO-TP consecutive frames also accept opcode `0x9F` → ACK `0xDF`.

## 2. Identification & Bus Initialization Sequences

- **Identify interface:** `0xAB` (interface ID string) and `0xAA` (firmware version `[major, minor]`).
- **Common pre-init:** `ac 01`, `74`, `73 01 00 fb`, `73 02 30 ec`, `73 03`, `8e 02`, `84 02`.
- **Bus relay + bitrate selection:**
  - **HS-CAN (500 kbps, OBD pins 6/14):** `20 22`, `20 23`, `8e 01`, `81 02`
  - **MS-CAN (95.238 kbps, OBD pins 3/11):** `20 22`, `20 24`, `8e 01`, `81 06`
  - **SW-CAN / LS-CAN (33.3 kbps, OBD pin 1):** `20 21`, `84 03`, `81 08 04 3c 03 03 03`
- **Hardware RX masks & filters (6 slots across PIC18F458's 2 RX buffers):**
  - `83 01 <mask0_le32>`, `83 02 <mask1_le32>` (`0xFFFFFFFF` = exact match, `0x00000000` = promiscuous)
  - `83 03 <flt0_le32>` .. `83 08 <flt5_le32>`
- **Enable CAN:** `82 03`, `82 01` (disable/close: `82 02`, `8e 02`).

## 3. PIC18F458 Timing & Reliability Gotchas

- **UART byte pacing (`byte_delay`):** The PIC18F458 has only a 2-byte hardware UART RX FIFO. `2.0 ms` per byte is VAUX-COM's proven safe pacing on HS-CAN (~38–46 ms per CAN frame, tested over 9,000+ frames with 0 drops). Faster pacing (`0.25 ms` on MS-CAN) works on lightly loaded buses when tested carefully, but too-short delays overflow the PIC UART FIFO.
- **FTDI latency timer:** Setting `ASYNC_LOW_LATENCY` via `TIOCGSERIAL`/`TIOCSSERIAL` drops Linux USB RX batching from `16 ms` to `1 ms` without root.
- **Hardware filtering matters:** Always program tight hardware RX filters (`0xFFFFFFFF` masks + target reply IDs) during flashing or multi-frame ISO-TP transfers so unrelated bus traffic cannot overflow the PIC's 2-slot RX buffer.
