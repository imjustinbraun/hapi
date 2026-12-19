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
    # Ale's office (attic)
    "sensor.wn1820b_temperature_3",
    "sensor.wn1820b_humidity_3",
    "sensor.hvac_target_ale_s_office",
    # House & HVAC
    "sensor.hvac_controller",
    "sensor.hvac_house_temperature",
    "sensor.avg_home_temp",
    "sensor.hvac_house_rh",
    "sensor.hvac_house_max_rh",
    "sensor.hvac_outdoor_temperature",
    "sensor.michigan_city_temperature",
    "climate.living_room",
    "binary_sensor.hvac_furnace_heating",
    "binary_sensor.hvac_blower_running",
    "switch.office_hvac_fan",
    "binary_sensor.fireplace_living_room_burning",
    "input_boolean.hvac_auto_enabled",
    "input_boolean.hvac_vacation",
    "input_boolean.hvac_manual_override",
    "binary_sensor.ecowitt_data_stale",
    # Room temps & targets (H1)
    "sensor.wn1820b_temperature_8",
    "sensor.wn1820b_temperature_7",
    "sensor.wn1820b_temperature_2",
    "sensor.wn1820b_temperature_1",
    "sensor.wn1820b_temperature_5",
    "sensor.wn1820b_temperature_6",
    "sensor.wn1820b_indoor_temperature",
    "sensor.office_aqm_temperature",
    "sensor.hvac_living_room_temperature",
    "sensor.hvac_master_control_temperature",
    "sensor.hvac_target_master",
    "sensor.hvac_target_kitchen",
    "sensor.hvac_target_living_room",
    "sensor.hvac_target_dining",
    "sensor.hvac_target_sw_guest",
    "sensor.hvac_target_justin_s_office",
    # Security
    "alarm_control_panel.gaia_gardens_alarm",
    "binary_sensor.contact_sensor_b9bc_2",
    "binary_sensor.contact_sensor_be8c_2",
    "binary_sensor.contact_sensor_2663_2",
    "binary_sensor.contact_sensor_25b2_2",
})

HISTORY_ENTITIES: tuple[str, ...] = (
    "sensor.wn1820b_temperature_3",
    "sensor.wn1820b_temperature_8",
)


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
    # Forward-fill short gaps up to 2 buckets (10 min) where sensor didn't change
    last_val: float | None = None
    last_idx = -999
    for i in range(count):
        if values[i] is not None:
            last_val = values[i]
            last_idx = i
        elif last_val is not None and (i - last_idx) <= 12:
            values[i] = last_val
    return Series24h(t0=t0, step_s=step_s, values=values)


class HAStore:
    """Read-only Home Assistant state & 24h history store."""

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

        self.states: dict[str, EntityState] = {}
        self.history: dict[str, Series24h] = {}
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

    def trend_30m(self, entity_id: str) -> str | None:
        ser = self.history.get(entity_id)
        cur = self.get_float(entity_id)
        if ser is None or cur is None or len(ser.values) < 7:
            return None
        # 6 buckets * 5 min = 30 min ago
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
        # Synthesize a gentle 24h series around current attic temp if present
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

                        # 1. Fetch initial states
                        await ws.send_json({"id": 1, "type": "get_states"})
                        # 2. Subscribe to state_changed events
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

    async def _history_loop(self) -> None:
        # Short initial delay so WS connects first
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
        start = now - timedelta(hours=24)
        start_iso = quote(start.strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")
        eids = ",".join(HISTORY_ENTITIES)
        url = f"{self.ha_url}/api/history/period/{start_iso}?filter_entity_id={eids}&minimal_response&no_attributes"
        headers = {"Authorization": f"Bearer {self.ha_token}"}
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HA history HTTP {resp.status}")
                payload = await resp.json()
        now_ts = int(now.timestamp())
        for series_raw in payload:
            if not series_raw:
                continue
            eid = series_raw[0].get("entity_id")
            if not eid:
                continue
            pts: list[tuple[int, float]] = []
            for item in series_raw:
                st = item.get("state")
                if st in (None, "unknown", "unavailable", ""):
                    continue
                try:
                    val = float(st)
                except ValueError:
                    continue
                ts = _parse_iso_ts(item.get("last_changed") or item.get("last_updated"))
                pts.append((ts, val))
            self.history[eid] = _bucket_history(pts, now_ts)
        self.last_history_ts = now_ts
        log.info("Refreshed 24h history for %d entities", len(self.history))
