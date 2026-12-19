from __future__ import annotations

import time
from dataclasses import dataclass

from .ha_client import HAStore

DOOR_ENTITIES: tuple[tuple[str, str], ...] = (
    ("binary_sensor.contact_sensor_b9bc_2", "FRONT"),
    ("binary_sensor.contact_sensor_be8c_2", "OFFICE"),
    ("binary_sensor.contact_sensor_2663_2", "SUNROOM"),
    ("binary_sensor.contact_sensor_25b2_2", "KITCHEN"),
)

ROOM_SPECS: tuple[tuple[str, str, str | None], ...] = (
    ("ALE'S OFFICE", "sensor.wn1820b_temperature_3", "sensor.hvac_target_ale_s_office"),
    ("JUSTIN'S OFFICE", "sensor.office_aqm_temperature", "sensor.hvac_target_justin_s_office"),
    ("KITCHEN", "sensor.wn1820b_temperature_2", "sensor.hvac_target_kitchen"),
    ("LIVING ROOM", "sensor.hvac_living_room_temperature", "sensor.hvac_target_living_room"),
    ("DINING ROOM", "sensor.wn1820b_temperature_7", "sensor.hvac_target_dining"),
    ("MASTER BEDROOM", "sensor.hvac_master_control_temperature", "sensor.hvac_target_master"),
    ("SW GUEST", "sensor.wn1820b_temperature_5", "sensor.hvac_target_sw_guest"),
    ("SE GUEST", "sensor.wn1820b_temperature_1", None),
    ("SUNROOM", "sensor.wn1820b_indoor_temperature", None),
)


@dataclass(frozen=True)
class ClientProfile:
    profile: str
    home_page: str
    pages: tuple[dict, ...]
    min_font_px: int = 28
    max_streams: int = 1


PROFILES: dict[str, ClientProfile] = {
    "ale-office": ClientProfile(
        profile="ale-office",
        home_page="a1",
        pages=(
            {"id": "a1", "dwell_s": 60, "enabled": True},
        ),
        min_font_px=28,
        max_streams=1,
    ),
    "tv-right": ClientProfile(
        profile="tv-right",
        home_page="h1",
        pages=(
            {"id": "h1", "dwell_s": 30, "enabled": True},
            {"id": "a1", "dwell_s": 30, "enabled": True},
        ),
        min_font_px=28,
        max_streams=4,
    ),
}


def get_profile(client_id: str) -> ClientProfile:
    return PROFILES.get(client_id, PROFILES["ale-office"])


def _ha_chip(store: HAStore, now: int) -> dict:
    if not store.connected:
        age = max(0, now - store.last_event_ts) if store.last_event_ts else 9999
        return {"name": "HA", "state": "dead", "age_s": age}
    age = max(0, now - store.last_event_ts) if store.last_event_ts else 0
    state = "ok" if age < 300 else "late"
    return {"name": "HA", "state": state, "age_s": age}


def _outdoor_header(store: HAStore) -> dict:
    val = store.get_float("sensor.hvac_outdoor_temperature")
    src = "NWS"
    if val is None:
        val = store.get_float("sensor.michigan_city_temperature")
    if val is None:
        return {"label": "OUT", "value": "--", "src": src, "stale": True}
    return {"label": "OUT", "value": f"{round(val)}F", "src": src, "stale": False}


def _alarm_annunciator(store: HAStore, wid: str, rect: list[int], now: int) -> dict:
    st = store.get("alarm_control_panel.gaia_gardens_alarm")
    if not st or st.state in ("unknown", "unavailable"):
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "ALARM", "text2": "UNKNOWN", "state": "off", "color": "amber",
            "flash": False, "ts": now, "stale_after_s": 900, "stale": True,
        }
    s = st.state.lower()
    if s == "triggered":
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "ALARM", "text2": "TRIGGERED", "state": "on", "color": "red",
            "flash": True, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
        }
    if s.startswith("armed"):
        mode = s.replace("armed_", "").upper()
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "ALARM", "text2": f"ARMED {mode}", "state": "on", "color": "green",
            "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
        }
    if s in ("arming", "pending"):
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "ALARM", "text2": s.upper(), "state": "on", "color": "amber",
            "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
        }
    return {
        "id": wid, "type": "annunciator", "rect": rect,
        "text": "ALARM", "text2": "DISARMED", "state": "off", "color": "cyan",
        "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
    }


def _doors_annunciator(store: HAStore, wid: str, rect: list[int], now: int) -> dict:
    open_names: list[str] = []
    known = 0
    newest_ts = 0
    for eid, label in DOOR_ENTITIES:
        st = store.get(eid)
        if not st or st.state in ("unknown", "unavailable"):
            continue
        known += 1
        newest_ts = max(newest_ts, st.last_updated_ts)
        if st.state == "on":
            open_names.append(label)
    if known == 0:
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "DOORS", "text2": "--", "state": "off", "color": "gray",
            "flash": False, "ts": now, "stale_after_s": 900, "stale": True,
        }
    if open_names:
        sub = open_names[0] if len(open_names) == 1 else f"{len(open_names)} OPEN"
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "DOORS", "text2": sub, "state": "on", "color": "amber",
            "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
        }
    return {
        "id": wid, "type": "annunciator", "rect": rect,
        "text": "DOORS", "text2": "CLOSED", "state": "on", "color": "green",
        "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
    }


def _binary_annunciator(
    store: HAStore,
    eid: str,
    wid: str,
    rect: list[int],
    label: str,
    on_color: str,
    now: int,
) -> dict:
    st = store.get(eid)
    if not st or st.state in ("unknown", "unavailable"):
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": label, "text2": "--", "state": "off", "color": "gray",
            "flash": False, "ts": now, "stale_after_s": 900, "stale": True,
        }
    is_on = st.state == "on"
    return {
        "id": wid, "type": "annunciator", "rect": rect,
        "text": label, "text2": "ON" if is_on else "OFF",
        "state": "on" if is_on else "off",
        "color": on_color if is_on else "dim",
        "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
    }


def _temp_color(temp: float | None, target: float | None) -> str:
    if temp is None:
        return "gray"
    if target is None:
        return "white"
    delta = temp - target
    if delta <= -3.0 or delta >= 4.0:
        return "red"
    if delta <= -1.5 or delta >= 2.5:
        return "amber"
    return "green"


def build_page_a1(store: HAStore, client_id: str, tz_name: str, page_i: int = 1, page_n: int = 1) -> tuple[str, list[dict]]:
    """Build A1: Ale's Office Comfort page (48x27 grid, 1920x1080)."""
    now = int(time.time())
    ecowitt_stale = (store.get("binary_sensor.ecowitt_data_stale") is not None
                     and store.get("binary_sensor.ecowitt_data_stale").state == "on")

    temp_st = store.get("sensor.wn1820b_temperature_3")
    temp = store.get_float("sensor.wn1820b_temperature_3")
    tgt_st = store.get("sensor.hvac_target_ale_s_office")
    tgt = store.get_float("sensor.hvac_target_ale_s_office")
    rh_st = store.get("sensor.wn1820b_humidity_3")
    rh = store.get_float("sensor.wn1820b_humidity_3")

    house_avg = store.get_float("sensor.hvac_house_temperature")
    if house_avg is None:
        house_avg = store.get_float("sensor.avg_home_temp")
    nest_st = store.get("climate.living_room")
    nest_sp = None
    if nest_st and isinstance(nest_st.attributes.get("temperature"), (int, float)):
        nest_sp = float(nest_st.attributes["temperature"])

    max_rh = store.get_float("sensor.hvac_house_max_rh") or 50.0

    temp_stale = ecowitt_stale or temp is None
    temp_color = "gray" if temp_stale else _temp_color(temp, tgt)
    if temp is not None and tgt is not None:
        delta = temp - tgt
        sub_txt = f"DELTA {delta:+.1f}F"
        sub_color = "green" if abs(delta) < 1.5 else ("amber" if abs(delta) < 3.0 else "red")
    else:
        sub_txt = "NO TARGET"
        sub_color = "gray"

    rh_color = "white"
    if rh is None:
        rh_color = "gray"
    elif rh < 25 or rh > 60:
        rh_color = "amber"
    elif 30 <= rh <= 50:
        rh_color = "green"

    widgets: list[dict] = [
        {
            "id": "hdr",
            "type": "header",
            "rect": [0, 0, 48, 2],
            "title": "ALE'S OFFICE",
            "clock": {"fmt": "EEE dd MMM HH:mm", "tz": tz_name},
            "right": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
        _alarm_annunciator(store, "a1.ann.alarm", [0, 2, 11, 3], now),
        _doors_annunciator(store, "a1.ann.doors", [12, 2, 11, 3], now),
        _binary_annunciator(store, "binary_sensor.hvac_furnace_heating", "a1.ann.furnace", [24, 2, 11, 3], "FURNACE", "green", now),
        _binary_annunciator(store, "binary_sensor.hvac_blower_running", "a1.ann.blower", [36, 2, 12, 3], "BLOWER", "green", now),
        {
            "id": "a1.office.temp",
            "type": "value",
            "rect": [0, 6, 24, 8],
            "title": "ATTIC / ALE'S OFFICE",
            "frame": True,
            "label": "ROOM TEMP",
            "value": f"{temp:.1f}" if temp is not None else "--",
            "unit": "°F",
            "size": "hero",
            "color": temp_color,
            "sub": sub_txt,
            "sub_color": sub_color,
            "trend": store.trend_30m("sensor.wn1820b_temperature_3"),
            "ts": (store.last_event_ts or now),
            "stale_after_s": 900,
            "stale": temp_stale,
        },
        {
            "id": "a1.office.target",
            "type": "value",
            "rect": [25, 6, 11, 4],
            "title": "TARGET",
            "frame": True,
            "label": None,
            "value": f"{tgt:.1f}" if tgt is not None else "--",
            "unit": "°F",
            "size": "value",
            "color": "magenta" if tgt is not None else "gray",
            "sub": None,
            "trend": None,
            "ts": (store.last_event_ts or now),
            "stale_after_s": 900,
            "stale": tgt is None,
        },
        {
            "id": "a1.office.rh",
            "type": "value",
            "rect": [37, 6, 11, 4],
            "title": "HUMIDITY",
            "frame": True,
            "label": None,
            "value": f"{round(rh)}" if rh is not None else "--",
            "unit": "%",
            "size": "value",
            "color": rh_color,
            "sub": None,
            "trend": None,
            "ts": (store.last_event_ts or now),
            "stale_after_s": 900,
            "stale": ecowitt_stale or rh is None,
        },
        {
            "id": "a1.house.avg",
            "type": "value",
            "rect": [25, 10, 11, 4],
            "title": "HOUSE AVG",
            "frame": True,
            "label": None,
            "value": f"{house_avg:.1f}" if house_avg is not None else "--",
            "unit": "°F",
            "size": "value",
            "color": "white" if house_avg is not None else "gray",
            "sub": None,
            "trend": None,
            "ts": now,
            "stale_after_s": 900,
            "stale": house_avg is None,
        },
        {
            "id": "a1.nest.setpoint",
            "type": "value",
            "rect": [37, 10, 11, 4],
            "title": "NEST SET",
            "frame": True,
            "label": None,
            "value": f"{nest_sp:.0f}" if nest_sp is not None else "--",
            "unit": "°F",
            "size": "value",
            "color": "magenta" if nest_sp is not None else "gray",
            "sub": None,
            "trend": None,
            "ts": (store.last_event_ts or now),
            "stale_after_s": 900,
            "stale": nest_sp is None,
        },
        {
            "id": "a1.rh.bar",
            "type": "bar",
            "rect": [0, 15, 48, 2],
            "title": None,
            "frame": False,
            "orient": "h",
            "min": 0.0,
            "max": 80.0,
            "value": rh if rh is not None else 0.0,
            "text": "ATTIC RH",
            "value_text": f"{round(rh)}%" if rh is not None else "--",
            "fill": rh_color,
            "bands": [
                {"from": 0, "to": 20, "color": "red"},
                {"from": 20, "to": 30, "color": "amber"},
                {"from": 30, "to": 50, "color": "green"},
                {"from": 50, "to": 60, "color": "amber"},
                {"from": 60, "to": 80, "color": "red"},
            ],
            "ticks": [{"at": 30, "label": "30"}, {"at": 50, "label": "50"}],
            "bug": {"at": max_rh, "color": "magenta"},
            "ts": (store.last_event_ts or now),
            "stale_after_s": 900,
            "stale": ecowitt_stale or rh is None,
        },
    ]

    # 24h Sparkline for Attic Temp
    ser = store.history.get("sensor.wn1820b_temperature_3")
    if ser and any(v is not None for v in ser.values):
        vals = [v for v in ser.values if v is not None]
        lo = min(vals)
        hi = max(vals)
        if tgt is not None:
            lo = min(lo, tgt - 0.5)
            hi = max(hi, tgt + 0.5)
        span = hi - lo
        if span < 6.0:
            mid = (hi + lo) / 2.0
            lo = round(mid - 3.0, 1)
            hi = round(mid + 3.0, 1)
        else:
            lo = round(lo - 0.5, 1)
            hi = round(hi + 0.5, 1)
        series_obj = {"t0": ser.t0, "step_s": ser.step_s, "v": ser.values}
        spark_stale = temp_stale
    else:
        lo = (tgt - 4.0) if tgt is not None else 64.0
        hi = (tgt + 4.0) if tgt is not None else 76.0
        series_obj = {"t0": now - 86400, "step_s": 300, "v": [None] * 288}
        spark_stale = True

    ref_lines = []
    if tgt is not None:
        ref_lines.append({"y": round(tgt, 1), "color": "magenta", "dash": True, "label": f"TGT {tgt:.1f}"})

    widgets.append({
        "id": "a1.temp.spark",
        "type": "sparkline",
        "rect": [0, 18, 48, 7],
        "title": "ALE'S OFFICE TEMP — 24H",
        "frame": True,
        "style": "line",
        "series": series_obj,
        "y": {"min": lo, "max": hi, "auto": True, "min_span": 6.0},
        "lines": ref_lines,
        "color": "white",
        "show_minmax": True,
        "axis": {"ticks_every_s": 21600, "labels": ["-24h", "-18h", "-12h", "-6h", "now"]},
        "last": {"text": f"{temp:.1f}F" if temp is not None else "--", "color": temp_color},
        "ts": store.last_history_ts or now,
        "stale_after_s": 1800,
        "stale": spark_stale,
    })

    widgets.append({
        "id": "ftr",
        "type": "footer",
        "rect": [0, 25, 48, 2],
        "chips": [_ha_chip(store, now)],
        "right": f"mfd v0.1 {client_id}",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })

    return "ALE'S OFFICE", widgets


def build_page_h1(store: HAStore, client_id: str, tz_name: str, page_i: int = 1, page_n: int = 1) -> tuple[str, list[dict]]:
    """Build H1: House Status glance page (48x27 grid, 1920x1080)."""
    now = int(time.time())
    ctrl = store.get("sensor.hvac_controller")
    ctrl_attrs = ctrl.attributes if ctrl else {}
    mode = str(ctrl_attrs.get("mode", "LIVE")).upper()
    reason = str(ctrl_attrs.get("furnace_reason") or ctrl_attrs.get("summary") or "")
    bsmt = store.get_float("sensor.wn1820b_temperature_8")
    house_avg = store.get_float("sensor.hvac_house_temperature") or store.get_float("sensor.avg_home_temp")

    # Build rooms table sorted by worst deficit first
    rows = []
    for name, temp_eid, tgt_eid in ROOM_SPECS:
        t = store.get_float(temp_eid)
        tgt = store.get_float(tgt_eid) if tgt_eid else None
        delta = (t - tgt) if (t is not None and tgt is not None) else None
        sort_key = delta if delta is not None else 999.0
        c = _temp_color(t, tgt)
        rows.append((sort_key, {
            "cells": {
                "room": {"t": name[:16], "c": "white"},
                "now": {"t": f"{t:.1f}F" if t is not None else "--", "c": c},
                "tgt": {"t": f"{tgt:.1f}F" if tgt is not None else "--", "c": "magenta" if tgt is not None else "gray"},
                "delta": {"t": f"{delta:+.1f}" if delta is not None else "--", "c": c},
            },
            "mark": "priority" if ctrl_attrs.get("priority_room", "").upper() == name else None,
        }))
    rows.sort(key=lambda item: item[0])

    widgets: list[dict] = [
        {
            "id": "hdr", "type": "header", "rect": [0, 0, 48, 2],
            "title": "HOUSE STATUS",
            "clock": {"fmt": "EEE dd MMM HH:mm", "tz": tz_name},
            "right": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now, "stale_after_s": 600, "stale": False,
        },
        _binary_annunciator(store, "binary_sensor.hvac_furnace_heating", "h1.ann.furnace", [0, 2, 7, 3], "FURNACE", "green", now),
        _binary_annunciator(store, "binary_sensor.hvac_blower_running", "h1.ann.blower", [8, 2, 7, 3], "BLOWER", "green", now),
        _binary_annunciator(store, "switch.office_hvac_fan", "h1.ann.booster", [16, 2, 7, 3], "BOOSTER", "green", now),
        _binary_annunciator(store, "binary_sensor.fireplace_living_room_burning", "h1.ann.fp", [24, 2, 7, 3], "FIREPLACE", "green", now),
        {
            "id": "h1.ann.mode", "type": "annunciator", "rect": [32, 2, 7, 3],
            "text": "HVAC", "text2": mode, "state": "on",
            "color": "green" if mode == "LIVE" else "magenta",
            "flash": False, "ts": now, "stale_after_s": 900, "stale": ctrl is None,
        },
        _alarm_annunciator(store, "h1.ann.alarm", [40, 2, 8, 3], now),
        {
            "id": "h1.rooms", "type": "table", "rect": [0, 6, 33, 14],
            "title": "ROOMS", "frame": True, "row_h": 48, "font": "body",
            "columns": [
                {"key": "room", "title": "ROOM", "chars": 16, "align": "left"},
                {"key": "now", "title": "NOW", "chars": 7, "align": "right"},
                {"key": "tgt", "title": "TARGET", "chars": 7, "align": "right"},
                {"key": "delta", "title": "DELTA", "chars": 6, "align": "right"},
            ],
            "rows": [r for _, r in rows[:9]],
            "ts": now, "stale_after_s": 900, "stale": False,
        },
        {
            "id": "h1.stove.temp", "type": "value", "rect": [34, 6, 14, 6],
            "title": "STOVE / BASEMENT", "frame": True,
            "label": "BASEMENT", "value": f"{bsmt:.1f}" if bsmt is not None else "--",
            "unit": "°F", "size": "value",
            "color": "green" if (bsmt is not None and bsmt >= 82.0) else "white",
            "sub": f"BSMT-AVG {bsmt - house_avg:+.1f}F" if (bsmt is not None and house_avg is not None) else None,
            "sub_color": "cyan", "trend": store.trend_30m("sensor.wn1820b_temperature_8"),
            "ts": now, "stale_after_s": 900, "stale": bsmt is None,
        },
        {
            "id": "h1.house.avg", "type": "value", "rect": [34, 13, 14, 5],
            "title": "HOUSE AVG", "frame": True,
            "label": None, "value": f"{house_avg:.1f}" if house_avg is not None else "--",
            "unit": "°F", "size": "value", "color": "white",
            "sub": None, "trend": None, "ts": now, "stale_after_s": 900, "stale": house_avg is None,
        },
        {
            "id": "h1.reason", "type": "label", "rect": [0, 21, 48, 2],
            "text": ("WHY  " + reason)[:96] if reason else "WHY  --",
            "size": "label", "color": "cyan", "align": "left", "max_chars": 96,
            "ts": now, "stale_after_s": 900, "stale": not bool(reason),
        },
        {
            "id": "ftr", "type": "footer", "rect": [0, 25, 48, 2],
            "chips": [_ha_chip(store, now)],
            "right": f"mfd v0.1 {client_id}",
            "ts": now, "stale_after_s": 600, "stale": False,
        },
    ]
    return "HOUSE STATUS", widgets


def build_page(page_id: str, store: HAStore, client_id: str, tz_name: str, page_i: int = 1, page_n: int = 1) -> tuple[str, list[dict]]:
    if page_id == "a1":
        return build_page_a1(store, client_id, tz_name, page_i, page_n)
    if page_id == "h1":
        return build_page_h1(store, client_id, tz_name, page_i, page_n)
    raise KeyError(f"unknown page_id: {page_id}")


def render_ascii_preview(page_id: str, title: str, widgets: list[dict]) -> str:
    """Compact ASCII preview for GET /render/<page>.txt debugging."""
    lines = [f"=== {page_id.upper()}: {title} ==="]
    for w in widgets:
        wt = w.get("type")
        wid = w.get("id")
        stale = " [STALE]" if w.get("stale") else ""
        if wt == "header":
            r = w.get("right") or {}
            lines.append(f"[HDR] {w.get('title')}  |  {r.get('label','')} {r.get('value','')} ({r.get('src','')})")
        elif wt == "annunciator":
            lines.append(f"[ANN] {w.get('text'):10s} : {w.get('text2') or w.get('state'):12s} ({w.get('color')}){stale}")
        elif wt == "value":
            lbl = w.get("title") or w.get("label") or wid
            sub = f" | {w.get('sub')}" if w.get("sub") else ""
            tr = f" ({w.get('trend')})" if w.get("trend") else ""
            lines.append(f"[VAL] {lbl:20s} : {w.get('value')}{w.get('unit') or ''}{tr}{sub} ({w.get('color')}){stale}")
        elif wt == "bar":
            lines.append(f"[BAR] {w.get('text'):12s} : {w.get('value_text')} [{w.get('min')}..{w.get('max')}]{stale}")
        elif wt == "sparkline":
            v = (w.get("series") or {}).get("v") or []
            non_null = sum(1 for x in v if x is not None)
            y = w.get("y") or {}
            lines.append(f"[SPK] {w.get('title') or wid} : {non_null}/{len(v)} pts, y=[{y.get('min')}..{y.get('max')}], last={(w.get('last') or {}).get('text')}{stale}")
        elif wt == "table":
            lines.append(f"[TBL] {w.get('title') or wid} ({len(w.get('rows') or [])} rows){stale}")
            for row in w.get("rows") or []:
                c = row.get("cells") or {}
                lines.append(f"      {c.get('room',{}).get('t',''):16s} {c.get('now',{}).get('t',''):>7s} {c.get('tgt',{}).get('t',''):>7s} {c.get('delta',{}).get('t',''):>6s}")
        elif wt == "label":
            lines.append(f"[LBL] {w.get('text')}{stale}")
        elif wt == "footer":
            chips = ", ".join(f"{c['name']}:{c['state']}({c['age_s']}s)" for c in (w.get("chips") or []))
            lines.append(f"[FTR] {chips} | {w.get('right')}")
    return "\n".join(lines) + "\n"
