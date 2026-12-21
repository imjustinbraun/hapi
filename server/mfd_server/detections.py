"""Per-camera UniFi Protect smart detections for the camera pages (c1 Driveway, c2 Back Deck).

Source: Home Assistant recorder history of event.<camera>_smart_detection (read-only REST).
History is fetched one day at a time (a single multi-day request gets cut off), duplicates
written again by Home Assistant restarts are removed, sound detections are left out, and
repeats of the same type within about 2 minutes are grouped into one row with a count.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp

log = logging.getLogger("mfd.detections")

SMART_TYPES = ("person", "vehicle", "animal", "face", "license_plate")
TYPE_LABEL = {
    "person": "PERSON",
    "vehicle": "VEHICLE",
    "animal": "ANIMAL",
    "face": "FACE",
    "license_plate": "PLATE",
}
TYPE_COLOR = {
    "person": "amber",
    "vehicle": "green",
    "animal": "magenta",
    "face": "white",
    "license_plate": "cyan",
}
CAMERAS = ("driveway", "back_deck")
LOOKBACK_DAYS = 3          # covers the 24 h window even across day boundaries
WINDOW_S = 24 * 3600       # list shows the last 24 hours
GROUP_GAP_S = 120          # same type again within 2 minutes joins the previous row
REFRESH_S = 60
PAGE_S = 10                # seconds per detections page
ROWS_PER_PAGE = 8          # rows that fit in the side panel (rect height 11 cells, row_h 40)


STORE: "DetectionStore | None" = None


class DetectionStore:
    def __init__(self, ha_url: str, ha_token: str, tz_name: str = "America/Chicago") -> None:
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token
        self.tz_name = tz_name
        # camera -> list of (epoch, type) unique detections, oldest first
        self.events: dict[str, list[tuple[float, str]]] = {c: [] for c in CAMERAS}
        self.loaded: dict[str, bool] = {c: False for c in CAMERAS}
        self.last_ok_ts: int = 0
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        if not self.ha_token:
            return
        while not self._stop.is_set():
            try:
                await self.refresh_once()
            except Exception as exc:  # keep last good data
                log.warning("Detection history refresh failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=REFRESH_S)
            except asyncio.TimeoutError:
                pass

    async def refresh_once(self) -> None:
        now = datetime.now(timezone.utc)
        headers = {"Authorization": f"Bearer {self.ha_token}"}
        timeout = aiohttp.ClientTimeout(total=30)
        ids = ",".join(f"event.{c}_smart_detection" for c in CAMERAS)
        found: dict[str, dict[tuple[str, str], tuple[float, str]]] = {c: {} for c in CAMERAS}
        ok = True
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for dd in range(LOOKBACK_DAYS, -1, -1):
                a = now - timedelta(days=dd)
                b = min(a + timedelta(days=1), now + timedelta(minutes=1))
                url = (f"{self.ha_url}/api/history/period/{quote(a.isoformat(), safe='')}"
                       f"?end_time={quote(b.isoformat(), safe='')}&filter_entity_id={ids}")
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        ok = False
                        continue
                    data = await resp.json()
                for series in data:
                    for p in series or []:
                        eid = p.get("entity_id", "")
                        cam = eid[len("event."):-len("_smart_detection")] if eid.startswith("event.") else ""
                        if cam not in found:
                            continue
                        etype = (p.get("attributes") or {}).get("event_type")
                        state = str(p.get("state", ""))
                        if etype not in SMART_TYPES or not state[:4].isdigit():
                            continue  # unavailable/unknown, or not a smart detection
                        try:
                            ts = datetime.fromisoformat(state).timestamp()
                        except ValueError:
                            continue
                        # Key on the event's own timestamp + type: HA restarts re-record the
                        # last event with the same state, which collapses here.
                        found[cam][(state, etype)] = (ts, etype)
        if not ok and not any(found[c] for c in CAMERAS):
            return
        for cam in CAMERAS:
            if ok or found[cam]:
                self.events[cam] = sorted(found[cam].values())
                self.loaded[cam] = True
        if ok:
            self.last_ok_ts = int(time.time())
        log.debug("Detections refreshed: %s", {c: len(self.events[c]) for c in CAMERAS})

    def grouped_rows(self, cam: str, now: float | None = None) -> list[tuple[float, str, int]]:
        """Grouped rows newest first: (latest epoch in group, type, count)."""
        now = time.time() if now is None else now
        groups: list[list] = []  # [start, last, type, count]
        open_by_type: dict[str, list] = {}
        for ts, etype in self.events.get(cam, []):
            g = open_by_type.get(etype)
            if g is not None and ts - g[1] <= GROUP_GAP_S:
                g[1] = ts
                g[3] += 1
            else:
                g = [ts, ts, etype, 1]
                groups.append(g)
                open_by_type[etype] = g
        rows = [(g[1], g[2], g[3]) for g in groups if g[1] >= now - WINDOW_S]
        rows.sort(key=lambda r: r[0], reverse=True)
        return rows


def page_slice(rows: list, now: float, per_page: int = ROWS_PER_PAGE, page_s: int = PAGE_S):
    """Return (rows for current page, page index 0-based, page count). Pages advance every page_s."""
    n = len(rows)
    pages = max(1, -(-n // per_page))
    idx = 0 if pages == 1 else int(now // page_s) % pages
    return rows[idx * per_page:(idx + 1) * per_page], idx, pages


def fmt_time(ts: float, tz_name: str, now: float) -> str:
    """MM/DD HH:MM (24 h, local time), e.g. 12/20 18:26."""
    return datetime.fromtimestamp(ts, ZoneInfo(tz_name)).strftime("%m/%d %H:%M")
