#!/usr/bin/env python3
"""Refresh Ale's AIRE (TeamUp) calendar feed into a JSON supplement for the MFD display.

Read-only: fetches the public Google Calendar ICS for the imported AIRE schedule and
writes /var/lib/mfd-server/calendar-aire.json with every event labeled "Ale".
Requested by Justin Braun on Dec 20, 2026.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ICS_URL = os.environ.get("MFD_AIRE_ICS_URL", "").strip()  # private calendar feed URL; set in the environment, never commit it
OUT = "/var/lib/mfd-server/calendar-aire.json"
TZ = ZoneInfo("America/Chicago")


def unfold(text):
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def parse_dt(key, val):
    params = key.split(";")[1:]
    val = val.strip()
    if len(val) == 8 and "VALUE=DATE" in ";".join(params).upper() or (len(val) == 8 and val.isdigit()):
        d = datetime.strptime(val, "%Y%m%d").replace(tzinfo=TZ)
        return d, True
    if val.endswith("Z"):
        return datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc), False
    tz = TZ
    for p in params:
        if p.upper().startswith("TZID="):
            try:
                tz = ZoneInfo(p.split("=", 1)[1])
            except Exception:
                tz = TZ
    return datetime.strptime(val, "%Y%m%dT%H%M%S").replace(tzinfo=tz), False


def unescape(s):
    return s.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ").replace("\\N", " ").replace("\\\\", "\\").strip()


def main():
    if not ICS_URL:
        raise SystemExit("MFD_AIRE_ICS_URL is not set")
    with urllib.request.urlopen(ICS_URL, timeout=20) as r:
        text = r.read().decode("utf-8")
    if "BEGIN:VCALENDAR" not in text:
        raise RuntimeError("feed is not an ICS calendar")
    now = datetime.now(TZ)
    lo = (now - timedelta(days=2)).timestamp()
    hi = (now + timedelta(days=60)).timestamp()
    events = []
    cur = None
    for line in unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            try:
                if cur.get("STATUS", "").upper() == "CANCELLED" or "DTSTART" not in cur:
                    cur = None
                    continue
                st, all_day = parse_dt(cur["DTSTART"][0], cur["DTSTART"][1])
                if "DTEND" in cur:
                    en, _ = parse_dt(cur["DTEND"][0], cur["DTEND"][1])
                else:
                    en = st + (timedelta(days=1) if all_day else timedelta(hours=1))
                if en.timestamp() >= lo and st.timestamp() <= hi:
                    if all_day:
                        start_s, end_s = st.strftime("%Y-%m-%d"), en.strftime("%Y-%m-%d")
                    else:
                        start_s = st.astimezone(TZ).isoformat()
                        end_s = en.astimezone(TZ).isoformat()
                    events.append({
                        "start": start_s,
                        "end": end_s,
                        "all_day": all_day,
                        "summary": unescape(cur.get("SUMMARY", "(No title)")),
                        "calendar": "Ale",
                        "location": unescape(cur.get("LOCATION", "")),
                    })
            except Exception as exc:
                print("skip event:", exc, file=sys.stderr)
            cur = None
        elif cur is not None and ":" in line:
            k, v = line.split(":", 1)
            base = k.split(";", 1)[0].upper()
            if base in ("DTSTART", "DTEND"):
                cur[base] = (k, v)
            else:
                cur[base] = v
    events.sort(key=lambda e: e["start"])
    data = {
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source": "Ale's AIRE schedule (public Google Calendar import of TeamUp feed), read-only",
        "calendars": ["Ale"],
        "events": events,
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT)
    print(f"wrote {len(events)} events to {OUT}")


if __name__ == "__main__":
    main()
