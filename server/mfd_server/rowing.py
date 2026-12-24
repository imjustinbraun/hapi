from __future__ import annotations

"""Rowing preview slide (page id "row") for the attic display.

Shows on client ale-office from ROW_LEAD_S before each scheduled "Row" calendar event
until the event start. Data sources (all read-only files on the server):
  - calendar snapshot (CalendarStore) for Row events: title + times
  - rowing-events.json: Row events with descriptions (rules / warm-up), incl. beyond the snapshot window
  - whoop-extract.json: read-only WHOOP extract (daily recovery + rowing workouts)
  - rowing-plan.json: optional plan from Charles (never required)
"""

import json
import logging
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("mfd.rowing")

ROW_PAGE_ID = "row"
ROW_CLIENTS = ("ale-office",)
ROW_LEAD_S = 45 * 60
DATA_DIR = os.environ.get("MFD_ROWING_DIR", "/var/lib/mfd-server")
WHOOP_STALE_S = 36 * 3600
WORKOUT_PATH = (os.environ.get("MFD_WORKOUT_MODE_FILE", "").strip()
                or os.path.join(DATA_DIR, "workout-mode.json"))
WORKOUT_DURATION_S = 3 * 3600  # 3-hour safety auto-expiry
_workout_lock = threading.Lock()


def _is_row_title(summary: str) -> bool:
    s = (summary or "").strip().lower()
    return s == "row" or s.startswith("row ") or s.startswith("row\u2013") or s.startswith("row-") or s.startswith("row:")


def _session_name(summary: str) -> str:
    s = (summary or "").strip()
    m = re.match(r"^row\s*[\u2013\u2012\u2015\-:]*\s*(.*)$", s, flags=re.IGNORECASE)
    name = (m.group(1) if m else s).strip()
    return name or "ROW"


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception as exc:
        log.warning("Rowing data %s unreadable: %s", path.name, exc)
        return None


class _FileCache:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self._mtime = -1.0
        self.data = None

    def get(self):
        try:
            m = self.path.stat().st_mtime
        except OSError:
            self.data = None
            self._mtime = -1.0
            return None
        if m != self._mtime:
            self.data = _load_json(self.path)
            self._mtime = m
        return self.data

    def mtime(self) -> int:
        try:
            return int(self.path.stat().st_mtime)
        except OSError:
            return 0


_events_file = _FileCache(os.path.join(DATA_DIR, "rowing-events.json"))
_whoop_file = _FileCache(os.path.join(DATA_DIR, "whoop-extract.json"))
_plan_file = _FileCache(os.path.join(DATA_DIR, "rowing-plan.json"))


def _parse_iso(s: str, tz: ZoneInfo) -> int | None:
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return int(dt.timestamp())
    except (ValueError, TypeError):
        return None


def row_events(cal, tz_name: str) -> list[dict]:
    """Merged Row events: [{start_ts, end_ts, summary, description}]."""
    tz = ZoneInfo(tz_name)
    merged: dict[int, dict] = {}
    data = _events_file.get() or {}
    for ev in data.get("events", []) if isinstance(data, dict) else []:
        st = _parse_iso(ev.get("start", ""), tz)
        if st is None or not _is_row_title(ev.get("summary", "")):
            continue
        en = _parse_iso(ev.get("end", ""), tz) or st + 3600
        merged[st] = {"start_ts": st, "end_ts": en, "summary": str(ev.get("summary", "")),
                      "description": str(ev.get("description", "") or "")}
    if cal is not None:
        for ev in getattr(cal, "events", []) or []:
            if getattr(ev, "all_day", False) or not _is_row_title(getattr(ev, "summary", "")):
                continue
            calname = str(getattr(ev, "calendar", "") or "").strip().lower()
            if calname and calname != "justin":
                continue
            st = int(ev.start_ts)
            # match an existing entry within 2 minutes (snapshot vs file rounding)
            key = next((k for k in merged if abs(k - st) <= 120), st)
            if key in merged:
                merged[key]["summary"] = ev.summary or merged[key]["summary"]
                merged[key]["end_ts"] = int(ev.end_ts) or merged[key]["end_ts"]
            else:
                merged[st] = {"start_ts": st, "end_ts": int(ev.end_ts), "summary": ev.summary, "description": ""}
    return sorted(merged.values(), key=lambda e: e["start_ts"])


def active_preview(cal, tz_name: str, now: int | None = None) -> dict | None:
    """The Row event whose preview window (start-45min .. start) contains now."""
    now = int(time.time()) if now is None else now
    for ev in row_events(cal, tz_name):
        if ev["start_ts"] - ROW_LEAD_S <= now < ev["start_ts"]:
            return ev
    # verification only: a force file naming an event start (ISO) shows that event's slide
    force = Path(DATA_DIR) / "rowing-preview-force"
    try:
        if force.is_file():
            want = force.read_text(encoding="utf-8").strip()
            evs = row_events(cal, tz_name)
            if want:
                ts = _parse_iso(want, ZoneInfo(tz_name))
                for ev in evs:
                    if ts is not None and abs(ev["start_ts"] - ts) <= 120:
                        return ev
            fut = [e for e in evs if e["start_ts"] > now]
            return fut[0] if fut else (evs[-1] if evs else None)
    except OSError:
        pass
    return None


def _read_workout_locked() -> dict:
    p = Path(WORKOUT_PATH)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                "active": bool(raw.get("active", False)),
                "started_at": int(raw.get("started_at", 0) or 0),
                "expires_at": int(raw.get("expires_at", 0) or 0),
            }
    except FileNotFoundError:
        pass
    except Exception as exc:
        log.warning("Could not read %s (%s); defaulting workout mode OFF", p, exc)
    return {"active": False, "started_at": 0, "expires_at": 0}


def _write_workout_locked(payload: dict) -> None:
    p = Path(WORKOUT_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".workout-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, str(p))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_workout_state(now: int | None = None) -> dict:
    '''Return manual workout mode state, auto-expiring after expires_at.'''
    ts = int(time.time()) if now is None else int(now)
    with _workout_lock:
        st = _read_workout_locked()
        if st["active"] and st["expires_at"] > 0 and ts >= st["expires_at"]:
            log.info("Manual workout mode auto-expired (started=%s, expires=%s)",
                     st["started_at"], st["expires_at"])
            st = {"active": False, "started_at": 0, "expires_at": 0}
            try:
                _write_workout_locked(st)
            except OSError as exc:
                log.warning("Could not persist expired workout mode: %s", exc)
        active = bool(st["active"])
        started_at = st["started_at"] if active else 0
        expires_at = st["expires_at"] if active else 0
        remaining_s = max(0, expires_at - ts) if active and expires_at > 0 else 0
        elapsed_s = max(0, ts - started_at) if active and started_at > 0 else 0
        return {
            "active": active,
            "started_at": started_at,
            "expires_at": expires_at,
            "remaining_s": remaining_s,
            "elapsed_s": elapsed_s,
            "duration_s": WORKOUT_DURATION_S,
        }


def set_workout_active(active: bool, now: int | None = None, duration_s: int = WORKOUT_DURATION_S) -> dict:
    '''Persist manual workout mode ON (with safety auto-expiry) or OFF.'''
    ts = int(time.time()) if now is None else int(now)
    dur = max(300, min(6 * 3600, int(duration_s)))
    val = bool(active)
    payload = (
        {"active": True, "started_at": ts, "expires_at": ts + dur}
        if val else
        {"active": False, "started_at": 0, "expires_at": 0}
    )
    with _workout_lock:
        _write_workout_locked(payload)
    log.info("Manual workout mode set to %s%s",
             "ON" if val else "OFF",
             f" (auto-ends in {dur}s)" if val else "")
    return get_workout_state(now=ts)


def workout_active(client_id: str, now: int | None = None) -> bool:
    return client_id in ROW_CLIENTS and bool(get_workout_state(now=now)["active"])


def auto_preview_active(client_id: str, cal, tz_name: str, now: int | None = None) -> bool:
    return client_id in ROW_CLIENTS and active_preview(cal, tz_name, now) is not None


def preview_active(client_id: str, cal, tz_name: str, now: int | None = None) -> bool:
    return auto_preview_active(client_id, cal, tz_name, now) or workout_active(client_id, now)


def rotation_pages_for(client_id: str, base_pages, cal, tz_name: str) -> list[dict]:
    pages = [dict(p) for p in base_pages]
    manual = workout_active(client_id)
    if manual or auto_preview_active(client_id, cal, tz_name):
        # Dec 23, 2026: "row" can be configured into the rotation; never add it twice.
        already = any(
            isinstance(p, dict) and p.get("id") == ROW_PAGE_ID
            and p.get("enabled", True) and p.get("rotate", False)
            for p in pages
        )
        if not already:
            entry = {"id": ROW_PAGE_ID, "dwell_s": 25, "enabled": True, "rotate": True}
            if manual:
                pages.insert(0, entry)
            else:
                pages.append(entry)
    return pages


# ---------------------------------------------------------------- WHOOP helpers

def _zone(rec: float | None) -> tuple[str, str]:
    if rec is None:
        return "--", "gray"
    if rec >= 67:
        return "GREEN", "green"
    if rec >= 34:
        return "YELLOW", "amber"
    return "RED", "red"


def _fmt(v, digits=0) -> str:
    if v is None:
        return "--"
    return f"{v:.{digits}f}"


def _whoop_days() -> list[dict]:
    d = _whoop_file.get() or {}
    days = [x for x in (d.get("days", []) if isinstance(d, dict) else []) if isinstance(x, dict)]
    return sorted(days, key=lambda x: str(x.get("date", "")))


def _whoop_rows() -> list[dict]:
    d = _whoop_file.get() or {}
    rows = [x for x in (d.get("rows", []) if isinstance(d, dict) else []) if isinstance(x, dict)]
    return sorted(rows, key=lambda x: str(x.get("start", "")))


def whoop_chip(now: int) -> dict:
    d = _whoop_file.get()
    if not isinstance(d, dict):
        return {"name": "WHOOP:OFF", "state": "dead", "age_s": 0}
    ts = _parse_iso(d.get("generated_at", ""), ZoneInfo("UTC")) or _whoop_file.mtime()
    age = max(0, now - ts)
    return {"name": "WHOOP", "state": "ok" if age < WHOOP_STALE_S else "late", "age_s": age}


# ---------------------------------------------------------------- rule parsing

def _plan_override(ev: dict, tz: ZoneInfo) -> dict | None:
    p = _plan_file.get()
    if not isinstance(p, dict):
        return None
    sessions = p.get("sessions") if isinstance(p.get("sessions"), list) else [p]
    day = datetime.fromtimestamp(ev["start_ts"], tz).date().isoformat()
    for s in sessions:
        if not isinstance(s, dict):
            continue
        sd = str(s.get("date", "") or s.get("start", ""))[:10]
        if sd == day:
            return s
    return None


def _rules(ev: dict, name: str, tz: ZoneInfo) -> dict:
    desc = (ev.get("description") or "")
    dl = desc.lower()
    plan = _plan_override(ev, tz)
    if plan:
        for k in ("description", "rule", "goal"):
            if plan.get(k):
                desc = str(plan[k]); dl = desc.lower()
                break
    short = name.upper()
    out = {"check": "CHECK RECOVERY FIRST",
           "left": ("GREEN  67% OR MORE", short),
           "right": ("YELLOW / RED", "SEE PLAN"),
           "warmup": ""}
    if "2k" in dl and "green" in dl:
        out["left"] = ("GREEN  67% OR MORE", "2K TEST")
        out["right"] = ("YELLOW / RED", "EASY 30 MIN")
    elif "yellow" in dl and "red" in dl:
        out["left"] = ("GREEN  67% OR MORE", "AS PLANNED")
        y = "EASY ROW" if "easy row" in dl else "EASY"
        r = "20 MIN / REST" if ("20 min" in dl and "rest" in dl) else ("REST" if "rest" in dl else "EASY")
        out["right"] = (f"YELLOW: {y}", f"RED: {r}")
    m = re.search(r"warm[- ]?up\s+(\d+)\s*(?:min|minutes)\s+easy(?:\s+with\s+(\d+|three|two)\s+short\s+pickups)?", dl)
    if m:
        mins = m.group(1)
        pick = m.group(2)
        if pick:
            pick = {"three": "3", "two": "2"}.get(pick, pick)
            out["warmup"] = f"WARM-UP: {mins} MIN EASY + {pick} SHORT PICKUPS"
        else:
            out["warmup"] = f"WARM-UP: {mins} MIN EASY"
    if plan and plan.get("warmup"):
        out["warmup"] = "WARM-UP: " + str(plan["warmup"]).upper()
    return out


# ---------------------------------------------------------------- page builder

def build_page_row(store, client_id: str, tz_name: str, cameras=(), cal=None, trello=None,
                   page_i: int = 1, page_n: int = 1) -> tuple[str, list[dict]]:
    from .pages import _footer_chips, _tz_short, _ascii_display, _fit

    tz = ZoneInfo(tz_name)
    now = int(time.time())
    ev = active_preview(cal, tz_name, now)
    if ev is None:
        evs = [e for e in row_events(cal, tz_name) if e["start_ts"] > now]
        ev = evs[0] if evs else {"start_ts": now, "end_ts": now + 3600, "summary": "Row", "description": ""}

    st = datetime.fromtimestamp(ev["start_ts"], tz)
    en = datetime.fromtimestamp(ev["end_ts"], tz)
    day = st.date()
    day_lbl = st.strftime("%a %d %b").upper()
    name = _ascii_display(_session_name(ev["summary"])).upper()
    rules = _rules(ev, name, tz)

    days = _whoop_days()
    scored = [d for d in days if d.get("recovery") is not None]
    latest = scored[-1] if scored else None
    by_date = {str(d.get("date")): d for d in days}
    today = by_date.get(day.isoformat())

    widgets: list[dict] = []
    widgets.append({"id": "hdr", "type": "header", "rect": [0, 0, 48, 2],
                    "title": "GAIA GARDENS \u00b7 ROWING PREVIEW", "page": {"i": page_i, "n": page_n}})
    widgets.append({"id": "goal", "type": "frame", "rect": [0, 2, 24, 13],
                    "title": f"TODAY'S SESSION \u00b7 {day_lbl} \u00b7 {st:%H:%M}-{en:%H:%M} CT"})
    widgets.append({"id": "g1", "type": "label", "rect": [0, 3, 24, 2], "text": _fit(name, 22 if len(name) <= 22 else 34),
                    "size": "value" if len(name) <= 22 else "body", "color": "amber", "align": "center"})
    widgets.append({"id": "g2", "type": "label", "rect": [1, 5, 22, 1],
                    "text": f"CHECK {st.strftime('%A').upper()} RECOVERY FIRST",
                    "size": "label", "color": "cyan", "align": "center"})
    widgets.append({"id": "a1", "type": "annunciator", "rect": [1, 6, 11, 4],
                    "text": rules["left"][0], "text2": _fit(rules["left"][1], 16), "state": "on", "color": "green"})
    widgets.append({"id": "a2", "type": "annunciator", "rect": [12, 6, 11, 4],
                    "text": _fit(rules["right"][0], 18), "text2": _fit(rules["right"][1], 18), "state": "on", "color": "amber"})
    widgets.append({"id": "g3", "type": "label", "rect": [1, 10, 22, 1], "text": rules["warmup"],
                    "size": "label", "color": "white", "align": "center"})

    if today and today.get("recovery") is not None:
        z, zc = _zone(today["recovery"])
        rec_txt, rec_col = f"{_fmt(today['recovery'])}%  {z}", zc
    elif latest and str(latest.get("date")) > day.isoformat():
        rec_txt, rec_col = "NO SCORE", "gray"
    else:
        rec_txt, rec_col = "PENDING", "cyan"
    widgets.append({"id": "a3", "type": "annunciator", "rect": [1, 11, 22, 4],
                    "text": f"{day_lbl} RECOVERY", "text2": rec_txt, "state": "on", "color": rec_col})

    # latest WHOOP
    if latest:
        ld = datetime.fromisoformat(str(latest["date"])).date()
        l_lbl = ld.strftime("%a %d %b").upper()
        prev = next((d for d in reversed(scored) if str(d.get("date")) < str(latest["date"])), None)
        p_lbl = datetime.fromisoformat(str(prev["date"])).strftime("%a").upper() if prev else "PREV"
    else:
        l_lbl, prev, p_lbl = "NO DATA", None, "PREV"
    widgets.append({"id": "rdy", "type": "frame", "rect": [24, 2, 24, 13], "title": f"LATEST WHOOP \u00b7 {l_lbl}"})
    z, zc = _zone(latest.get("recovery") if latest else None)
    widgets.append({"id": "v1", "type": "value", "rect": [24, 3, 12, 6], "title": "RECOVERY",
                    "value": _fmt(latest.get("recovery") if latest else None), "unit": "%", "size": "hero",
                    "color": zc if latest else "gray", "sub": z, "sub_color": zc, "frame": True})
    widgets.append({"id": "v2", "type": "value", "rect": [36, 3, 12, 6], "title": "HRV",
                    "value": _fmt(latest.get("hrv_ms") if latest else None, 1), "unit": "MS", "size": "hero",
                    "color": "white", "sub": f"{p_lbl} {_fmt(prev.get('hrv_ms'), 1)}" if prev else "",
                    "sub_color": "cyan", "frame": True})
    widgets.append({"id": "v3", "type": "value", "rect": [24, 9, 12, 6], "title": "RESTING HR",
                    "value": _fmt(latest.get("resting_hr") if latest else None), "unit": "BPM", "size": "hero",
                    "color": "white", "sub": f"{p_lbl} {_fmt(prev.get('resting_hr'))}" if prev else "",
                    "sub_color": "cyan", "frame": True})
    sl = latest or {}
    widgets.append({"id": "v4", "type": "value", "rect": [36, 9, 12, 6], "title": "SLEEP",
                    "value": _fmt(sl.get("sleep_h"), 1), "unit": "H", "size": "hero", "color": "white",
                    "sub": f"PERF {_fmt(sl.get('sleep_perf'))}% \u00b7 EFF {_fmt(sl.get('sleep_eff'))}%",
                    "sub_color": "cyan", "frame": True})

    # recent rows
    rows = _whoop_rows()[-5:]
    trows = []
    for r in rows:
        try:
            rs = datetime.fromisoformat(str(r["start"]).replace("Z", "+00:00")).astimezone(tz)
        except (KeyError, ValueError):
            continue
        trows.append({"cells": {
            "d": {"t": rs.strftime("%m/%d")},
            "t": {"t": rs.strftime("%H:%M"), "c": "cyan"},
            "m": {"t": f"{_fmt(r.get('duration_min'))} MIN"},
            "a": {"t": _fmt(r.get("avg_hr")), "c": "amber"},
            "x": {"t": _fmt(r.get("max_hr"))},
            "s": {"t": _fmt(r.get("strain"), 1), "c": "green"},
        }})
    widgets.append({"id": "rows", "type": "table", "rect": [0, 15, 28, 10], "title": "RECENT ROWS (WHOOP)",
                    "row_h": 64 if len(trows) > 4 else 78,
                    "columns": [
                        {"key": "d", "title": "DATE", "chars": 7},
                        {"key": "t", "title": "START", "chars": 6, "align": "right"},
                        {"key": "m", "title": "DURATION", "chars": 9, "align": "right"},
                        {"key": "a", "title": "AVG HR", "chars": 7, "align": "right"},
                        {"key": "x", "title": "MAX HR", "chars": 7, "align": "right"},
                        {"key": "s", "title": "STRAIN", "chars": 7, "align": "right"},
                    ],
                    "rows": trows})

    # recovery last 7 days ending at the latest scored day
    bars = []
    if latest:
        end_d = datetime.fromisoformat(str(latest["date"])).date()
    else:
        end_d = datetime.fromtimestamp(now, tz).date()
    for i in range(6, -1, -1):
        d = end_d - timedelta(days=i)
        rec = (by_date.get(d.isoformat()) or {}).get("recovery")
        bars.append({"label": d.strftime("%m/%d"), "v": round(rec) if rec is not None else 0,
                     "c": _zone(rec)[1] if rec is not None else "gray"})
    widgets.append({"id": "rec", "type": "barchart", "rect": [28, 15, 20, 10], "title": "RECOVERY \u00b7 LAST 7 DAYS",
                    "max": 100, "bars": bars})

    chips = _footer_chips(store, now, cameras, cal, trello)
    chips = [c for c in chips if not str(c.get("name", "")).startswith(("CAM", "TRL"))]
    ha = [c for c in chips if c.get("name") == "HA"]
    rest = [c for c in chips if c.get("name") != "HA"]
    chips = ha + [whoop_chip(now)] + rest
    widgets.append({"id": "ftr", "type": "footer", "rect": [0, 25, 48, 2], "chips": chips,
                    "right": f"mfd v0.2 row \u00b7 {_tz_short(tz_name)}", "ts": now,
                    "stale_after_s": 600, "stale": False})
    return "ROWING PREVIEW", widgets
