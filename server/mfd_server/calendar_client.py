from __future__ import annotations

import asyncio
from pathlib import Path
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiohttp

log = logging.getLogger("mfd.calendar")


@dataclass(frozen=True)
class CalendarEvent:
    start_ts: int
    end_ts: int
    all_day: bool
    summary: str
    location: str = ""
    calendar: str = ""


def _unfold_ics(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _parse_ics_dt(val: str, tz: ZoneInfo) -> tuple[int, bool] | None:
    val = val.strip()
    try:
        if len(val) == 8 and val.isdigit():
            dt = datetime(int(val[0:4]), int(val[4:6]), int(val[6:8]), 0, 0, tzinfo=tz)
            return int(dt.timestamp()), True
        if val.endswith("Z"):
            dt = datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            return int(dt.timestamp()), False
        if "T" in val and len(val) >= 15:
            dt = datetime.strptime(val[:15], "%Y%m%dT%H%M%S").replace(tzinfo=tz)
            return int(dt.timestamp()), False
    except ValueError:
        return None
    return None


def parse_ics_events(text: str, tz_name: str, now_ts: int, days_ahead: int = 7) -> list[CalendarEvent]:
    tz = ZoneInfo(tz_name)
    now_local = datetime.fromtimestamp(now_ts, tz=tz)
    start_window = int(now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    end_window = int((now_local + timedelta(days=days_ahead + 1)).timestamp())

    events: list[CalendarEvent] = []
    in_ev = False
    cur: dict[str, str] = {}

    for line in _unfold_ics(text):
        if line == "BEGIN:VEVENT":
            in_ev = True
            cur = {}
        elif line == "END:VEVENT" and in_ev:
            in_ev = False
            st = _parse_ics_dt(cur.get("DTSTART", ""), tz)
            if not st:
                return None
            start_ts, all_day = st
            et = _parse_ics_dt(cur.get("DTEND", ""), tz)
            end_ts = et[0] if et else (start_ts + (86400 if all_day else 3600))
            if end_ts < start_window or start_ts > end_window:
                return None
            summary = cur.get("SUMMARY", "(No title)").replace("\\,", ",").replace("\\n", " ").strip()
            location = cur.get("LOCATION", "").replace("\\,", ",").strip()
            events.append(CalendarEvent(start_ts=start_ts, end_ts=end_ts, all_day=all_day, summary=summary, location=location))
        elif in_ev and ":" in line:
            k, v = line.split(":", 1)
            key = k.split(";", 1)[0].upper()
            cur[key] = v

    events.sort(key=lambda e: (e.start_ts, e.summary))
    return events


class CalendarStore:
    """Read-only ICS calendar feed store."""

    def __init__(self, ics_urls: tuple[str, ...], tz_name: str, refresh_s: int = 300, snapshot_path: str = "") -> None:
        self.ics_urls = ics_urls
        self.tz_name = tz_name
        self.refresh_s = refresh_s
        self.snapshot_path = snapshot_path
        self.snapshot_generated_ts: int = 0
        self.source: str = ""
        self._snap_mtime: float = -1.0
        self.events: list[CalendarEvent] = []
        self.last_ok_ts: int = 0
        self.last_error: str = ""
        self._stop = asyncio.Event()

    @property
    def configured(self) -> bool:
        return len(self.ics_urls) > 0 or bool(self.snapshot_path and Path(self.snapshot_path).is_file())

    @property
    def uses_snapshot(self) -> bool:
        return len(self.ics_urls) == 0 and bool(self.snapshot_path)

    @staticmethod
    def _parse_snapshot_event(ev: dict, tz: ZoneInfo) -> CalendarEvent | None:
        start = str(ev.get("start", ""))
        all_day = bool(ev.get("all_day")) or (len(start) == 10)
        try:
            if all_day:
                d = datetime.fromisoformat(start[:10]).replace(tzinfo=tz)
                st = int(d.timestamp())
                en = st + 86400
                end_s = str(ev.get("end") or "")[:10]
                if len(end_s) == 10:
                    try:
                        # All-day end dates are exclusive (Google convention).
                        e_dt = datetime.fromisoformat(end_s).replace(tzinfo=tz)
                        if int(e_dt.timestamp()) > st:
                            en = int(e_dt.timestamp())
                    except ValueError:
                        pass
            else:
                st = int(datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp())
                end = str(ev.get("end") or "")
                en = int(datetime.fromisoformat(end.replace("Z", "+00:00")).timestamp()) if end else st + 3600
        except ValueError:
            return None
        return CalendarEvent(
            start_ts=st, end_ts=en, all_day=all_day,
            summary=str(ev.get("summary", "(No title)")).strip(),
            location=str(ev.get("location", "") or ""),
            calendar=str(ev.get("calendar", "") or ""),
        )


    def _aire_path(self) -> Path | None:
        if not self.snapshot_path:
            return None
        return Path(self.snapshot_path).with_name("calendar-aire.json")

    def _extra_path(self) -> Path | None:
        if not self.snapshot_path:
            return None
        p = Path(self.snapshot_path)
        return p.with_name(p.stem + "-extra" + p.suffix)

    def load_snapshot(self) -> None:
        """Load a local JSON snapshot written by an agent that read Google Calendar (read-only)."""
        import json
        path = Path(self.snapshot_path)
        if not path.is_file():
            self.events = []
            self.last_ok_ts = 0
            return
        mtime = path.stat().st_mtime
        extra_p = self._extra_path()
        if extra_p is not None and extra_p.is_file():
            mtime += extra_p.stat().st_mtime
        aire_p = self._aire_path()
        if aire_p is not None and aire_p.is_file():
            mtime += aire_p.stat().st_mtime
        if mtime == self._snap_mtime:
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        tz = ZoneInfo(self.tz_name)
        out: list[CalendarEvent] = []
        for ev in data.get("events", []):
            parsed = self._parse_snapshot_event(ev, tz)
            if parsed is not None:
                out.append(parsed)
        # Optional supplement: calendars missing from the main snapshot (e.g. Ripple,
        # Chartercaptain) written to <snapshot>-extra alongside it. Events for a calendar
        # the main snapshot already lists are ignored, so the supplement never duplicates.
        extra = self._extra_path()
        if extra is not None and extra.is_file():
            try:
                xdata = json.loads(extra.read_text(encoding="utf-8"))
                listed = {str(c).strip().lower() for c in data.get("calendars", [])}
                listed |= {e.calendar.strip().lower() for e in out}
                added = 0
                for ev in xdata.get("events", []):
                    if str(ev.get("calendar", "") or "").strip().lower() in listed:
                        continue
                    parsed = self._parse_snapshot_event(ev, tz)
                    if parsed is not None:
                        out.append(parsed)
                        added += 1
                if added:
                    log.info("Calendar supplement merged: %d events", added)
            except Exception as exc:
                log.warning("Calendar supplement load failed: %s", exc)
        # Ale's AIRE schedule (added Dec 20, 2026 at Justin's request), written by
        # mfd-aire-refresh.timer to calendar-aire.json next to the snapshot. Every event
        # there is shown as Ale's. An event already on Ale's calendar at the same start
        # with the same title is skipped so it is not drawn twice.
        if aire_p is not None and aire_p.is_file():
            try:
                import json as _json
                adata = _json.loads(aire_p.read_text(encoding="utf-8"))
                seen = {(e.start_ts, e.summary.strip().lower()) for e in out if e.calendar.strip().lower() == "ale"}
                added = 0
                for ev in adata.get("events", []):
                    parsed = self._parse_snapshot_event(dict(ev, calendar="Ale"), tz)
                    if parsed is None:
                        continue
                    if (parsed.start_ts, parsed.summary.strip().lower()) in seen:
                        continue
                    out.append(parsed)
                    added += 1
                if added:
                    log.info("Ale AIRE calendar merged: %d events", added)
            except Exception as exc:
                log.warning("Ale AIRE calendar load failed: %s", exc)
        out.sort(key=lambda e: (e.start_ts, not e.all_day, e.summary))
        self.events = out
        gen = str(data.get("generated_at", ""))
        try:
            self.snapshot_generated_ts = int(datetime.fromisoformat(gen.replace("Z", "+00:00")).timestamp())
        except ValueError:
            self.snapshot_generated_ts = int(mtime)
        self.last_ok_ts = self.snapshot_generated_ts
        self.source = str(data.get("source", "snapshot"))
        self._snap_mtime = mtime
        self.last_error = ""
        log.info("Calendar snapshot loaded: %d events", len(out))

    def stop(self) -> None:
        self._stop.set()

    async def refresh_once(self) -> None:
        if not self.configured:
            return
        now = int(time.time())
        collected: list[CalendarEvent] = []
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                for url in self.ics_urls:
                    async with session.get(url) as resp:
                        if resp.status != 200:
                            raise RuntimeError(f"ICS HTTP {resp.status}")
                        text = await resp.text()
                        collected.extend(parse_ics_events(text, self.tz_name, now))
            collected.sort(key=lambda e: (e.start_ts, e.summary))
            self.events = collected
            self.last_ok_ts = now
            self.last_error = ""
            log.info("Calendar refreshed: %d upcoming events", len(collected))
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("Calendar refresh failed: %s", exc)

    async def run(self) -> None:
        if self.uses_snapshot:
            while not self._stop.is_set():
                try:
                    self.load_snapshot()
                except Exception as exc:
                    self.last_error = str(exc)
                    log.warning("Calendar snapshot load failed: %s", exc)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=60)
                except asyncio.TimeoutError:
                    pass
            return
        if not self.configured:
            return
        while not self._stop.is_set():
            await self.refresh_once()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.refresh_s)
            except asyncio.TimeoutError:
                pass
