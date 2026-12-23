from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote

import aiohttp

log = logging.getLogger("mfd.ha")

# Entities watched by mfd-server (read-only).
WATCHED_ENTITIES: frozenset[str] = frozenset({
    # Floorplan pages fp1/fp2 (Dec 23, 2026)
    "binary_sensor.ales_office_presence",
    "binary_sensor.back_deck_co_alarm_detected",
    "binary_sensor.back_deck_smoke_alarm_detected",
    "binary_sensor.dining_room_dining_room_window_back",
    "binary_sensor.driveway_co_alarm_detected",
    "binary_sensor.driveway_smoke_alarm_detected",
    "binary_sensor.hvac_t_relay_ha_heartbeat_ok",
    "binary_sensor.hvac_t_relay_hardware_fan_kill_smoke_co_relay",
    "binary_sensor.hvac_t_relay_k1_w_relay",
    "binary_sensor.hvac_t_relay_k2_g_relay",
    "binary_sensor.hvac_t_relay_k4_g_break_relay",
    "binary_sensor.justin_s_office_window",
    "binary_sensor.kitchen_coffee_station_window",
    "binary_sensor.kitchen_door",
    "binary_sensor.living_room_back_window",
    "binary_sensor.living_room_front_window",
    "camera.entryway_2",
    "camera.g6_bullet_high_resolution_channel",
    "camera.g6_bullet_high_resolution_channel_2",
    "camera.kitchen",
    "camera.outside_driveway_high_resolution_channel",
    "camera.outside_forest_2_high_resolution_channel",
    "camera.outside_forest_high_resolution_channel",
    "camera.outside_front_door_high_resolution_channel",
    "camera.outside_west_yard_high_resolution_channel",
    "fan.core_600s_series",
    "input_boolean.hvac_burst_active",
    "input_boolean.hvac_pm25_pause",
    "light.justins_office",
    "light.kitchen",
    "light.living_room",
    "light.master_bedroom",
    "light.sunroom",
    "light.upstairs_hallway",
    "person.alejandra_braun",
    "person.justin_braun",
    "sensor.basement_subpanel_a1_power",
    "sensor.basement_subpanel_a2_power",
    "sensor.basement_subpanel_a3_power",
    "sensor.basement_subpanel_b1_power",
    "sensor.core_600s_series_air_quality",
    "sensor.fireplace_heat_delta",
    "sensor.hvac_basement_house_dewpoint_delta",
    "sensor.hvac_house_dewpoint",
    "sensor.hvac_house_dewpoint_target",
    "sensor.hvac_master_bedroom_dewpoint",
    "sensor.hvac_t_relay_flue",
    "sensor.hvac_t_relay_heartbeat_age",
    "sensor.hvac_t_relay_last_release_reason",
    "sensor.hvac_t_relay_return_air",
    "sensor.hvac_t_relay_supply_minus_return",
    "sensor.hvac_t_relay_supply_plenum",
    "sensor.kitchen_echo_illuminance",
    "sensor.living_room_aqm_temperature",
    "sensor.main_panel_1_a1_power",
    "sensor.main_panel_1_a6_power",
    "sensor.main_panel_1_b1_power",
    "sensor.main_panel_1_b6_power",
    "sensor.main_panel_1_c3_power",
    "sensor.michigan_city_dew_point",
    "sensor.office_illuminance",
    "sensor.sunroom_illuminance",
    "switch.office_floor_lamp",
    "weather.michigan_city",
    # Ale's office (attic)
    "sensor.wn1820b_temperature_3",
    "sensor.wn1820b_humidity_3",
    "sensor.hvac_target_ale_s_office",
    "sensor.wn1820b_dewpoint_3",  # Attic dew point (a1), added Dec 22, 2026
    # House & HVAC
    "sensor.hvac_controller",
    "sensor.hvac_house_temperature",
    "sensor.avg_home_temp",
    "sensor.hvac_house_rh",
    "sensor.hvac_house_max_rh",
    "sensor.hvac_outdoor_temperature",
    "sensor.michigan_city_temperature",
    "sensor.michigan_city_relative_humidity",
    "climate.living_room",
    "binary_sensor.hvac_furnace_heating",
    "binary_sensor.hvac_blower_running",
    "sensor.hvac_furnace_heating_today",
    "sensor.hvac_humidity_advice",
    "switch.office_hvac_fan",
    "binary_sensor.fireplace_living_room_burning",
    "input_boolean.hvac_auto_enabled",
    "input_boolean.hvac_vacation",
    "input_boolean.hvac_manual_override",
    "binary_sensor.ecowitt_data_stale",
    "weather.forecast_home",
    # Room temps & humidity (12 rooms)
    "sensor.wn1820b_temperature_8",
    "sensor.wn1820b_humidity_8",
    "sensor.wn1820b_temperature_7",
    "sensor.wn1820b_humidity_7",
    "sensor.wn1820b_temperature_2",
    "sensor.wn1820b_humidity_2",
    "sensor.wn1820b_indoor_temperature",
    "sensor.wn1820b_indoor_humidity",
    "sensor.wn1820b_temperature_6",
    "sensor.wn1820b_humidity_6",
    "sensor.wn1820b_temperature_1",
    "sensor.wn1820b_humidity_1",
    "sensor.wn1820b_temperature_5",
    "sensor.wn1820b_humidity_5",
    "sensor.wn1820b_temperature_4",
    "sensor.wn1820b_humidity_4",
    "sensor.master_bedroom_aqm_temperature_clean",
    "sensor.master_bedroom_aqm_humidity_clean",
    "sensor.master_bedroom_aqm_co2_clean",
    "sensor.master_bedroom_aqm_temperature",
    "sensor.master_bedroom_aqm_humidity",
    "sensor.master_bedroom_aqm_co2",
    "sensor.core_600s_series_pm2_5",
    "sensor.living_room_temperature",
    "sensor.living_room_humidity",
    "sensor.living_room_aqm_pm25",
    "sensor.office_aqm_temperature",
    "sensor.office_aqm_humidity",
    "sensor.office_aqm_pm25",
    "sensor.hvac_living_room_temperature",
    "sensor.hvac_master_control_temperature",
    # HVAC targets
    "sensor.hvac_target_master",
    "sensor.hvac_target_kitchen",
    "sensor.hvac_target_living_room",
    "sensor.hvac_target_dining",
    "sensor.hvac_target_sw_guest",
    "sensor.hvac_target_justin_s_office",
    # Electrics / Power
    "sensor.total_power_consumption",
    "sensor.basement_subpanel",
    "sensor.garage_subpanel",
    "sensor.attic_subpanel",
    "sensor.hvac_power",
    "sensor.kitchen_power",
    "sensor.living_room_power",
    "sensor.basement_subpanel_b2_power",
    "sensor.main_panel_1_c5_power",
    "sensor.outside_lighting_power",
    # Dining room light circuits (d1 dining aggregate), added Dec 21, 2026
    "sensor.living_room_front_up_power",
    "sensor.living_room_front_down_power",
    "sensor.living_room_back_1_power",
    "sensor.living_room_back_2_power",
    # Security & locks
    "alarm_control_panel.gaia_gardens_alarm",
    "lock.kitchen",
    "binary_sensor.contact_sensor_b9bc_2",
    "binary_sensor.contact_sensor_be8c_2",
    "binary_sensor.contact_sensor_2663_2",
    "binary_sensor.contact_sensor_25b2_2",
    # Indoor motion sensors (d1 motion blocks)
    "binary_sensor.contact_sensor_b9bc",
    "binary_sensor.contact_sensor_be8c",
    "binary_sensor.contact_sensor_2663",
    "binary_sensor.contact_sensor_25b2",
    "binary_sensor.living_room_front_window_motion",
    "binary_sensor.living_room_back_window_motion",
    "binary_sensor.dining_room_dining_room_window_back_motion",
    "binary_sensor.kitchen_coffee_station_window_motion",
    "binary_sensor.ales_office_presence_motion",
    "binary_sensor.living_room_motion",
    "binary_sensor.justin_s_office_window_motion",
    # Notifications page (n1), added Dec 20, 2026
    "lock.lr006sl_lock_mechanism",
    "binary_sensor.hvac_t_relay_status",
    # Master Warning Silence helper (notifications n1), added Dec 20, 2026
    "input_boolean.master_warning_silence",
})

# Gas furnace heat call (Nest hvac_action heating), used for the d1 24h timeline strip.
FURNACE_TIMELINE_ENTITY = "binary_sensor.hvac_furnace_heating"

HISTORY_ENTITIES: tuple[str, ...] = (
    # Room temperatures
    "sensor.wn1820b_temperature_8",
    "sensor.wn1820b_temperature_7",
    "sensor.wn1820b_temperature_2",
    "sensor.wn1820b_indoor_temperature",
    "sensor.wn1820b_temperature_6",
    "sensor.wn1820b_temperature_1",
    "sensor.wn1820b_temperature_5",
    "sensor.wn1820b_temperature_3",
    "sensor.master_bedroom_aqm_temperature_clean",
    "sensor.master_bedroom_aqm_temperature",
    "sensor.living_room_temperature",
    "sensor.office_aqm_temperature",
    "sensor.wn1820b_temperature_4",
    # Electrics
    "sensor.total_power_consumption",
    "sensor.basement_subpanel",
    "sensor.garage_subpanel",
    "sensor.attic_subpanel",
    "sensor.hvac_power",
    "sensor.basement_subpanel_b2_power",
    "sensor.main_panel_1_c5_power",
    "sensor.outside_lighting_power",
    # Room electrics added to d1 Dec 21, 2026
    "sensor.kitchen_power",
    "sensor.living_room_power",
    # Dining room lights (SwitchBot relays, entity ids living_room_* but labeled Dining Room)
    "sensor.living_room_front_up_power",
    "sensor.living_room_front_down_power",
    "sensor.living_room_back_1_power",
    "sensor.living_room_back_2_power",
)

# Derived display-only series: sum of member series, for room aggregates that
# Home Assistant does not already provide as a group sensor.
DERIVED_SUMS: dict[str, tuple[str, ...]] = {
    "mfd.dining_room_power": (
        "sensor.living_room_front_up_power",
        "sensor.living_room_front_down_power",
        "sensor.living_room_back_1_power",
        "sensor.living_room_back_2_power",
    ),
}


@dataclass
class EntityState:
    entity_id: str
    state: str
    attributes: dict = field(default_factory=dict)
    last_changed_ts: int = 0
    last_updated_ts: int = 0


@dataclass
class Series24h:
    t0: int
    step_s: int
    values: list[float | None]


def _parse_iso_ts(val: str | None) -> int:
    if not val:
        return int(time.time())
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return int(dt.timestamp())
    except ValueError:
        return int(time.time())


def _bucket_history(points: list[tuple[int, float]], now_ts: int, step_s: int = 300, count: int = 288) -> Series24h:
    t1 = (now_ts // step_s) * step_s
    t0 = t1 - count * step_s
    sums = [0.0] * count
    cnts = [0] * count
    for ts, val in points:
        idx = (ts - t0) // step_s
        if 0 <= idx < count:
            sums[idx] += val
            cnts[idx] += 1
    values: list[float | None] = []
    for i in range(count):
        if cnts[i] > 0:
            values.append(round(sums[i] / cnts[i], 1))
        else:
            values.append(None)
    last_val: float | None = None
    last_idx = -999
    for i in range(count):
        if values[i] is not None:
            last_val = values[i]
            last_idx = i
        elif last_val is not None and (i - last_idx) <= 12:
            values[i] = last_val
    return Series24h(t0=t0, step_s=step_s, values=values)


STEP_S = 60            # d1 sparkline resolution: 1-minute step buckets over 24 h
STEP_COUNT = 1440
MISSING_MIN_S = 120    # unavailable/unknown shorter than this is treated as a blip, not missing data


def _step_history(
    events: list[tuple[int, float | None]],
    now_ts: int,
    step_s: int = STEP_S,
    count: int = STEP_COUNT,
) -> Series24h:
    """Step series: each bucket holds the value in effect at the end of the bucket.

    events: (ts, value) sorted by ts; value None marks the start of an unavailable/unknown
    stretch. The last known value is held across normal reporting gaps (HA only records
    changes), so flat stretches stay drawn. Buckets inside a missing stretch, or before the
    first known value, are None so the renderers leave a gap.
    """
    t1 = (now_ts // step_s) * step_s
    t0 = t1 - count * step_s
    ev = sorted(events, key=lambda e: e[0])
    cleaned: list[tuple[int, float | None]] = []
    for i, (ts, val) in enumerate(ev):
        if val is None:
            nxt = ev[i + 1][0] if i + 1 < len(ev) else now_ts
            if nxt - ts < MISSING_MIN_S:
                continue
        cleaned.append((ts, val))
    values: list[float | None] = []
    j = 0
    cur: float | None = None
    for i in range(count):
        end = t0 + (i + 1) * step_s
        while j < len(cleaned) and cleaned[j][0] < end:
            cur = cleaned[j][1]
            j += 1
        values.append(None if cur is None else round(cur, 1))
    return Series24h(t0=t0, step_s=step_s, values=values)


def _sum_events(members: list[list[tuple[int, float | None]]]) -> list[tuple[int, float | None]]:
    """Sum several step event lists. Missing where any member is missing or not yet known."""
    times = sorted({ts for m in members for ts, _ in m})
    idx = [0] * len(members)
    cur: list[float | None] = [None] * len(members)
    seen = [False] * len(members)
    out: list[tuple[int, float | None]] = []
    for t in times:
        for k, m in enumerate(members):
            while idx[k] < len(m) and m[idx[k]][0] <= t:
                cur[k] = m[idx[k]][1]
                seen[k] = True
                idx[k] += 1
        if not all(seen) or any(c is None for c in cur):
            out.append((t, None))
        else:
            out.append((t, float(sum(c for c in cur if c is not None))))
    return out


class HAStore:
    """Read-only Home Assistant state, 24h history, 7d furnace & weather forecast store."""

    def __init__(
        self,
        ha_url: str,
        ha_token: str,
        history_refresh_s: int = 300,
        on_change: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token
        self.history_refresh_s = history_refresh_s
        self.on_change = on_change
        self.tz_name = "America/Chicago"

        self.states: dict[str, EntityState] = {}
        self.history: dict[str, Series24h] = {}
        # Higher-resolution step series for the d1 tile sparklines (Dec 21, 2026).
        self.history_step: dict[str, Series24h] = {}
        self.furnace_daily: list[tuple[str, float]] = []
        # 24h gas-furnace firing timeline for the d1 strip (Dec 22, 2026):
        # (ts, state) events of binary_sensor.hvac_furnace_heating, state "on"/"off"/None.
        self.furnace_events: list[tuple[int, str | None]] = []
        self.furnace_events_ok: bool = False
        self.weather_forecast: list[dict] = []
        self.connected: bool = False
        self.last_event_ts: int = 0
        self.last_history_ts: int = 0
        self.last_error: str | None = None
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()

    def get(self, entity_id: str) -> EntityState | None:
        return self.states.get(entity_id)

    def get_float(self, entity_id: str) -> float | None:
        st = self.states.get(entity_id)
        if not st or st.state in ("unknown", "unavailable", "none", ""):
            return None
        try:
            return float(st.state)
        except ValueError:
            return None

    def spark_compact(self, entity_id: str, buckets: int = 36) -> list[float | None]:
        """Downsample 24h series to compact array for dense EFIS tiles."""
        ser = self.history.get(entity_id)
        if not ser or not ser.values:
            return []
        vals = ser.values
        n = len(vals)
        if n <= buckets:
            return list(vals)
        out: list[float | None] = []
        step = n / float(buckets)
        for i in range(buckets):
            lo = int(i * step)
            hi = max(lo + 1, int((i + 1) * step))
            chunk = [v for v in vals[lo:hi] if v is not None]
            out.append(round(sum(chunk) / len(chunk), 1) if chunk else None)
        return out

    def spark_step(self, entity_id: str) -> list[float | None]:
        """1-minute step series (24 h) for d1 tile sparklines; None marks missing data."""
        ser = self.history_step.get(entity_id)
        if not ser or not ser.values:
            return []
        return list(ser.values)

    def derived_float(self, key: str) -> float | None:
        members = DERIVED_SUMS.get(key)
        if not members:
            return self.get_float(key)
        vals = [self.get_float(m) for m in members]
        if any(v is None for v in vals):
            return None
        return float(sum(v for v in vals if v is not None))

    def trend_30m(self, entity_id: str) -> str | None:
        ser = self.history.get(entity_id)
        cur = self.get_float(entity_id)
        if ser is None or cur is None or len(ser.values) < 7:
            return None
        prev = None
        for idx in range(len(ser.values) - 7, max(-1, len(ser.values) - 13), -1):
            if ser.values[idx] is not None:
                prev = ser.values[idx]
                break
        if prev is None:
            return None
        delta = cur - prev
        if delta > 0.5:
            return "up"
        if delta < -0.5:
            return "down"
        return "flat"

    def load_replay(self, path: str) -> None:
        """Load recorded HA state objects from a JSON or JSONL file (offline test mode)."""
        raw = Path(path).read_text(encoding="utf-8").strip()
        if not raw:
            return
        now = int(time.time())
        if raw.startswith("["):
            items = json.loads(raw)
        else:
            items = [json.loads(line) for line in raw.splitlines() if line.strip()]
        for obj in items:
            eid = obj.get("entity_id")
            if not eid:
                continue
            self.states[eid] = EntityState(
                entity_id=eid,
                state=str(obj.get("state", "unknown")),
                attributes=obj.get("attributes") or {},
                last_changed_ts=_parse_iso_ts(obj.get("last_changed")),
                last_updated_ts=_parse_iso_ts(obj.get("last_updated")),
            )
        self.connected = True
        self.last_event_ts = now
        self.last_history_ts = now
        attic = self.get_float("sensor.wn1820b_temperature_3")
        if attic is not None:
            t1 = (now // 300) * 300
            t0 = t1 - 288 * 300
            vals = [round(attic - 0.8 + 0.8 * (i / 287.0), 1) for i in range(288)]
            self.history["sensor.wn1820b_temperature_3"] = Series24h(t0=t0, step_s=300, values=vals)

    async def start(self) -> None:
        self._stop.clear()
        self._tasks = [
            asyncio.create_task(self._ws_loop(), name="ha-ws"),
            asyncio.create_task(self._history_loop(), name="ha-history"),
        ]

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def _ws_url(self) -> str:
        if self.ha_url.startswith("https://"):
            return "wss://" + self.ha_url[len("https://"):] + "/api/websocket"
        if self.ha_url.startswith("http://"):
            return "ws://" + self.ha_url[len("http://"):] + "/api/websocket"
        return self.ha_url + "/api/websocket"

    async def _ws_loop(self) -> None:
        backoff = 1.0
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=90)
        while not self._stop.is_set():
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.ws_connect(self._ws_url(), heartbeat=30) as ws:
                        msg = await ws.receive_json()
                        if msg.get("type") != "auth_required":
                            raise RuntimeError(f"unexpected HA greeting: {msg.get('type')}")
                        await ws.send_json({"type": "auth", "access_token": self.ha_token})
                        auth = await ws.receive_json()
                        if auth.get("type") != "auth_ok":
                            raise RuntimeError("HA authentication failed")

                        self.connected = True
                        self.last_error = None
                        backoff = 1.0
                        log.info("Connected to Home Assistant websocket (read-only)")

                        await ws.send_json({"id": 1, "type": "get_states"})
                        await ws.send_json({"id": 2, "type": "subscribe_events", "event_type": "state_changed"})

                        async for raw in ws:
                            if raw.type == aiohttp.WSMsgType.TEXT:
                                data = json.loads(raw.data)
                                mtype = data.get("type")
                                if mtype == "result" and data.get("id") == 1 and data.get("success"):
                                    count = 0
                                    for s in data.get("result") or []:
                                        eid = s.get("entity_id")
                                        if eid in WATCHED_ENTITIES:
                                            self._ingest_state(s)
                                            count += 1
                                    self.last_event_ts = int(time.time())
                                    log.info("Loaded %d watched entities from HA", count)
                                    if self.on_change:
                                        await self.on_change()
                                elif mtype == "event":
                                    ev = (data.get("event") or {}).get("data") or {}
                                    eid = ev.get("entity_id")
                                    ns = ev.get("new_state")
                                    if eid in WATCHED_ENTITIES and ns:
                                        self._ingest_state(ns)
                                        self.last_event_ts = int(time.time())
                                        if self.on_change:
                                            await self.on_change()
                            elif raw.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                self.last_error = type(exc).__name__ + ": " + str(exc)
                log.warning("HA websocket disconnected (%s); retrying in %.1fs", self.last_error, backoff)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(30.0, backoff * 2.0)

    def _ingest_state(self, s: dict) -> None:
        eid = s["entity_id"]
        self.states[eid] = EntityState(
            entity_id=eid,
            state=str(s.get("state", "unknown")),
            attributes=s.get("attributes") or {},
            last_changed_ts=_parse_iso_ts(s.get("last_changed")),
            last_updated_ts=_parse_iso_ts(s.get("last_updated")),
        )

    async def _fetch_furnace_daily(self, tz_name: str) -> list[tuple[str, float]]:
        """Daily furnace heating hours for the last 14 local days via recorder/statistics_during_period."""
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tz_name)
        now_local = datetime.now(tz)
        start_local = (now_local - timedelta(days=15)).replace(hour=0, minute=0, second=0, microsecond=0)
        timeout = aiohttp.ClientTimeout(total=30)
        rows: list[dict] = []
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.ws_connect(self._ws_url(), heartbeat=30) as ws:
                msg = await ws.receive_json()
                if msg.get("type") != "auth_required":
                    raise RuntimeError("unexpected HA greeting")
                await ws.send_json({"type": "auth", "access_token": self.ha_token})
                auth = await ws.receive_json()
                if auth.get("type") != "auth_ok":
                    raise RuntimeError("HA authentication failed")
                await ws.send_json({
                    "id": 7,
                    "type": "recorder/statistics_during_period",
                    "start_time": start_local.astimezone(timezone.utc).isoformat(),
                    "statistic_ids": ["sensor.hvac_furnace_heating_today"],
                    "period": "hour",
                    "types": ["max"],
                })
                while True:
                    resp = await ws.receive_json()
                    if resp.get("id") == 7 and resp.get("type") == "result":
                        if not resp.get("success"):
                            raise RuntimeError(f"statistics query failed: {resp.get('error')}")
                        rows = (resp.get("result") or {}).get("sensor.hvac_furnace_heating_today") or []
                        break
        by_hour: dict[tuple[str, int], float] = {}
        for r in rows:
            st = r.get("start")
            mx = r.get("max")
            if st is None or mx is None:
                continue
            dt = datetime.fromtimestamp(float(st) / 1000.0, tz=tz)
            by_hour[(dt.date().isoformat(), dt.hour)] = float(mx)
        today = now_local.date()
        out: list[tuple[str, float]] = []
        for offset in range(13, -1, -1):
            d = today - timedelta(days=offset)
            ds = d.isoformat()
            if offset == 0:
                cur = self.get_float("sensor.hvac_furnace_heating_today")
                val = cur if cur is not None else 0.0
            elif (ds, 23) in by_hour:
                val = by_hour[(ds, 23)]
            else:
                vals = [v for (day, _h), v in by_hour.items() if day == ds]
                val = max(vals) if vals else 0.0
            out.append((ds, round(val, 2)))
        return out

    async def _fetch_furnace_events(self, session: "aiohttp.ClientSession", headers: dict, now: datetime) -> None:
        """Read-only: on/off history of the gas furnace heat call for the last ~26h."""
        # Without end_time HA ends the window at start + 1 day, so a 26h lookback
        # would silently drop the most recent ~2h. Always pass end_time=now.
        start = quote((now - timedelta(hours=26)).strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")
        end = quote(now.strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")
        url = (f"{self.ha_url}/api/history/period/{start}?end_time={end}&filter_entity_id={FURNACE_TIMELINE_ENTITY}"
               "&minimal_response&no_attributes")
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                raise RuntimeError(f"history status {resp.status}")
            payload = await resp.json()
        events: list[tuple[int, str | None]] = []
        for series_raw in payload or []:
            for item in series_raw or []:
                st = item.get("state")
                ts = _parse_iso_ts(item.get("last_changed") or item.get("last_updated"))
                events.append((ts, st if st in ("on", "off") else None))
        events.sort(key=lambda e: e[0])
        self.furnace_events = events
        self.furnace_events_ok = True

    async def _history_loop(self) -> None:
        await asyncio.sleep(1.0)
        while not self._stop.is_set():
            try:
                await self.fetch_history_once()
                if self.on_change:
                    await self.on_change()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("HA history fetch error: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.history_refresh_s)
            except asyncio.TimeoutError:
                pass

    async def fetch_history_once(self) -> None:
        if not self.ha_token:
            return
        now = datetime.now(timezone.utc)
        now_ts = int(now.timestamp())
        headers = {"Authorization": f"Bearer {self.ha_token}"}
        timeout = aiohttp.ClientTimeout(total=25)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            # 1. 24h sensor sparkline history
            start24 = quote((now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")
            eids = ",".join(HISTORY_ENTITIES)
            url24 = f"{self.ha_url}/api/history/period/{start24}?filter_entity_id={eids}&minimal_response&no_attributes"
            async with session.get(url24, headers=headers) as resp:
                if resp.status == 200:
                    payload = await resp.json()
                    step_events: dict[str, list[tuple[int, float | None]]] = {}
                    for series_raw in payload:
                        if not series_raw:
                            continue
                        eid = series_raw[0].get("entity_id")
                        if not eid:
                            continue
                        pts: list[tuple[int, float]] = []
                        events: list[tuple[int, float | None]] = []
                        for item in series_raw:
                            st = item.get("state")
                            ts = _parse_iso_ts(item.get("last_changed") or item.get("last_updated"))
                            if st in (None, "unknown", "unavailable", ""):
                                events.append((ts, None))
                                continue
                            try:
                                val = float(st)
                            except ValueError:
                                events.append((ts, None))
                                continue
                            pts.append((ts, val))
                            events.append((ts, val))
                        self.history[eid] = _bucket_history(pts, now_ts)
                        step_events[eid] = events
                        self.history_step[eid] = _step_history(events, now_ts)

                    for dkey, members in DERIVED_SUMS.items():
                        if all(m in step_events for m in members):
                            self.history_step[dkey] = _step_history(
                                _sum_events([step_events[m] for m in members]), now_ts
                            )

            # 2. 7-day Gas Furnace daily hours from recorder long-term statistics.
            # The counter resets at local midnight, but the daily "max" bucket can include the
            # previous day's final value recorded in the 00:00 hour. The 23:00 local hour's max
            # is the day's final total, so use hourly statistics and take each day's 23:00 max.
            # Today uses the live sensor value.
            try:
                self.furnace_daily = await self._fetch_furnace_daily(self.tz_name)
            except Exception as exc:
                log.warning("Furnace statistics error: %s", exc)

            # 2b. 24h furnace firing timeline (binary_sensor.hvac_furnace_heating on/off).
            try:
                await self._fetch_furnace_events(session, headers, now)
            except Exception as exc:
                log.warning("Furnace timeline history error: %s", exc)

            # 3. 6-day Weather Forecast (read-only service return_response)
            try:
                fc_headers = {**headers, "Content-Type": "application/json"}
                async with session.post(
                    f"{self.ha_url}/api/services/weather/get_forecasts?return_response",
                    headers=fc_headers,
                    json={"entity_id": "weather.forecast_home", "type": "daily"},
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        fc = (data.get("service_response") or {}).get("weather.forecast_home", {}).get("forecast") or []
                        self.weather_forecast = fc[:6]
            except Exception as exc:
                log.warning("Weather forecast fetch error: %s", exc)

        self.last_history_ts = now_ts
        log.info("Refreshed 24h history (%d series), furnace (%d days), forecast (%d days)",
                 len(self.history), len(self.furnace_daily), len(self.weather_forecast))
