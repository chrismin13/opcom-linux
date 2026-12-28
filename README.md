# opcom-linux

Zero-dependency Linux Python driver, ISO-TP / KWP2000 transport, sleep inhibitor, and trace-decoding tools for **OP-COM USB V2** (`FT232R` + `PIC18F458` FW 1.95) interfaces on **HS-CAN (500 kbps)**, **MS-CAN (95.238 kbps)**, and **SW-CAN / LS-CAN (33.3 kbps)**.

Shared transport library used across sibling Opel/GM and Siemens C16x ECU reverse-engineering repos (`../siemens-c16x-re`, `../EHUConnect`, and future GID/CID, CIM, and Opera repos).

## Contents

| Path | Purpose |
|---|---|
| [`opcom_linux/opcom.py`](opcom_linux/opcom.py) | `OpCom` serial/CAN/ISO-TP class (`termios`/`fcntl`/`select` only — zero external dependencies) |
| [`opcom_linux/keep_awake.py`](opcom_linux/keep_awake.py) | `KeepAwake` context manager (`systemd-inhibit` / desktop idle inhibitor) to prevent laptop sleep during flashing or logging |
| [`opcom_linux/decode_pcapng.py`](opcom_linux/decode_pcapng.py) | Decode Linux `usbmon` `.pcapng` USB captures of OP-COM traffic into human-readable CAN/KWP logs |
| [`opcom_linux/vauxcom_log.py`](opcom_linux/vauxcom_log.py) | Parse VAUX-COM / OP-COM `DebugFiles/` logs |
| [`docs/PROTOCOL.md`](docs/PROTOCOL.md) | Reverse-engineered OP-COM USB V2 wire protocol, bus switching, hardware RX filters, and PIC18F458 timing notes |
| [`tests/test_keep_awake.py`](tests/test_keep_awake.py) | Unit tests for `KeepAwake` (`python3 -m unittest discover tests -v`) |

## Install (editable) or Use Directly

```bash
pip install -e .
python3 -m unittest discover tests -v
```

```python
from opcom_linux import OpCom, KeepAwake

op = OpCom("/dev/ttyUSB0")
iface, fw = op.init_interface()
print(iface, fw)
op.open_mscan(filters=[0x641, 0x541])
```

## Policy: Zero PII

Never commit vehicle VINs, Car Pass / immobiliser codes, personal traces, or keys to this repository.
