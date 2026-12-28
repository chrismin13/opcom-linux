# AGENTS.md — opcom-linux

Shared, zero-dependency Linux Python library and protocol docs for **OP-COM USB V2** (`FT232R` + `PIC18F458`).

## Rules

- **Zero external runtime dependencies:** Stick to Python stdlib (`termios`, `fcntl`, `select`, `struct`, `os`, `subprocess`).
- **Zero PII:** Never commit vehicle VINs, Car Pass codes, personal logs, or private captures here.
- **Backward compatibility with sibling repos:** `../siemens-c16x-re` and `../EHUConnect` symlink directly to `opcom_linux/opcom.py`, `opcom_linux/keep_awake.py`, `opcom_linux/decode_pcapng.py`, `opcom_linux/vauxcom_log.py`, and `tests/test_keep_awake.py`. Keep public class/function signatures stable and verify tests (`python3 -m unittest discover tests -v`) before committing.
