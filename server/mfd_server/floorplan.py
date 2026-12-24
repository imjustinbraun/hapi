"""Live floorplan pages for the MFD displays (h3 / h4, formerly fp1 / fp2).

Two floorplan pages, each drawn in the everyday Boeing 767 EFIS look and in the
HAL 9000 look (Party Mode):
  h3  767: H3 ENVIRONMENTAL & THERMAL SYNOPTIC   HAL: HS 03 LIFE SUPPORT
  h4  767: H4 ELECTRICAL & PERIMETER SYNOPTIC    HAL: HS 04 POWER & SEC
Legacy ids fp1 / fp2 are accepted as aliases of h3 / h4.

The pages are rendered server-side to a 1920x1080 image (SVG -> CairoSVG) and
delivered to the Pi clients (mfd-client-c 0.4.2) through the existing
``hal_page`` image widget, which the client already knows how to fetch and
draw. Geometry is the CubiCasa floor plan, laid out as in the approved concepts.
"""
from __future__ import annotations

import hashlib
import io
import math
import threading
import time
import zlib
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

FLOORPLAN_PAGES: dict[str, str] = {"h3": "env", "h4": "pwr"}
# Legacy ids (before the Dec 23, 2026 H1-H4 convergence) still resolve.
FLOORPLAN_ALIASES: dict[str, str] = {"fp1": "h3", "fp2": "h4"}


def canonical_floorplan_id(page_id: str) -> str:
    return FLOORPLAN_ALIASES.get(page_id, page_id)


def is_floorplan(page_id: str) -> bool:
    return canonical_floorplan_id(page_id) in FLOORPLAN_PAGES

# Set by the server at startup (used by the HAL screensaver PNG path).
STORE: Any = None


def black_background_zlib() -> bytes:
    global _BLACK_Z
    if _BLACK_Z is None:
        from PIL import Image
        _BLACK_Z = _rgb565_zlib(Image.new("RGB", (W, H), (0, 0, 0)))
    return _BLACK_Z


_BLACK_Z: bytes | None = None


class _NA(float):
    """Missing numeric reading: formats as '--' and stays None-like in arithmetic."""

    def __format__(self, spec: str) -> str:
        return "--"

    def _bad(self, *a, **k):
        return NA

    __sub__ = __rsub__ = __add__ = __radd__ = __mul__ = __truediv__ = _bad

    def __abs__(self):
        return NA

    def __ge__(self, o): return False
    def __gt__(self, o): return False
    def __le__(self, o): return False
    def __lt__(self, o): return False


NA = _NA(0.0)


class _Src:
    """Adapter over HAStore (or a plain dict of states for offline tests)."""

    def __init__(self, store: Any) -> None:
        self.store = store

    def state(self, eid: str):
        st = self.store.states.get(eid) if hasattr(self.store, "states") else self.store.get(eid)
        return st


S: dict = {}
D: dict = {}
_SRC: _Src | None = None
TS_STR = ""
TS_SHORT = ""

def val(eid: str, default: str | None = None):
    s = S.get(eid)
    if not s:
        return default
    st = s.get("state")
    if st in (None, "unknown", "unavailable", ""):
        return default
    return st


def attr(eid: str, key: str, default=None):
    s = S.get(eid)
    if not s:
        return default
    return s.get("attributes", {}).get(key, default)


def fnum(eid: str, default=None):
    v = val(eid)
    if v is None:
        return default
    try:
        return float(v)
    except ValueError:
        return default


def fmt_temp(eid: str, dec: int = 1) -> str:
    n = fnum(eid)
    return "--" if n is None else f"{n:.{dec}f}°"


def fmt_pct(eid: str) -> str:
    n = fnum(eid)
    return "--" if n is None else f"{round(n)}%"


def fmt_w(eid: str) -> str:
    n = fnum(eid)
    if n is None:
        return "--"
    if abs(n) >= 1000:
        return f"{n:,.0f} W"
    if abs(n) >= 10:
        return f"{n:.0f} W"
    return f"{n:.1f} W"


def fmt_delta(t_eid: str, tgt_eid: str):
    t = fnum(t_eid)
    g = fnum(tgt_eid)
    if t is None or g is None:
        return None
    d = t - g
    return f"{d:+.1f}°"



def F(v, spec: str) -> str:
    if v is None:
        return "--"
    try:
        return format(float(v), spec)
    except (TypeError, ValueError):
        return "--"


def DIFF(a, b):
    if a is None or b is None:
        return None
    return a - b


def NZ(v, default: float = 0.0) -> float:
    return default if v is None else v

def _first_num(*eids: str):
    for e in eids:
        n = fnum(e)
        if n is not None:
            return n
    return None


def is_on(eid: str) -> bool:
    return val(eid) == "on"


def _load_states(store: Any) -> dict:
    """Snapshot HAStore states into plain dicts (state, attributes)."""
    out = {}
    src = getattr(store, "states", store)
    for eid, st in dict(src).items():
        if isinstance(st, dict):
            out[eid] = st
        else:
            out[eid] = {"state": st.state, "attributes": dict(st.attributes or {})}
    return out


def refresh_data(store: Any, tz_name: str = "America/Chicago") -> None:
    global S, D, TS_STR, TS_SHORT
    S = _load_states(store)
    # Snapshot time in America/Chicago (derived from latest state update or box time)
    now_cst = datetime.now(ZoneInfo("America/Chicago"))
    TS_STR = now_cst.strftime("%a %m/%d/%Y  %I:%M %p %Z").upper()
    TS_SHORT = now_cst.strftime("%a %m/%d  %H:%M %Z").upper()

    # Collect live telemetry dict
    D = {
        # Outdoor weather
        "out_temp": attr("weather.michigan_city", "temperature"),
        "out_hum": attr("weather.michigan_city", "humidity"),
        "out_wind": attr("weather.michigan_city", "wind_speed"),
        "out_cond": (val("weather.michigan_city") or "--").upper(),
        "out_dew": fnum("sensor.michigan_city_dew_point"),
        # House summary
        "house_temp": fnum("sensor.hvac_house_temperature"),
        "house_avg": fnum("sensor.avg_home_temp"),
        "house_rh": fnum("sensor.hvac_house_rh"),
        "house_dew": fnum("sensor.hvac_house_dewpoint"),
        "house_dew_tgt": fnum("sensor.hvac_house_dewpoint_target"),
        "hum_advice": (val("sensor.hvac_humidity_advice") or "--").upper(),
        "bsmt_dew_delta": fnum("sensor.hvac_basement_house_dewpoint_delta"),
        # Nest / HVAC
        "nest_cur": attr("climate.living_room", "current_temperature"),
        "nest_tgt": attr("climate.living_room", "temperature"),
        "nest_act": (attr("climate.living_room", "hvac_action") or "idle").upper(),
        "blower_on": is_on("binary_sensor.hvac_blower_running"),
        "furnace_on": is_on("binary_sensor.hvac_furnace_heating"),
        "fireplace_on": is_on("binary_sensor.fireplace_living_room_burning"),
        "fp_delta": fnum("sensor.fireplace_heat_delta"),
        "office_booster_on": is_on("switch.office_hvac_fan"),
        "office_lamp_on": is_on("switch.office_floor_lamp"),
        "pm25_pause": is_on("input_boolean.hvac_pm25_pause"),
        "burst_active": is_on("input_boolean.hvac_burst_active"),
        # T-Relay probes
        "flue": fnum("sensor.hvac_t_relay_flue"),
        "ret_air": fnum("sensor.hvac_t_relay_return_air"),
        "sup_plenum": fnum("sensor.hvac_t_relay_supply_plenum"),
        "sup_ret_delta": fnum("sensor.hvac_t_relay_supply_minus_return"),
        "trelay_on": is_on("binary_sensor.hvac_t_relay_status"),
        "trelay_hb_ok": is_on("binary_sensor.hvac_t_relay_ha_heartbeat_ok"),
        "trelay_hb_age_s": fnum("sensor.hvac_t_relay_heartbeat_age"),
        "trelay_release": (val("sensor.hvac_t_relay_last_release_reason") or "--").upper(),
        "k1_w": is_on("binary_sensor.hvac_t_relay_k1_w_relay"),
        "k2_g": is_on("binary_sensor.hvac_t_relay_k2_g_relay"),
        "k4_kill": is_on("binary_sensor.hvac_t_relay_k4_g_break_relay"),
        # Room temps/RH/targets
        "office_t": fnum("sensor.office_aqm_temperature"),
        "office_rh": fnum("sensor.office_aqm_humidity"),
        "office_tgt": fnum("sensor.hvac_target_justin_s_office"),
        "office_pm": fnum("sensor.office_aqm_pm25"),
        "office_lux": fnum("sensor.office_illuminance"),
        "sun_t": fnum("sensor.wn1820b_indoor_temperature"),
        "sun_rh": fnum("sensor.wn1820b_indoor_humidity"),
        "sun_lux": fnum("sensor.sunroom_illuminance"),
        "kit_t": fnum("sensor.wn1820b_temperature_2"),
        "kit_rh": fnum("sensor.wn1820b_humidity_2"),
        "kit_tgt": fnum("sensor.hvac_target_kitchen"),
        "kit_lux": fnum("sensor.kitchen_echo_illuminance"),
        "lr_t": fnum("sensor.living_room_temperature"),
        "lr_aqm_t": fnum("sensor.living_room_aqm_temperature"),
        "lr_rh": fnum("sensor.living_room_humidity"),
        "lr_tgt": fnum("sensor.hvac_target_living_room"),
        "lr_pm": fnum("sensor.living_room_aqm_pm25"),
        "din_t": fnum("sensor.wn1820b_temperature_7"),
        "din_rh": fnum("sensor.wn1820b_humidity_7"),
        "din_tgt": fnum("sensor.hvac_target_dining"),
        "mstr_t_last": fnum("sensor.hvac_master_control_temperature"),
        "mstr_dew_last": fnum("sensor.hvac_master_bedroom_dewpoint"),
        "mstr_aqm_ok": val("sensor.master_bedroom_aqm_temperature") is not None,
        "mstr_co2": _first_num("sensor.master_bedroom_aqm_co2_clean", "sensor.master_bedroom_aqm_co2"),
    "mstr_pm": fnum("sensor.core_600s_series_pm2_5"),
    "mstr_t_live": _first_num("sensor.master_bedroom_aqm_temperature_clean", "sensor.master_bedroom_aqm_temperature"),
    "mstr_rh_live": _first_num("sensor.master_bedroom_aqm_humidity_clean", "sensor.master_bedroom_aqm_humidity"),
        "mstr_tgt": fnum("sensor.hvac_target_master"),
        "sw_t": fnum("sensor.wn1820b_temperature_5"),
        "sw_rh": fnum("sensor.wn1820b_humidity_5"),
        "sw_tgt": fnum("sensor.hvac_target_sw_guest"),
        "se_t": fnum("sensor.wn1820b_temperature_1"),
        "se_rh": fnum("sensor.wn1820b_humidity_1"),
        "ubath_t": fnum("sensor.wn1820b_temperature_6"),
        "ubath_rh": fnum("sensor.wn1820b_humidity_6"),
        "attic_t": fnum("sensor.wn1820b_temperature_3"),
        "attic_rh": fnum("sensor.wn1820b_humidity_3"),
        "attic_tgt": fnum("sensor.hvac_target_ale_s_office"),
        "bsmt_t": fnum("sensor.wn1820b_temperature_8"),
        "bsmt_rh": fnum("sensor.wn1820b_humidity_8"),
        "gar_t": fnum("sensor.wn1820b_temperature_4"),
        "gar_rh": fnum("sensor.wn1820b_humidity_4"),
        "core_pm": fnum("sensor.core_600s_series_pm2_5"),
        "core_aq": (val("sensor.core_600s_series_air_quality") or "--").upper(),
        "core_on": is_on("fan.core_600s_series"),
        # Power
        "pwr_total": fnum("sensor.total_power_consumption", 0.0),
        "pwr_bsmt_sub": fnum("sensor.basement_subpanel", 0.0),
        "pwr_a1": fnum("sensor.main_panel_1_a1_power", 0.0),
        "pwr_b1": fnum("sensor.main_panel_1_b1_power", 0.0),
        "pwr_hvac": fnum("sensor.hvac_power", 0.0),
        "pwr_office_b2": fnum("sensor.basement_subpanel_b2_power", 0.0),
        "pwr_office_b6": fnum("sensor.main_panel_1_b6_power", 0.0),
        "pwr_lab": fnum("sensor.basement_subpanel_a3_power", 0.0),
        "pwr_bsmt_ltg": fnum("sensor.basement_subpanel_a2_power", 0.0),
        "pwr_gar": fnum("sensor.garage_subpanel", 0.0),
        "pwr_attic": fnum("sensor.attic_subpanel", 0.0),
        "pwr_se": fnum("sensor.main_panel_1_c3_power", 0.0),
        "pwr_laundry": fnum("sensor.main_panel_1_c5_power", 0.0),
        "pwr_kit": fnum("sensor.kitchen_power", 0.0),
        "pwr_lr": fnum("sensor.living_room_power", 0.0),
        "pwr_din": sum(fnum(e, 0.0) for e in [
            "sensor.living_room_front_up_power",
            "sensor.living_room_front_down_power",
            "sensor.living_room_back_1_power",
            "sensor.living_room_back_2_power",
        ]),
        "pwr_ext": fnum("sensor.outside_lighting_power", 0.0),
        "pwr_unalloc_a1": fnum("sensor.basement_subpanel_a1_power", 0.0),
        "pwr_unalloc_b1": fnum("sensor.basement_subpanel_b1_power", 0.0),
        "pwr_main_a6": fnum("sensor.main_panel_1_a6_power", 0.0),
        # Locks, Doors, Windows, Motion
        "lock_kit": (val("lock.kitchen") or "--").upper(),
        "lock_front": (val("lock.lr006sl_lock_mechanism") or "--").upper(),
        "door_kit_open": is_on("binary_sensor.contact_sensor_25b2_2"),
        "door_kit_alt_open": is_on("binary_sensor.kitchen_door"),
        "door_front_open": is_on("binary_sensor.contact_sensor_b9bc_2"),
        "door_sun_open": is_on("binary_sensor.contact_sensor_2663_2"),
        "door_off_open": is_on("binary_sensor.contact_sensor_be8c_2"),
        "win_off_open": is_on("binary_sensor.justin_s_office_window"),
        "win_kit_open": is_on("binary_sensor.kitchen_coffee_station_window"),
        "win_lr_f_open": is_on("binary_sensor.living_room_front_window"),
        "win_lr_b_open": is_on("binary_sensor.living_room_back_window"),
        "win_din_b_open": is_on("binary_sensor.dining_room_dining_room_window_back"),
        "mot_ale": is_on("binary_sensor.ales_office_presence") or is_on("binary_sensor.ales_office_presence_motion"),
        "mot_off_dr": is_on("binary_sensor.contact_sensor_be8c"),
        "mot_off_win": is_on("binary_sensor.justin_s_office_window_motion"),
        "mot_sun": is_on("binary_sensor.contact_sensor_2663"),
        "mot_kit_dr": is_on("binary_sensor.contact_sensor_25b2"),
        "mot_kit_win": is_on("binary_sensor.kitchen_coffee_station_window_motion"),
        "mot_lr": is_on("binary_sensor.living_room_motion") or is_on("binary_sensor.living_room_front_window_motion") or is_on("binary_sensor.living_room_back_window_motion"),
        "mot_din": is_on("binary_sensor.dining_room_dining_room_window_back_motion"),
        "mot_fd": is_on("binary_sensor.contact_sensor_b9bc"),
        # Lights on count / notable lights
        "sun_ltg_on": is_on("light.sunroom"),
        "off_ltg_on": is_on("light.justins_office"),
        "kit_ltg_on": is_on("light.kitchen"),
        "lr_ltg_on": is_on("light.living_room"),
        "mstr_ltg_on": is_on("light.master_bedroom"),
        "hall_ltg_on": is_on("light.upstairs_hallway"),
        # Persons
        "justin_home": val("person.justin_braun") == "home",
        "ale_home": val("person.alejandra_braun") == "home",
        # Cameras
        "cams": [
            ("DRIVEWAY", val("camera.g6_bullet_high_resolution_channel")),
            ("FRONT DOOR", val("camera.outside_driveway_high_resolution_channel")),
            ("FRONT (LEG)", val("camera.outside_front_door_high_resolution_channel")),
            ("BACK DECK", val("camera.g6_bullet_high_resolution_channel_2")),
            ("WEST YARD", val("camera.outside_west_yard_high_resolution_channel")),
            ("FOREST 1", val("camera.outside_forest_high_resolution_channel")),
            ("FOREST 2", val("camera.outside_forest_2_high_resolution_channel")),
            ("ENTRYWAY", val("camera.entryway_2")),
            ("KITCHEN", val("camera.kitchen")),
        ],
        "cam_ok": {
            "front_door": val("camera.outside_driveway_high_resolution_channel") in ("recording", "streaming", "idle"),
            "west_yard": val("camera.outside_west_yard_high_resolution_channel") in ("recording", "streaming", "idle"),
            "forest1": val("camera.outside_forest_high_resolution_channel") in ("recording", "streaming", "idle"),
            "forest2": val("camera.outside_forest_2_high_resolution_channel") in ("recording", "streaming", "idle"),
            "back_deck": val("camera.g6_bullet_high_resolution_channel_2") in ("recording", "streaming", "idle"),
            "driveway": val("camera.g6_bullet_high_resolution_channel") in ("recording", "streaming", "idle"),
        },
        # Smoke/CO cameras
        "smoke_co_alert": any(is_on(e) for e in [
            "binary_sensor.back_deck_co_alarm_detected",
            "binary_sensor.back_deck_smoke_alarm_detected",
            "binary_sensor.driveway_co_alarm_detected",
            "binary_sensor.driveway_smoke_alarm_detected",
            "binary_sensor.hvac_t_relay_hardware_fan_kill_smoke_co_relay",
        ]),
    }

    D["trelay_hb_min"] = int(round((D["trelay_hb_age_s"] or 0) / 60))


    D["pwr_office_total"] = NZ(D["pwr_office_b2"]) + NZ(D["pwr_office_b6"])


# =========================================================================
# Color helpers for heatmaps & power load
# =========================================================================
def temp_tint_hal(t: float | None) -> str:
    """Subtle translucent Discovery-friendly thermal tint for room polygons."""
    if t is None:
        return "rgba(10,36,56,0.20)"
    if t >= 80:
        return "rgba(255,98,64,0.44)"
    if t >= 73.0:
        return "rgba(255,168,78,0.34)"
    if t >= 71.8:
        return "rgba(250,206,108,0.23)"
    if t >= 70.3:
        return "rgba(92,216,225,0.14)"
    if t >= 69.2:
        return "rgba(60,152,228,0.22)"
    return "rgba(42,102,210,0.36)"


def temp_color_767(t: float | None) -> str:
    if t is None:
        return "#6c8d96"
    if t >= 80:
        return "#ff5840"
    if t >= 73.0:
        return "#ffb000"
    if t >= 71.5:
        return "#ffd266"
    if t >= 69.5:
        return "#00e060"
    return "#48b8ff"


def temp_tint_767(t: float | None) -> str:
    if t is None:
        return "rgba(255,255,255,0.015)"
    if t >= 80:
        return "rgba(255,70,48,0.16)"
    if t >= 73.0:
        return "rgba(255,176,0,0.11)"
    if t >= 71.5:
        return "rgba(255,210,102,0.07)"
    if t >= 69.5:
        return "rgba(0,224,96,0.06)"
    return "rgba(72,184,255,0.10)"


def pwr_color_767(w: float) -> str:
    if w >= 1000:
        return "#ff5840"
    if w >= 350:
        return "#ffb000"
    if w >= 100:
        return "#00e060"
    if w >= 2:
        return "#00d8f0"
    return "#587078"


def pwr_tint_767(w: float) -> str:
    if w >= 1000:
        return "rgba(255,70,48,0.20)"
    if w >= 350:
        return "rgba(255,176,0,0.14)"
    if w >= 100:
        return "rgba(0,224,96,0.10)"
    if w >= 2:
        return "rgba(0,216,240,0.07)"
    return "rgba(255,255,255,0.01)"


def pwr_tint_hal(w: float) -> str:
    if w >= 1000:
        return "rgba(255,112,86,0.30)"
    if w >= 350:
        return "rgba(255,186,90,0.22)"
    if w >= 100:
        return "rgba(110,224,185,0.18)"
    if w >= 2:
        return "rgba(130,175,255,0.13)"
    return "rgba(200,215,245,0.025)"


def pwr_color_hal(w: float) -> str:
    if w >= 1000:
        return "#ff9e8a"
    if w >= 350:
        return "#ffd080"
    if w >= 100:
        return "#7ef0c0"
    if w >= 2:
        return "#9ec2ff"
    return "#9aa8d0"


# =========================================================================
# Faithful architectural SVG primitives (all coordinates in FEET inside each floor group)
# =========================================================================
def rect(x, y, w, h, fill="none", stroke="none", sw=0, dash="", rx=0, opacity=1.0):
    da = f' stroke-dasharray="{dash}"' if dash else ""
    r = f' rx="{rx}"' if rx else ""
    op = f' opacity="{opacity:.2f}"' if opacity != 1.0 else ""
    return f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" fill="{fill}" stroke="{stroke}" stroke-width="{sw:.2f}"{da}{r}{op}/>'


def line(x1, y1, x2, y2, stroke, sw=0.14, dash="", opacity=1.0):
    da = f' stroke-dasharray="{dash}"' if dash else ""
    op = f' opacity="{opacity:.2f}"' if opacity != 1.0 else ""
    return f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{stroke}" stroke-width="{sw:.2f}"{da}{op}/>'


def stairs_v(x, y, w, h, steps, stroke, dir_up=True):
    out = [rect(x, y, w, h, "none", stroke, 0.11)]
    dy = h / steps
    for i in range(1, steps):
        out.append(line(x, y + i * dy, x + w, y + i * dy, stroke, 0.06, opacity=0.7))
    cx = x + w / 2
    if dir_up:
        out.append(line(cx, y + h - 0.6, cx, y + 0.6, stroke, 0.08, opacity=0.8))
        out.append(f'<polyline points="{cx-0.45:.2f},{y+1.25:.2f} {cx:.2f},{y+0.55:.2f} {cx+0.45:.2f},{y+1.25:.2f}" fill="none" stroke="{stroke}" stroke-width="0.09" opacity="0.9"/>')
    else:
        out.append(line(cx, y + 0.6, cx, y + h - 0.6, stroke, 0.08, opacity=0.8))
        out.append(f'<polyline points="{cx-0.45:.2f},{y+h-1.25:.2f} {cx:.2f},{y+h-0.55:.2f} {cx+0.45:.2f},{y+h-1.25:.2f}" fill="none" stroke="{stroke}" stroke-width="0.09" opacity="0.9"/>')
    return "".join(out)


def win_h(x, y, w, col, bg="#000"):
    return rect(x, y - 0.22, w, 0.44, bg, col, 0.09) + line(x, y, x + w, y, col, 0.07)


def win_v(x, y, h, col, bg="#000"):
    return rect(x - 0.22, y, 0.44, h, bg, col, 0.09) + line(x, y, x, y + h, col, 0.07)


def door_arc(hx, hy, lx, ly, ex, ey, col, bg="#000"):
    # Door gap clearing not always exact; draw thin swing leaf + dashed quarter arc
    return (
        line(hx, hy, lx, ly, col, 0.11, opacity=0.9) +
        f'<path d="M {lx:.2f} {ly:.2f} A {math.hypot(lx-hx, ly-hy):.2f} {math.hypot(lx-hx, ly-hy):.2f} 0 0 1 {ex:.2f} {ey:.2f}" fill="none" stroke="{col}" stroke-width="0.07" stroke-dasharray="0.35 0.28" opacity="0.65"/>'
    )


def cam_wedge(cx, cy, angle_deg, radius, spread_deg, stroke, fill, avail=True):
    a1 = math.radians(angle_deg - spread_deg / 2)
    a2 = math.radians(angle_deg + spread_deg / 2)
    x1, y1 = cx + radius * math.cos(a1), cy + radius * math.sin(a1)
    x2, y2 = cx + radius * math.cos(a2), cy + radius * math.sin(a2)
    dash = "" if avail else ' stroke-dasharray="0.5 0.35"'
    op = "1" if avail else "0.7"
    return (
        f'<path d="M {cx:.2f} {cy:.2f} L {x1:.2f} {y1:.2f} A {radius:.2f} {radius:.2f} 0 0 1 {x2:.2f} {y2:.2f} Z" fill="{fill}" stroke="{stroke}" stroke-width="0.08"{dash} opacity="{op}"/>'
        f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="0.58" fill="{stroke}"/>'
    )


def padlock(cx, cy, col, bg, locked=True):
    shackle_y = cy - 0.12 if locked else cy - 0.42
    return (
        f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="0.98" fill="{bg}" stroke="{col}" stroke-width="0.14"/>'
        f'<path d="M {cx-0.28:.2f} {cy-0.02:.2f} V {shackle_y-0.18:.2f} A 0.28 0.28 0 0 1 {cx+0.28:.2f} {shackle_y-0.18:.2f} V {cy-0.02:.2f}" fill="none" stroke="{col}" stroke-width="0.14"/>'
        f'<rect x="{cx-0.42:.2f}" y="{cy-0.04:.2f}" width="0.84" height="0.62" rx="0.10" fill="{col}"/>'
    )


def txt(x, y, s, size, col, weight="400", anchor="middle", family="Space Mono", ls="0", opacity=1.0):
    ls_a = f' letter-spacing="{ls}"' if ls != "0" else ""
    op = f' opacity="{opacity:.2f}"' if opacity != 1.0 else ""
    esc = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") if "&quot;" not in s else s
    return f'<text x="{x:.2f}" y="{y:.2f}" font-family="{family}" font-size="{size:.2f}" font-weight="{weight}" fill="{col}" text-anchor="{anchor}" dominant-baseline="central"{ls_a}{op}>{esc}</text>'


def pill(x, y, w, h, s, bg, stroke, fg, size, family="Aldrich", ls="0.06"):
    return (
        rect(x - w/2, y - h/2, w, h, bg, stroke, 0.10, rx=0.35) +
        txt(x, y + 0.03, s, size, fg, "400", "middle", family, ls)
    )


# =========================================================================
# Floor geometry builders (parameterized by mode: 'env' | 'pwr' and style: '767' | 'hal')
# =========================================================================
def build_main_floor(mode: str, style: str, stage: int = 4) -> str:
    """CubiCasa Floor 2: x in [-2.5..38], y in [0..51.5] (feet)."""
    if style == "767":
        wall = "#00d8f0"
        inwall = "#3b8ea0"
        dim = "#6c8d96"
        fg = "#f0f7fa"
        bg = "#000000"
        stair_c = "#4e737d"
        fix_c = "#3a5a64"
        accent_g = "#00e060"
        accent_a = "#ffb000"
        accent_r = "#ff5840"
        accent_c = "#00d8f0"
    else:
        wall = "#d6f4fb" if mode == "env" else "#e2e6f6"
        inwall = "#a9dcef" if mode == "env" else "#b3bce4"
        dim = "#c8ebf6" if mode == "env" else "#cbd3f2"
        fg = "#f2fbff" if mode == "env" else "#f0f3ff"
        bg = "#1d4662" if mode == "env" else "#16246d"
        stair_c = inwall
        fix_c = inwall
        accent_g = "#7ef0b0"
        accent_a = "#ffd078"
        accent_r = "#ff9884"
        accent_c = "#d6f4fb" if mode == "env" else "#c2d4ff"

    fills = {}
    if mode == "env":
        fn = temp_tint_767 if style == "767" else temp_tint_hal
        fills = {
            "office": fn(D["office_t"]),
            "sunroom": fn(D["sun_t"]),
            "kitchen": fn(D["kit_t"]),
            "living": fn(D["lr_t"]),
            "dining": fn(D["din_t"]),
            "bath": fn(None),
            "laundry": fn(None),
            "foyer": fn(None),
            "entry": fn(None),
        }
    else:
        fn = pwr_tint_767 if style == "767" else pwr_tint_hal
        fills = {
            "office": fn(D["pwr_office_total"]),
            "sunroom": fn(0),
            "kitchen": fn(D["pwr_kit"]),
            "living": fn(D["pwr_lr"]),
            "dining": fn(D["pwr_din"]),
            "bath": fn(0),
            "laundry": fn(D["pwr_laundry"]),
            "foyer": fn(0),
            "entry": fn(0),
        }

    p = []
    # Room fills (stage 4: thermal / electrical load coloring)
    if stage >= 4:
        p.append(rect(0, 4.1, 7.8, 19.9, fills["office"]))            # Office NW
        p.append(rect(7.8, 2.0, 5.7, 10.0, fills["entry"]))            # Entry stairs
        p.append(rect(13.5, 0.0, 16.5, 12.0, fills["sunroom"]))        # Sunroom
        p.append(rect(7.8, 12.0, 25.6, 12.0, fills["kitchen"]))        # Kitchen
        p.append(rect(0, 24.0, 14.5, 27.5, fills["living"]))           # Living Room (combined)
        p.append(rect(-2.3, 42.0, 2.3, 5.8, fills["living"]))          # Fireplace bump-out
        p.append(rect(22.2, 24.0, 15.8, 27.5, fills["dining"]))        # Dining Room (ex-Billiard)
        p.append(rect(14.5, 24.0, 7.7, 9.6, fills["bath"]))            # Bath
        p.append(rect(19.2, 30.2, 5.2, 7.6, fills["laundry"]))         # Laundry
        p.append(rect(14.5, 33.6, 7.7, 17.9, fills["foyer"]))          # Foyer + stairs

    # Architectural fixtures (subtle, authentic)
    # Fireplace + hearth on west Living Room wall
    p.append(rect(-2.3, 42.0, 2.3, 5.8, "none", wall, 0.30))
    p.append(rect(-1.7, 43.0, 1.3, 3.8, "none", fix_c, 0.10))
    p.append(line(-1.7, 43.0, -0.4, 46.8, fix_c, 0.07))
    p.append(line(-0.4, 43.0, -1.7, 46.8, fix_c, 0.07))
    # Kitchen island + double sink
    p.append(rect(14.8, 17.3, 10.6, 1.9, "none", fix_c, 0.12))
    p.append(rect(19.1, 17.6, 2.0, 1.25, "none", fix_c, 0.09))
    p.append(line(20.1, 17.6, 20.1, 18.85, fix_c, 0.07))
    # Range / counters along south kitchen wall
    p.append(rect(13.8, 22.0, 11.4, 2.0, "none", fix_c, 0.09, opacity=0.75))
    p.append(rect(14.2, 22.2, 2.4, 1.6, "none", fix_c, 0.09))
    # Office south closet
    p.append(rect(0, 22.2, 7.8, 1.8, "none", fix_c, 0.09, dash="0.3 0.25"))
    # Bath toilet/sink + Laundry washer/dryer
    p.append(rect(19.6, 30.6, 2.0, 1.9, "none", fix_c, 0.08))
    p.append(rect(22.0, 30.6, 2.0, 1.9, "none", fix_c, 0.08))
    # Stairs
    p.append(stairs_v(7.9, 4.8, 4.4, 7.0, 9, stair_c, dir_up=False))
    p.append(stairs_v(14.6, 38.0, 3.6, 8.6, 10, stair_c, dir_up=True))

    # Interior walls
    p.append(line(7.8, 4.1, 7.8, 24.0, inwall, 0.24))
    p.append(line(13.5, 2.0, 13.5, 12.0, inwall, 0.24))
    p.append(line(7.8, 12.0, 30.0, 12.0, inwall, 0.24))
    # South wall of Kitchen with open archways to Living & Dining
    p.append(line(0.0, 24.0, 8.2, 24.0, inwall, 0.26))
    p.append(line(13.2, 24.0, 26.8, 24.0, inwall, 0.26))
    p.append(line(32.0, 24.0, 38.0, 24.0, inwall, 0.26))
    # Bath / Laundry / Foyer partitions
    p.append(line(14.5, 24.0, 14.5, 51.5, inwall, 0.20))
    p.append(line(22.2, 24.0, 22.2, 30.2, inwall, 0.20))
    p.append(line(14.5, 30.2, 24.4, 30.2, inwall, 0.20))
    p.append(line(19.2, 30.2, 19.2, 37.8, inwall, 0.20))
    p.append(line(19.2, 37.8, 24.4, 37.8, inwall, 0.20))
    p.append(line(24.4, 30.2, 24.4, 37.8, inwall, 0.20))
    p.append(line(22.2, 37.8, 22.2, 51.5, inwall, 0.20))
    # Exterior hull polyline (clean crisp walls)
    hull = (
        "M 0,4.1 L 7.8,4.1 L 7.8,2.0 L 13.5,2.0 L 13.5,0.0 "
        "L 30.0,0.0 L 30.0,12.0 L 33.4,12.0 L 33.4,24.0 L 38.0,24.0 "
        "L 38.0,51.5 L 0.0,51.5 L 0.0,47.8 L -2.3,47.8 L -2.3,42.0 L 0.0,42.0 Z"
    )
    p.append(f'<path d="{hull}" fill="none" stroke="{wall}" stroke-width="0.46" stroke-linejoin="miter"/>')

    # Windows (color reflects contact sensor in PWR mode!)
    def wcol(is_open: bool, instrumented: bool = True):
        if stage >= 3 and mode == "pwr" and instrumented:
            return accent_r if is_open else accent_g
        return wall

    p.append(win_h(16.0, 0.0, 3.0, wall, bg))
    p.append(win_h(24.0, 0.0, 3.0, wall, bg))
    p.append(win_v(30.0, 3.6, 4.4, wall, bg))
    p.append(win_v(0.0, 6.2, 3.4, wcol(D["win_off_open"]), bg))           # Office W window
    p.append(win_v(0.0, 14.5, 3.4, wall, bg))
    p.append(win_h(1.8, 4.1, 2.8, wall, bg))
    p.append(win_v(33.4, 18.8, 3.0, wcol(D["win_kit_open"]), bg))         # Kitchen coffee window
    p.append(win_v(0.0, 29.0, 3.6, wcol(D["win_lr_b_open"]), bg))         # LR back window
    p.append(win_v(0.0, 35.8, 3.6, wcol(D["win_lr_f_open"]), bg))         # LR front window
    p.append(win_h(2.5, 51.5, 3.0, wall, bg))
    p.append(win_h(9.0, 51.5, 3.0, wall, bg))
    p.append(win_h(25.8, 51.5, 3.0, wall, bg))
    p.append(win_h(32.0, 51.5, 3.0, wall, bg))
    p.append(win_v(38.0, 28.0, 3.4, wcol(D["win_din_b_open"]), bg))       # Dining back window
    p.append(win_v(38.0, 40.5, 3.4, wall, bg))

    # Exterior doors (swing arcs)
    p.append(door_arc(20.6, 0.0, 20.6, 2.6, 23.2, 0.0, wcol(D["door_sun_open"]), bg))        # Sunroom N door
    p.append(door_arc(33.4, 14.0, 35.9, 14.0, 33.4, 16.5, wcol(D["door_kit_open"]), bg))    # Kitchen E door
    p.append(door_arc(18.0, 51.5, 18.0, 48.6, 20.9, 51.5, wcol(D["door_front_open"]), bg))  # Front door

    # ---------- ROOM DATA OVERLAYS (stage 3: telemetry) ----------
    if stage < 3:
        pass
    elif mode == "env":
        tc = temp_color_767 if style == "767" else (lambda t: fg)
        # Office (vertical narrow room NW)
        p.append(txt(3.9, 8.2, "OFFICE", 1.15, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(3.9, 10.6, f"{F(D['office_t'], '.1f')}°", 2.05, tc(D["office_t"]), "700", "middle", "Space Mono"))
        p.append(txt(3.9, 12.6, f"{F(D['office_rh'], '.0f')}% RH", 1.05, dim))
        p.append(txt(3.9, 14.2, f"TGT {F(D['office_tgt'], '.1f')}°", 0.92, dim))
        p.append(txt(3.9, 15.6, f"{F(DIFF(D['office_t'], D['office_tgt']), '+.1f')}°", 0.98, accent_a if abs(NZ(DIFF(D["office_t"], D["office_tgt"])))>=1.2 else accent_g))
        p.append(txt(3.9, 17.5, f"PM2.5 {F(D['office_pm'], '.0f')}", 0.88, accent_g))
        if D["office_booster_on"]:
            p.append(pill(3.9, 20.0, 6.6, 1.95, "BOOST ON", "rgba(0,224,96,0.16)" if style=="767" else "rgba(227,242,247,0.18)", accent_g, accent_g, 0.80))

        # Sunroom
        p.append(txt(21.75, 4.0, "SUNROOM", 1.35, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(21.75, 6.7, f"{F(D['sun_t'], '.1f')}°", 2.35, tc(D["sun_t"]), "700", "middle", "Space Mono"))
        p.append(txt(21.75, 8.9, f"{F(D['sun_rh'], '.0f')}% RH  ·  {F(D['sun_lux'], '.0f')} lx", 1.02, dim))
        p.append(txt(21.75, 10.6, "NO TARGET", 0.86, dim, opacity=0.75))

        # Kitchen (centered cleanly above/below island)
        p.append(txt(20.4, 13.4, "KITCHEN", 1.32, wall, "400", "middle", "Aldrich", "0.12"))
        p.append(txt(19.0, 15.65, f"{F(D['kit_t'], '.1f')}°", 2.20, tc(D["kit_t"]), "700", "middle", "Space Mono"))
        p.append(txt(25.2, 15.65, f"{F(D['kit_rh'], '.0f')}% RH", 1.00, dim, "400", "start"))
        p.append(txt(20.2, 20.7, f"TGT {F(D['kit_tgt'], '.1f')}° ({F(DIFF(D['kit_t'], D['kit_tgt']), '+.1f')}°)  ·  {F(D['kit_lux'], '.0f')} lx", 0.92, dim))

        # Living Room (combined)
        p.append(txt(7.25, 31.0, "LIVING ROOM", 1.35, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(7.25, 34.0, f"{F(D['lr_t'], '.1f')}°", 2.55, tc(D["lr_t"]), "700", "middle", "Space Mono"))
        p.append(txt(7.25, 36.4, f"{F(D['lr_rh'], '.0f')}% RH  ·  PM2.5 {F(D['lr_pm'], '.0f')}", 1.00, dim))
        p.append(txt(7.25, 38.2, f"TGT {F(D['lr_tgt'], '.1f')}° ({F(DIFF(D['lr_t'], D['lr_tgt']), '+.1f')}°)", 0.96, accent_a))
        p.append(txt(7.25, 40.3, f"NEST {F(D['nest_cur'], '.0f')}° → {F(D['nest_tgt'], '.0f')}° {D['nest_act']}", 0.90, accent_c))
        fp_lbl = "STOVE BURN" if D["fireplace_on"] else "STOVE IDLE"
        fp_col = accent_r if D["fireplace_on"] else dim
        p.append(pill(7.6, 44.5, 9.2, 2.0, fp_lbl, "rgba(255,255,255,0.04)", fp_col, fp_col, 0.90))
        p.append(txt(7.6, 46.9, f"ΔT {F(D['fp_delta'], '+.1f')}°F", 0.88, dim))

        # Dining Room (ex-Billiard)
        p.append(txt(30.1, 32.0, "DINING ROOM", 1.35, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(30.1, 35.2, f"{F(D['din_t'], '.1f')}°", 2.55, tc(D["din_t"]), "700", "middle", "Space Mono"))
        p.append(txt(30.1, 37.6, f"{F(D['din_rh'], '.0f')}% RH", 1.08, dim))
        p.append(txt(30.1, 39.5, f"TGT {F(D['din_tgt'], '.1f')}°", 0.96, dim))
        p.append(txt(30.1, 41.3, f"{F(DIFF(D['din_t'], D['din_tgt']), '+.1f')}°", 1.05, accent_a))
        p.append(txt(30.1, 44.0, "WARMEST 1F", 0.85, accent_a, opacity=0.9))

        # Uninstrumented small rooms
        p.append(txt(18.3, 27.1, "BATH", 0.92, dim, "400", "middle", "Aldrich", "0.08", 0.75))
        p.append(txt(18.3, 28.6, "--", 0.92, dim, opacity=0.6))
        p.append(txt(21.8, 34.4, "LDRY", 0.85, dim, "400", "middle", "Aldrich", "0.06", 0.75))
        p.append(txt(21.8, 35.9, "--", 0.88, dim, opacity=0.6))
        p.append(txt(18.3, 49.0, "FOYER", 0.96, dim, "400", "middle", "Aldrich", "0.08", 0.75))
        p.append(txt(10.4, 3.2, "ENTRY", 0.80, dim, "400", "middle", "Aldrich", "0.06", 0.65))
    else:
        pc = pwr_color_767 if style == "767" else pwr_color_hal
        # Camera FOV wedges (outside exterior doors)
        fov_fill = "rgba(0,216,240,0.09)" if style == "767" else "rgba(180,205,255,0.12)"
        fov_stroke = "#00d8f0" if style == "767" else "#c2d4ff"
        # Camera FOV wedges, placed per Justin (Dec 23, 2026):
        #  FD west of the front door, pointing east across the porch;
        #  WY immediately west of FD (FD + WY together ~150 deg across the front);
        #  F1 out the office SW (west wall, south) window, pointing slightly north of west;
        #  F2 out the office north window, pointing slightly west of north (F1 + F2 ~140 deg).
        #  BD / DW are on the detached garage and are drawn on the garage card.
        #  Front Door (leg) stays in the roster only (no cone).
        def camcol(key):
            ok = D["cam_ok"].get(key, False)
            if ok:
                return fov_stroke, fov_fill, True
            return accent_r, "rgba(255,80,60,0.08)", False
        c1, f1, a1 = camcol("front_door")
        p.append(cam_wedge(15.2, 52.9, 15, 6.0, 75, c1, f1, a1))       # FD -> east
        p.append(txt(21.6, 54.3, "FD", 0.82, c1, "700"))
        c2, f2, a2 = camcol("west_yard")
        p.append(cam_wedge(11.6, 53.1, 165, 5.0, 75, c2, f2, a2))      # WY -> west, slightly south (Justin, Dec 24, 2026)
        p.append(txt(11.6, 55.9, "WY", 0.82, c2, "700"))
        c3, f3, a3 = camcol("forest1")
        p.append(cam_wedge(-0.7, 16.2, 205, 5.0, 90, c3, f3, a3))      # F1 -> W, slightly N
        p.append(txt(-4.6, 13.3, "F1", 0.82, c3, "700"))
        c4, f4, a4 = camcol("forest2")
        p.append(cam_wedge(3.9, 3.4, 255, 5.0, 90, c4, f4, a4))        # F2 -> N, slightly W
        p.append(txt(0.6, -0.6, "F2", 0.82, c4, "700"))

        # Office
        p.append(txt(3.9, 8.2, "OFFICE", 1.15, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(3.9, 10.6, f"{F(D['pwr_office_total'], '.0f')} W", 1.95, pc(D["pwr_office_total"]), "700"))
        p.append(txt(3.9, 12.6, f"B2 {F(D['pwr_office_b2'], '.0f')}W", 0.88, dim))
        p.append(txt(3.9, 14.1, f"B6 {F(D['pwr_office_b6'], '.1f')}W", 0.88, dim))
        if D["off_ltg_on"]:
            p.append(pill(3.9, 16.5, 5.6, 1.65, "LTG ON", "rgba(0,224,96,0.14)", accent_g, accent_g, 0.80))
        if D["office_lamp_on"]:
            p.append(txt(3.9, 18.6, "LAMP ON", 0.82, accent_g))
        if D["office_booster_on"]:
            p.append(txt(3.9, 20.1, "FAN ON", 0.82, accent_c))

        # Sunroom
        p.append(txt(21.75, 4.4, "SUNROOM", 1.32, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(21.75, 6.8, "LTG ON" if D["sun_ltg_on"] else "LTG OFF", 1.15, accent_g if D["sun_ltg_on"] else dim, "700"))
        p.append(txt(21.75, 8.9, "DOOR CLSD" if not D["door_sun_open"] else "DOOR OPEN", 0.90, accent_g if not D["door_sun_open"] else accent_r))
        p.append(txt(21.75, 10.5, "NO PWR METER", 0.78, dim, opacity=0.75))

        # Kitchen (centered cleanly above/below island)
        p.append(txt(20.4, 13.4, "KITCHEN", 1.32, wall, "400", "middle", "Aldrich", "0.12"))
        p.append(txt(17.5, 15.65, f"{F(D['pwr_kit'], '.0f')} W", 2.00, pc(D["pwr_kit"]), "700"))
        p.append(txt(23.5, 15.65, "CAM LIVE", 0.88, accent_c, "700", "start"))
        p.append(txt(19.8, 20.7, "APP/MW/DW 0W · WIN " + ("CLSD" if not D["win_kit_open"] else "OPEN") + (" · ALT DR*" if D["door_kit_alt_open"] else ""), 0.80, accent_a if D["door_kit_alt_open"] else dim))

        # Living Room
        p.append(txt(7.25, 31.8, "LIVING ROOM", 1.32, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(7.25, 34.8, f"{F(D['pwr_lr'], '.0f')} W", 2.25, pc(D["pwr_lr"]), "700"))
        p.append(txt(7.25, 37.2, "WIN F/B CLSD" if not (D["win_lr_f_open"] or D["win_lr_b_open"]) else "WIN OPEN!", 0.88, accent_g if not (D["win_lr_f_open"] or D["win_lr_b_open"]) else accent_r))
        p.append(txt(7.25, 39.2, "MOTION CLR" if not D["mot_lr"] else "MOTION ACT", 0.86, dim if not D["mot_lr"] else accent_a))
        p.append(txt(7.25, 41.2, "LTG OFF" if not D["lr_ltg_on"] else "LTG ON", 0.84, dim if not D["lr_ltg_on"] else accent_g))

        # Dining Room
        p.append(txt(30.1, 32.8, "DINING ROOM", 1.32, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(30.1, 35.8, f"{F(D['pwr_din'], '.0f')} W", 2.25, pc(D["pwr_din"]), "700"))
        p.append(txt(30.1, 38.2, "4 RELAYS OFF", 0.86, dim))
        p.append(txt(30.1, 40.0, "WIN B CLSD" if not D["win_din_b_open"] else "WIN B OPEN", 0.86, accent_g if not D["win_din_b_open"] else accent_r))
        p.append(txt(30.1, 41.8, "NO OUTLET CT", 0.78, dim, opacity=0.72))

        # Laundry / Foyer
        p.append(txt(21.8, 34.0, "LDRY", 0.85, wall, "400", "middle", "Aldrich", "0.06"))
        p.append(txt(21.8, 35.9, f"{F(D['pwr_laundry'], '.1f')}W", 0.88, pc(D["pwr_laundry"]), "700"))
        p.append(txt(18.3, 47.4, "FOYER", 0.84, dim, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(18.3, 48.9, "ENTRY CAM", 0.68, accent_c))

        # Padlocks on exterior doors
        p.append(padlock(33.4, 15.2, accent_g if D["lock_kit"] == "LOCKED" else accent_r, bg, D["lock_kit"] == "LOCKED"))
        p.append(padlock(19.2, 51.5, accent_g if D["lock_front"] == "LOCKED" else accent_r, bg, D["lock_front"] == "LOCKED"))
        # Office interior door dot
        p.append(f'<circle cx="7.8" cy="18.0" r="0.55" fill="{accent_r if D["door_off_open"] else accent_g}"/>')
        # Contact dot on Sunroom N door
        p.append(f'<circle cx="21.9" cy="0.0" r="0.55" fill="{accent_r if D["door_sun_open"] else accent_g}"/>')

    # Floor header label above main floor
    p.append(txt(19.0, -3.4 if mode == "env" else -7.5, "1F · MAIN FLOOR  (25'7&quot; KIT · LIVING · DINING · OFFICE · SUNROOM)", 1.02, dim, "400", "middle", "Aldrich", "0.08"))
    return "".join(p)


def build_upstairs_floor(mode: str, style: str, stage: int = 4) -> str:
    """CubiCasa Floor 3: x in [-2.3..38], y in [0..27.5] (feet)."""
    if style == "767":
        wall, inwall, dim, fg, bg = "#00d8f0", "#3b8ea0", "#6c8d96", "#f0f7fa", "#000000"
        accent_g, accent_a, accent_r, accent_c = "#00e060", "#ffb000", "#ff5840", "#00d8f0"
    else:
        wall = "#d6f4fb" if mode == "env" else "#e2e6f6"
        inwall = "#a9dcef" if mode == "env" else "#b3bce4"
        dim = "#9ecde0" if mode == "env" else "#b3bce4"
        fg = "#f2fbff" if mode == "env" else "#f0f3ff"
        bg = "#1d4662" if mode == "env" else "#16246d"
        accent_g, accent_a, accent_r = "#7ef0b0", "#ffd078", "#ff9884"
        accent_c = "#d6f4fb" if mode == "env" else "#c2d4ff"

    if mode == "env":
        fn = temp_tint_767 if style == "767" else temp_tint_hal
        f_mstr = fn(D["mstr_t_last"])
        f_ne = fn(None)
        f_sw = fn(D["sw_t"])
        f_se = fn(D["se_t"])
        f_bath = fn(D["ubath_t"])
        f_hall = fn(None)
    else:
        fn = pwr_tint_767 if style == "767" else pwr_tint_hal
        f_mstr = f_ne = f_sw = f_bath = f_hall = fn(0)
        f_se = fn(D["pwr_se"])

    p = []
    # Room fills (stage 4: thermal / electrical load coloring)
    if stage >= 4:
        p.append(rect(0, 0, 14.5, 12.2, f_mstr))                 # Master Bed NW
        p.append(rect(14.5, 0, 12.0, 5.2, f_bath))               # Up Bath
        p.append(rect(26.5, 0, 11.5, 5.2, f_ne))                 # NE Bed wrap around bath
        p.append(rect(23.2, 5.2, 14.8, 7.2, f_ne))               # NE Bed main
        p.append(rect(14.5, 5.2, 8.7, 22.3, f_hall))             # Hall
        p.append(rect(0, 15.4, 14.5, 12.1, f_sw))                # SW Guest
        p.append(rect(-2.3, 18.2, 2.3, 5.4, f_sw))               # Chimney bump
        p.append(rect(23.2, 15.5, 14.8, 12.0, f_se))             # SE Guest
    # Closets subtle hatch
    p.append(rect(0, 12.2, 14.5, 3.2, "none", inwall, 0.14, dash="0.35 0.25"))
    p.append(line(7.25, 12.2, 7.25, 15.4, inwall, 0.14))
    p.append(rect(23.2, 12.4, 14.8, 3.1, "none", inwall, 0.14, dash="0.35 0.25"))
    p.append(line(30.6, 12.4, 30.6, 15.5, inwall, 0.14))

    # Bath fixtures
    p.append(rect(23.8, 0.5, 2.2, 4.1, "none", inwall, 0.10, rx=0.7))  # tub
    p.append(stairs_v(14.6, 7.8, 3.6, 13.4, 12, inwall, dir_up=True))

    # Interior walls
    p.append(line(14.5, 0, 14.5, 27.5, inwall, 0.24))
    p.append(line(14.5, 5.2, 26.5, 5.2, inwall, 0.22))
    p.append(line(26.5, 0, 26.5, 5.2, inwall, 0.22))
    p.append(line(23.2, 5.2, 23.2, 27.5, inwall, 0.24))
    p.append(line(0, 12.2, 14.5, 12.2, inwall, 0.20))
    p.append(line(0, 15.4, 14.5, 15.4, inwall, 0.20))
    p.append(line(23.2, 12.4, 38.0, 12.4, inwall, 0.20))
    p.append(line(23.2, 15.5, 38.0, 15.5, inwall, 0.20))
    # Chimney
    p.append(rect(-2.3, 18.2, 2.3, 5.4, "none", wall, 0.30))
    p.append(rect(-1.6, 19.3, 1.1, 3.2, "none", inwall, 0.09))

    # Exterior hull
    hull = "M 0,0 L 38,0 L 38,27.5 L 0,27.5 L 0,23.6 L -2.3,23.6 L -2.3,18.2 L 0,18.2 Z"
    p.append(f'<path d="{hull}" fill="none" stroke="{wall}" stroke-width="0.46"/>')

    # Windows
    p.append(win_h(6.0, 0, 2.8, wall, bg))
    p.append(win_h(19.0, 0, 2.5, wall, bg))
    p.append(win_h(30.0, 0, 2.8, wall, bg))
    p.append(win_v(0, 4.8, 2.8, wall, bg))
    p.append(win_v(38, 4.8, 2.8, wall, bg))
    p.append(win_v(38, 19.8, 2.8, wall, bg))
    p.append(win_h(3.6, 27.5, 2.6, wall, bg))
    p.append(win_h(10.0, 27.5, 2.6, wall, bg))
    p.append(win_h(18.0, 27.5, 2.6, wall, bg))
    p.append(win_h(26.0, 27.5, 2.6, wall, bg))
    p.append(win_h(32.2, 27.5, 2.6, wall, bg))

    if stage < 3:
        pass
    elif mode == "env":
        tc = temp_color_767 if style == "767" else (lambda t: fg)
        # Master Bed NW (last good temp + AQM offline warning!)
        m_online = D["mstr_t_live"] is not None
        m_t = D["mstr_t_live"] if m_online else D["mstr_t_last"]
        p.append(txt(7.25, 2.3, "MASTER BED", 1.18, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(7.25, 4.8, f"{F(m_t, '.1f')}°" + ("" if m_online else "*"), 2.05, tc(m_t), "700"))
        rh_s = f"{F(D['mstr_rh_live'], '.0f')}% RH  ·  " if m_online else ""
        p.append(txt(7.25, 6.9, f"{rh_s}TGT {F(D['mstr_tgt'], '.1f')}°", 0.84, dim))
        co2_s = F(D["mstr_co2"], ".0f") if m_online else "--"
        pm_s = F(D["mstr_pm"], ".0f")
        p.append(txt(7.25, 8.6, f"CO2 {co2_s} ppm  ·  PM2.5 {pm_s}", 0.86, fg if m_online else dim, "700"))
        if m_online:
            p.append(pill(7.25, 10.5, 9.6, 1.6, "AQM ONLINE", "rgba(0,224,96,0.10)" if style == "767" else "rgba(126,240,176,0.12)", accent_g, accent_g, 0.66))
        else:
            p.append(pill(7.25, 10.5, 11.6, 1.6, "AQM OFFLINE · LAST GOOD", "rgba(255,176,0,0.14)", accent_a, accent_a, 0.64))

        # Up Bath
        p.append(txt(19.6, 1.8, "UP BATH", 0.90, wall, "400", "middle", "Aldrich", "0.06"))
        p.append(txt(19.6, 3.6, f"{F(D['ubath_t'], '.1f')}°  ·  {F(D['ubath_rh'], '.0f')}%", 0.92, tc(D["ubath_t"]), "700"))

        # NE Bed (uninstrumented! centered inside right side clear of bath wall x=26.5)
        p.append(txt(32.25, 2.8, "NE BEDROOM", 1.02, dim, "400", "middle", "Aldrich", "0.06"))
        p.append(txt(32.25, 6.0, "--", 2.10, dim, "700", opacity=0.72))
        p.append(txt(31.0, 8.8, "NO SENSOR", 0.86, dim, opacity=0.85))
        p.append(txt(31.0, 10.5, "WISHLIST #1", 0.76, accent_a, opacity=0.92))

        # SW Guest Room
        p.append(txt(7.25, 18.0, "SW GUEST", 1.18, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(7.25, 20.8, f"{F(D['sw_t'], '.1f')}°", 2.15, tc(D["sw_t"]), "700"))
        p.append(txt(7.25, 23.0, f"{F(D['sw_rh'], '.0f')}% RH  ·  TGT {F(D['sw_tgt'], '.1f')}°", 0.88, dim))
        p.append(txt(7.25, 24.8, f"{F(DIFF(D['sw_t'], D['sw_tgt']), '+.1f')}° COOLEST", 0.88, accent_c if style=="767" else dim))

        # SE Guest Room
        p.append(txt(30.6, 18.0, "SE GUEST", 1.18, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(30.6, 20.8, f"{F(D['se_t'], '.1f')}°", 2.15, tc(D["se_t"]), "700"))
        p.append(txt(30.6, 23.0, f"{F(D['se_rh'], '.0f')}% RH", 0.92, dim))
        p.append(txt(30.6, 24.8, "NO TARGET", 0.84, dim, opacity=0.75))

        # Hall
        p.append(txt(20.6, 15.8, "HALL", 0.90, dim, "400", "middle", "Aldrich", "0.10", 0.7))
    else:
        pc = pwr_color_767 if style == "767" else pwr_color_hal
        m_online = D["mstr_t_live"] is not None
        p.append(txt(7.25, 2.3, "MASTER BED", 1.15, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(7.25, 4.5, "LTG OFF" if not D["mstr_ltg_on"] else "LTG ON", 1.0, dim if not D["mstr_ltg_on"] else accent_g))
        co2_s = F(D["mstr_co2"], ".0f") if m_online else "--"
        p.append(txt(7.25, 6.6, f"CO2 {co2_s} ppm", 0.92, fg if m_online else dim, "700"))
        p.append(txt(7.25, 8.4, f"PM2.5 {F(D['mstr_pm'], '.0f')} µg/m³", 0.92, fg if D["mstr_pm"] is not None else dim, "700"))
        if m_online:
            p.append(txt(7.25, 10.4, f"{F(D['mstr_t_live'], '.1f')}°  ·  AQM ONLINE", 0.76, accent_g))
        else:
            p.append(txt(7.25, 10.4, "AQM OFFLINE", 0.80, accent_a))

        p.append(txt(19.6, 2.6, "UP BATH", 0.86, dim, "400", "middle", "Aldrich", "0.06"))
        p.append(txt(32.25, 3.0, "NE BEDROOM", 1.02, dim, "400", "middle", "Aldrich", "0.06"))
        p.append(txt(32.25, 6.4, "--", 1.85, dim, "700", opacity=0.72))
        p.append(txt(31.0, 9.4, "NO CT / SENSORS", 0.78, dim, opacity=0.82))

        p.append(txt(7.25, 18.8, "SW GUEST", 1.15, dim, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(7.25, 21.5, "--", 1.85, dim, "700", opacity=0.6))
        p.append(txt(7.25, 23.8, "NO CT / MOTION", 0.78, dim, opacity=0.72))

        p.append(txt(30.6, 18.2, "SE GUEST", 1.15, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(30.6, 21.0, f"{F(D['pwr_se'], '.1f')} W", 2.05, pc(D["pwr_se"]), "700"))
        p.append(txt(30.6, 23.4, "REFOSS C3 OUTLETS", 0.80, dim))

        p.append(txt(20.6, 14.8, "HALL", 0.86, dim, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(20.6, 17.0, "LTG ON" if D["hall_ltg_on"] else "LTG OFF", 0.76, accent_g if D["hall_ltg_on"] else dim))

    p.append(txt(19.0, -2.1, "2F · BEDROOMS  (MASTER NW · NE · SW GUEST · SE GUEST)", 1.05, dim, "400", "middle", "Aldrich", "0.08"))
    return "".join(p)


def build_basement_floor(mode: str, style: str, stage: int = 4) -> str:
    """CubiCasa Floor 1: x in [0..37.1], y in [-4.5..24.8] (feet)."""
    if style == "767":
        wall, inwall, dim, fg, bg = "#00d8f0", "#3b8ea0", "#6c8d96", "#f0f7fa", "#000000"
        accent_g, accent_a, accent_r, accent_c = "#00e060", "#ffb000", "#ff5840", "#00d8f0"
    else:
        wall = "#d6f4fb" if mode == "env" else "#e2e6f6"
        inwall = "#a9dcef" if mode == "env" else "#b3bce4"
        dim = "#9ecde0" if mode == "env" else "#b3bce4"
        fg = "#f2fbff" if mode == "env" else "#f0f3ff"
        bg = "#1d4662" if mode == "env" else "#16246d"
        accent_g, accent_a, accent_r = "#7ef0b0", "#ffd078", "#ff9884"
        accent_c = "#d6f4fb" if mode == "env" else "#c2d4ff"

    if mode == "env":
        fn = temp_tint_767 if style == "767" else temp_tint_hal
        f_stor = fn(None)
        f_lab = fn(None)
        f_furn = fn(D["bsmt_t"])
    else:
        fn = pwr_tint_767 if style == "767" else pwr_tint_hal
        f_stor = fn(D["pwr_bsmt_ltg"])
        f_lab = fn(D["pwr_lab"])
        f_furn = fn(D["pwr_hvac"])

    p = []
    # Fills (stage 4: thermal / electrical load coloring)
    if stage >= 4:
        p.append(rect(8.0, 0.0, 23.8, 12.0, f_stor))       # Storage (N)
        p.append(rect(0.0, 12.0, 18.3, 12.8, f_lab))       # Electronics Lab (SW)
        p.append(rect(18.3, 12.0, 18.8, 12.8, f_furn))     # Furnace (SE)
    # Stairs NW
    p.append(stairs_v(8.0, -4.4, 3.6, 4.4, 6, inwall, dir_up=True))
    # Interior wall & furnace icon
    p.append(line(8.0, 12.0, 31.8, 12.0, inwall, 0.24))
    p.append(line(18.3, 12.0, 18.3, 24.8, inwall, 0.26))
    p.append(door_arc(11.4, 12.0, 11.4, 14.4, 13.8, 12.0, inwall, bg))
    p.append(rect(20.2, 17.5, 3.2, 3.4, "none", inwall, 0.16))  # furnace unit symbol
    if stage >= 3:
        p.append(txt(21.8, 19.2, "AHU", 0.72, dim, "700"))

    # Exterior hull
    hull = "M 8.0,0.0 L 31.8,0.0 L 31.8,12.0 L 37.1,12.0 L 37.1,24.8 L 0.0,24.8 L 0.0,12.0 L 8.0,12.0 Z"
    p.append(f'<path d="{hull}" fill="none" stroke="{wall}" stroke-width="0.46"/>')
    p.append(win_v(0, 15.2, 2.4, wall, bg))
    p.append(win_v(0, 19.6, 2.4, wall, bg))
    p.append(win_v(37.1, 15.2, 2.4, wall, bg))
    p.append(win_v(37.1, 19.6, 2.4, wall, bg))

    if stage < 3:
        pass
    elif mode == "env":
        tc = temp_color_767 if style == "767" else (lambda t: fg)
        # Storage N
        p.append(txt(21.2, 3.2, "STORAGE", 1.20, dim, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(21.2, 6.2, "--", 1.85, dim, "700", opacity=0.65))
        p.append(txt(21.2, 8.8, "UNINSTRUMENTED  ·  NO LEAK SENSOR", 0.80, dim, opacity=0.75))

        # Electronics Lab SW
        p.append(txt(9.15, 14.8, "ELECTRONICS LAB", 1.05, dim, "400", "middle", "Aldrich", "0.06"))
        p.append(txt(9.15, 17.9, "--", 1.85, dim, "700", opacity=0.65))
        p.append(txt(9.15, 20.6, "NO TEMP / RH PROBE", 0.80, dim, opacity=0.75))
        p.append(txt(9.15, 22.3, "WISHLIST #2", 0.74, accent_a, opacity=0.85))

        # Furnace SE
        p.append(txt(28.5, 14.2, "FURNACE", 1.18, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(29.8, 16.9, f"{F(D['bsmt_t'], '.1f')}°", 2.05, tc(D["bsmt_t"]), "700"))
        p.append(txt(29.8, 19.0, f"{F(D['bsmt_rh'], '.0f')}% RH (CH 8)", 0.86, dim))
        p.append(txt(28.5, 21.1, f"SUP {F(D['sup_plenum'], '.1f')}°  RET {F(D['ret_air'], '.1f')}°", 0.84, accent_c))
        p.append(txt(28.5, 22.8, f"ΔT {F(D['sup_ret_delta'], '+.1f')}°  ·  FLUE {F(D['flue'], '.1f')}°", 0.84, accent_g if D["sup_ret_delta"] < 15 else accent_a))
    else:
        pc = pwr_color_767 if style == "767" else pwr_color_hal
        # Storage N
        p.append(txt(21.2, 3.3, "STORAGE", 1.18, wall, "400", "middle", "Aldrich", "0.10"))
        p.append(txt(21.2, 6.2, f"{F(D['pwr_bsmt_ltg'], '.0f')} W", 1.85, pc(D["pwr_bsmt_ltg"]), "700"))
        p.append(txt(21.2, 8.6, "SUBPANEL A2 (BSMT LTG)", 0.80, dim))

        # Electronics Lab SW
        p.append(txt(9.15, 14.8, "ELECTRONICS LAB", 1.05, wall, "400", "middle", "Aldrich", "0.06"))
        p.append(txt(9.15, 17.8, f"{F(D['pwr_lab'], '.0f')} W", 2.15, pc(D["pwr_lab"]), "700"))
        p.append(txt(9.15, 20.4, "SUBPANEL A3 · LAB & NET", 0.78, dim))
        p.append(txt(9.15, 22.1, "NO LEAK / SMOKE", 0.74, accent_a, opacity=0.85))

        # Furnace SE
        p.append(txt(28.5, 14.4, "FURNACE / HVAC", 1.12, wall, "400", "middle", "Aldrich", "0.07"))
        p.append(txt(29.8, 17.4, f"{F(D['pwr_hvac'], ',.0f')} W", 2.00, pc(D["pwr_hvac"]), "700"))
        p.append(txt(29.8, 19.7, "SUBPANEL A5", 0.80, dim))
        p.append(txt(28.5, 21.8, "BLOWER ON" if D["blower_on"] else "BLOWER OFF", 0.84, accent_g if D["blower_on"] else dim))
        p.append(txt(28.5, 23.3, f"SUB TOTAL {F(D['pwr_bsmt_sub'], ',.0f')} W", 0.74, accent_a))
        # EICAS bus feeder lines from basement subpanel
        p.append(line(18.3, 19.2, 16.5, 19.2, accent_a, 0.16, dash="0.55 0.3"))
        p.append(line(20.2, 12.0, 20.2, 9.8, accent_c, 0.14, dash="0.55 0.3"))

    p.append(txt(24.0, -2.4, "BSMT · MECH, LAB & STORAGE", 1.05, dim, "400", "middle", "Aldrich", "0.08"))
    return "".join(p)


def build_attic_floor(mode: str, style: str, stage: int = 4) -> str:
    """CubiCasa Floor 4: x in [0..26.3], y in [-2.0..20.4] (feet)."""
    if style == "767":
        wall, inwall, dim, fg, bg = "#00d8f0", "#3b8ea0", "#6c8d96", "#f0f7fa", "#000000"
        accent_g, accent_a, accent_r, accent_c = "#00e060", "#ffb000", "#ff5840", "#00d8f0"
    else:
        wall = "#d6f4fb" if mode == "env" else "#e2e6f6"
        inwall = "#a9dcef" if mode == "env" else "#b3bce4"
        dim = "#9ecde0" if mode == "env" else "#b3bce4"
        fg = "#f2fbff" if mode == "env" else "#f0f3ff"
        bg = "#1d4662" if mode == "env" else "#16246d"
        accent_g, accent_a, accent_r = "#7ef0b0", "#ffd078", "#ff9884"
        accent_c = "#d6f4fb" if mode == "env" else "#c2d4ff"

    fill = (temp_tint_767(D["attic_t"]) if style=="767" else temp_tint_hal(D["attic_t"])) if mode=="env" else (pwr_tint_767(D["pwr_attic"]) if style=="767" else pwr_tint_hal(D["pwr_attic"]))
    p = []
    if stage >= 4:
        p.append(rect(0, 0, 26.3, 20.4, fill))
        p.append(rect(8.5, -2.0, 9.3, 2.0, fill))
    p.append(stairs_v(8.2, 6.2, 3.8, 9.2, 9, inwall, dir_up=False))
    p.append(rect(16.2, 10.6, 2.1, 2.1, "rgba(0,0,0,0.22)", inwall, 0.14))
    p.append(line(16.2, 10.6, 18.3, 12.7, inwall, 0.08, opacity=0.65))
    p.append(line(18.3, 10.6, 16.2, 12.7, inwall, 0.08, opacity=0.65))
    if stage >= 3:
        p.append(txt(17.25, 13.7, "CHIM", 0.62, dim, "400", "middle", "Space Mono", "0", 0.65))

    hull = "M 0,0 L 8.5,0 L 8.5,-2.0 L 17.8,-2.0 L 17.8,0 L 26.3,0 L 26.3,20.4 L 0,20.4 Z"
    p.append(f'<path d="{hull}" fill="none" stroke="{wall}" stroke-width="0.46"/>')
    p.append(win_h(10.0, -2.0, 6.3, wall, bg))
    p.append(win_v(0, 5.8, 2.8, wall, bg))
    p.append(win_v(0, 10.6, 2.8, wall, bg))
    p.append(win_v(26.3, 5.8, 2.8, wall, bg))
    p.append(win_v(26.3, 10.6, 2.8, wall, bg))
    p.append(win_h(11.6, 20.4, 3.2, wall, bg))

    if stage < 3:
        pass
    elif mode == "env":
        tc = temp_color_767 if style == "767" else (lambda t: fg)
        p.append(txt(13.15, 2.0, "ALE'S OFFICE", 1.15, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(19.6, 5.4, f"{F(D['attic_t'], '.1f')}°", 2.15, tc(D["attic_t"]), "700"))
        p.append(txt(19.6, 7.8, f"{F(D['attic_rh'], '.0f')}% RH", 0.96, dim))
        p.append(txt(19.6, 15.2, f"TGT {F(D['attic_tgt'], '.1f')}°", 0.92, dim))
        p.append(txt(19.6, 17.0, f"{F(DIFF(D['attic_t'], D['attic_tgt']), '+.1f')}°", 0.98, accent_g))
        p.append(txt(4.1, 10.5, "CH 3", 0.85, dim, opacity=0.75))
    else:
        pc = pwr_color_767 if style == "767" else pwr_color_hal
        p.append(txt(13.15, 2.0, "ALE'S OFFICE", 1.15, wall, "400", "middle", "Aldrich", "0.08"))
        p.append(txt(19.8, 5.8, f"{F(D['pwr_attic'], '.1f')} W", 1.95, pc(D["pwr_attic"]), "700"))
        p.append(txt(19.8, 8.1, "ATTIC SUBPANEL", 0.78, dim))
        p.append(pill(19.6, 16.0, 9.6, 1.95, "PRESENCE: ON" if D["mot_ale"] else "PRESENCE: CLR",
                      "rgba(0,224,96,0.16)" if D["mot_ale"] else "rgba(255,255,255,0.04)",
                      accent_g if D["mot_ale"] else dim, accent_g if D["mot_ale"] else dim, 0.78))

    p.append(txt(13.15, -4.0, "3F · ATTIC", 1.05, dim, "400", "middle", "Aldrich", "0.08"))
    return "".join(p)


# =========================================================================
# Page Shell (exact local fonts + 1920x1080 canvas)
# =========================================================================



def compass_svg(x, y, col, dim):
    return f"""
    <g transform="translate({x},{y})">
      <circle cx="0" cy="0" r="24" fill="none" stroke="{dim}" stroke-width="1.2" opacity="0.7"/>
      <polygon points="0,-18 -6,6 0,2 6,6" fill="{col}"/>
      <text x="0" y="-29" font-family="Aldrich" font-size="13" fill="{col}" text-anchor="middle" letter-spacing="2">N</text>
    </g>"""


def right_rail_env(style: str) -> str:
    if style == "767":
        border, bg_box, ink, dim, g, a, r, c = "#1b3842", "#060d11", "#f0f7fa", "#7f9fa8", "#00e060", "#ffb000", "#ff5840", "#00d8f0"
        title_c = "#00d8f0"
        rad = "3"
    else:
        border, bg_box, ink, dim, g, a, r, c = "rgba(191,233,245,0.45)", "rgba(12,35,54,0.34)", "#e4f7fc", "#a9dcef", "#7ef0b0", "#ffd078", "#ff9884", "#d6f4fb"
        title_c = "#d6f4fb"
        rad = "10"

    hb_col = g if D["trelay_hb_ok"] else a
    hb_txt = "OK" if D["trelay_hb_ok"] else f"STALE {D['trelay_hb_min']}m"
    advice_col = a if "HUMID" in D["hum_advice"] else g
    scale_stops = (
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:#48b8ff;display:inline-block"></i>≤69°</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:#00e060;display:inline-block"></i>70–71°</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:#ffd266;display:inline-block"></i>72°</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:#ffb000;display:inline-block"></i>73°+</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:#ff5840;display:inline-block"></i>80°+</span>'
    ) if style == "767" else (
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:rgba(70,136,220,0.65);border:1px solid #bfe9f5;display:inline-block"></i>≤69°</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:rgba(120,214,235,0.55);border:1px solid #bfe9f5;display:inline-block"></i>70–71°</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:rgba(248,200,118,0.55);border:1px solid #bfe9f5;display:inline-block"></i>72°</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:rgba(255,172,92,0.65);border:1px solid #bfe9f5;display:inline-block"></i>73°+</span>'
        '<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:14px;height:10px;background:rgba(255,120,75,0.75);border:1px solid #bfe9f5;display:inline-block"></i>80°+</span>'
    )

    return f"""
    <div style="display:flex;flex-direction:column;gap:12px;">
      <!-- T-RELAY PLENUM & FLUE -->
      <div style="border:1.5px solid {border};background:{bg_box};border-radius:{rad}px;padding:12px 14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
          <span style="font-family:Aldrich;font-size:15px;letter-spacing:2px;color:{title_c};">HVAC · T-RELAY PROBES</span>
          <span style="font-family:'Space Mono';font-size:12px;color:{hb_col};font-weight:700;">HB {hb_txt}</span>
        </div>
        <div style="display:grid;grid-template-columns:1fr auto 1fr auto 1fr;align-items:center;gap:6px;margin-bottom:8px;text-align:center;">
          <div style="border:1px solid {border};border-radius:5px;padding:6px 4px;">
            <div style="font-family:Aldrich;font-size:10px;color:{dim};letter-spacing:1.2px;">RETURN AIR</div>
            <div style="font-family:'Space Mono';font-size:21px;font-weight:700;color:{c};">{F(D['ret_air'], '.1f')}°</div>
          </div>
          <div style="color:{dim};font-size:16px;">→</div>
          <div style="border:1.5px solid {g if D['blower_on'] else dim};border-radius:5px;padding:6px 4px;background:{'rgba(0,224,96,0.10)' if style=='767' and D['blower_on'] else 'rgba(126,240,176,0.12)'};">
            <div style="font-family:Aldrich;font-size:10px;color:{dim};letter-spacing:1.2px;">BLOWER</div>
            <div style="font-family:'Space Mono';font-size:15px;font-weight:700;color:{g if D['blower_on'] else dim};">{'RUN' if D['blower_on'] else 'OFF'}</div>
            <div style="font-family:'Space Mono';font-size:10px;color:{dim};">{'HEAT' if D['furnace_on'] else 'IDLE'}</div>
          </div>
          <div style="color:{dim};font-size:16px;">→</div>
          <div style="border:1px solid {border};border-radius:5px;padding:6px 4px;">
            <div style="font-family:Aldrich;font-size:10px;color:{dim};letter-spacing:1.2px;">SUPPLY</div>
            <div style="font-family:'Space Mono';font-size:21px;font-weight:700;color:{c};">{F(D['sup_plenum'], '.1f')}°</div>
          </div>
        </div>
        <div style="display:flex;justify-content:space-between;font-family:'Space Mono';font-size:12.5px;color:{ink};padding-top:4px;border-top:1px solid {border};">
          <span>ΔT <b style="color:{g};">{F(D['sup_ret_delta'], '+.2f')}°F</b></span>
          <span>FLUE <b style="color:{ink};">{F(D['flue'], '.1f')}°F</b></span>
          <span>W/K1 <b style="color:{a if D['k1_w'] else dim};">{'ON' if D['k1_w'] else 'OFF'}</b></span>
        </div>
      </div>

      <!-- HOUSE ENVELOPE & HUMIDITY -->
      <div style="border:1.5px solid {border};background:{bg_box};border-radius:{rad}px;padding:12px 14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
          <span style="font-family:Aldrich;font-size:15px;letter-spacing:2px;color:{title_c};">ENVELOPE &amp; DEW POINT</span>
          <span style="font-family:'Space Mono';font-size:12px;color:{advice_col};font-weight:700;">{D['hum_advice']}</span>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;text-align:center;">
          <div>
            <div style="font-family:Aldrich;font-size:10px;color:{dim};letter-spacing:1.2px;">HOUSE AVG</div>
            <div style="font-family:'Space Mono';font-size:22px;font-weight:700;color:{ink};">{F(D['house_temp'], '.1f')}°</div>
          </div>
          <div>
            <div style="font-family:Aldrich;font-size:10px;color:{dim};letter-spacing:1.2px;">HOUSE RH</div>
            <div style="font-family:'Space Mono';font-size:22px;font-weight:700;color:{ink};">{F(D['house_rh'], '.0f')}%</div>
          </div>
          <div>
            <div style="font-family:Aldrich;font-size:10px;color:{dim};letter-spacing:1.2px;">DEW PT</div>
            <div style="font-family:'Space Mono';font-size:22px;font-weight:700;color:{c};">{F(D['house_dew'], '.1f')}°</div>
            <div style="font-family:'Space Mono';font-size:10px;color:{dim};">TGT {F(D['house_dew_tgt'], '.0f')}°</div>
          </div>
        </div>
        <div style="margin-top:8px;padding-top:6px;border-top:1px solid {border};display:flex;justify-content:space-between;font-family:'Space Mono';font-size:12px;color:{dim};">
          <span>BSMT ΔDP <b style="color:{ink};">{F(D['bsmt_dew_delta'], '+.1f')}°</b></span>
          <span>OUT <b style="color:{ink};">{F(D['out_temp'], '.0f')}° · {F(D['out_hum'], '.0f')}%</b></span>
          <span>{F(D['out_wind'], '.0f')} mph</span>
        </div>
      </div>

      <!-- AIR QUALITY & NOTES -->
      <div style="border:1.5px solid {border};background:{bg_box};border-radius:{rad}px;padding:12px 14px;">
        <div style="font-family:Aldrich;font-size:15px;letter-spacing:2px;color:{title_c};margin-bottom:7px;">AIR QUALITY · PM2.5</div>
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;font-family:'Space Mono';font-size:12.5px;">
          <div><div style="color:{dim};font-size:10px;">OFFICE</div><div style="font-size:19px;font-weight:700;color:{g};">{F(D['office_pm'], '.0f')} <span style="font-size:10px;font-weight:400;">µg/m³</span></div></div>
          <div><div style="color:{dim};font-size:10px;">LIVING</div><div style="font-size:19px;font-weight:700;color:{g};">{F(D['lr_pm'], '.0f')} <span style="font-size:10px;font-weight:400;">µg/m³</span></div></div>
          <div><div style="color:{dim};font-size:10px;">CORE 600S</div><div style="font-size:19px;font-weight:700;color:{g};">{F(D['core_pm'], '.0f')} <span style="font-size:10px;font-weight:400;">{D['core_aq'][:3]}</span></div></div>
        </div>
        <div style="margin-top:8px;font-family:'Space Mono';font-size:11px;color:{a};line-height:1.35;">
          * MASTER AQM OFFLINE (last good 71.1°F / 50.5° DP; CO2 --)<br>
          <span style="color:{dim};">UNINSTRUMENTED: NE BED · LAB · STORAGE · 1F BATH</span>
        </div>
      </div>

      <!-- LEGEND -->
      <div style="display:flex;justify-content:space-between;align-items:center;font-family:'Space Mono';font-size:11px;color:{dim};padding:2px 4px;">
        {scale_stops}
      </div>
    </div>
    """


def right_rail_pwr(style: str) -> str:
    if style == "767":
        border, bg_box, ink, dim, g, a, r, c = "#1b3842", "#060d11", "#f0f7fa", "#7f9fa8", "#00e060", "#ffb000", "#ff5840", "#00d8f0"
        title_c = "#00d8f0"
        rad = "3"
        bar_bg = "#132229"
    else:
        border, bg_box, ink, dim, g, a, r, c = "rgba(197,203,238,0.42)", "rgba(18,28,96,0.36)", "#eef1fc", "#b3bce4", "#7ef0c0", "#ffd080", "#ff9e8a", "#c2d4ff"
        title_c = "#e2e6f6"
        rad = "10"
        bar_bg = "rgba(255,255,255,0.10)"

    loads = [
        ("HVAC (A5)", D["pwr_hvac"], r if style=="767" else "#ff9e8a"),
        ("OFFICE (B2+B6)", D["pwr_office_total"], a if style=="767" else "#ffd080"),
        ("LAB & NET (A3)", D["pwr_lab"], g if style=="767" else "#7ef0c0"),
        ("GARAGE SUB", D["pwr_gar"], g if style=="767" else "#7ef0c0"),
        ("BSMT LTG (A2)", D["pwr_bsmt_ltg"], c),
        ("SE GUEST (C3)", D["pwr_se"], c),
        ("ATTIC SUB", D["pwr_attic"], c),
        ("LAUNDRY (C5)", D["pwr_laundry"], c),
    ]
    max_w = max(w for _, w, _ in loads) or 1.0
    bars_html = ""
    for label, w, col in loads:
        pct = min(100, (w / max_w) * 100)
        bars_html += f"""
        <div style="display:grid;grid-template-columns:125px 1fr 68px;align-items:center;gap:8px;margin-bottom:5px;">
          <span style="font-family:'Space Mono';font-size:11.5px;color:{ink};white-space:nowrap;">{label}</span>
          <div style="height:10px;background:{bar_bg};border-radius:2px;overflow:hidden;">
            <div style="height:100%;width:{pct:.1f}%;background:{col};"></div>
          </div>
          <span style="font-family:'Space Mono';font-size:11.5px;color:{col};text-align:right;font-weight:700;">{F(w, ',.0f')} W</span>
        </div>"""

    cam_chips = ""
    for name, st in D["cams"]:
        ok = st in ("recording", "streaming")
        col = g if ok else r
        lbl = "REC" if st == "recording" else ("LIVE" if st == "streaming" else "ERR")
        cam_chips += f"""<div style="display:flex;justify-content:space-between;border:1px solid {border};border-radius:4px;padding:3px 7px;font-family:'Space Mono';font-size:10.5px;"><span style="color:{ink};">{name}</span><span style="color:{col};font-weight:700;">{lbl}</span></div>"""

    hal_eye = "" if style == "767" else '<span style="display:inline-block;width:11px;height:11px;border-radius:50%;background:radial-gradient(circle,#ffcf80 0%,#ff3030 45%,#660812 85%);box-shadow:0 0 8px #ff3030;margin-right:6px;"></span>'

    return f"""
    <div style="display:flex;flex-direction:column;gap:12px;">
      <!-- POWER TOTALS & LOAD BARS -->
      <div style="border:1.5px solid {border};background:{bg_box};border-radius:{rad}px;padding:12px 14px;">
        <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px;">
          <span style="font-family:Aldrich;font-size:15px;letter-spacing:2px;color:{title_c};">ELECTRICAL LOAD</span>
          <span style="font-family:'Space Mono';font-size:21px;font-weight:700;color:{a};">{F(D['pwr_total'], ',.0f')} W</span>
        </div>
        <div style="display:flex;justify-content:space-between;font-family:'Space Mono';font-size:10.8px;color:{dim};margin-bottom:8px;padding-bottom:6px;border-bottom:1px solid {border};">
          <span>A1: {F(D['pwr_a1'], ',.0f')}W</span>
          <span>B1: {F(D['pwr_b1'], ',.0f')}W</span>
          <span>BSMT SUB: {F(D['pwr_bsmt_sub'], ',.0f')}W</span>
        </div>
        {bars_html}
      </div>

      <!-- PERIMETER & LOCKS -->
      <div style="border:1.5px solid {border};background:{bg_box};border-radius:{rad}px;padding:11px 14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <span style="font-family:Aldrich;font-size:14.5px;letter-spacing:2px;color:{title_c};display:flex;align-items:center;">{hal_eye}PERIMETER &amp; LOCKS</span>
          <span style="font-family:'Space Mono';font-size:11px;color:{g};font-weight:700;">HOME: {'J' if D['justin_home'] else ''}{'/' if D['justin_home'] and D['ale_home'] else ''}{'A' if D['ale_home'] else ''}</span>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:5px 24px;font-family:'Space Mono';font-size:11.3px;">
          <div style="display:flex;justify-content:space-between;"><span style="color:{dim};">FRONT LK</span><span style="color:{g};font-weight:700;">{D['lock_front']}</span></div>
          <div style="display:flex;justify-content:space-between;"><span style="color:{dim};">KITCHEN LK</span><span style="color:{g};font-weight:700;">{D['lock_kit']}</span></div>
          <div style="display:flex;justify-content:space-between;"><span style="color:{dim};">SUN DR</span><span style="color:{g if not D['door_sun_open'] else r};">{'CLOSED' if not D['door_sun_open'] else 'OPEN'}</span></div>
          <div style="display:flex;justify-content:space-between;"><span style="color:{dim};">5 WINDOWS</span><span style="color:{g};">ALL CLSD</span></div>
          <div style="display:flex;justify-content:space-between;"><span style="color:{dim};">SMOKE / CO</span><span style="color:{r if D['smoke_co_alert'] else g};">{'ALERT' if D['smoke_co_alert'] else 'CLEAR'}</span></div>
          <div style="display:flex;justify-content:space-between;"><span style="color:{dim};">MOTION</span><span style="color:{a if (D['mot_lr'] or D['mot_ale']) else dim};">0 ACTIVE</span></div>
        </div>
        <div style="margin-top:6px;font-family:'Space Mono';font-size:10.5px;color:{a};">
          NOTE: binary_sensor.kitchen_door = ON (contact CLOSED + LOCKED)
        </div>
      </div>

      <!-- PROTECT CAMERAS -->
      <div style="border:1.5px solid {border};background:{bg_box};border-radius:{rad}px;padding:11px 14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <span style="font-family:Aldrich;font-size:14.5px;letter-spacing:2px;color:{title_c};">PROTECT CAMERAS</span>
          <span style="font-family:'Space Mono';font-size:11px;color:{a};">8/9 OK</span>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:5px;">
          {cam_chips}
        </div>
      </div>
    </div>
    """


def garage_card(mode: str, style: str) -> str:
    if style == "767":
        border, bg_box, ink, dim, g, a, c = "#1b3842", "#060d11", "#f0f7fa", "#7f9fa8", "#00e060", "#ffb000", "#00d8f0"
        rad = "3"
    else:
        border = "rgba(191,233,245,0.45)" if mode=="env" else "rgba(197,203,238,0.42)"
        bg_box = "rgba(12,35,54,0.34)" if mode=="env" else "rgba(18,28,96,0.36)"
        ink = "#e4f7fc" if mode=="env" else "#eef1fc"
        dim = "#a9dcef" if mode=="env" else "#b3bce4"
        g, a, c = "#7ef0b0", "#ffd078", "#d6f4fb" if mode=="env" else "#c2d4ff"
        rad = "10"

    if mode == "env":
        body = f"""
        <div style="font-family:'Space Mono';font-size:32px;font-weight:700;color:{'#48b8ff' if style=='767' else ink};line-height:1.1;">{F(D['gar_t'], '.1f')}°</div>
        <div style="font-family:'Space Mono';font-size:13px;color:{dim};margin-top:4px;">{F(D['gar_rh'], '.0f')}% RH · CH 4</div>
        <div style="font-family:'Space Mono';font-size:11px;color:{dim};margin-top:6px;">OUT {F(D['out_temp'], '.0f')}° · {D['out_cond']}</div>
        """
    else:
        body = f"""
        <div style="font-family:'Space Mono';font-size:29px;font-weight:700;color:{g};line-height:1.1;">{F(D['pwr_gar'], '.0f')} W</div>
        <div style="font-family:'Space Mono';font-size:12px;color:{dim};margin-top:4px;">GARAGE SUBPANEL</div>
        <div style="font-family:'Space Mono';font-size:11px;color:{dim};margin-top:6px;">EXT LTG: {F(D['pwr_ext'], '.0f')} W</div>
        """
    return f"""
    <div style="border:1.5px solid {border};border-style:dashed;background:{bg_box};border-radius:{rad}px;padding:14px 16px;text-align:center;width:210px;height:185px;display:flex;flex-direction:column;justify-content:center;">
      <div style="font-family:Aldrich;font-size:13px;letter-spacing:2px;color:{c};margin-bottom:8px;">DETACHED<br>GARAGE</div>
      {body}
    </div>
    """




# =========================================================================
# Page composition: one 1920x1080 SVG per view (replaces the concept HTML shell)
# =========================================================================
W, H = 1920, 1080


def _e(s: Any) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def T(x, y, s, size, col, family="Space Mono", weight="400", anchor="start", ls=0.0, opacity=1.0):
    a = {"start": "start", "middle": "middle", "end": "end"}[anchor]
    lsa = f' letter-spacing="{ls}"' if ls else ""
    op = f' opacity="{opacity}"' if opacity != 1.0 else ""
    # dominant-baseline central keeps vertical centering predictable
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
            f'fill="{col}" text-anchor="{a}" dominant-baseline="central"{lsa}{op}>{_e(s)}</text>')


def R(x, y, w, h, fill="none", stroke="none", sw=1.0, rx=0.0, dash="", opacity=1.0):
    da = f' stroke-dasharray="{dash}"' if dash else ""
    op = f' opacity="{opacity}"' if opacity != 1.0 else ""
    return (f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="{sw}"{da}{op}/>')


def L(x1, y1, x2, y2, col, sw=1.0, opacity=1.0):
    op = f' opacity="{opacity}"' if opacity != 1.0 else ""
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{col}" stroke-width="{sw}"{op}/>'


def nested(x, y, w, h, viewbox, inner):
    return (f'<svg x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" viewBox="{viewbox}" '
            f'preserveAspectRatio="xMidYMid meet" overflow="visible">{inner}</svg>')


def _theme(mode: str, style: str) -> dict:
    if style == "767":
        return dict(border="#1b3842", box="#060d11", ink="#f0f7fa", dim="#7f9fa8", g="#00e060", a="#ffb000",
                    r="#ff5840", c="#00d8f0", title="#00d8f0", rad=3, div="#1b3842", wall="#00d8f0")
    if mode == "env":
        return dict(border="rgba(191,233,245,0.45)", box="rgba(12,35,54,0.34)", ink="#e4f7fc", dim="#a9dcef",
                    g="#7ef0b0", a="#ffd078", r="#ff9884", c="#d6f4fb", title="#d6f4fb", rad=10,
                    div="rgba(191,233,245,0.40)", wall="#d6f4fb")
    return dict(border="rgba(197,203,238,0.42)", box="rgba(18,28,96,0.36)", ink="#eef1fc", dim="#b3bce4",
                g="#7ef0c0", a="#ffd080", r="#ff9e8a", c="#c2d4ff", title="#e2e6f6", rad=10,
                div="rgba(197,203,238,0.38)", wall="#e2e6f6")


def _panel(x, y, w, h, th, title, right="", right_col=None, dash="", stage: int = 4):
    out = [R(x, y, w, h, th["box"], th["border"], 1.5, th["rad"], dash)]
    if stage >= 3:
        if title:
            out.append(T(x + 16, y + 24, title, 16, th["title"], "Aldrich", ls=2))
        if right:
            out.append(T(x + w - 16, y + 24, right, 13, right_col or th["dim"], weight="700", anchor="end"))
    return "".join(out)


def _master_status() -> tuple[bool, str]:
    online = D.get("mstr_t_live") is not None
    return online, ("MASTER AQM ONLINE" if online else "MASTER AQM OFFLINE")


def _hb() -> tuple[bool, int]:
    return bool(D["trelay_hb_ok"]), int(D["trelay_hb_min"])


def garage_svg(x, y, w, h, mode, style, th, stage: int = 4) -> str:
    """Detached garage card. In perimeter mode it carries the BD and DW cameras."""
    out = [R(x, y, w, h, th["box"], th["border"], 1.5, th["rad"], "7 5")]
    cx = x + w / 2
    out.append(T(cx if mode == "env" else x + 14, y + 24, "DETACHED GARAGE", 14, th["c"], "Aldrich", anchor="middle" if mode == "env" else "start", ls=2))
    if stage < 3:
        if mode == "pwr":
            gw_, gh_ = 84, 58
            gx, gy = x + w - gw_ - 22, y + 46
            out.append(R(gx, gy, gw_, gh_, "rgba(255,255,255,0.02)", th["wall"], 2))
        return "".join(out)
    if mode == "env":
        out.append(T(cx, y + 72, f"{F(D['gar_t'], '.1f')}°", 38, "#48b8ff" if style == "767" else th["ink"], weight="700", anchor="middle"))
        out.append(T(cx, y + 108, f"{F(D['gar_rh'], '.0f')}% RH · CH 4", 14, th["dim"], anchor="middle"))
        return "".join(out)

    # Perimeter: small garage outline with the two garage-mounted cameras.
    # Pixel coordinates here, so the wedge is drawn directly (cam_wedge is in feet).
    def px_wedge(cx, cy, ang, rad, spread, stroke, fill, avail=True):
        a1 = math.radians(ang - spread / 2)
        a2 = math.radians(ang + spread / 2)
        x1, y1 = cx + rad * math.cos(a1), cy + rad * math.sin(a1)
        x2, y2 = cx + rad * math.cos(a2), cy + rad * math.sin(a2)
        dash = "" if avail else ' stroke-dasharray="6 4"'
        return (f'<path d="M {cx:.1f} {cy:.1f} L {x1:.1f} {y1:.1f} A {rad:.1f} {rad:.1f} 0 0 1 {x2:.1f} {y2:.1f} Z" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.4"{dash}/>'
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="5" fill="{stroke}"/>')

    fov_stroke = "#00d8f0" if style == "767" else "#c2d4ff"
    fov_fill = "rgba(0,216,240,0.16)" if style == "767" else "rgba(180,205,255,0.20)"
    # Garage outline sits right of centre so the BD cone off the west wall and the
    # south-pointing DW cone have room. East = right, south = down.
    gw_, gh_ = 84, 58
    gx, gy = x + w - gw_ - 22, y + 46
    out.append(R(gx, gy, gw_, gh_, "rgba(255,255,255,0.02)", th["wall"], 2))
    out.append(T(gx + gw_ / 2, gy + gh_ / 2, "GARAGE", 10, th["dim"], "Aldrich", anchor="middle", ls=1))
    ok_bd = D["cam_ok"].get("back_deck", False)
    ok_dw = D["cam_ok"].get("driveway", False)
    bd_c = fov_stroke if ok_bd else th["r"]
    dw_c = fov_stroke if ok_dw else th["r"]
    # BD: west wall of the garage near the NW (back) corner, pointing SSW toward the
    # house / back deck (Justin, Dec 24, 2026: mounted on the west side towards the
    # north corner, pointed mostly south but could go west a little).
    bdx, bdy = gx - 2, gy + gh_ * 0.25
    # 70 deg FOV centred on 110 deg (SSW); the east edge runs straight down the west
    # wall line so the cone never spills into the garage box.
    bd_rad = 50
    bd_fill = fov_fill if ok_bd else "rgba(255,80,60,0.10)"
    bd_dash = "" if ok_bd else ' stroke-dasharray="6 4"'
    bd_ex = bdx + bd_rad * math.cos(math.radians(145))
    bd_ey = bdy + bd_rad * math.sin(math.radians(145))
    out.append(f'<path d="M {bdx:.1f} {bdy:.1f} L {gx:.1f} {bdy + bd_rad:.1f} '
               f'A {bd_rad:.1f} {bd_rad:.1f} 0 0 1 {bd_ex:.1f} {bd_ey:.1f} Z" '
               f'fill="{bd_fill}" stroke="{bd_c}" stroke-width="1.4"{bd_dash}/>'
               f'<circle cx="{bdx:.1f}" cy="{bdy:.1f}" r="5" fill="{bd_c}"/>')
    out.append(T(bdx - 9, bdy - 8, "BD", 12, bd_c, weight="700", anchor="end"))
    # DW: centred on the south wall of the garage, pointing south down the driveway.
    dwx, dwy = gx + gw_ * 0.5, gy + gh_ + 2
    out.append(px_wedge(dwx, dwy, 90, 46, 70, dw_c, fov_fill if ok_dw else "rgba(255,80,60,0.10)", ok_dw))
    out.append(T(dwx, dwy + 62, "DW", 12, dw_c, weight="700", anchor="middle"))
    out.append(T(x + 14, y + h - 40, "BD", 12, bd_c, weight="700"))
    out.append(T(x + 36, y + h - 40, "NW CORNER → SSW / DECK", 10.5, th["dim"]))
    out.append(T(x + 14, y + h - 22, "DW", 12, dw_c, weight="700"))
    out.append(T(x + 36, y + h - 22, "→ SOUTH DOWN DRIVEWAY", 10.5, th["dim"]))
    out.append(T(x + w - 12, y + h - 22, f"{F(D['pwr_gar'], '.0f')} W", 13, th["g"], weight="700", anchor="end"))
    return "".join(out)


def _missing(v) -> bool:
    return v is None or isinstance(v, _NA)


def outdoor_temp_color(t, style: str) -> str:
    """Outdoor temperature lettering: freezing -> cold -> mild -> warm -> hot."""
    if _missing(t):
        return "#6c8d96" if style == "767" else "#b3bce4"
    t = float(t)
    if style == "767":
        if t <= 32: return "#8ff4ff"
        if t < 50: return "#48b8ff"
        if t < 75: return "#00e060"
        if t < 85: return "#ffb000"
        return "#ff5840"
    if t <= 32: return "#c4fbff"
    if t < 50: return "#b9e3ff"
    if t < 75: return "#86f5b8"
    if t < 85: return "#ffd27a"
    return "#ff9c86"


def outdoor_rh_color(rh, style: str) -> str:
    """Outdoor humidity lettering: dry -> comfortable -> sticky -> very humid."""
    if _missing(rh):
        return "#6c8d96" if style == "767" else "#b3bce4"
    rh = float(rh)
    if style == "767":
        if rh < 30: return "#ffd266"
        if rh <= 60: return "#00e060"
        if rh < 80: return "#ffb000"
        return "#ff7040"
    if rh < 30: return "#ffe08a"
    if rh <= 60: return "#86f5b8"
    if rh < 80: return "#ffd27a"
    return "#ff9c6e"


def outdoor_card(x, y, w, h, style, th, stage: int = 4) -> str:
    """Prominent OUTDOOR temp + humidity card under the detached garage on H3 / HS 03.

    Stage 2 (framing): card outline + title. Stage 3+: big color-coded readings.
    """
    out = [R(x, y, w, h, th["box"], th["border"], 1.5, th["rad"], "7 5")]
    cx = x + w / 2
    if stage >= 2:
        out.append(T(cx, y + 24, "OUTDOOR", 14, th["c"], "Aldrich", anchor="middle", ls=2))
    if stage < 3:
        return "".join(out)
    lx, rx = x + w * 0.27, x + w * 0.73
    t, rh = D.get("out_temp"), D.get("out_hum")
    out.append(T(lx, y + 46, "TEMP", 11, th["dim"], "Aldrich", anchor="middle", ls=1.2))
    out.append(T(rx, y + 46, "HUMIDITY", 11, th["dim"], "Aldrich", anchor="middle", ls=1.2))
    out.append(T(lx, y + 92, f"{F(t, '.0f')}°", 46, outdoor_temp_color(t, style), weight="700", anchor="middle"))
    out.append(T(rx, y + 92, f"{F(rh, '.0f')}%", 46, outdoor_rh_color(rh, style), weight="700", anchor="middle"))
    out.append(L(x + w / 2, y + 40, x + w / 2, y + 96, th["border"], 1, 0.8))
    cond = str(D.get("out_cond") or "--")
    if len(cond) > 16:
        cond = cond[:15] + "…"
    out.append(T(cx, y + 122, cond, 13, th["ink"], anchor="middle", ls=1))
    out.append(T(cx, y + 144, f"DEW {F(D.get('out_dew'), '.0f')}° · WIND {F(D.get('out_wind'), '.0f')} mph", 11.5, th["dim"], anchor="middle"))
    return "".join(out)


def rail_env(x, y, w, style, th, stage: int = 4) -> str:
    out = []
    hb_ok, hb_min = _hb()
    if stage < 3:
        # Stage 2: empty schematic side-panel frames
        for ph in (176, 160, 150):
            out.append(_panel(x, y, w, ph, th, "", stage=stage))
            y += ph + 12
        return "".join(out)
    # T-relay probes
    ph = 176
    out.append(_panel(x, y, w, ph, th, "HVAC · T-RELAY PROBES", "HB OK" if hb_ok else f"HB STALE {hb_min}m",
                      th["g"] if hb_ok else th["a"], stage=stage))
    bw = (w - 32 - 2 * 30) / 3
    by = y + 44
    bh = 78
    boxes = [
        ("RETURN AIR", f"{F(D['ret_air'], '.1f')}°", th["c"], th["border"], ""),
        ("BLOWER", "RUN" if D["blower_on"] else "OFF", th["g"] if D["blower_on"] else th["dim"],
         th["g"] if D["blower_on"] else th["dim"], "HEAT" if D["furnace_on"] else "IDLE"),
        ("SUPPLY", f"{F(D['sup_plenum'], '.1f')}°", th["c"], th["border"], ""),
    ]
    for i, (lab, val_, col, stroke, sub) in enumerate(boxes):
        bx = x + 16 + i * (bw + 30)
        out.append(R(bx, by, bw, bh, "none", stroke, 1.2, 5))
        bcx = bx + bw / 2
        out.append(T(bcx, by + 17, lab, 11, th["dim"], "Aldrich", anchor="middle", ls=1.2))
        out.append(T(bcx, by + 45, val_, 24 if i != 1 else 18, col, weight="700", anchor="middle"))
        if sub:
            out.append(T(bcx, by + 66, sub, 11, th["dim"], anchor="middle"))
        if i < 2:
            out.append(T(bx + bw + 15, by + bh / 2, "→", 18, th["dim"], anchor="middle"))
    fy = y + ph - 22
    out.append(L(x + 16, fy - 16, x + w - 16, fy - 16, th["border"], 1))
    out.append(T(x + 16, fy, "ΔT", 13, th["ink"]))
    out.append(T(x + 40, fy, f"{F(D['sup_ret_delta'], '+.2f')}°F", 13, th["g"], weight="700"))
    out.append(T(x + w / 2 - 40, fy, "FLUE", 13, th["ink"]))
    out.append(T(x + w / 2 - 2, fy, f"{F(D['flue'], '.1f')}°F", 13, th["ink"], weight="700"))
    out.append(T(x + w - 70, fy, "W/K1", 13, th["ink"]))
    out.append(T(x + w - 16, fy, "ON" if D["k1_w"] else "OFF", 13, th["a"] if D["k1_w"] else th["dim"], weight="700", anchor="end"))
    y += ph + 12

    # envelope
    ph = 160
    advice = D["hum_advice"]
    out.append(_panel(x, y, w, ph, th, "ENVELOPE & DEW POINT", advice, th["a"] if "HUMID" in advice else th["g"]))
    cols = [("HOUSE AVG", f"{F(D['house_temp'], '.1f')}°", th["ink"], ""),
            ("HOUSE RH", f"{F(D['house_rh'], '.0f')}%", th["ink"], ""),
            ("DEW PT", f"{F(D['house_dew'], '.1f')}°", th["c"], f"TGT {F(D['house_dew_tgt'], '.0f')}°")]
    for i, (lab, v, col, sub) in enumerate(cols):
        ccx = x + w * (i + 0.5) / 3
        out.append(T(ccx, y + 56, lab, 11, th["dim"], "Aldrich", anchor="middle", ls=1.2))
        out.append(T(ccx, y + 84, v, 26, col, weight="700", anchor="middle"))
        if sub:
            out.append(T(ccx, y + 108, sub, 11, th["dim"], anchor="middle"))
    fy = y + ph - 20
    out.append(L(x + 16, fy - 15, x + w - 16, fy - 15, th["border"], 1))
    out.append(T(x + 16, fy, f"BSMT ΔDP {F(D['bsmt_dew_delta'], '+.1f')}°", 13, th["dim"]))
    out.append(T(x + w / 2, fy, f"OUT {F(D['out_temp'], '.0f')}° · {F(D['out_hum'], '.0f')}%", 13, th["dim"], anchor="middle"))
    out.append(T(x + w - 16, fy, f"{F(D['out_wind'], '.0f')} mph", 13, th["dim"], anchor="end"))
    y += ph + 12

    # air quality
    ph = 150
    out.append(_panel(x, y, w, ph, th, "AIR QUALITY · PM2.5 / CO2"))
    online = D.get("mstr_t_live") is not None
    cols = [("OFFICE PM2.5", F(D["office_pm"], ".0f"), "µg/m³"),
            ("LIVING PM2.5", F(D["lr_pm"], ".0f"), "µg/m³"),
            ("MASTER PM2.5", F(D["mstr_pm"], ".0f"), "µg/m³"),
            ("MASTER CO2", F(D["mstr_co2"], ".0f") if online else "--", "ppm")]
    for i, (lab, v, unit) in enumerate(cols):
        ccx = x + 16 + (w - 32) * i / 4
        out.append(T(ccx, y + 56, lab, 11, th["dim"], "Aldrich", ls=1))
        out.append(T(ccx, y + 84, v, 24, th["g"] if v != "--" else th["dim"], weight="700"))
        out.append(T(ccx + 50, y + 88, unit, 11, th["dim"]))
    note_col = th["g"] if online else th["a"]
    out.append(T(x + 16, y + 116, ("MASTER AQM ONLINE" if online else "MASTER AQM OFFLINE (showing last good temp)")
                 + f"  ·  CORE 600S {D['core_aq']}", 12, note_col))
    out.append(T(x + 16, y + 136, "UNINSTRUMENTED: NE BED · LAB · STORAGE · 1F BATH", 12, th["dim"]))
    y += ph + 10

    # legend
    if style == "767":
        stops = [("#48b8ff", "≤69°"), ("#00e060", "70–71°"), ("#ffd266", "72°"), ("#ffb000", "73°+"), ("#ff5840", "80°+")]
    else:
        stops = [("rgba(70,136,220,0.65)", "≤69°"), ("rgba(120,214,235,0.55)", "70–71°"),
                 ("rgba(248,200,118,0.55)", "72°"), ("rgba(255,172,92,0.65)", "73°+"), ("rgba(255,120,75,0.75)", "80°+")]
    lx = x + 6
    for col, lab in stops:
        out.append(R(lx, y + 4, 16, 11, col, th["border"] if style != "767" else "none", 1))
        out.append(T(lx + 22, y + 10, lab, 12, th["dim"]))
        lx += 22 + 9 * len(lab) + 26
    return "".join(out)


def rail_pwr(x, y, w, style, th, stage: int = 4) -> str:
    out = []
    loads = [
        ("HVAC (A5)", D["pwr_hvac"], th["r"]),
        ("OFFICE (B2+B6)", D["pwr_office_total"], th["a"]),
        ("LAB & NET (A3)", D["pwr_lab"], th["g"]),
        ("GARAGE SUB", D["pwr_gar"], th["g"]),
        ("BSMT LTG (A2)", D["pwr_bsmt_ltg"], th["c"]),
        ("SE GUEST (C3)", D["pwr_se"], th["c"]),
        ("ATTIC SUB", D["pwr_attic"], th["c"]),
        ("LAUNDRY (C5)", D["pwr_laundry"], th["c"]),
    ]
    ph = 64 + 24 * len(loads)
    if stage < 3:
        # Stage 2: empty schematic side-panel frames
        out.append(_panel(x, y, w, ph, th, "", stage=stage))
        y += ph + 12
        out.append(_panel(x, y, w, 128, th, "", stage=stage))
        y += 128 + 12
        cams = D["cams"]
        nrow = (len(cams) + 2) // 3
        out.append(_panel(x, y, w, 50 + 30 * nrow, th, "", stage=stage))
        return "".join(out)
    out.append(_panel(x, y, w, ph, th, "ELECTRICAL LOAD", f"{F(D['pwr_total'], ',.0f')} W", th["a"], stage=stage))
    out.append(T(x + 16, y + 48, f"A1: {F(D['pwr_a1'], ',.0f')}W", 12, th["dim"]))
    out.append(T(x + w / 2, y + 48, f"B1: {F(D['pwr_b1'], ',.0f')}W", 12, th["dim"], anchor="middle"))
    out.append(T(x + w - 16, y + 48, f"BSMT SUB: {F(D['pwr_bsmt_sub'], ',.0f')}W", 12, th["dim"], anchor="end"))
    out.append(L(x + 16, y + 60, x + w - 16, y + 60, th["border"], 1))
    max_w = max([abs(NZ(v)) for _, v, _ in loads] + [1.0])
    bar_bg = "#132229" if style == "767" else "rgba(255,255,255,0.10)"
    for i, (lab, v, col) in enumerate(loads):
        ry = y + 76 + i * 24
        out.append(T(x + 16, ry, lab, 12.5, th["ink"]))
        bx0 = x + 160
        bx1 = x + w - 100
        out.append(R(bx0, ry - 5, bx1 - bx0, 10, bar_bg, rx=2))
        pct = min(1.0, abs(NZ(v)) / max_w)
        bcol = "#48b8ff" if (v is not None and v < 0) else col
        if pct > 0:
            out.append(R(bx0, ry - 5, max(2.0, (bx1 - bx0) * pct), 10, bcol, rx=2))
        out.append(T(x + w - 16, ry, f"{F(v, ',.0f')} W", 12.5, bcol, weight="700", anchor="end"))
    y += ph + 12

    # perimeter & locks
    ph = 128
    home = "/".join([n for n, ok in (("J", D["justin_home"]), ("A", D["ale_home"])) if ok]) or "NONE"
    out.append(_panel(x, y, w, ph, th, "PERIMETER & LOCKS", f"HOME: {home}", th["g"]))
    wins = [D["win_off_open"], D["win_kit_open"], D["win_lr_f_open"], D["win_lr_b_open"], D["win_din_b_open"]]
    n_open = sum(1 for v in wins if v)
    rows = [
        ("FRONT LK", D["lock_front"], th["g"] if D["lock_front"] == "LOCKED" else th["r"],
         "KITCHEN LK", D["lock_kit"], th["g"] if D["lock_kit"] == "LOCKED" else th["r"]),
        ("SUN DR", "OPEN" if D["door_sun_open"] else "CLOSED", th["r"] if D["door_sun_open"] else th["g"],
         "5 WINDOWS", f"{n_open} OPEN" if n_open else "ALL CLSD", th["r"] if n_open else th["g"]),
        ("SMOKE / CO", "ALERT" if D["smoke_co_alert"] else "CLEAR", th["r"] if D["smoke_co_alert"] else th["g"],
         "MOTION", "ACTIVE" if (D["mot_lr"] or D["mot_ale"]) else "CLEAR", th["a"] if (D["mot_lr"] or D["mot_ale"]) else th["dim"]),
    ]
    for i, (l1, v1, c1, l2, v2, c2) in enumerate(rows):
        ry = y + 54 + i * 24
        out.append(T(x + 16, ry, l1, 12.5, th["dim"]))
        out.append(T(x + w / 2 - 20, ry, v1, 12.5, c1, weight="700", anchor="end"))
        out.append(T(x + w / 2 + 16, ry, l2, 12.5, th["dim"]))
        out.append(T(x + w - 16, ry, v2, 12.5, c2, weight="700", anchor="end"))
    y += ph + 12

    # cameras roster
    cams = D["cams"]
    nrow = (len(cams) + 2) // 3
    ph = 50 + 30 * nrow
    n_ok = sum(1 for _, st in cams if st in ("recording", "streaming"))
    out.append(_panel(x, y, w, ph, th, "PROTECT CAMERAS", f"{n_ok}/{len(cams)} OK", th["g"] if n_ok == len(cams) else th["a"]))
    cw = (w - 32 - 12) / 3
    for i, (name, st) in enumerate(cams):
        ok = st in ("recording", "streaming")
        lbl = "REC" if st == "recording" else ("LIVE" if st == "streaming" else "ERR")
        cxx = x + 16 + (i % 3) * (cw + 6)
        cyy = y + 46 + (i // 3) * 30
        out.append(R(cxx, cyy, cw, 24, "none", th["border"], 1, 4))
        out.append(T(cxx + 8, cyy + 12, name, 11.5, th["ink"]))
        out.append(T(cxx + cw - 8, cyy + 12, lbl, 11.5, th["g"] if ok else th["r"], weight="700", anchor="end"))
    return "".join(out)


def build_svg(mode: str, style: str, stage: int = 4) -> str:
    th = _theme(mode, style)
    p: list[str] = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">']
    if style == "767":
        p.append(R(0, 0, W, H, "#000000"))
        top, bot = 78, 44
        # header
        pid = "H3" if mode == "env" else "H4"
        title = "ENVIRONMENTAL & THERMAL SYNOPTIC" if mode == "env" else "ELECTRICAL & PERIMETER SYNOPTIC"
        p.append(R(34, 22, 92, 36, "#00d8f0", rx=3))
        p.append(T(80, 41, pid, 21, "#000000", "Aldrich", anchor="middle", ls=3))
        p.append(T(144, 41, title, 31, "#f0f7fa", "Aldrich", ls=5))
        p.append(T(W - 34, 30, TS_SHORT, 19, "#00d8f0", anchor="end", ls=1.5))
        p.append(T(W - 34, 56, f"GAIA GARDENS · OUT {F(D['out_temp'], '.0f')}°F · {D['out_cond']}", 13, "#6c8d96", anchor="end", ls=1.5))
        p.append(L(0, top, W, top, "#1b3842", 2))
        p.append(L(0, H - bot, W, H - bot, "#1b3842", 2))
        hb_ok, hb_min = _hb()
        online, mtxt = _master_status()
        fx = 34
        fy = H - bot / 2
        for txt_, col in (("● HA LIVE", "#00e060"),
                          ("● T-RELAY OK" if hb_ok else f"● T-RELAY HB {hb_min}m", "#00e060" if hb_ok else "#ffb000"),
                          ("● " + mtxt, "#00e060" if online else "#ffb000")):
            p.append(T(fx, fy, txt_, 14, col, ls=1))
            fx += 11 * len(txt_) + 30
        p.append(T(W - 34, fy, f"767 EFIS SYNOPTIC · CUBICASA SCALED · {TS_STR}", 13, "#6c8d96", anchor="end", ls=1))
    else:
        top, bot = 132, 42
        if mode == "env":
            c0, c1 = "#4aa3d0", "#25597a"
            line_c, dim = "rgba(191,233,245,0.40)", "#a9dcef"
            plate_bg, plate_fg, ink = "#e3f2f7", "#2a5f7c", "#d6f4fb"
            cap, plate_txt, big = "GAIA GARDENS  ·  ENVIRONMENTAL DECK PLAN", "HS 03", "LIFE SUPPORT"
        else:
            c0, c1 = "#2438ad", "#172a86"
            line_c, dim = "rgba(197,203,238,0.38)", "#b3bce4"
            plate_bg, plate_fg, ink = "#e4e7f4", "#1d2f86", "#e2e6f6"
            cap, plate_txt, big = "GAIA GARDENS  ·  POWER & PERIMETER DECK PLAN", "HS 04", "POWER & SEC"
        p.append('<defs><radialGradient id="bg" cx="50%" cy="46%" r="66%">'
                 f'<stop offset="0" stop-color="{c0}"/><stop offset="1" stop-color="{c1}"/></radialGradient></defs>')
        p.append(R(0, 0, W, H, "url(#bg)"))
        p.append(T(42, 40, f"OUT {F(D['out_temp'], '.1f')} F", 19, dim, ls=2))
        p.append(T(42, 66, f"SRC KMGC · {D['out_cond']}", 14, dim, ls=2, opacity=0.8))
        p.append(T(W - 42, 40, TS_SHORT, 19, dim, anchor="end", ls=2))
        p.append(T(W - 42, 66, f"TOTAL {F(D['pwr_total'], ',.0f')} W", 14, dim, anchor="end", ls=2, opacity=0.8))
        p.append(T(W / 2, 36, cap, 15, dim, "Aldrich", anchor="middle", ls=6))
        # plate + big title centered as a group
        pw = 34 + 15 * len(plate_txt)
        bw_ = 30 * len(big) + 16 * len(big)
        total = pw + 22 + bw_
        px = W / 2 - total / 2
        p.append(R(px, 62, pw, 40, plate_bg, rx=7))
        p.append(T(px + pw / 2, 83, plate_txt, 22, plate_fg, "Aldrich", anchor="middle", ls=4))
        p.append(T(px + pw + 22, 84, big, 48, ink, "Aldrich", ls=16))
        p.append(L(0, top, W, top, line_c, 1))
        p.append(L(0, H - bot, W, H - bot, line_c, 1))
        hb_ok, hb_min = _hb()
        online, mtxt = _master_status()
        fy = H - bot / 2
        p.append(T(42, fy, f"HA OK   ·   T-RELAY {'OK' if hb_ok else f'STALE {hb_min}M'}   ·   {mtxt}", 13, dim, ls=2))
        p.append(T(W - 42, fy, "USS DISCOVERY THEME · CUBICASA DECK PLAN · LIVE", 13, dim, anchor="end", ls=2))

    if stage >= 2:
        main_h = H - top - bot
            # column geometry (matches concept grid: 28px side padding, 585 / 605 / rest, 20px gaps)
        c1x, c1w = 28, 585
        c2x, c2w = c1x + c1w + 20, 605
        c3x = c2x + c2w + 20
        c3w = W - 28 - c3x
        my0 = top + 18
        mh = main_h - 32

        # COL 1: main floor
        p.append(nested(c1x, my0, c1w - 14, mh, "-6.5 -10.0 50.0 67.5", build_main_floor(mode, style, stage=stage)))
        comp_col = "#00d8f0" if style == "767" else th["ink"]
        comp_dim = "#6c8d96" if style == "767" else th["dim"]
        p.append(f'<g transform="translate({c1x + 46},{top + main_h - 60})">{compass_svg(0, 4, comp_col, comp_dim)}</g>')
        p.append(L(c1x + c1w, top + 18, c1x + c1w, top + main_h - 14, th["div"], 1))

        # COL 2: upstairs + basement
        gap = 10
        inner_h = mh - gap - 1
        up_h = inner_h * 0.51
        bs_h = inner_h * 0.48
        p.append(nested(c2x, my0, c2w - 16, up_h, "-4.2 -4.8 44.5 34.5", build_upstairs_floor(mode, style, stage=stage)))
        div_y = my0 + up_h + gap / 2
        p.append(L(c2x, div_y, c2x + c2w - 16, div_y, th["div"], 1, 0.7))
        p.append(nested(c2x, my0 + up_h + gap, c2w - 16, bs_h + inner_h * 0.01, "-2.0 -6.4 41.2 33.4", build_basement_floor(mode, style, stage=stage)))
        p.append(L(c2x + c2w, top + 18, c2x + c2w, top + main_h - 14, th["div"], 1))

        # COL 3: attic + garage + rail
        att_w, att_h = 390, 310
        p.append(nested(c3x, my0 - 6, att_w, att_h, "-2.2 -6.5 30.8 29.0", build_attic_floor(mode, style, stage=stage)))
        gw = c3w - att_w - 14
        gh = 250 if mode == "pwr" else 185
        garage_x = c3x + att_w + 14
        garage_y = my0 + (att_h - gh) / 2 - 6
        if mode == "pwr":
            # leave room to the right/below the garage outline for the camera cones
            p.append(garage_svg(garage_x, garage_y, gw, gh, mode, style, th, stage=stage))
        else:
            # H3 / HS 03: tighter garage on top, prominent OUTDOOR card beneath it,
            # both stacked to the right of the attic and ending above the rail.
            gw2 = min(gw, 230)
            gx2 = garage_x + (gw - gw2) / 2
            stack_top = my0 - 2
            stack_bot = my0 + att_h + 8 - 10
            ogap = 10
            gar_h = 128
            out_h = stack_bot - stack_top - gar_h - ogap
            p.append(garage_svg(gx2, stack_top, gw2, gar_h, mode, style, th, stage=stage))
            p.append(outdoor_card(gx2, stack_top + gar_h + ogap, gw2, out_h, style, th, stage=stage))

        rail_y = my0 + att_h + 8
        if mode == "env":
            p.append(rail_env(c3x, rail_y, c3w, style, th, stage=stage))
        else:
            p.append(rail_pwr(c3x, rail_y, c3w, style, th, stage=stage))


    if style == "hal":
        p.append('<g opacity="0.05">' + "".join(
            R(0, yy, W, 1, "#000000") for yy in range(0, H, 4)) + "</g>")
    p.append("</svg>")
    return "".join(p)


# =========================================================================
# Rendering + caches
# =========================================================================
_LOCK = threading.Lock()
_IMG_CACHE: dict[tuple[str, str], tuple[str, Any, float]] = {}
_Z_CACHE: dict[tuple[str, str], tuple[str, bytes]] = {}
_PNG_CACHE: dict[tuple[str, str], tuple[str, bytes]] = {}
_STAGE_PNG_CACHE: dict[tuple[str, str, int], tuple[str, bytes]] = {}
MIN_RENDER_INTERVAL_S = 4.0


def style_for(party: bool) -> str:
    return "hal" if party else "767"


def render_image(page_id: str, store: Any, party: bool, tz_name: str = "America/Chicago"):
    """Return a 1920x1080 RGB PIL image for h3/h4 in the requested style."""
    import cairosvg
    from PIL import Image

    page_id = canonical_floorplan_id(page_id)
    mode = FLOORPLAN_PAGES[page_id]
    style = style_for(party)
    key = (page_id, style)
    with _LOCK:
        refresh_data(store, tz_name)
        svg = build_svg(mode, style)
        sig = hashlib.md5(svg.encode("utf-8")).hexdigest()
        hit = _IMG_CACHE.get(key)
        now = time.monotonic()
        if hit is not None and (hit[0] == sig or now - hit[2] < MIN_RENDER_INTERVAL_S):
            return hit[1]
        png = cairosvg.svg2png(bytestring=svg.encode("utf-8"), output_width=W, output_height=H)
        img = Image.open(io.BytesIO(png)).convert("RGB")
        img.load()
        _IMG_CACHE[key] = (sig, img, now)
        return img


def _rgb565_zlib(img) -> bytes:
    import numpy as np
    a = np.asarray(img, dtype=np.uint16)
    rgb565 = ((a[:, :, 0] & 0xF8) << 8) | ((a[:, :, 1] & 0xFC) << 3) | (a[:, :, 2] >> 3)
    return zlib.compress(rgb565.astype("<u2").tobytes(), 3)


def render_zlib(page_id: str, store: Any, party: bool, tz_name: str = "America/Chicago") -> tuple[bytes, str]:
    img = render_image(page_id, store, party, tz_name)
    page_id = canonical_floorplan_id(page_id)
    key = (page_id, style_for(party))
    sig = _IMG_CACHE[key][0]
    hit = _Z_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1], sig[:10]
    z = _rgb565_zlib(img)
    _Z_CACHE[key] = (sig, z)
    return z, sig[:10]


def render_png(page_id: str, store: Any, party: bool, tz_name: str = "America/Chicago") -> tuple[bytes, str]:
    img = render_image(page_id, store, party, tz_name)
    page_id = canonical_floorplan_id(page_id)
    key = (page_id, style_for(party))
    sig = _IMG_CACHE[key][0]
    hit = _PNG_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1], sig[:10]
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    _PNG_CACHE[key] = (sig, buf.getvalue())
    return buf.getvalue(), sig[:10]


HAL_STAGE_TIMINGS = (
    (1, 0, 220, "HEADERS"),
    (2, 450, 340, "FRAMING"),
    (3, 1350, 340, "TELEMETRY"),
    (4, 2250, 520, "COLORING"),
)


def hal_stage_meta(page_id: str) -> list[dict]:
    pid = canonical_floorplan_id(page_id)
    last_label = "THERMAL" if pid == "h3" else "LOADS"
    return [
        {"stage": s, "t0": t0, "fade": fade, "label": (last_label if s == 4 else lbl)}
        for s, t0, fade, lbl in HAL_STAGE_TIMINGS
    ]


def render_png_stage(page_id: str, store: Any, party: bool, stage: int = 4,
                     tz_name: str = "America/Chicago") -> tuple[bytes, str]:
    '''Render one stage (1=headers, 2=framing, 3=telemetry, 4=full colored) as compressed PNG bytes.

    Only compressed PNG bytes are cached for stages 1-3 (~1.4 MB total max across h3/h4)
    to keep RSS well under MemoryMax=512M. Stage 4 shares _PNG_CACHE with render_png.
    '''
    import cairosvg
    st = max(1, min(4, int(stage)))
    if st == 4:
        return render_png(page_id, store, party, tz_name)
    page_id = canonical_floorplan_id(page_id)
    mode = FLOORPLAN_PAGES[page_id]
    style = style_for(party)
    # Ensure Stage 4 data snapshot + sig are fresh first so all 4 stages match exactly.
    _, h = render_png(page_id, store, party, tz_name)
    sig = _IMG_CACHE[(page_id, style)][0]
    ckey = (page_id, style, st)
    with _LOCK:
        hit = _STAGE_PNG_CACHE.get(ckey)
        if hit is not None and hit[0] == sig:
            return hit[1], h
        svg = build_svg(mode, style, stage=st)
        png = cairosvg.svg2png(bytestring=svg.encode("utf-8"), output_width=W, output_height=H)
        _STAGE_PNG_CACHE[ckey] = (sig, png)
        return png, h


def hal_reveals(style: str) -> list[dict]:
    """Reveal descriptors for the floorplan image pages.

    HAL look (Party Mode / Mac screensavers): the classic slow HAL 9000 computer
    print-in, about 2.9 s in total: the header prints left to right, then the deck
    plans are drawn in staggered horizontal bands top to bottom, then the footer.
    The Pi client (mfd_hal.c), the Mac screensaver (HAL9000View.swift) and the HTML
    screensaver all restart the reveal only when a bay/screen switches to a different
    page, so periodic in-place data refreshes of the same floorplan update the frame
    without replaying the reveal (no flicker).

    767 look: unchanged single instant full-frame reveal.
    """
    if style != "hal":
        return [{"x": 0, "y": 0, "w": W, "h": H, "t0": 0, "dur": 0, "dir": 0}]
    top, bot = 132, 42
    revs: list[dict] = [{"x": 0, "y": 0, "w": W, "h": top, "t0": 0, "dur": 320, "dir": 1}]
    bands = 8
    body_h = H - bot - top
    for i in range(bands):
        y0 = top + (body_h * i) // bands
        y1 = top + (body_h * (i + 1)) // bands
        # alternate sweep direction for the computer-drawing look
        revs.append({"x": 0, "y": y0, "w": W, "h": y1 - y0, "t0": 300 + i * 260,
                     "dur": 520, "dir": 1})
    # last band ends at 300 + 7*260 + 520 = 2640 ms
    revs.append({"x": 0, "y": H - bot, "w": W, "h": bot, "t0": 2640, "dur": 260, "dir": 1})
    return revs


def image_widget(page_id: str, client_id: str, store: Any, party: bool, tz_name: str = "America/Chicago") -> dict:
    """hal_page widget the Pi client (0.4.x) fetches and draws as a full-screen image."""
    _, h = render_zlib(page_id, store, party, tz_name)
    style = style_for(party)
    page_id = canonical_floorplan_id(page_id)
    w: dict = {
        "id": "hal",
        "type": "hal_page",
        "bg_url": "/hal/bg/black" if style == "767" else f"/hal/bg/{'teal' if page_id == 'h3' else 'royal'}",
        "fg_url": f"/hal/fg/{client_id}/{page_id}?h={h}&s={style}",
        "reveals": hal_reveals(style),
        "blinks": [],
        "floorplan": True,
        "style": style,
        "png_url": f"/viewer/floorplan/{page_id}.png?s={style}&h={h}",
    }
    if style == "hal":
        w["stages"] = [
            {
                "stage": s["stage"],
                "t0": s["t0"],
                "fade": s["fade"],
                "label": s["label"],
                "url": f"/viewer/floorplan/{page_id}.png?s=hal&stage={s['stage']}&h={h}",
            }
            for s in hal_stage_meta(page_id)
        ]
    return w


def page_title(page_id: str, party: bool) -> str:
    if party:
        return "Life Support" if canonical_floorplan_id(page_id) == "h3" else "Power & Security"
    return "Floorplan Environment" if canonical_floorplan_id(page_id) == "h3" else "Floorplan Electrical & Perimeter"
