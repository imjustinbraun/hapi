from __future__ import annotations

import math
import time
import dataclasses
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .calendar_client import CalendarStore
from .config import CameraConfig
from .ha_client import HAStore
from .trello_client import TrelloStore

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

# 12-room dense overview grid (6 cols x 2 rows): (label, temp_eid, rh_eid, sub_kind, sub_eid)
# Order set by Justin Dec 20, 2026: row 1 Attic, Master Bed, SW Bed, SE Bed, Up Bath, Garage;
# row 2 Basement, Living, Dining, Kitchen, Office, Sunroom.
DENSE_ROOMS: tuple[tuple[str, str, str, str | None, str | None], ...] = (
    ("ATTIC", "sensor.wn1820b_temperature_3", "sensor.wn1820b_humidity_3", None, None),
    ("MASTER BED", "sensor.master_bedroom_aqm_temperature_clean", "sensor.master_bedroom_aqm_humidity_clean", "master_air", None),
    ("SW GUEST", "sensor.wn1820b_temperature_5", "sensor.wn1820b_humidity_5", None, None),
    ("SE GUEST", "sensor.wn1820b_temperature_1", "sensor.wn1820b_humidity_1", None, None),
    ("UP BATH", "sensor.wn1820b_temperature_6", "sensor.wn1820b_humidity_6", None, None),
    ("GARAGE", "sensor.wn1820b_temperature_4", "sensor.wn1820b_humidity_4", None, None),
    ("BASEMENT", "sensor.wn1820b_temperature_8", "sensor.wn1820b_humidity_8", None, None),
    ("LIVING RM", "sensor.living_room_temperature", "sensor.living_room_humidity", "pm", "sensor.living_room_aqm_pm25"),
    ("DINING", "sensor.wn1820b_temperature_7", "sensor.wn1820b_humidity_7", None, None),
    ("KITCHEN", "sensor.wn1820b_temperature_2", "sensor.wn1820b_humidity_2", None, None),
    ("OFFICE", "sensor.office_aqm_temperature", "sensor.office_aqm_humidity", "pm", "sensor.office_aqm_pm25"),
    ("SUNROOM", "sensor.wn1820b_indoor_temperature", "sensor.wn1820b_indoor_humidity", None, None),
)

# Optional CO2 sensors per dense room, shown next to PM2.5 when the room has both.
# Only rooms with a real CO2 sensor are listed (master bedroom is handled by master_air).
DENSE_ROOM_CO2: dict[str, tuple[str, ...]] = {}

# Days shown on the d1 Gas Furnace Use chart.
FURNACE_CHART_DAYS = 14

# Indoor motion sensors shown as small state blocks on d1 (camera motion excluded).
MOTION_SENSORS: tuple[tuple[str, tuple[str, str]], ...] = (
    ("binary_sensor.contact_sensor_b9bc", ("FRONT", "DOOR")),
    ("binary_sensor.contact_sensor_be8c", ("OFFICE", "DOOR")),
    ("binary_sensor.contact_sensor_2663", ("SUNRM", "DOOR")),
    ("binary_sensor.contact_sensor_25b2", ("KITCH", "DOOR")),
    ("binary_sensor.living_room_front_window_motion", ("LR", "FRONT")),
    ("binary_sensor.living_room_back_window_motion", ("LR", "BACK")),
    ("binary_sensor.dining_room_dining_room_window_back_motion", ("DINING", "BACK WIN")),
    ("binary_sensor.kitchen_coffee_station_window_motion", ("COFFEE", "WINDOW")),
    ("binary_sensor.ales_office_presence_motion", ("ALE'S", "OFFICE")),
    ("binary_sensor.living_room_motion", ("LIVING", "ROOM")),
    ("binary_sensor.justin_s_office_window_motion", ("OFFICE", "WINDOW")),
)

# Motion tags drawn at the bottom-left of d1 room tiles: room index -> [(entity, tag, width)]
ROOM_MOTION_TAGS: dict[int, tuple[tuple[str, str, int], ...]] = {
    0: (("binary_sensor.ales_office_presence_motion", "ALE", 2),),
    7: (
        ("binary_sensor.contact_sensor_b9bc", "FD", 2),
        ("binary_sensor.living_room_motion", "LR", 2),
        ("binary_sensor.living_room_front_window_motion", "LR F", 2),
        ("binary_sensor.living_room_back_window_motion", "LR B", 2),
    ),
    8: (("binary_sensor.dining_room_dining_room_window_back_motion", "DIN WIN", 2),),
    9: (
        ("binary_sensor.contact_sensor_25b2", "K DR", 2),
        ("binary_sensor.kitchen_coffee_station_window_motion", "COFFEE", 2),
    ),
    10: (
        ("binary_sensor.contact_sensor_be8c", "OF DR", 2),
        ("binary_sensor.justin_s_office_window_motion", "OF WIN", 2),
    ),
    11: (("binary_sensor.contact_sensor_2663", "SUN DR", 2),),
}

# Electrics tiles (5 cols x 2 rows + 2 on the bottom row), Dec 21, 2026
ELECTRICS_TILES: tuple[tuple[str, str], ...] = (
    ("TOTAL PWR", "sensor.total_power_consumption"),
    ("BSMT SUB", "sensor.basement_subpanel"),
    ("GARAGE SUB", "sensor.garage_subpanel"),
    ("ATTIC SUB", "sensor.attic_subpanel"),
    ("HVAC TOTAL", "sensor.hvac_power"),
    ("OFFICE PWR", "sensor.basement_subpanel_b2_power"),
    ("LAUNDRY", "sensor.main_panel_1_c5_power"),
    ("EXT LTG", "sensor.outside_lighting_power"),
    # Added Dec 21, 2026 (Justin): room electrics. Kitchen and Living Room use the
    # existing HA group sensors; Dining is the sum of its four light circuits.
    # Justin's Office is already shown above as OFFICE PWR (subpanel B2).
    ("KITCHEN", "sensor.kitchen_power"),
    ("LIVING RM", "sensor.living_room_power"),
    ("DINING", "mfd.dining_room_power"),
)

# Known Protect cameras for status roster on c1
PROTECT_ROSTER: tuple[tuple[str, str], ...] = (
    ("driveway", "DRIVEWAY"),
    ("back_deck", "BACK DECK"),
    ("west_yard", "WEST YARD"),
    ("entryway", "ENTRYWAY"),
    ("front_door", "FRONT DOOR"),
)


@dataclass(frozen=True)
class ClientProfile:
    profile: str
    home_page: str
    pages: tuple[dict, ...]
    min_font_px: int = 16
    max_streams: int = 1


PROFILES: dict[str, ClientProfile] = {
    "ale-office": ClientProfile(
        profile="ale-office",
        home_page="c1",
        # Ale's attic: interlace one camera, one Trello, one calendar, then House Systems.
        # d1 repeats because the client rotates the page list in order.
        pages=(
            {"id": "c1", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "t1", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "g2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "h2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "c2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "t2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "g3", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "h2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "g1", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "h2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "a1", "dwell_s": 30, "enabled": True, "rotate": False},
            {"id": "h1", "dwell_s": 30, "enabled": True, "rotate": False},
        ),
        min_font_px=16,
        max_streams=1,
    ),
    # Left office TV: Trello and calendar only. Cameras c1/c2 moved to the right office TV
    # (Dec 19, 2026); they stay enabled here but do not rotate. No House Systems.
    "tv-left": ClientProfile(
        profile="tv-left",
        home_page="t1",
        pages=(
            {"id": "c1", "dwell_s": 25, "enabled": True, "rotate": False},
            {"id": "t1", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "g2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "c2", "dwell_s": 25, "enabled": True, "rotate": False},
            {"id": "t2", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "g3", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "g1", "dwell_s": 25, "enabled": True, "rotate": True},
            {"id": "h2", "dwell_s": 60, "enabled": True, "rotate": False},
        ),
        min_font_px=16,
        max_streams=1,
    ),
    # Right office TV: House Systems (d1) alternating with Driveway (c1) and Back Deck (c2).
    # No calendar or Trello in rotation.
    "tv-right": ClientProfile(
        profile="tv-right",
        home_page="h2",
        pages=(
            {"id": "h2", "dwell_s": 45, "enabled": True, "rotate": True},
            {"id": "c1", "dwell_s": 30, "enabled": True, "rotate": True},
            {"id": "h2", "dwell_s": 45, "enabled": True, "rotate": True},
            {"id": "c2", "dwell_s": 30, "enabled": True, "rotate": True},
            {"id": "h1", "dwell_s": 30, "enabled": True, "rotate": False},
            {"id": "a1", "dwell_s": 30, "enabled": True, "rotate": False},
        ),
        min_font_px=16,
        max_streams=1,
    ),
}


def get_profile(client_id: str) -> ClientProfile:
    base = PROFILES.get(client_id, PROFILES["ale-office"])
    # Rotation settings file (web configurator) overrides a known screen's page list.
    if client_id in PROFILES:
        from . import rotations
        pages = rotations.pages_for(client_id)
        if pages is not None:
            return dataclasses.replace(base, pages=tuple(pages))
    return base


def rotation_page_ids(prof: ClientProfile) -> list[str]:
    """Pages the client rotates through locally, in order."""
    return [p["id"] for p in prof.pages if p.get("enabled", True) and p.get("rotate", False)]


def _ha_chip(store: HAStore, now: int) -> dict:
    if not store.connected:
        age = max(0, now - store.last_event_ts) if store.last_event_ts else 9999
        return {"name": "HA", "state": "dead", "age_s": age}
    age = max(0, now - store.last_event_ts) if store.last_event_ts else 0
    state = "ok" if age < 300 else "late"
    return {"name": "HA", "state": state, "age_s": age}


def _footer_chips(
    store: HAStore,
    now: int,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
) -> list[dict]:
    chips = [_ha_chip(store, now)]
    chips.append({"name": f"CAM:{len(cameras)}", "state": "ok" if cameras else "late", "age_s": 0})
    if cal and cal.configured:
        chips.append({"name": "CAL", "state": "ok" if cal.last_ok_ts else "late", "age_s": max(0, now - cal.last_ok_ts)})
    else:
        chips.append({"name": "CAL:OFF", "state": "late", "age_s": 0})
    if trello and trello.configured:
        chips.append({"name": "TRL", "state": "ok" if trello.last_ok_ts else "late", "age_s": max(0, now - trello.last_ok_ts)})
    else:
        chips.append({"name": "TRL:OFF", "state": "late", "age_s": 0})
    return chips


def _tz_short(tz_name: str) -> str:
    try:
        return datetime.now(ZoneInfo(tz_name)).tzname() or tz_name
    except Exception:
        return tz_name


def _outdoor_header(store: HAStore) -> dict:
    val = store.get_float("sensor.hvac_outdoor_temperature")
    rh = store.get_float("sensor.michigan_city_relative_humidity")
    if val is None:
        val = store.get_float("sensor.michigan_city_temperature")
    if val is None:
        return {"label": "OUT", "value": "--", "src": "NWS", "stale": True}
    txt = f"{round(val)}°F" if rh is None else f"{round(val)}°F {round(rh)}%"
    return {"label": "OUT", "value": txt, "src": "NWS", "stale": False}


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
        "text": "ALARM", "text2": "DISARMED", "state": "off", "color": "gray",
        "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
    }


def _doors_annunciator(store: HAStore, wid: str, rect: list[int], now: int) -> dict:
    open_doors = []
    any_known = False
    for eid, label in DOOR_ENTITIES:
        st = store.get(eid)
        if st and st.state not in ("unknown", "unavailable"):
            any_known = True
            if st.state == "on":
                open_doors.append(label)
    if not any_known:
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "DOORS", "text2": "UNKNOWN", "state": "off", "color": "amber",
            "flash": False, "ts": now, "stale_after_s": 900, "stale": True,
        }
    if open_doors:
        return {
            "id": wid, "type": "annunciator", "rect": rect,
            "text": "DOOR OPEN", "text2": " ".join(open_doors[:2]), "state": "on", "color": "amber",
            "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
        }
    return {
        "id": wid, "type": "annunciator", "rect": rect,
        "text": "DOORS", "text2": "ALL CLOSED", "state": "on", "color": "green",
        "flash": False, "ts": (store.last_event_ts or now), "stale_after_s": 900, "stale": False,
    }


def _temp_color(temp: float | None, target: float | None) -> str:
    if temp is None:
        return "gray"
    if target is None:
        if temp >= 80.0:
            return "amber"
        if temp <= 45.0:
            return "cyan"
        return "white"
    diff = temp - target
    if diff <= -4.0 or diff >= 6.0:
        return "red"
    if abs(diff) >= 2.0:
        return "amber"
    return "green"


def _room_temp_color(name: str, temp: float | None) -> str:
    if temp is None:
        return "gray"
    if name == "GARAGE":
        return "cyan" if temp < 40.0 else "white"
    if name == "BASEMENT":
        return "amber" if temp >= 82.0 else "green"
    if temp < 62.0:
        return "cyan"
    if temp > 75.0:
        return "amber"
    return "white"


def _cond_short(cond: str) -> tuple[str, str]:
    c = (cond or "").lower()
    mapping = {
        "sunny": ("SUNNY", "amber"),
        "clear-night": ("CLEAR", "cyan"),
        "partlycloudy": ("PTLY CLD", "cyan"),
        "cloudy": ("CLOUDY", "gray"),
        "rainy": ("RAIN", "cyan"),
        "pouring": ("HEAVY RN", "amber"),
        "snowy": ("SNOW", "white"),
        "snowy-rainy": ("MIX", "amber"),
        "lightning-rainy": ("STORM", "red"),
        "windy": ("WINDY", "amber"),
        "fog": ("FOG", "gray"),
    }
    return mapping.get(c, (c[:8].upper() or "--", "white"))


def _snapshot_note(src, now: int, tz_name: str) -> str:
    gen = getattr(src, "snapshot_generated_ts", 0) or 0
    if not getattr(src, "uses_snapshot", False) or not gen:
        return ""
    t = datetime.fromtimestamp(gen, tz=ZoneInfo(tz_name)).strftime("%a %H:%M").upper()
    age_h = max(0, now - gen) / 3600.0
    age = f"{int(age_h * 60)} MIN AGO" if age_h < 1 else f"{age_h:.1f} H AGO"
    return f"SNAPSHOT {t} · {age}"


def _ascii_display(text: str) -> str:
    """Map punctuation the bitmap font lacks to ASCII so it does not render as '?'."""
    table = {
        "\u2013": "-", "\u2012": "-", "\u2015": "-", "\u2010": "-", "\u2011": "-",
        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2022": "*",
        "\u00a0": " ",
    }
    return "".join(table.get(ch, ch) for ch in text)


def _fit(text: str, n: int) -> str:
    text = _ascii_display(text)
    return text if len(text) <= n else text[: max(1, n - 1)].rstrip() + "…"


def build_page_d1(
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
    page_i: int = 1,
    page_n: int = 1,
) -> tuple[str, list[dict]]:
    """Build D1: Dense EFIS House Systems overview (48x27 grid, 1920x1080)."""
    now = int(time.time())
    stale_ha = not store.connected
    widgets: list[dict] = []

    # 1. Header
    widgets.append({
        "id": "hdr",
        "type": "header",
        "rect": [0, 0, 48, 2],
        "title": "GAIA GARDENS · HOUSE SYSTEMS",
        "outdoor": _outdoor_header(store),
        "page": {"i": page_i, "n": page_n},
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })

    # 2. Top band: 12 Room Temp / RH / Sparkline tiles (6 cols x 2 rows, y=2..12)
    house_max_rh = store.get_float("sensor.hvac_house_max_rh")
    for idx, (label, t_eid, rh_eid, sub_kind, sub_eid) in enumerate(DENSE_ROOMS):
        col = idx % 6
        row = idx // 6
        x = col * 8
        y = 2 + row * 5
        t = store.get_float(t_eid)
        rh = store.get_float(rh_eid)
        sub_txt = ""
        sub_col = "gray"
        if sub_kind == "master_air":
            # Master AQM "clean" sensors drop to unavailable during AQM power cycles;
            # fall back to the raw AQM readings so temp/RH/CO2 stay live.
            if t is None:
                t = store.get_float("sensor.master_bedroom_aqm_temperature")
            if rh is None:
                rh = store.get_float("sensor.master_bedroom_aqm_humidity")
            pm = store.get_float("sensor.core_600s_series_pm2_5")
            co2v = store.get_float("sensor.master_bedroom_aqm_co2_clean")
            if co2v is None:
                co2v = store.get_float("sensor.master_bedroom_aqm_co2")
            pm_s = f"PM {round(pm)}" if pm is not None else "PM -"
            co2_s = f"CO2 {round(co2v)}" if co2v is not None else "CO2 -"
            sub_txt = f"{pm_s} {co2_s}"
            if pm is None and co2v is None:
                sub_col = "gray"
            elif (pm is not None and pm >= 35) or (co2v is not None and co2v >= 1200):
                sub_col = "red"
            elif (pm is not None and pm >= 15) or (co2v is not None and co2v >= 900):
                sub_col = "amber"
            else:
                sub_col = "green"
        elif sub_kind and sub_eid:
            sv = store.get_float(sub_eid)
            if sv is not None:
                if sub_kind == "co2":
                    sub_txt = f"CO2 {round(sv)}"
                    sub_col = "red" if sv >= 1200 else ("amber" if sv >= 900 else "green")
                elif sub_kind == "pm":
                    sub_txt = f"PM {round(sv)}ug"
                    sub_col = "red" if sv >= 35 else ("amber" if sv >= 15 else "green")
                    co2v = None
                    for ce in DENSE_ROOM_CO2.get(label, ()):
                        co2v = store.get_float(ce)
                        if co2v is not None:
                            break
                    if co2v is not None:
                        sub_txt = f"PM {round(sv)} CO2 {round(co2v)}"
                        if co2v >= 1200:
                            sub_col = "red"
                        elif co2v >= 900 and sub_col == "green":
                            sub_col = "amber"

        pts = store.spark_step(t_eid)
        if sub_kind == "master_air" and not any(v is not None for v in pts):
            pts = store.spark_step("sensor.master_bedroom_aqm_temperature")
        widgets.append({
            "id": f"rm_{idx}",
            "type": "tile",
            "rect": [x, y, 8, 5],
            "label": label,
            "sub": sub_txt,
            "sub_color": sub_col,
            "val": f"{t:.1f}" if t is not None else "--",
            "unit": "°F",
            "color": _room_temp_color(label, t),
            "val2": f"{round(rh)}%" if rh is not None else "",
            "color2": "amber" if (rh is not None and (rh < 30 or rh > 65)) else "cyan",
            "points": pts,
            "spark_color": "amber",
            "rh_gauge": {"value": rh, "bug": house_max_rh, "min": 0, "max": 80},
            "border": "dim",
            "ts": store.last_event_ts or now,
            "stale_after_s": 900,
            "stale": stale_ha or (t is None),
        })

    # 3. Electrics / Power tiles. Dec 21, 2026: 5 columns x 2 rows (x=0..30, y=12..20)
    #    plus the bottom row freed by moving the motion blocks and by narrowing the
    #    furnace/forecast panels (x=18..30, y=20..25).
    electric_slots = [(c * 6, 12) for c in range(5)] + [(c * 6, 16) for c in range(5)] + [(18, 20), (24, 20)]
    for idx, (label, p_eid) in enumerate(ELECTRICS_TILES):
        if idx >= len(electric_slots):
            break
        x, y = electric_slots[idx]
        w = store.derived_float(p_eid)
        if w is None:
            v_str, u_str, col_c = "--", "W", "gray"
        elif w >= 1000.0:
            v_str, u_str = f"{w:,.0f}", "W"
            col_c = "amber" if w >= 3000.0 else "green"
        else:
            v_str, u_str = f"{w:.0f}", "W"
            col_c = "green" if w > 5.0 else "gray"
            # Garage subpanel carries the solar: a negative value means it is exporting
            # power, so show it blue instead of gray (Justin, Dec 21, 2026).
            if label == "GARAGE SUB" and w < 0.0:
                col_c = "blue"

        pts = store.spark_step(p_eid)
        widgets.append({
            "id": f"pwr_{idx}",
            "type": "tile",
            "rect": [x, y, 6, 4] if y < 20 else [x, y, 6, 5],
            "label": label,
            "val": v_str,
            "unit": u_str,
            "color": col_c,
            "points": pts,
            "spark_color": "green",
            "border": "dim",
            "ts": store.last_event_ts or now,
            "stale_after_s": 900,
            "stale": stale_ha or (w is None),
        })

    # 4. Bottom-left status strip (x=0..24, y=20..25): Furnace, Humidity Advice, Kitchen Door, AQM summary
    furnace_on = (store.get("binary_sensor.hvac_furnace_heating") or type("X", (), {"state": "off"})()).state == "on"
    blower_on = (store.get("binary_sensor.hvac_blower_running") or type("X", (), {"state": "off"})()).state == "on"
    if furnace_on:
        f_txt, f_col, f_st = "HEATING", "amber", "on"
    elif blower_on:
        f_txt, f_col, f_st = "BLOWER", "cyan", "on"
    else:
        f_txt, f_col, f_st = "IDLE", "green", "on"   # was NORMAL; Justin, Dec 21, 2026

    widgets.append({
        "id": "st_furnace",
        "type": "annunciator",
        "rect": [0, 20, 6, 5],
        "text": "FURNACE",
        "text2": f_txt,
        "state": f_st,
        "color": f_col,
        "flash": False,
        "ts": store.last_event_ts or now,
        "stale_after_s": 900,
        "stale": stale_ha,
    })

    hum_st = store.get("sensor.hvac_humidity_advice")
    raw_hum = (hum_st.state.upper() if hum_st and hum_st.state not in ("unknown", "unavailable") else "UNKNOWN")
    hum_txt = "ADD HUMID" if "ADD" in raw_hum else ("DEHUMID" if "DEHUM" in raw_hum else raw_hum[:9])
    hum_col = "amber" if "ADD" in hum_txt or "DEHUM" in hum_txt else ("green" if hum_txt != "UNKNOWN" else "gray")
    widgets.append({
        "id": "st_hum",
        "type": "annunciator",
        "rect": [6, 20, 6, 5],
        "text": "HUMIDITY",
        "text2": hum_txt,
        "state": "on" if hum_col != "gray" else "off",
        "color": hum_col,
        "flash": False,
        "ts": store.last_event_ts or now,
        "stale_after_s": 900,
        "stale": stale_ha,
    })

    k_lock = store.get("lock.kitchen")
    kl_state = k_lock.state.lower() if k_lock else "unknown"
    widgets.append({
        "id": "st_lock",
        "type": "annunciator",
        "rect": [12, 20, 6, 5],
        "text": "KITCHEN",
        "text2": "LOCKED" if kl_state == "locked" else ("UNLOCKED" if kl_state == "unlocked" else "UNKNOWN"),
        "state": "on" if kl_state in ("locked", "unlocked") else "off",
        "color": "green" if kl_state == "locked" else ("red" if kl_state == "unlocked" else "amber"),
        "flash": kl_state == "unlocked",
        "ts": store.last_event_ts or now,
        "stale_after_s": 900,
        "stale": stale_ha,
    })

    # Motion indicators moved to the bottom-left of each room temperature tile
    # (Justin, Dec 21, 2026), freeing the old MOTION block at [18, 20, 6, 5].
    motion_state: dict[str, str] = {}
    for m_eid, _m_lines in MOTION_SENSORS:
        m_st = store.get(m_eid)
        ms = (m_st.state or "").lower() if m_st else "unknown"
        motion_state[m_eid] = "motion" if ms == "on" else ("clear" if ms == "off" else "unknown")
    for ridx, tags in ROOM_MOTION_TAGS.items():
        col = ridx % 6
        row = ridx // 6
        tx = col * 8
        ty = 2 + row * 5
        n = len(tags)
        # Stack area at the bottom-left of the room tile: 3 rows tall for 3-4 tags,
        # 2 rows for 1-2 tags, so the blocks stay clear of the temperature value.
        h = 3 if n >= 3 else 2
        items = [
            {"text": tag, "state": motion_state.get(m_eid, "unknown")}
            for (m_eid, tag, _tw) in tags
        ]
        # motionstack needs the client/viewer support added for it; until that is
        # deployed the old clients ignore this widget type.
        widgets.append({
            "id": f"mot_{ridx}",
            "type": "motionstack",
            "rect": [tx, ty + 5 - h, 3, h],
            "items": items,
            "ts": store.last_event_ts or now,
            "stale_after_s": 900,
            "stale": stale_ha,
        })

    # 5. Bottom-right top: Gas Furnace Use daily bar chart (14 days) (x=24..48, y=12..19)
    from datetime import timedelta
    tz_f = ZoneInfo(tz_name)
    today_dt = datetime.fromtimestamp(now, tz=tz_f).date()
    f_map = dict(store.furnace_daily)
    today_h = store.get_float("sensor.hvac_furnace_heating_today")
    if today_h is not None:
        f_map[today_dt.isoformat()] = max(f_map.get(today_dt.isoformat(), 0.0), today_h)
    bars = []
    # 14 days (was 7) so the bars are about twice as dense. Justin, Dec 20, 2026.
    for offset in range(FURNACE_CHART_DAYS - 1, -1, -1):
        d = today_dt - timedelta(days=offset)
        ds = d.isoformat()
        hrs = f_map.get(ds, 0.0)
        bars.append({
            "label": d.strftime("%m/%d"),
            "v": round(hrs, 2),
            "c": "amber" if hrs >= 4.0 else "cyan",
        })
    today_h = store.get_float("sensor.hvac_furnace_heating_today")
    title_f = f"GAS FURNACE USE ({FURNACE_CHART_DAYS}D · TODAY {today_h:.1f}H)" if today_h is not None else f"GAS FURNACE USE ({FURNACE_CHART_DAYS}D HRS)"
    furnace_widget = {
        "id": "furnace_chart",
        "type": "barchart",
        "rect": [30, 12, 18, 7],
        "title": title_f,
        "unit": "h",
        "bars": bars,
        "ts": store.last_history_ts or now,
        "stale_after_s": 1800,
        "stale": False,
    }
    # Optional 24h firing strip under the daily bars (Justin, Dec 22, 2026).
    # Clients/viewers that do not know "timeline" simply ignore the field.
    tl = _furnace_timeline_24h(store, int(now), tz_name)
    if tl is not None:
        furnace_widget["timeline"] = tl
    widgets.append(furnace_widget)

    # 6. Bottom-right bottom: 6-day Weather Forecast (x=24..48, y=19..25)
    fc_days = []
    tz = ZoneInfo(tz_name)
    for d in store.weather_forecast[:6]:
        dt_raw = str(d.get("datetime", ""))
        try:
            dt = datetime.fromisoformat(dt_raw.replace("Z", "+00:00")).astimezone(tz)
            day_lbl = dt.strftime("%a").upper()
        except ValueError:
            day_lbl = dt_raw[:3].upper()
        cond_txt, cond_col = _cond_short(str(d.get("condition", "")))
        hi = d.get("temperature")
        lo = d.get("templow")
        fc_days.append({
            "day": day_lbl,
            "cond": cond_txt,
            "hi": f"{round(float(hi))}°" if hi is not None else "--",
            "lo": f"LO {round(float(lo))}°" if lo is not None else "",
            "c": cond_col,
        })
    widgets.append({
        "id": "wx_fc",
        "type": "forecast",
        "rect": [30, 19, 18, 6],
        "title": "6-DAY WEATHER FORECAST",
        "days": fc_days,
        "ts": store.last_history_ts or now,
        "stale_after_s": 3600,
        "stale": False,
    })

    # 7. Footer
    widgets.append({
        "id": "ftr",
        "type": "footer",
        "rect": [0, 25, 48, 2],
        "chips": _footer_chips(store, now, cameras, cal, trello),
        "right": f"mfd v0.2 h2 · {_tz_short(tz_name)}",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })

    return "HOUSE SYSTEMS", widgets


def _furnace_timeline_24h(store: HAStore, now: int, tz_name: str) -> dict | None:
    """Rolling last-24h on/off strip of the gas furnace heat call for the d1 chart.

    Returns {"label", "on": [[start, end], ...] fractions 0..1 of the window
    (0 = 24h ago, 1 = now), "ticks": [{"p", "l"}] at local clock hours divisible
    by 4, "runs", "mins"}. Fractions are computed against the current time on
    every page build, so the strip slides continuously between history refreshes.
    """
    if not getattr(store, "furnace_events_ok", False):
        return None
    span = 86400
    t0 = now - span
    ev = list(store.furnace_events)
    # Fold in the live state so a firing that started after the last history
    # refresh still shows (the websocket state updates immediately).
    live = store.get("binary_sensor.hvac_furnace_heating")
    live_state = getattr(live, "state", None) if live is not None else None
    if live_state in ("on", "off"):
        last_known = next((st for _ts, st in reversed(ev) if st in ("on", "off")), None)
        if last_known != live_state:
            ch = getattr(live, "last_changed_ts", 0) or now
            ev.append((min(max(int(ch), ev[-1][0] if ev else 0), now), live_state))
    # Build on-intervals over [t0, now].
    runs: list[list[int]] = []
    cur: str | None = None
    cur_start = t0
    # state in effect at t0
    for ts, st in ev:
        if ts <= t0:
            cur = st
        else:
            break
    for ts, st in ev:
        if ts <= t0:
            continue
        if ts > now:
            break
        if cur == "on" and st != "on":
            runs.append([cur_start, ts])
        if st == "on" and cur != "on":
            cur_start = ts
        cur = st
    if cur == "on":
        runs.append([cur_start, now])
    on = [[round((a - t0) / span, 4), round((b - t0) / span, 4)] for a, b in runs if b > a]
    total_s = sum(b - a for a, b in runs if b > a)
    tz = ZoneInfo(tz_name)
    ticks = []
    # local clock hours divisible by 4 within (t0, now)
    start_local = datetime.fromtimestamp(t0, tz=tz).replace(minute=0, second=0, microsecond=0)
    t = start_local
    while t.timestamp() <= now:
        ts = int(t.timestamp())
        if ts > t0 and t.hour % 4 == 0:
            h = t.hour
            lbl = f"{12 if h % 12 == 0 else h % 12}{'A' if h < 12 else 'P'}"
            ticks.append({"p": round((ts - t0) / span, 4), "l": lbl})
        t = t + timedelta(hours=1)
        # skip DST fold duplicates safely
    return {
        "label": "24H",
        "on": on,
        "ticks": ticks,
        "runs": len(on),
        "mins": int(round(total_s / 60)),
    }


def _detections_table(cam_key: str, tz_name: str, now: int) -> dict:
    """Side panel on c1/c2: this camera's smart detections, grouped, newest first, paged."""
    from . import detections as det
    store = det.STORE
    rows_out: list[dict] = []
    title = "DETECTIONS · 24H"
    if store is None or not store.loaded.get(cam_key, False):
        rows_out.append({"cells": {"ln": {"t": "LOADING", "c": "gray"}}})
    else:
        rows = store.grouped_rows(cam_key, now)
        page_rows, idx, pages = det.page_slice(rows, now)
        if pages > 1:
            title = f"DETECTIONS · 24H · {idx + 1}/{pages}"
        if not rows:
            rows_out.append({"cells": {"ln": {"t": "NONE", "c": "gray"}}})
        for ts, etype, count in page_rows:
            label = det.TYPE_LABEL.get(etype, etype.upper())
            if count > 1:
                label = f"{label} ({count})"
            color = det.TYPE_COLOR.get(etype, "white")
            when = det.fmt_time(ts, tz_name, now)
            rows_out.append({"cells": {"ln": {"t": f"{when}  {label}", "c": color}}})
    return {
        "id": "cam_roster",
        "type": "table",
        "rect": [34, 3, 13, 11],
        "title": title,
        "columns": [
            {"key": "ln", "title": "NEWEST FIRST", "chars": 25, "align": "left"},
        ],
        "rows": rows_out,
        "row_h": 40,
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    }


def build_page_c1(
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
    page_i: int = 2,
    page_n: int = 4,
    primary_id: str | None = None,
    page_tag: str = "c1",
) -> tuple[str, list[dict]]:
    """Build C1/C2: Direct UniFi Protect Cameras page (48x27 grid, 1920x1080)."""
    now = int(time.time())
    cam_map = {c.cam_id.lower(): c for c in cameras}
    primary = cam_map.get(primary_id.lower()) if primary_id else (cameras[0] if cameras else None)

    widgets: list[dict] = [
        {
            "id": "hdr",
            "type": "header",
            "rect": [0, 0, 48, 2],
            "title": "GAIA GARDENS · CAMERAS",
            "outdoor": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
    ]

    # Main 1280x720 (32x18 grid cells) native video tile
    if primary:
        widgets.append({
            "id": "cam_primary",
            "type": "video",
            "rect": [1, 3, 32, 18],
            "title": primary.title,
            "stream_id": primary.cam_id,
            "url": primary.rtsp_url,
            "src_w": primary.src_w,
            "src_h": primary.src_h,
            "codec": getattr(primary, "codec", "h264"),
            "status": "live",
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        })
    else:
        widgets.append({
            "id": "cam_primary",
            "type": "video",
            "rect": [1, 3, 32, 18],
            "title": "PRIMARY CAMERA",
            "status": "unavailable",
            "message": "SET MFD_CAMERAS IN SERVER ENV",
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        })

    # Right sidebar: detections for the camera on screen (replaces the PROTECT FEEDS roster).
    # Justin, Dec 20, 2026: smart detections only, repeats within 2 min grouped with count in
    # parentheses, newest first, paging every 10 s.
    cam_key = primary.cam_id.lower() if primary else (primary_id or "driveway").lower()
    widgets.append(_detections_table(cam_key, tz_name, now))

    # Security annunciators on right sidebar
    widgets.append(_alarm_annunciator(store, "cam_alarm", [34, 14, 13, 3], now))
    widgets.append(_doors_annunciator(store, "cam_doors", [34, 17, 13, 4], now))

    # Bottom info bar
    widgets.append({
        "id": "cam_note",
        "type": "label",
        "rect": [1, 22, 46, 2],
        "text": ("DIRECT PROTECT RTSP · 1280x720 HEVC SOFTWARE DECODE"
                 if primary and getattr(primary, "codec", "h264") in ("hevc", "h265")
                 else "DIRECT PROTECT RTSP · 1280x720 H264 V4L2M2M"),
        "size": "compact",
        "color": "cyan",
        "align": "left",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })

    widgets.append({
        "id": "ftr",
        "type": "footer",
        "rect": [0, 25, 48, 2],
        "chips": _footer_chips(store, now, cameras, cal, trello),
        "right": f"mfd v0.2 {page_tag} · {_tz_short(tz_name)}",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })

    return "CAMERAS", widgets


def build_page_g1(
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
    page_i: int = 3,
    page_n: int = 4,
) -> tuple[str, list[dict]]:
    """Build G1: Google Calendar Agenda page (read-only)."""
    now = int(time.time())
    tz = ZoneInfo(tz_name)
    widgets: list[dict] = [
        {
            "id": "hdr",
            "type": "header",
            "rect": [0, 0, 48, 2],
            "title": "GAIA GARDENS · CALENDAR",
            "outdoor": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
    ]

    if not cal or not cal.configured:
        widgets.append({
            "id": "cal_unavail",
            "type": "annunciator",
            "rect": [8, 6, 32, 5],
            "text": "CALENDAR UNAVAILABLE",
            "text2": "NO CALENDAR SOURCE CONFIGURED",
            "state": "on",
            "color": "amber",
            "flash": False,
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        })
    else:
        today = datetime.fromtimestamp(now, tz=tz).date()
        horizon = today + timedelta(days=7)
        rows = []
        upcoming = [ev for ev in cal.events
                    if datetime.fromtimestamp(ev.end_ts - 1, tz=tz).date() >= today
                    and datetime.fromtimestamp(ev.start_ts, tz=tz).date() <= horizon]
        # The same item on more than one calendar (same title, start and end) is listed
        # once, with every owning calendar kept for the CAL column (Dec 24, 2026, Justin).
        upcoming = _merge_shared_agenda_events(upcoming)
        max_rows = 18
        for ev, owners in upcoming[:max_rows]:
            dt = datetime.fromtimestamp(ev.start_ts, tz=tz)
            day_s = "TODAY" if dt.date() == today else dt.strftime("%a %m/%d").upper()
            if ev.all_day:
                time_s = "ALL DAY"
            else:
                edt = datetime.fromtimestamp(ev.end_ts, tz=tz)
                time_s = dt.strftime("%H:%M") + "-" + edt.strftime("%H:%M")
            cal_label = ev.calendar or ev.location or ""
            cal_cell: dict = {"t": cal_label[:10].upper(), "c": "gray"}
            cal_rgb = g1_cal_color(ev.calendar or "") if ev.calendar else None
            if cal_rgb is not None:
                # CAL name in its calendar colour (Dec 23, 2026, Justin). Table cells only
                # carry named colours, so the exact RGB rides in the chip/rgb fields that
                # client >= 0.4.2 and the browser viewer draw; "c" is the nearest named
                # colour for older clients.
                cal_cell.update({"c": _nearest_named(cal_rgb), "chip": True, "rgb": list(cal_rgb)})
            if len(owners) > 1:
                # Shared item: "ALE/JUSTIN", each name in its own calendar colour via
                # "parts" (browser viewer, HAL). Single-colour renderers (Pi client) draw
                # the joined text in the shared gray used by the Week view.
                parts = []
                for lab in owners:
                    name, col = _owner_tag(lab)
                    parts.append({"t": name, "rgb": list(col)})
                joined = "/".join(pt["t"] for pt in parts)
                cal_cell = {"t": joined[:14], "c": "gray", "chip": True,
                            "rgb": list(SHARED_COLOR), "parts": parts}
            rows.append({
                "cells": {
                    "day": {"t": day_s, "c": "green" if dt.date() == today else "cyan"},
                    "time": {"t": time_s, "c": "amber" if not ev.all_day else "green"},
                    "title": {"t": _fit(ev.summary, 36), "c": "white"},
                    "cal": cal_cell,
                }
            })
        note = _snapshot_note(cal, now, tz_name)
        extra = f" · +{len(upcoming) - max_rows} MORE" if len(upcoming) > max_rows else ""
        widgets.append({
            "id": "cal_tbl",
            "type": "table",
            "rect": [1, 3, 46, 21],
            "title": f"NEXT 7 DAYS · {len(upcoming)} EVENTS{extra}" + (f" · {note}" if note else ""),
            "columns": [
                {"key": "day", "title": "DATE", "chars": 10, "align": "left"},
                {"key": "time", "title": "TIME", "chars": 12, "align": "left"},
                {"key": "title", "title": "EVENT", "chars": 40, "align": "left"},
                {"key": "cal", "title": "CAL", "chars": 10, "align": "left"},
            ],
            "rows": rows,
            "row_h": 36,
            "ts": now,
            "stale_after_s": 86400 * 3,
            "stale": bool(cal.last_error),
        })

    widgets.append({
        "id": "ftr",
        "type": "footer",
        "rect": [0, 25, 48, 2],
        "chips": _footer_chips(store, now, cameras, cal, trello),
        "right": f"mfd v0.2 g1 · {_tz_short(tz_name)}",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })
    return "CALENDAR", widgets


def build_page_t1(
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
    page_i: int = 4,
    page_n: int = 4,
) -> tuple[str, list[dict]]:
    """Build T1: Trello Tasks page (read-only)."""
    now = int(time.time())
    widgets: list[dict] = [
        {
            "id": "hdr",
            "type": "header",
            "rect": [0, 0, 48, 2],
            "title": "GAIA GARDENS · TRELLO TASKS",
            "outdoor": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
    ]

    if not trello or not trello.configured:
        widgets.append({
            "id": "trl_unavail",
            "type": "annunciator",
            "rect": [8, 6, 32, 5],
            "text": "TRELLO UNAVAILABLE",
            "text2": "NO TRELLO SOURCE CONFIGURED",
            "state": "on",
            "color": "amber",
            "flash": False,
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        })
    else:
        rows = []
        for c in trello.cards[:18]:
            ln = c.list_name.upper()
            lc = {"TODAY": "green", "DOING": "amber", "THIS WEEK": "cyan"}.get(ln, "cyan")
            rows.append({
                "cells": {
                    "list": {"t": ln[:12], "c": lc},
                    "card": {"t": _fit(c.name, 42), "c": "white"},
                    "label": {"t": ", ".join(c.labels)[:10].upper(), "c": "magenta"},
                    "due": {"t": c.due or "--", "c": "amber" if c.due else "gray"},
                }
            })
        btitle = trello.board_name.upper() if trello.board_name else "TRELLO BOARD"
        note = _snapshot_note(trello, now, tz_name)
        widgets.append({
            "id": "trl_tbl",
            "type": "table",
            "rect": [1, 3, 46, 21],
            "title": f"{btitle} · {len(trello.cards)} OPEN" + (f" · {note}" if note else ""),
            "columns": [
                {"key": "list", "title": "LIST", "chars": 12, "align": "left"},
                {"key": "card", "title": "TASK", "chars": 44, "align": "left"},
                {"key": "label", "title": "LABEL", "chars": 10, "align": "left"},
                {"key": "due", "title": "DUE", "chars": 6, "align": "right"},
            ],
            "rows": rows,
            "row_h": 36,
            "ts": now,
            "stale_after_s": 86400 * 3,
            "stale": bool(trello.last_error),
        })

    widgets.append({
        "id": "ftr",
        "type": "footer",
        "rect": [0, 25, 48, 2],
        "chips": _footer_chips(store, now, cameras, cal, trello),
        "right": f"mfd v0.2 t1 · {_tz_short(tz_name)}",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })
    return "TRELLO TASKS", widgets


def _a1_onoff(store: HAStore, eid: str) -> str | None:
    st = store.get(eid)
    if st is None or st.state in ("unknown", "unavailable", "none", ""):
        return None
    return st.state


def _a1_status_annunciator(wid: str, rect: list[int], label: str, state: str | None,
                          on_text: str, off_text: str, on_color: str, now: int) -> dict:
    if state is None:
        txt, st, col = "UNKNOWN", "off", "amber"
    elif state == "on":
        txt, st, col = on_text, "on", on_color
    else:
        txt, st, col = off_text, "off", "gray"
    return {
        "id": wid, "type": "annunciator", "rect": rect,
        "text": label, "text2": txt, "state": st, "color": col,
        "flash": False, "ts": now, "stale_after_s": 900, "stale": state is None,
    }


def _a1_reading(wid: str, rect: list[int], title: str, val: float | None, unit: str,
               color: str, now: int, stale_ha: bool, sub: str | None = None,
               sub_color: str = "cyan", fmt: str = "{:.1f}") -> dict:
    w = {
        "id": wid, "type": "value", "rect": rect,
        "frame": True, "title": title,
        "value": fmt.format(val) if val is not None else "--",
        "unit": unit, "size": "value", "color": color,
        "ts": now, "stale_after_s": 900, "stale": stale_ha or val is None,
    }
    if sub:
        w["sub"] = sub
        w["sub_color"] = sub_color
    return w


def _a1_rh_color(rh: float | None) -> str:
    if rh is None:
        return "gray"
    if rh < 25.0 or rh > 65.0:
        return "red"
    if rh < 30.0 or rh > 60.0:
        return "amber"
    return "green"


def build_page_a1(
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
    page_i: int = 1,
    page_n: int = 1,
) -> tuple[str, list[dict]]:
    """Build A1: Ale's Office Comfort page (48x27 grid, 1920x1080).

    Dec 22, 2026: rebuilt. The old v0.2 builder emitted legacy field names
    (value widgets used "val", the sparkline used "points", the bar used
    "label"/"val"/"color"), which neither the Pi client v0.4.x nor the browser
    viewer read, so every reading rendered as "--" and the chart was empty.
    Now uses the current schema ("value", "series"."v", "text"/"value_text"/
    "fill") and the richer v0.1 comfort layout.
    """
    now = int(time.time())
    attic_t = store.get_float("sensor.wn1820b_temperature_3")
    attic_rh = store.get_float("sensor.wn1820b_humidity_3")
    attic_dp = store.get_float("sensor.wn1820b_dewpoint_3")
    target = store.get_float("sensor.hvac_target_ale_s_office")
    house_avg = store.get_float("sensor.hvac_house_temperature")
    if house_avg is None:
        house_avg = store.get_float("sensor.avg_home_temp")
    bsmt = store.get_float("sensor.wn1820b_temperature_8")
    nest = store.get("climate.living_room")
    nest_set = None
    nest_action = None
    if nest is not None and nest.state not in ("unknown", "unavailable"):
        try:
            nest_set = float(nest.attributes.get("temperature"))
        except (TypeError, ValueError):
            nest_set = None
        nest_action = str(nest.attributes.get("hvac_action") or nest.state or "").upper() or None
    stale_ha = not store.connected
    ts = store.last_event_ts or now

    delta = (attic_t - target) if (attic_t is not None and target is not None) else None
    tcol = _temp_color(attic_t, target)
    trend = store.trend_30m("sensor.wn1820b_temperature_3")

    widgets: list[dict] = [
        {
            "id": "hdr",
            "type": "header",
            "rect": [0, 0, 48, 2],
            "title": "ALE'S OFFICE",
            "outdoor": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
        _alarm_annunciator(store, "a1_alarm", [0, 2, 12, 3], now),
        _doors_annunciator(store, "a1_doors", [12, 2, 12, 3], now),
        _a1_status_annunciator("a1_furnace", [24, 2, 12, 3], "FURNACE",
                              _a1_onoff(store, "binary_sensor.hvac_furnace_heating"),
                              "HEATING", "OFF", "amber", ts),
        _a1_status_annunciator("a1_blower", [36, 2, 12, 3], "BLOWER",
                              _a1_onoff(store, "binary_sensor.hvac_blower_running"),
                              "ON", "OFF", "green", ts),
        {
            "id": "temp_hero",
            "type": "value",
            "rect": [0, 5, 24, 8],
            "frame": True,
            "title": "ATTIC / ALE'S OFFICE",
            "value": f"{attic_t:.1f}" if attic_t is not None else "--",
            "unit": "\u00b0F",
            "size": "hero",
            "color": tcol,
            "trend": trend or "flat",
            "sub": f"DELTA {delta:+.1f}\u00b0F" if delta is not None else "NO TARGET",
            "sub_color": tcol,
            "ts": ts,
            "stale_after_s": 900,
            "stale": stale_ha or attic_t is None,
        },
        _a1_reading("a1_target", [24, 5, 12, 4], "TARGET", target, "\u00b0F", "magenta", ts, stale_ha),
        _a1_reading("a1_rh", [36, 5, 12, 4], "HUMIDITY", attic_rh, "%", _a1_rh_color(attic_rh),
                    ts, stale_ha, fmt="{:.0f}"),
        _a1_reading("a1_house", [24, 9, 12, 4], "HOUSE AVG", house_avg, "\u00b0F", "white", ts, stale_ha,
                    sub=(f"ATTIC {attic_t - house_avg:+.1f}\u00b0F"
                         if attic_t is not None and house_avg is not None else None),
                    sub_color="cyan"),
        _a1_reading("a1_nest", [36, 9, 12, 4], "NEST SET", nest_set, "\u00b0F", "magenta", ts, stale_ha,
                    sub=(f"NEST {nest_action}" if nest_action else None), sub_color="cyan", fmt="{:.0f}"),
    ]

    # Attic humidity bar with comfort bands and a dew point note.
    rh_txt = f"{attic_rh:.0f}%" if attic_rh is not None else "--"
    widgets.append({
        "id": "rh_bar",
        "type": "bar",
        "rect": [0, 13, 36, 3],
        "text": "ATTIC RH",
        "value": attic_rh if attic_rh is not None else 0,
        "value_text": rh_txt,
        "min": 0,
        "max": 100,
        "fill": _a1_rh_color(attic_rh) if attic_rh is not None else "gray",
        "bands": [
            {"from": 0, "to": 30, "color": "amber"},
            {"from": 30, "to": 60, "color": "green"},
            {"from": 60, "to": 100, "color": "red"},
        ],
        "ticks": [{"at": v, "label": str(v)} for v in (30, 50, 70)],
        "ts": ts,
        "stale_after_s": 900,
        "stale": stale_ha or attic_rh is None,
    })
    widgets.append(_a1_reading("a1_dew", [36, 13, 12, 3], "DEW POINT", attic_dp, "\u00b0F", "cyan", ts, stale_ha))

    # 24h attic temperature chart, auto-scaled to the data and the target.
    ser = store.history.get("sensor.wn1820b_temperature_3")
    pts = [round(v, 1) if v is not None else None for v in (ser.values if ser else [])]
    nums = [v for v in pts if v is not None]
    if attic_t is not None:
        nums = nums + [attic_t]
    lo_src = list(nums) + ([target] if target is not None else [])
    if lo_src:
        ymin = math.floor(min(lo_src) - 1.0)
        ymax = math.ceil(max(lo_src) + 1.0)
        if ymax - ymin < 4:
            mid = (ymax + ymin) / 2.0
            ymin, ymax = math.floor(mid - 2), math.ceil(mid + 2)
    else:
        ymin, ymax = 60, 80
    lines = []
    if target is not None:
        lines.append({"y": target, "color": "magenta", "dash": True, "label": f"TGT {target:.1f}"})
    spark = {
        "id": "attic_spark",
        "type": "sparkline",
        "rect": [0, 16, 48, 9],
        "frame": True,
        "title": "ALE'S OFFICE TEMP - 24H",
        "series": {"v": pts},
        "y": {"min": ymin, "max": ymax},
        "lines": lines,
        "axis": {"labels": ["-24h", "-18h", "-12h", "-6h", "now"]},
        "color": "white",
        "ts": store.last_history_ts or now,
        "stale_after_s": 1800,
        "stale": not nums,
    }
    if attic_t is not None:
        spark["last"] = {"text": f"{attic_t:.1f}\u00b0F", "color": tcol}
    widgets.append(spark)

    widgets.append({
        "id": "ftr",
        "type": "footer",
        "rect": [0, 25, 48, 2],
        "chips": _footer_chips(store, now, cameras, cal, trello),
        "right": f"mfd a1 \u00b7 {_tz_short(tz_name)}",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })
    return "ALE'S OFFICE", widgets


def _h1_mode_text(ctrl) -> tuple[str, str | None]:
    """H1 HVAC MODE: controller mode attribute (LIVE / DRY RUN / ...) plus the
    current lever (state) and season/zone as a sub line."""
    if ctrl is None or ctrl.state in ("unknown", "unavailable", ""):
        return "--", None
    attrs = ctrl.attributes or {}
    mode = str(attrs.get("mode") or "").strip().upper()
    lever = str(ctrl.state or "").strip().replace("_", " ").upper()
    if not mode:
        mode = lever or "--"
        lever = ""
    parts = []
    if lever and lever != mode:
        parts.append(lever)
    season = str(attrs.get("season") or "").strip().upper()
    zone = str(attrs.get("zone") or attrs.get("active_mode") or "").strip().upper()
    if season:
        parts.append(season)
    if zone:
        parts.append(zone)
    if attrs.get("vacation"):
        parts.append("VACATION")
    return mode[:12], (" \u00b7 ".join(parts) if parts else None)


def build_page_h1(
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
    page_i: int = 1,
    page_n: int = 1,
) -> tuple[str, list[dict]]:
    """Build H1: House Status table page (48x27 grid, 1920x1080).

    Dec 22, 2026: the HVAC MODE tile used the legacy field names "label"/"val"
    and had no frame, so the Pi client and browser viewer drew "--" with no
    title. It now uses the current value schema ("title", "value", "frame").
    Rooms without a target sensor (SE GUEST, SUNROOM) show "N/A" instead of
    "--". The empty lower-right area now carries FURNACE / BLOWER / HOUSE AVG
    / BASEMENT readouts so the page reads as a full house status.
    """
    now = int(time.time())
    ctrl = store.get("sensor.hvac_controller")
    ts = store.last_event_ts or now
    stale_ha = not store.connected
    rows = []
    for name, temp_eid, tgt_eid in ROOM_SPECS:
        t = store.get_float(temp_eid)
        tgt = store.get_float(tgt_eid) if tgt_eid else None
        delta = (t - tgt) if (t is not None and tgt is not None) else None
        sort_key = delta if delta is not None else 999.0
        c = _temp_color(t, tgt)
        if tgt_eid:
            tgt_cell = {"t": f"{tgt:.1f}F" if tgt is not None else "--", "c": "magenta" if tgt is not None else "gray"}
            dlt_cell = {"t": f"{delta:+.1f}" if delta is not None else "--", "c": c}
        else:
            tgt_cell = {"t": "N/A", "c": "gray"}
            dlt_cell = {"t": "N/A", "c": "gray"}
        rows.append((sort_key, {
            "cells": {
                "room": {"t": name[:16], "c": "white"},
                "now": {"t": f"{t:.1f}F" if t is not None else "--", "c": c},
                "tgt": tgt_cell,
                "delta": dlt_cell,
            },
        }))
    rows.sort(key=lambda x: x[0])

    mode_txt, mode_sub = _h1_mode_text(ctrl)
    house_avg = store.get_float("sensor.hvac_house_temperature")
    if house_avg is None:
        house_avg = store.get_float("sensor.avg_home_temp")
    bsmt = store.get_float("sensor.wn1820b_temperature_8")

    widgets: list[dict] = [
        {
            "id": "hdr",
            "type": "header",
            "rect": [0, 0, 48, 2],
            "title": "HOUSE STATUS",
            "outdoor": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
        {
            "id": "rooms_tbl",
            "type": "table",
            "rect": [1, 3, 30, 21],
            "title": "ROOMS (WORST DEFICIT FIRST)",
            "columns": [
                {"key": "room", "title": "ROOM", "chars": 16, "align": "left"},
                {"key": "now", "title": "NOW", "chars": 6, "align": "right"},
                {"key": "tgt", "title": "TGT", "chars": 6, "align": "right"},
                {"key": "delta", "title": "DELTA", "chars": 6, "align": "right"},
            ],
            "rows": [r for _, r in rows],
            "row_h": 46,
            "ts": ts,
            "stale_after_s": 900,
            "stale": stale_ha,
        },
        _alarm_annunciator(store, "h1_alarm", [32, 3, 15, 4], now),
        _doors_annunciator(store, "h1_doors", [32, 8, 15, 4], now),
        {
            "id": "h1_mode",
            "type": "value",
            "rect": [32, 13, 15, 5],
            "frame": True,
            "title": "HVAC MODE",
            "value": mode_txt,
            "unit": "",
            "size": "value",
            "color": "cyan",
            "ts": ts,
            "stale_after_s": 900,
            "stale": stale_ha or mode_txt == "--",
        },
        _a1_status_annunciator("h1_furnace", [32, 18, 7, 3], "FURNACE",
                              _a1_onoff(store, "binary_sensor.hvac_furnace_heating"),
                              "HEATING", "OFF", "amber", ts),
        _a1_status_annunciator("h1_blower", [40, 18, 7, 3], "BLOWER",
                              _a1_onoff(store, "binary_sensor.hvac_blower_running"),
                              "ON", "OFF", "green", ts),
        _a1_reading("h1_house", [32, 21, 7, 3], "HOUSE AVG", house_avg, "°F", "white", ts, stale_ha),
        _a1_reading("h1_bsmt", [40, 21, 7, 3], "BASEMENT", bsmt, "°F", "white", ts, stale_ha),
        {
            "id": "ftr",
            "type": "footer",
            "rect": [0, 25, 48, 2],
            "chips": _footer_chips(store, now, cameras, cal, trello),
            "right": f"mfd h1 · {_tz_short(tz_name)}",
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
    ]
    if mode_sub:
        for w in widgets:
            if w["id"] == "h1_mode":
                w["sub"] = mode_sub
                w["sub_color"] = "cyan"
    return "HOUSE STATUS", widgets


# ---------------------------------------------------------------------------
# Calendar Today (g2) and Week (g3) grid pages.
# Layout mirrors the approved mockups (pixel coordinates on 1920x1080); the
# client paints them with its "calgrid" widget.
# ---------------------------------------------------------------------------

# Person colors (Justin's choice, Dec 20, 2026): Ale pink, CharterCaptain green,
# JB personal blue, Ripple yellow. The Trello person chips below use the same values.
PERSON_PINK: tuple[int, int, int] = (255, 105, 180)
PERSON_GREEN: tuple[int, int, int] = (70, 210, 90)
PERSON_BLUE: tuple[int, int, int] = (90, 150, 255)
PERSON_YELLOW: tuple[int, int, int] = (255, 220, 40)

CAL_COLUMNS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("ALE", PERSON_PINK),
    ("CHARTERCAPTAIN", PERSON_GREEN),
    ("PERSONAL", PERSON_BLUE),
    ("RIPPLE", PERSON_YELLOW),
)
HOLIDAY_COLOR: tuple[int, int, int] = (220, 80, 180)
OTHER_COLOR: tuple[int, int, int] = (170, 170, 170)

# Snapshot "calendar" label (lower-case) -> Today column index. None = not shown in columns.
CAL_LABEL_COLUMN: dict[str, int | None] = {
    "ale": 0,
    "chartercaptain": 1,
    "charters": 1,
    "justin": 2,
    "personal": 2,
    "justin braun - personal": 2,
    "ripple": 3,
    "holiday": None,
    "holidays in united states": None,
    "family": None,
    "braun llano family": None,
}

GRID_START_MIN = 4 * 60
GRID_END_MIN = 23 * 60


def calendar_column(label: str) -> int | None:
    """Today-view column for a snapshot calendar label; -1 for holiday/other, None to hide."""
    key = (label or "").strip().lower()
    if key in CAL_LABEL_COLUMN:
        v = CAL_LABEL_COLUMN[key]
        return -1 if v is None else v
    if "holiday" in key:
        return -1
    return None


# G1 agenda CAL column (Dec 23, 2026, Justin): each calendar name in its own colour.
G1_CAL_ALIASES: dict[str, str] = {
    "aire": "ale", "alejandra": "ale", "jb": "justin", "justin braun": "justin",
    "cc": "chartercaptain", "charter captain": "chartercaptain", "chtr capt": "chartercaptain",
}


def g1_cal_color(label: str) -> tuple[int, int, int] | None:
    """Canonical colour for a G1 CAL name, or None for unknown calendars (stay gray)."""
    key = (label or "").strip().lower()
    if not key:
        return None
    key = G1_CAL_ALIASES.get(key, key)
    col = calendar_column(key)
    if col is not None and col >= 0:
        return CAL_COLUMNS[col][1]
    if "holiday" in key:
        return HOLIDAY_COLOR
    return None


def _nearest_named(rgb: tuple[int, int, int]) -> str:
    """Nearest named palette colour, for clients that ignore chip/rgb."""
    named = {"white": (232, 232, 232), "green": (0, 224, 96), "cyan": (0, 216, 240),
             "amber": (255, 176, 0), "red": (255, 48, 48), "magenta": (255, 64, 255),
             "gray": (112, 112, 112), "blue": (90, 150, 255)}
    return min(named, key=lambda n: sum((a - b) ** 2 for a, b in zip(named[n], rgb)))


def calendar_color(label: str) -> tuple[int, int, int]:
    col = calendar_column(label)
    if col is not None and col >= 0:
        return CAL_COLUMNS[col][1]
    if "holiday" in (label or "").lower():
        return HOLIDAY_COLOR
    return OTHER_COLOR


def _assign_lanes(items: list[dict]) -> None:
    """Place overlapping events side by side (same algorithm as the mockup)."""
    items.sort(key=lambda e: (e["start_min"], e["end_min"], e.get("col_idx", 0)))
    lanes_end: list[int] = []
    placed: list[tuple[dict, int]] = []
    for e in items:
        lane = None
        for li, endm in enumerate(lanes_end):
            if e["start_min"] >= endm:
                lane = li
                lanes_end[li] = e["end_min"]
                break
        if lane is None:
            lane = len(lanes_end)
            lanes_end.append(e["end_min"])
        placed.append((e, lane))
    for e, lane in placed:
        overlapping = [p for p in placed if not (p[0]["end_min"] <= e["start_min"] or p[0]["start_min"] >= e["end_min"])]
        lane_count = max(p[1] for p in overlapping) + 1
        e["x0"] = round(lane / lane_count, 4)
        e["x1"] = round((lane + 1) / lane_count, 4)


def _fmt_hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _day_slices(cal: CalendarStore, tz: ZoneInfo, days: list) -> tuple[dict, dict]:
    """Split events per local day. Returns (timed[day_index] -> list, allday[day_index] -> list)."""
    timed: dict[int, list[dict]] = {i: [] for i in range(len(days))}
    allday: dict[int, list[dict]] = {i: [] for i in range(len(days))}
    for ev in cal.events:
        label = ev.calendar or ""
        col = calendar_column(label)
        if col is None:
            continue
        sdt = datetime.fromtimestamp(ev.start_ts, tz=tz)
        edt = datetime.fromtimestamp(ev.end_ts, tz=tz)
        for i, day in enumerate(days):
            day_start = datetime(day.year, day.month, day.day, tzinfo=tz)
            day_end = day_start + timedelta(days=1)
            if ev.all_day:
                last = (edt - timedelta(seconds=1)).date() if edt > sdt else sdt.date()
                if sdt.date() <= day <= last:
                    allday[i].append({"label": label, "col_idx": col, "title": _ascii_display(ev.summary).strip()})
                continue
            if ev.end_ts <= ev.start_ts:
                edt = sdt + timedelta(minutes=30)
            if edt <= day_start or sdt >= day_end:
                continue
            s_clip = max(sdt, day_start)
            e_clip = min(edt, day_end)
            sm = int((s_clip - day_start).total_seconds() // 60)
            em = int((e_clip - day_start).total_seconds() // 60)
            if e_clip >= day_end:
                em = 24 * 60
            if em <= GRID_START_MIN or sm >= GRID_END_MIN:
                continue
            end_label = "24:00" if edt >= day_end and edt.date() != day else _fmt_hm(edt)
            timed[i].append({
                "label": label,
                "col_idx": col,
                "start_min": sm,
                "end_min": max(em, sm + 5),
                "title": _ascii_display(ev.summary).strip(),
                "time": f"{_fmt_hm(sdt)}-{end_label}",
                "color": list(calendar_color(label)),
            })
    return timed, allday


# Week view: the same item on more than one calendar (same title and time) is
# drawn once as a gray block with owner tags ("who"), like the Trello chips.
SHARED_COLOR: tuple[int, int, int] = (200, 200, 200)
OWNER_TAGS: dict[str, tuple[str, tuple[int, int, int]]] = {
    "ale": ("ALE", CAL_COLUMNS[0][1]),
    "justin": ("JUSTIN", CAL_COLUMNS[2][1]),
    "personal": ("JUSTIN", CAL_COLUMNS[2][1]),
    "justin braun - personal": ("JUSTIN", CAL_COLUMNS[2][1]),
    "ripple": ("RIPPLE", CAL_COLUMNS[3][1]),
    "chartercaptain": ("CHARTERCAPTAIN", CAL_COLUMNS[1][1]),
    "charters": ("CHARTERCAPTAIN", CAL_COLUMNS[1][1]),
}
OWNER_ORDER = ("ALE", "JUSTIN", "CHARTERCAPTAIN", "RIPPLE")


def _owner_tag(label: str) -> tuple[str, tuple[int, int, int]]:
    key = (label or "").strip().lower()
    if key in OWNER_TAGS:
        return OWNER_TAGS[key]
    if "holiday" in key:
        return ("HOLIDAY", HOLIDAY_COLOR)
    return ((label or "").strip().upper(), OTHER_COLOR)


def _norm_title(title: str) -> str:
    return " ".join((title or "").lower().replace("\u2013", "-").split())


def _merge_shared_week_events(day_events: list[dict], di: int) -> list[dict]:
    groups: list[dict] = []
    for e in day_events:
        key = (_norm_title(e["title"]), e["start_min"], e["end_min"])
        g = next((g for g in groups if g["key"] == key), None)
        if g is None:
            g = {"key": key, "items": []}
            groups.append(g)
        g["items"].append(e)
    items: list[dict] = []
    for g in groups:
        e = dict(g["items"][0])
        e["col"] = di
        e.pop("time", None)
        owners: list[dict] = []
        for it in g["items"]:
            name, color = _owner_tag(it["label"])
            if name not in [o["label"] for o in owners]:
                owners.append({"label": name, "color": list(color)})
        owners.sort(key=lambda o: OWNER_ORDER.index(o["label"]) if o["label"] in OWNER_ORDER else 9)
        if len(owners) > 1:
            e["who"] = owners
            e["color"] = list(SHARED_COLOR)
        items.append(e)
    return items


def _merge_shared_agenda_events(events: list) -> list[tuple]:
    """Group agenda events that are the same item on several calendars.

    Same normalized title (case, spacing, dash style) and the same start, end and
    all-day flag. Returns [(first_event, [calendar labels...]), ...] in the input
    order; labels are de-duplicated and ordered ALE, JUSTIN, CHARTERCAPTAIN, RIPPLE.
    A repeat of the same item on the same calendar collapses too.
    """
    groups: dict[tuple, list] = {}
    order: list[tuple] = []
    for ev in events:
        key = (_norm_title(_ascii_display(ev.summary)), ev.start_ts, ev.end_ts, bool(ev.all_day))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(ev)
    out: list[tuple] = []
    for key in order:
        evs = groups[key]
        labels: list[str] = []
        names: set[str] = set()
        for e in evs:
            lab = e.calendar or ""
            name = _owner_tag(lab)[0] if lab else ""
            if name in names:
                continue
            names.add(name)
            labels.append(lab)
        labels.sort(key=lambda l: OWNER_ORDER.index(_owner_tag(l)[0]) if _owner_tag(l)[0] in OWNER_ORDER else 9)
        out.append((evs[0], labels))
    return out


def _cal_footer_right(cal: CalendarStore | None, now: int, tz_name: str) -> str:
    if not cal or not cal.configured:
        return "CALENDAR UNAVAILABLE"
    note = _snapshot_note(cal, now, tz_name)
    if cal.last_error:
        return "CALENDAR DATA ERROR"
    return note


def _build_calgrid_page(mode: str, cal: CalendarStore | None, tz_name: str) -> tuple[str, list[dict]]:
    now = int(time.time())
    tz = ZoneInfo(tz_name)
    today = datetime.fromtimestamp(now, tz=tz).date()
    widget: dict = {
        "id": f"cal_{mode}",
        "type": "calgrid",
        "mode": mode,
        "start_min": GRID_START_MIN,
        "end_min": GRID_END_MIN,
        "today_date": today.isoformat(),
        "columns": [],
        "events": [],
        "allday": [],
        "footer_right": _cal_footer_right(cal, now, tz_name),
        "ts": int(getattr(cal, "snapshot_generated_ts", 0) or now) if cal else now,
        "stale_after_s": 3 * 3600,
        "stale": bool(cal.last_error) if cal else True,
    }
    store_ok = bool(cal and cal.configured)
    if mode == "today":
        days = [today]
        widget["title"] = "GAIA GARDENS  \u00b7  CALENDAR  \u00b7  TODAY"
        widget["page_label"] = "TODAY"
        widget["now_col"] = -1
        widget["footer"] = "4:00 AM - 11:00 PM   \u00b7   15 MIN ROWS   \u00b7   RED LINE IS NOW"
        cols = [{"label": n, "color": list(c), "empty": False} for n, c in CAL_COLUMNS]
    else:
        days = [today + timedelta(days=i) for i in range(7)]
        widget["title"] = "GAIA GARDENS  \u00b7  CALENDAR  \u00b7  WEEK"
        widget["page_label"] = "WEEK"
        widget["now_col"] = 0
        # Short note so it ends well before the legend, which starts at legend_x.
        widget["footer"] = "COLUMNS ARE DAYS, STARTING TODAY"
        widget["legend"] = [{"label": n, "color": list(c)} for n, c in CAL_COLUMNS]
        widget["legend_x"] = 620
        cols = [{"label": d.strftime("%a %d").upper(), "today": i == 0} for i, d in enumerate(days)]

    if store_ok:
        timed, allday = _day_slices(cal, tz, days)
        if mode == "today":
            per_col: dict[int, list[dict]] = {i: [] for i in range(4)}
            for e in timed[0]:
                if e["col_idx"] is None or e["col_idx"] < 0:
                    continue
                e = dict(e)
                e["col"] = e["col_idx"]
                per_col[e["col"]].append(e)
            notes: dict[int, list[str]] = {i: [] for i in range(4)}
            for a in allday[0]:
                if a["col_idx"] is not None and a["col_idx"] >= 0:
                    notes[a["col_idx"]].append(a["title"])
            for ci in range(4):
                _assign_lanes(per_col[ci])
                widget["events"].extend(per_col[ci])
                cols[ci]["empty"] = not per_col[ci] and not notes[ci]
                if notes[ci]:
                    cols[ci]["allday_note"] = "ALL DAY: " + ", ".join(notes[ci])
        else:
            for di in range(7):
                items = _merge_shared_week_events(timed[di], di)
                _assign_lanes(items)
                widget["events"].extend(items)
                seen: set[tuple[str, str]] = set()
                slot = 0
                for a in allday[di]:
                    key = (a["label"].lower(), a["title"])
                    if key in seen:
                        continue
                    seen.add(key)
                    widget["allday"].append({"col": di, "slot": slot, "title": a["title"],
                                             "color": list(calendar_color(a["label"]))})
                    slot += 1
    for e in widget["events"]:
        e.pop("label", None)
        e.pop("col_idx", None)
    widget["columns"] = cols
    title = "CALENDAR TODAY" if mode == "today" else "CALENDAR WEEK"
    return title, [widget]


def build_page_g2(store, client_id, tz_name, cameras=(), cal=None, trello=None, page_i=1, page_n=1):
    """G2: Calendar Today grid, one column per calendar (read-only)."""
    return _build_calgrid_page("today", cal, tz_name)


def build_page_g3(store, client_id, tz_name, cameras=(), cal=None, trello=None, page_i=1, page_n=1):
    """G3: Calendar Week grid, one column per day starting today (read-only)."""
    return _build_calgrid_page("week", cal, tz_name)


# ---------------------------------------------------------------------------
# Trello list (t1, updated with ASSIGNED chips) and Trello board (t2).
# Pixel layout matches the approved mockups; the client paints "trello" widgets.
# ---------------------------------------------------------------------------

WHO_COLORS: dict[str, tuple[int, int, int]] = {
    "ELMER": (255, 255, 255),   # Elmer is white (Justin, Dec 21, 2026)
    "ARTHUR": (190, 190, 190),   # gray, Arthur's bot color
    "CHARLES": (240, 60, 60),    # red
    "BUFORD": (70, 210, 90),     # green
    "HENRY": (180, 120, 255),    # purple, unchanged
    "EUGENE": (70, 130, 255),    # blue
    "LEROY": (255, 150, 40),     # orange
    "CLIFFORD": (190, 125, 70),  # brown
    "ROUTINE": (100, 200, 255),  # sky blue, was green; Justin, Dec 21, 2026
    "IMPORTANT": (170, 35, 45),  # dark red; Justin, Dec 21, 2026
    "JUSTIN": PERSON_BLUE,
    "ALE": PERSON_PINK,
    "RIPPLE": PERSON_YELLOW,
    "CHARTERCAPTAIN": PERSON_GREEN,
}
WHO_OTHER: tuple[int, int, int] = (200, 200, 200)

TRELLO_LIST_COLORS: dict[str, tuple[int, int, int]] = {
    "TODAY": (40, 220, 90),
    "DOING": (255, 190, 40),
    "THIS WEEK": (0, 220, 230),
    "DONE THIS WEEK": (120, 220, 160),
    "BLOCKED": (255, 90, 80),
}

# List view shows the same three lists as before.
TRELLO_LIST_VIEW_LISTS: tuple[str, ...] = ("Today", "Doing", "This Week")
# Board lanes in display order: (display title, Trello list name)
TRELLO_BOARD_LANES: tuple[tuple[str, str], ...] = (
    ("THIS WEEK", "This Week"),
    ("TODAY", "Today"),
    ("DOING", "Doing"),
    ("DONE THIS WEEK", "Done Today"),
    ("BLOCKED", "Blocked"),
)


def _member_short(name: str) -> str:
    n = (name or "").strip()
    low = n.lower()
    if "justin" in low:
        return "JUSTIN"
    if "alejandra" in low or low == "ale":
        return "ALE"
    return n.split()[0].upper() if n else ""


def _assigned(card) -> list[dict]:
    """Person labels first, then Trello members; duplicates removed."""
    out: list[dict] = []
    seen: set[str] = set()
    names = [str(x).strip().upper() for x in card.labels if str(x).strip()]
    names += [_member_short(m) for m in getattr(card, "members", ()) or ()]
    for n in names:
        if not n or n in seen:
            continue
        seen.add(n)
        out.append({"label": n, "color": list(WHO_COLORS.get(n, WHO_OTHER))})
    return out


def _trello_footer_right(trello, now: int, tz_name: str) -> str:
    if not trello or not trello.configured:
        return "TRELLO UNAVAILABLE"
    if trello.last_error:
        return "TRELLO DATA ERROR"
    return _snapshot_note(trello, now, tz_name)


def _trello_widget(mode: str, trello, tz_name: str) -> dict:
    now = int(time.time())
    return {
        "id": f"trello_{mode}",
        "type": "trello",
        "mode": mode,
        "page_label": "LIST" if mode == "list" else "BOARD",
        "title": "GAIA GARDENS  \u00b7  TRELLO TASKS" if mode == "list" else "GAIA GARDENS  \u00b7  TRELLO BOARD",
        "footer_right": _trello_footer_right(trello, now, tz_name),
        "ts": int(getattr(trello, "snapshot_generated_ts", 0) or now) if trello else now,
        "stale_after_s": 3 * 3600,
        "stale": bool(trello.last_error) if trello else True,
    }


def build_page_t1_v2(trello, tz_name: str) -> tuple[str, list[dict]]:
    w = _trello_widget("list", trello, tz_name)
    w["footer"] = "ASSIGNED SHOWS THE PERSON LABEL AND ANY TRELLO MEMBER ON THE CARD"
    rows: list[dict] = []
    if not trello or not trello.configured:
        w["message"] = "TRELLO UNAVAILABLE"
    else:
        order = {n.lower(): i for i, n in enumerate(TRELLO_LIST_VIEW_LISTS)}
        cards = [c for c in trello.cards if c.list_name.strip().lower() in order]
        cards.sort(key=lambda c: order[c.list_name.strip().lower()])
        for c in cards:
            ln = c.list_name.strip().upper()
            rows.append({
                "list": ln,
                "list_color": list(TRELLO_LIST_COLORS.get(ln, (0, 220, 230))),
                "task": _ascii_display(c.name).strip(),
                "who": _assigned(c),
                "due": c.due or "--",
            })
        board = trello.board_name.upper() if trello.board_name else "TRELLO BOARD"
        w["subtitle"] = f"{board}  \u00b7  {len(cards)} OPEN"
    w["rows"] = rows
    return "TRELLO TASKS", [w]


def build_page_t2(store=None, client_id: str = "", tz_name: str = "America/Chicago", cameras=(),
                  cal=None, trello=None, page_i: int = 1, page_n: int = 1) -> tuple[str, list[dict]]:
    """T2: Trello board, swim lanes This Week, Today, Doing, Done This Week, Blocked (read-only)."""
    w = _trello_widget("board", trello, tz_name)
    w["footer"] = "SWIM LANES    \u00b7    DONE TODAY IS SHOWN AS DONE THIS WEEK"
    lanes = []
    for title, src in TRELLO_BOARD_LANES:
        cards = []
        if trello and trello.configured:
            for c in trello.cards:
                if c.list_name.strip().lower() == src.lower():
                    cards.append({
                        "task": _ascii_display(c.name).strip(),
                        "who": _assigned(c),
                        "due": c.due or "",
                    })
        lanes.append({"title": title, "color": list(TRELLO_LIST_COLORS[title]), "cards": cards})
    w["lanes"] = lanes
    return "TRELLO BOARD", [w]


# Nearest named colour for clients that only know the named palette (pre-0.4.2).
_CAT_FALLBACK = {
    "PKG": "blue", "SALE": "magenta", "HOME": "cyan", "YARD": "green", "GARAGE": "white",
    "BILLS": "magenta", "HEALTH": "cyan", "COMMS": "blue", "ADMIN": "white",
}


# N1 FOR assignment colours (Dec 22, 2026, Justin): each named person or bot in the
# FOR column uses the same colour as their Trello ASSIGNED chip / calendar colour
# (WHO_COLORS above; Elmer white). HOME / FAMILY (shared) stay muted gray text.
N1_FOR_ALIASES: dict[str, str] = {"JB": "JUSTIN", "PERSONAL": "JUSTIN", "ALEJANDRA": "ALE",
                                  "AIRE": "ALE", "CC": "CHARTERCAPTAIN",
                                  "CHTR CAPT": "CHARTERCAPTAIN", "CHARTER CAPTAIN": "CHARTERCAPTAIN"}
N1_FOR_NEUTRAL: frozenset[str] = frozenset({"HOME", "FAMILY", "SHARED", "ALL", "HOUSE", ""})


def n1_for_parts(who: str) -> list[tuple[str, tuple[int, int, int] | None]]:
    """Split a FOR value ("ALE", "ALE/JUSTIN", ...) into (name, rgb or None) parts."""
    import re as _re
    out: list[tuple[str, tuple[int, int, int] | None]] = []
    for part in _re.split(r"[/,&+]", str(who or "")):
        name = part.strip().upper()
        if not name:
            continue
        key = N1_FOR_ALIASES.get(name, name)
        col = None if key in N1_FOR_NEUTRAL else WHO_COLORS.get(key)
        if key in ("ROUTINE", "IMPORTANT"):
            col = None
        out.append((name, tuple(col) if col else None))
    return out


def n1_for_color(who: str) -> tuple[int, int, int] | None:
    """Colour for a single-chip FOR value: the first named person/bot colour, else None."""
    for _name, col in n1_for_parts(who):
        if col:
            return col
    return None


def build_page_n1(
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
    page_i: int = 1,
    page_n: int = 1,
) -> tuple[str, list[dict]]:
    """Build N1: Notifications page, laid out like the g1 calendar agenda (read-only)."""
    from . import notifications as notif
    now = int(time.time())
    widgets: list[dict] = [
        {
            "id": "hdr",
            "type": "header",
            "rect": [0, 0, 48, 2],
            "title": "GAIA GARDENS · NOTIFICATIONS",
            "outdoor": _outdoor_header(store),
            "page": {"i": page_i, "n": page_n},
            "ts": now,
            "stale_after_s": 600,
            "stale": False,
        },
    ]
    items = notif.collect(store, cal, trello, tz_name, now)
    shown, hidden = notif.visible_items(items)
    counts = {lv: sum(1 for it in shown if it.level == lv) for lv in (3, 2, 1)}

    # Paging: level 3 rows stay on every page; the rest rotate every PAGE_S seconds.
    top = [it for it in shown if it.level == 3]
    rest = [it for it in shown if it.level != 3]
    per = max(1, notif.ROWS_PER_PAGE - len(top))
    npages = max(1, -(-len(rest) // per))
    pidx = 0 if npages == 1 else int(now // notif.PAGE_S) % npages
    view = (top + rest[pidx * per:(pidx + 1) * per])[:notif.ROWS_PER_PAGE]

    flash_off = bool(getattr(notif, "FLASH_OFF", False))
    level_name = {3: "WARN", 2: "CAUT", 1: "ADVS"}
    level_color = {3: "red", 2: "amber", 1: "cyan"}
    rows = []
    for it in view:
        lc = level_color[it.level]
        is_pm25 = it.id.startswith(("pm25_warn:", "pm25_caut:")) or it.id in ("ecowitt_warn", "ecowitt_caut")
        is_flash = notif.is_flashing_item(it)
        blank = is_flash and flash_off and not is_pm25
        pm_dim = is_pm25 and is_flash and flash_off
        c_lvl = "black" if (blank or pm_dim) else lc
        if is_pm25:
            c_item = "gray" if pm_dim else lc
            c_who = "gray"
            c_when = "gray" if pm_dim else lc
            if pm_dim:
                lvl_cell = {"t": "", "c": "black"}
            else:
                badge_rgb = [255, 68, 68] if it.level == 3 else [255, 176, 32]
                lvl_cell = {"t": level_name[it.level], "c": lc, "chip": True, "rgb": badge_rgb}
        else:
            c_item = "black" if blank else ("red" if it.level == 3 else "white")
            c_who = "black" if blank else "gray"
            c_when = "black" if blank else (lc if it.level >= 2 else "amber")
            lvl_cell = {"t": level_name[it.level], "c": c_lvl}
        # Domain category chip (Dec 22, 2026): independent of the LVL severity column.
        # "chip"/"rgb" are drawn as a coloured outline chip by client >= 0.4.2 and the
        # browser viewer; older clients show the code as plain text in the nearest
        # named colour ("c").
        cat = notif.category_info(getattr(it, "category", "") or notif.classify(it))
        cat_cell = {"t": "" if blank else cat["category"], "c": "black" if blank else _CAT_FALLBACK[cat["category"]],
                    "chip": True, "rgb": cat["category_color"], "label": cat["category_label"]}
        # FOR assignment (Dec 22, 2026): named people/bots get an outlined chip in
        # their own colour, drawn by client >= 0.4.2 and the browser viewer with the
        # same "chip"/"rgb" cell fields as the CAT chips. HOME / FAMILY stay gray text.
        who_col = n1_for_color(it.who)
        who_parts = n1_for_parts(it.who)
        if who_col:
            who_cell = {"t": "" if blank else str(it.who or "").strip().upper(),
                        "c": "black" if blank else "gray",
                        "chip": True, "rgb": list(who_col)}
            if len(who_parts) > 1:
                # Several assignees ("ALE/JUSTIN"): per-name colours for renderers that
                # can draw them (HAL 9000, browser viewer). Single-chip clients keep rgb.
                who_cell["parts"] = [{"t": n, "rgb": list(c) if c else None} for n, c in who_parts]
        else:
            who_cell = {"t": _fit(it.who, 10), "c": c_who}
        row_obj = {"cells": {
            "lvl": lvl_cell,
            "cat": cat_cell,
            "item": {"t": _fit(it.text, 36), "c": c_item},
            "who": who_cell,
            "when": {"t": _fit(it.when, 17), "c": c_when},
        }}
        if is_flash:
            row_obj["flash"] = True
            row_obj["flash_off"] = flash_off
            if is_pm25:
                if it.id.startswith("ecowitt_"):
                    row_obj["flash_kind"] = "ecowitt_warn" if it.level == 3 else "ecowitt_caut"
                else:
                    row_obj["flash_kind"] = "pm25_warn" if it.level == 3 else "pm25_caut"
            else:
                row_obj["flash_kind"] = "warn"
        rows.append(row_obj)
    if not shown:
        rows.append({"cells": {
            "lvl": {"t": "", "c": "gray"},
            "cat": {"t": "", "c": "gray"},
            "item": {"t": "NO URGENT OR IMPORTANT ITEMS", "c": "green"},
            "who": {"t": "", "c": "gray"},
            "when": {"t": "", "c": "gray"},
        }})
    parts = [f"{len(shown)} ITEMS", f"WARN {counts[3]}", f"CAUT {counts[2]}", f"ADVS {counts[1]}"]
    if npages > 1:
        parts.append(f"PAGE {pidx + 1}/{npages}")
    if hidden:
        parts.append(f"{len(hidden)} HIDDEN")
    if notif.CONTROL.silenced:
        parts.append("CHIME SILENCED")
    widgets.append({
        "id": "notif_tbl",
        "type": "table",
        "rect": [1, 3, 46, 21],
        "title": "NEEDS ATTENTION · " + " · ".join(parts),
        "columns": [
            {"key": "lvl", "title": "LVL", "chars": 5, "align": "left"},
            {"key": "cat", "title": "CAT", "chars": 7, "align": "left"},
            {"key": "item", "title": "ITEM", "chars": 36, "align": "left"},
            {"key": "who", "title": "FOR", "chars": 10, "align": "left"},
            {"key": "when", "title": "DUE / AGE", "chars": 17, "align": "left"},
        ],
        "rows": rows,
        "row_h": 36,
        "ts": now,
        "stale_after_s": 86400 * 3,
        "stale": False,
    })
    widgets.append({
        "id": "ftr",
        "type": "footer",
        "rect": [0, 25, 48, 2],
        "chips": _footer_chips(store, now, cameras, cal, trello),
        "right": f"mfd v0.2 n1 · {_tz_short(tz_name)}",
        "ts": now,
        "stale_after_s": 600,
        "stale": False,
    })
    return "NOTIFICATIONS", widgets


def build_page(
    page_id: str,
    store: HAStore,
    client_id: str,
    tz_name: str,
    cameras: tuple[CameraConfig, ...] = (),
    cal: CalendarStore | None = None,
    trello: TrelloStore | None = None,
) -> tuple[str, list[dict]]:
    from .rotations import canonical_page_id
    page_id = canonical_page_id(page_id)
    prof = get_profile(client_id)
    rot_ids = rotation_page_ids(prof)
    if page_id in rot_ids:
        page_ids = rot_ids
    else:
        page_ids = [p["id"] for p in prof.pages if p.get("enabled", True)]
    pi = (page_ids.index(page_id) + 1) if page_id in page_ids else 1
    pn = max(1, len(page_ids))
    if page_id == "h2":
        return build_page_d1(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "c1":
        return build_page_c1(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "c2":
        return build_page_c1(store, client_id, tz_name, cameras, cal, trello, pi, pn,
                             primary_id="back_deck", page_tag="c2")
    if page_id == "g1":
        return build_page_g1(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "g2":
        return build_page_g2(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "g3":
        return build_page_g3(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "t1":
        return build_page_t1_v2(trello, tz_name)
    if page_id == "t2":
        return build_page_t2(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "a1":
        return build_page_a1(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "h1":
        return build_page_h1(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id == "n1":
        return build_page_n1(store, client_id, tz_name, cameras, cal, trello, pi, pn)
    if page_id in ("h3", "h4"):
        # Floorplan pages are server-rendered images delivered through the hal_page
        # image widget (drawn by mfd-client-c 0.4.x and by the browser viewer).
        from . import floorplan
        from . import party_mode
        party = party_mode.is_enabled()
        try:
            widget = floorplan.image_widget(page_id, client_id, store, party, tz_name)
            return floorplan.page_title(page_id, party), [widget]
        except Exception as exc:  # never break the page stream; show a readable fallback
            import logging
            logging.getLogger(__name__).exception("floorplan render failed: %s", exc)
            return "Floorplan", [{"id": "fp_err", "type": "label", "rect": [4, 12, 40, 3],
                                  "text": "FLOORPLAN RENDER UNAVAILABLE", "size": 32,
                                  "color": "amber", "align": "center"}]
    if page_id == "row":
        # Rowing preview slide (attic).
        from .rowing import build_page_row
        return build_page_row(store, client_id, tz_name, cameras, cal, trello, 1, 1)
    raise KeyError(f"Unknown page_id: {page_id}")


def build_alerts(store: HAStore) -> list[dict]:
    now = int(time.time())
    alerts: list[dict] = []
    alarm = store.get("alarm_control_panel.gaia_gardens_alarm")
    if alarm and alarm.state.lower() == "triggered":
        alerts.append({
            "id": "alarm_triggered",
            "severity": "warning",
            "title": "SECURITY ALARM TRIGGERED",
            "detail": "CHECK HOME ASSISTANT / PROTECT",
            "flash": True,
            "ts": now,
        })
    return alerts


def render_page_ascii(title: str, widgets: list[dict]) -> str:
    lines = [f"=== {title} ({len(widgets)} widgets) ==="]
    for w in widgets:
        wt = w.get("type")
        wid = w.get("id")
        if wt == "tile":
            lines.append(f"  [{wid}] {w.get('label')}: {w.get('val')}{w.get('unit','')} {w.get('val2','')} {w.get('sub','')}")
        elif wt == "value":
            lines.append(f"  [{wid}] {w.get('label')}: {w.get('val')}{w.get('unit','')}")
        elif wt == "annunciator":
            lines.append(f"  [{wid}] [{w.get('color')}] {w.get('text')} / {w.get('text2')}")
        elif wt == "video":
            lines.append(f"  [{wid}] VIDEO {w.get('title')} ({w.get('status')})")
        elif wt == "barchart":
            lines.append(f"  [{wid}] BARCHART {w.get('title')} ({len(w.get('bars',[]))} bars)")
        elif wt == "forecast":
            lines.append(f"  [{wid}] FORECAST {w.get('title')} ({len(w.get('days',[]))} days)")
    return "\n".join(lines) + "\n"
