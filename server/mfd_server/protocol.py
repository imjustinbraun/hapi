from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

PROTO_VERSION = 1


def now_epoch() -> int:
    return int(time.time())


def now_ms() -> int:
    return int(time.time() * 1000)


def utc_offset_s(tz_name: str) -> int:
    dt = datetime.now(ZoneInfo(tz_name))
    off = dt.utcoffset()
    return int(off.total_seconds()) if off else 0


def msg_config(
    profile: str,
    pages: list[dict],
    home_page: str,
    tz_name: str,
    min_font_px: int = 28,
    max_streams: int = 1,
) -> dict:
    return {
        "v": PROTO_VERSION,
        "t": "config",
        "profile": profile,
        "pages": pages,
        "home_page": home_page,
        "clock": {
            "epoch_ms": now_ms(),
            "tz": tz_name,
            "utc_offset_s": utc_offset_s(tz_name),
        },
        "min_font_px": min_font_px,
        "night": {"start": "22:00", "end": "06:00", "brightness": 0.6},
        "stale_defaults": {"sensor_s": 900, "weather_s": 1800},
        "max_streams": max_streams,
    }


def msg_page(page_id: str, rev: int, title: str, widgets: list[dict], background: bool = False) -> dict:
    msg = {
        "v": PROTO_VERSION,
        "t": "page",
        "page_id": page_id,
        "rev": rev,
        "title": title,
        "widgets": widgets,
    }
    if background:
        # Sent only to fill the client's local page cache (rotation); never changes the shown page.
        msg["background"] = True
    return msg


def msg_goto(page_id: str, hold_s: int = 0) -> dict:
    return {"v": PROTO_VERSION, "t": "goto", "page_id": page_id, "hold_s": hold_s}


def msg_sound(name: str, url: str = "") -> dict:
    msg = {"v": PROTO_VERSION, "t": "sound", "name": name}
    if url:
        msg["url"] = url
    return msg


def msg_patch(page_id: str, rev: int, ops: list[dict]) -> dict:
    return {
        "v": PROTO_VERSION,
        "t": "patch",
        "page_id": page_id,
        "rev": rev,
        "ops": ops,
    }


def msg_alerts(active: list[dict]) -> dict:
    return {
        "v": PROTO_VERSION,
        "t": "alerts",
        "active": active,
    }


def msg_ping() -> dict:
    return {"v": PROTO_VERSION, "t": "ping", "ts": now_epoch()}


def msg_time(tz_name: str) -> dict:
    return {
        "v": PROTO_VERSION,
        "t": "time",
        "epoch_ms": now_ms(),
        "utc_offset_s": utc_offset_s(tz_name),
    }


def diff_widgets(old_widgets: list[dict], new_widgets: list[dict]) -> list[dict] | None:
    """Compute patch ops if widget list structure matches; else return None for full page."""
    if len(old_widgets) != len(new_widgets):
        return None
    ops: list[dict] = []
    for old_w, new_w in zip(old_widgets, new_widgets):
        if old_w.get("id") != new_w.get("id") or old_w.get("type") != new_w.get("type"):
            return None
        changed: dict = {}
        keys = set(old_w.keys()) | set(new_w.keys())
        for k in keys:
            if k in ("id", "type"):
                continue
            if old_w.get(k) != new_w.get(k):
                changed[k] = new_w.get(k)
        if changed:
            ops.append({"id": new_w["id"], "set": changed})
    return ops
