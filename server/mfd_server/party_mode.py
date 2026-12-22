"""Persistent toggle for HAL 9000 / USS Discovery Party Mode.

Default is OFF (everyday Boeing 767 EFIS mode). State is stored in
/var/lib/mfd-server/party-mode.json (override with MFD_PARTY_MODE_FILE).
If the file is missing or unreadable, party mode defaults safely to OFF.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger("mfd.party")

PARTY_PATH = os.environ.get("MFD_PARTY_MODE_FILE", "/var/lib/mfd-server/party-mode.json").strip() \
    or "/var/lib/mfd-server/party-mode.json"

_lock = threading.Lock()
_state: dict = {"loaded": False, "enabled": False, "updated_ts": 0}


def _load_locked() -> None:
    p = Path(PARTY_PATH)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            _state["enabled"] = bool(raw.get("enabled", False))
            _state["updated_ts"] = int(raw.get("updated_ts", 0))
    except FileNotFoundError:
        _state["enabled"] = False
        _state["updated_ts"] = 0
    except Exception as exc:
        log.warning("Could not read %s (%s); defaulting party mode OFF", p, exc)
        _state["enabled"] = False
    _state["loaded"] = True


def is_enabled() -> bool:
    with _lock:
        if not _state["loaded"]:
            _load_locked()
        return bool(_state["enabled"])


def get_state() -> dict:
    with _lock:
        if not _state["loaded"]:
            _load_locked()
        return {
            "enabled": bool(_state["enabled"]),
            "updated_ts": int(_state["updated_ts"]),
        }


def set_enabled(enabled: bool) -> dict:
    val = bool(enabled)
    now = int(time.time())
    payload = {"enabled": val, "updated_ts": now}
    p = Path(PARTY_PATH)
    with _lock:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".party-", dir=str(p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o640)
            os.replace(tmp, str(p))
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        _state["enabled"] = val
        _state["updated_ts"] = now
        _state["loaded"] = True
    log.info("HAL 9000 Party Mode set to %s", "ON" if val else "OFF")
    return {"enabled": val, "updated_ts": now}
