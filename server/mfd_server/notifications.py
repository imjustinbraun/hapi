from __future__ import annotations

"""Notifications page (n1): urgent and important items, ECAM-style levels.

Added Dec 20, 2026 at Justin's request. Sources:
- Home Assistant (read-only, via the server's HA store and recorder history):
  alarm, locks, smoke/CO/glass-break/siren audio detections from the Protect cameras,
  CO2, PM2.5, offline house sensors, weather forecast (snow, ice, freeze).
- Trello snapshot (Braun Family Tasks): overdue cards, cards due today / this week,
  cards due within 24 h, open cards with no due date or no matching calendar event.
- Camera detections: person (smart detections) and dog barking, glass breaking,
  car horn (sound detections).
- Inbox file /var/lib/mfd-server/notifications-inbox.json for items other bots track
  (failed payments, cancellation deadlines, vehicle faults, service due, family texts,
  packages, parts). Nothing is shown from the inbox unless a bot writes it.

Levels: 3 = red master warning (row flashes), 2 = amber caution, 1 = advisory.
Per-item Silence and Dismiss (Dec 21, 2026, Justin): every row can be silenced (hidden
for 2 days, then back if still active) or dismissed (hidden until the condition clears
and happens again). Level 3 dismiss needs the two-step confirmation (formerly "override").
The master silence button only affects chimes (no chime output yet).
"""

import asyncio
import json
import logging
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp

log = logging.getLogger("mfd.notifications")

STATE_DIR = Path(os.environ.get("MFD_STATE_DIR", "/var/lib/mfd-server"))
INBOX_PATH = Path(os.environ.get("MFD_NOTIF_INBOX", str(STATE_DIR / "notifications-inbox.json")))
CONTROL_PATH = Path(os.environ.get("MFD_NOTIF_CONTROL", str(STATE_DIR / "notifications-control.json")))

PAGE_ID = "n1"
ROWS_PER_PAGE = 18          # same as the g1 agenda table
PAGE_S = 10
FLASH_PERIOD_S = 1.0
CONFIRM_WINDOW_S = 60      # second override step must follow within this time
OVERRIDE_MAX_AGE_S = 7 * 86400   # legacy (old level-3 overrides); no longer applied
SILENCE_S = 2 * 86400           # per-item Silence hides for 2 days
CLEAR_GRACE_S = 5 * 60          # absent this long (source available) = condition cleared
SEEN_WRITE_S = 60               # persist last_seen at most this often
HIDDEN_KEEP_S = 30 * 86400      # forget records whose condition cleared this long ago
EPISODE_DRIFT_S = 2.0           # ignore sub-2 s last_changed drift (HA restart)
TRACK_TICK_S = 5.0

DETECTION_WINDOW_S = 10 * 60    # camera detections stay listed this long after the latest one
                                # (Dec 22, 2026, Justin: was 2 h; camera detections clear after 10 min)
DOOR_CHANGE_WINDOW_S = 10 * 60  # DOOR UNLOCKED rows clear this long after the lock changed to unlocked
                                # (Dec 22, 2026, Justin: door unlock/lock changes clear after 10 min)
GROUP_GAP_S = 120

PM25_CAUTION = 35.0          # EPA 24-hr / USG standard; matches HA hvac_pm25_pause_ug
PM25_CAUTION_CLEAR = 20.0    # hysteresis clear; matches HA hvac_pm25_resume_ug
PM25_WARNING = 75.0          # serious smoke spike (Dec 24: LR 110, Office 212 vs 50 stove puff)
PM25_WARNING_CLEAR = 60.0    # hysteresis step-down from Warning to Caution
_pm25_level: dict[str, int] = {}

# Ecowitt WN1820B stale temperatures (Dec 24, 2026, Justin: "Can you add this as a
# caution & warning on n1?" after the iPhone alert "Ecowitt temps are stale").
# Source of truth is HA binary_sensor.ecowitt_data_stale (packages/hvac.yaml): on when any
# WN1820B temperature is unavailable or its last_reported is older than 30 minutes, which is
# when HVAC treats that room as missing. HA's phone alert fires once that sensor has been on
# for 15 minutes.
#   Level 2 CAUTION (amber): binary_sensor.ecowitt_data_stale is on.
#   Level 3 WARNING (red):   it has been on for >= 15 minutes (same moment as the phone alert).
# Both clear on the next evaluation after the sensor turns off (fresh data again).
ECOWITT_STALE = "binary_sensor.ecowitt_data_stale"
ECOWITT_WARNING_AFTER_S = 15 * 60
ECOWITT_ROOMS = {
    "sensor.wn1820b_indoor_temperature": "SUNROOM",
    "sensor.wn1820b_temperature_1": "SE GUEST",
    "sensor.wn1820b_temperature_2": "KITCHEN",
    "sensor.wn1820b_temperature_3": "ATTIC",
    "sensor.wn1820b_temperature_4": "GARAGE",
    "sensor.wn1820b_temperature_5": "SW GUEST",
    "sensor.wn1820b_temperature_6": "UP BATH",
    "sensor.wn1820b_temperature_7": "DINING",
    "sensor.wn1820b_temperature_8": "BASEMENT",
}
CO2_WARNING_PPM = 2000.0       # "CO2 beyond safe": sustained at or above this
CO2_CLEAR_PPM = 1800.0
FREEZE_F = 32.0

# Sunroom fireplace left on (Dec 22, 2026, Justin: "if it's in the 70's it's been left
# on ... N1 level 2 telling me to turn it off"). Level 2 CAUT, HOME, FOR JUSTIN, listed
# from 20:30 until 06:00 local while the sunroom is >= 70.0 F, unless it is a warm
# night outside (outdoor >= 65 F, or outdoor unavailable while the HVAC season is Summer).
SUNROOM_TEMP = "sensor.wn1820b_indoor_temperature"   # same sunroom sensor as H1
OUTDOOR_TEMPS = ("sensor.hvac_outdoor_temperature", "sensor.michigan_city_temperature")
HVAC_CONTROLLER = "sensor.hvac_controller"           # attributes.season: Winter / Summer / ...
SUNROOM_FIREPLACE_F = 70.0
SUNROOM_WARM_OUTDOOR_F = 65.0
SUNROOM_WINDOW_START = (20, 30)
SUNROOM_WINDOW_END = (6, 0)
SUNROOM_FIREPLACE_KEY = "sunroom_fireplace"

CAMERAS = {"driveway": "DRIVEWAY", "back_deck": "BACK DECK"}

# Level 3 candidates from the Protect cameras: sound of a smoke / CO alarm, glass break.
SOUND_WARNING_TYPES = {"smoke": "SMOKE ALARM SOUND", "co": "CO ALARM SOUND", "glass_break": "GLASS BREAK"}
SOUND_NOTICE_TYPES = {"bark": "DOG BARKING", "car_horn": "CAR HORN", "siren": "SIREN SOUND"}

LOCKS = (("lock.kitchen", "KITCHEN"), ("lock.lr006sl_lock_mechanism", "LOCK LR006SL"))
ALARM = "alarm_control_panel.gaia_gardens_alarm"
CO2 = "sensor.master_bedroom_aqm_co2_clean"
PM25 = (
    ("sensor.living_room_aqm_pm25", "LIVING ROOM"),
    ("sensor.office_aqm_pm25", "OFFICE"),
    ("sensor.core_600s_series_pm2_5", "CORE 600S"),
)
# House sensors/devices whose loss is a house problem. (Legacy "Front Door (leg)"
# entities and phones are left out: they are permanently unavailable.)
OFFLINE_WATCH = (
    (ALARM, "ALARM PANEL"),
    ("lock.kitchen", "KITCHEN LOCK"),
    ("binary_sensor.contact_sensor_b9bc_2", "FRONT DOOR SENSOR"),
    ("binary_sensor.contact_sensor_25b2_2", "KITCHEN DOOR SENSOR"),
    ("binary_sensor.contact_sensor_2663_2", "SUNROOM DOOR SENSOR"),
    ("binary_sensor.contact_sensor_be8c_2", "OFFICE DOOR SENSOR"),
    ("sensor.master_bedroom_aqm_co2", "MASTER BEDROOM AQM"),
    ("sensor.living_room_aqm_pm25", "LIVING ROOM AQM"),
    ("sensor.office_aqm_pm25", "OFFICE AQM"),
    ("weather.forecast_home", "WEATHER"),
    ("binary_sensor.hvac_t_relay_status", "HVAC T-RELAY"),
)

DONE_LISTS = {"done today", "done", "bot projects: done"}

INBOX_KINDS = {
    "failed_payment": ("PAYMENT", 2),
    "cancel_deadline": ("CANCEL BY", 1),
    "vehicle_fault": ("VEHICLE", 2),
    "service_overdue": ("SERVICE", 2),
    "family_text": ("TEXT", 1),
    "due_24h": ("DUE", 1),
    "package": ("PACKAGE", 1),
    "parts": ("PARTS", 1),
    "other": ("NOTICE", 1),
}


@dataclass
class Item:
    id: str
    level: int
    text: str
    who: str
    when: str
    sort_ts: float = 0.0
    source: str = ""
    episode: str = ""      # changes when the same condition happens again
    # Domain category (Dec 22, 2026): independent of level. "" = auto-classify.
    category: str = ""
    kind: str = ""         # inbox kind, when the item came from the inbox
    labels: tuple = ()     # Trello card labels

    @property
    def okey(self) -> str:
        return f"{self.id}|{self.episode}" if self.episode else self.id


# ---------------------------------------------------------------- detection history
class EventHistory:
    """Recent Protect smart (person) and sound detections from recorder history."""

    def __init__(self, ha_url: str, ha_token: str) -> None:
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token
        # list of (ts, camera, kind)
        self.events: list[tuple[float, str, str]] = []
        self.last_ok_ts = 0
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        if not self.ha_token:
            return
        while not self._stop.is_set():
            try:
                await self.refresh_once()
            except Exception as exc:
                log.warning("Notification detection history refresh failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    async def refresh_once(self) -> None:
        now = datetime.now(timezone.utc)
        ids = []
        for cam in CAMERAS:
            ids += [f"event.{cam}_smart_detection", f"event.{cam}_sound_detection"]
        headers = {"Authorization": f"Bearer {self.ha_token}"}
        found: dict[tuple[str, str, str], tuple[float, str, str]] = {}
        ok = True
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            for dd in (1, 0):
                a = now - timedelta(days=dd)
                b = min(a + timedelta(days=1), now + timedelta(minutes=1))
                url = (f"{self.ha_url}/api/history/period/{quote(a.isoformat(), safe='')}"
                       f"?end_time={quote(b.isoformat(), safe='')}&filter_entity_id={','.join(ids)}")
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        ok = False
                        continue
                    data = await resp.json()
                for series in data:
                    for p in series or []:
                        eid = p.get("entity_id", "")
                        m = re.match(r"event\.(.+)_(smart|sound)_detection$", eid)
                        if not m or m.group(1) not in CAMERAS:
                            continue
                        etype = (p.get("attributes") or {}).get("event_type")
                        state = str(p.get("state", ""))
                        if not etype or not state[:4].isdigit():
                            continue
                        try:
                            ts = datetime.fromisoformat(state).timestamp()
                        except ValueError:
                            continue
                        found[(state, eid, etype)] = (ts, m.group(1), etype)
        if ok or found:
            self.events = sorted(found.values())
        if ok:
            self.last_ok_ts = int(time.time())


HISTORY: EventHistory | None = None
FLASH_OFF = False   # set by the server flash loop: hide level 3 row text this phase


# ---------------------------------------------------------------- persistent control state
class Control:
    """Silence flag, level-3 overrides and one-time chime bookkeeping (JSON file)."""

    def __init__(self, path: Path = CONTROL_PATH) -> None:
        self.path = path
        self.data: dict = {"silenced": False, "silenced_ts": 0, "silenced_by": "",
                           "overrides": {}, "pending": {}, "chimed": {}}
        self._mtime = -1.0
        self.load()

    def load(self) -> None:
        try:
            mt = self.path.stat().st_mtime
        except OSError:
            return
        if mt == self._mtime:
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                self.data.update(d)
            self._mtime = mt
        except Exception as exc:
            log.warning("Notifications control file unreadable: %s", type(exc).__name__)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".notif-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o644)
        except OSError:
            pass
        self._mtime = self.path.stat().st_mtime

    # silence
    @property
    def silenced(self) -> bool:
        self.load()
        return bool(self.data.get("silenced"))

    def set_silenced(self, on: bool, by: str) -> None:
        self.load()
        self.data.update(silenced=bool(on), silenced_ts=int(time.time()), silenced_by=by)
        self.save()

    # overrides (two-step)
    def overrides(self) -> dict:
        self.load()
        return dict(self.data.get("overrides") or {})

    def arm_override(self, okey: str, by: str, level: int = 3, it: "Item | None" = None) -> str:
        self.load()
        tok = secrets.token_hex(8)
        pend = {k: v for k, v in (self.data.get("pending") or {}).items()
                if time.time() - v.get("ts", 0) < CONFIRM_WINDOW_S}
        pend[tok] = {"okey": okey, "ts": time.time(), "by": by, "level": level}
        if it is not None:
            pend[tok]["item"] = {"id": it.id, "episode": it.episode or "", "source": it.source,
                                 "text": it.text, "who": it.who, "when": it.when}
        self.data["pending"] = pend
        self.save()
        return tok

    def confirm_override(self, tok: str, by: str) -> str | None:
        """Second step of a level 3 dismiss. Returns the confirmed key."""
        self.load()
        p = (self.data.get("pending") or {}).pop(tok, None)
        if not p or time.time() - p.get("ts", 0) > CONFIRM_WINDOW_S:
            self.save()
            return None
        meta = p.get("item")
        it = Item(meta["id"], int(p.get("level") or 3), meta.get("text", ""), meta.get("who", ""),
                  meta.get("when", ""), source=meta.get("source", ""), episode=meta.get("episode", "")) if meta else None
        self._hide(p["okey"], "dismiss", by, int(p.get("level") or 3), it)
        self.save()
        return p["okey"]

    # per-item silence / dismiss records
    def hidden(self) -> dict:
        self.load()
        return dict(self.data.get("hidden") or {})

    def _hide(self, key: str, mode: str, by: str, level: int, it: "Item | None" = None) -> None:
        now = time.time()
        h = self.data.setdefault("hidden", {})
        rec = dict(h.get(key) or {})
        rec.update(mode=mode, ts=int(now), by=by, level=level)
        if mode == "silence":
            rec["until"] = int(now + SILENCE_S)
        else:
            rec.pop("until", None)
        rec.pop("legacy_override", None)
        if it is not None:
            rec.update(id=it.id, episode=it.episode or "", source=it.source, text=it.text,
                       who=it.who, when=it.when)
        else:
            rec.setdefault("id", key.split("|", 1)[0])
            if "|" in key:
                rec.setdefault("episode", key.split("|", 1)[1])
        rec["last_seen"] = now
        rec["absent_since"] = None
        rec.pop("absent_paused", None)
        rec["cleared"] = False
        h[key] = rec
        (self.data.get("overrides") or {}).pop(key, None)

    def hide_item(self, it: "Item", mode: str, by: str) -> None:
        self.load()
        self._hide(it.okey, mode, by, it.level, it)
        self.save()

    def show_again(self, key: str) -> bool:
        self.load()
        h = self.data.get("hidden") or {}
        ov = self.data.get("overrides") or {}
        found = key in h or key in ov
        h.pop(key, None)
        ov.pop(key, None)
        if found:
            self.save()
        return found

    def clear_override(self, okey: str) -> None:
        self.show_again(okey)

    def prune_overrides(self, active_okeys: set[str]) -> None:
        """Legacy no-op: hidden records are ended by evaluate_hidden(), not by a time limit."""
        return


CONTROL = Control()


# ---------------------------------------------------------------- helpers
def _age(ts: float, now: float) -> str:
    s = max(0, int(now - ts))
    if s < 60:
        return f"{s}S AGO"
    if s < 3600:
        return f"{s // 60} MIN AGO"
    if s < 86400:
        h = s // 3600
        m = (s % 3600) // 60
        return f"{h}H{m:02d} AGO" if m else f"{h}H AGO"
    return f"{s // 86400}D AGO"


def _fmt_day(d, today) -> str:
    if d == today:
        return "TODAY"
    if d == today + timedelta(days=1):
        return "TOMORROW"
    return d.strftime("%a %m/%d").upper()


def _state(store, eid):
    return store.get(eid) if store is not None else None


def _is_on(store, eid) -> bool:
    st = _state(store, eid)
    return bool(st and st.state.lower() == "on")


def _ascii(text: str) -> str:
    return (text or "").replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'").replace("\u2018", "'")


def _fit(text: str, n: int) -> str:
    text = _ascii(text)
    return text if len(text) <= n else text[: max(0, n - 1)] + "\u2026"


_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "to", "for", "and", "of", "in", "on", "at", "with", "my"}


def _tokens(s: str) -> set[str]:
    return {w for w in _WORD.findall((s or "").lower()) if w not in _STOP}


def _matches_calendar(card_name: str, summaries: list[str]) -> bool:
    ct = _tokens(card_name)
    if not ct:
        return False
    cn = " ".join(_WORD.findall(card_name.lower()))
    for s in summaries:
        sn = " ".join(_WORD.findall((s or "").lower()))
        if cn and (cn in sn or (len(sn) >= 6 and sn in cn)):
            return True
        st = _tokens(s)
        if st and len(ct & st) / max(1, min(len(ct), len(st))) >= 0.6:
            return True
    return False


def _card_due(card, tz: ZoneInfo):
    """Return (datetime, date_only) for a Trello card due, or None."""
    raw = getattr(card, "due_raw", None) or card.due
    if not raw:
        return None
    raw = str(raw)
    try:
        if "T" in raw:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(tz)
            # Trello all-day style dues are often set to 23:59 local.
            return dt, (dt.hour, dt.minute) in ((23, 59), (0, 0))
        if re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
            d = datetime.fromisoformat(raw).replace(tzinfo=tz)
            return d.replace(hour=23, minute=59), True
        if re.match(r"^\d{2}/\d{2}$", raw):
            now = datetime.now(tz)
            d = datetime(now.year, int(raw[:2]), int(raw[3:]), 23, 59, tzinfo=tz)
            return d, True
    except ValueError:
        return None
    return None


def _who_for_card(card) -> str:
    from .pages import _member_short
    names = [_member_short(m) for m in (getattr(card, "members", ()) or ())]
    names = [n for n in names if n]
    if not names:
        names = [str(x).strip().upper() for x in (card.labels or ()) if str(x).strip() and str(x).lower() != "routine"]
    return "/".join(dict.fromkeys(names)) or "FAMILY"


# ---------------------------------------------------------------- domain categories
# Dec 22, 2026, approved by Justin: nine colour-coded domain chips on N1.
# A category says WHAT an item is about. It is strictly separate from the severity
# level (3 master warning / 2 caution / 1 advisory), which keeps control of grouping,
# order, the red/amber indicators, Silence/Dismiss and the chime.
NOTIFICATION_CATEGORIES: dict[str, dict] = {
    "PKG":    {"label": "Packages",          "rgb": (90, 200, 255)},   # bright sky blue
    "SALE":   {"label": "Pickups / Sales",   "rgb": (235, 90, 210)},   # magenta
    "HOME":   {"label": "Home / Systems",    "rgb": (70, 225, 220)},   # cyan
    "YARD":   {"label": "Property & Forest", "rgb": (70, 215, 115)},   # emerald green
    "GARAGE": {"label": "Garage / Fleet",    "rgb": (175, 190, 210)},  # steel / silver
    "BILLS":  {"label": "Bills & Renewals",  "rgb": (180, 120, 255)},  # purple
    "HEALTH": {"label": "Health & Training", "rgb": (55, 190, 175)},   # teal
    "COMMS":  {"label": "Messages & RSVPs",  "rgb": (95, 145, 255)},   # royal blue
    "ADMIN":  {"label": "Admin / Deadlines", "rgb": (235, 240, 245)},  # white
}
CATEGORY_ORDER = tuple(NOTIFICATION_CATEGORIES)

# Names accepted in an explicit "category" field or a [TAG] in the text.
_CATEGORY_ALIASES = {
    "PKG": "PKG", "PACKAGE": "PKG", "PACKAGES": "PKG", "DELIVERY": "PKG",
    "SALE": "SALE", "SALES": "SALE", "PICKUP": "SALE", "PICKUPS": "SALE", "MARKETPLACE": "SALE",
    "HOME": "HOME", "SYSTEMS": "HOME", "HOUSE": "HOME",
    "YARD": "YARD", "PROPERTY": "YARD", "FOREST": "YARD", "OUTDOOR": "YARD",
    "GARAGE": "GARAGE", "FLEET": "GARAGE", "VEHICLE": "GARAGE", "VEHICLES": "GARAGE",
    "BILLS": "BILLS", "BILL": "BILLS", "BILLING": "BILLS", "PAYMENTS": "BILLS", "SUBSCRIPTIONS": "BILLS",
    "HEALTH": "HEALTH", "TRAINING": "HEALTH", "FITNESS": "HEALTH",
    "COMMS": "COMMS", "MESSAGES": "COMMS", "RSVP": "COMMS", "RSVPS": "COMMS",
    "ADMIN": "ADMIN", "DEADLINES": "ADMIN",
}

# Bot labels (Trello / bot notifications) -> default category.
BOT_CATEGORY = {
    "LEROY": "SALE", "ARTHUR": "GARAGE", "HENRY": "BILLS", "CHARLES": "HEALTH",
    "EUGENE": "COMMS", "CLIFFORD": "YARD", "BUFORD": "HOME", "ELMER": "ADMIN",
}

# Inbox kinds -> category (used when the bot did not set one).
INBOX_KIND_CATEGORY = {
    "failed_payment": "BILLS", "cancel_deadline": "BILLS", "vehicle_fault": "GARAGE",
    "service_overdue": "GARAGE", "family_text": "COMMS", "package": "PKG", "parts": "GARAGE",
}

# Keyword overrides, checked in this order (first match wins), on whole words.
_KEYWORD_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("PKG", ("package", "packages", "parcel", "parcels", "tracking", "usps", "ups", "fedex", "dhl",
             "delivery", "deliveries", "delivered", "in transit", "in-transit", "shipment", "shipments",
             "out for delivery", "return label", "amazon order", "orders")),
    ("SALE", ("marketplace", "fb marketplace", "buyer", "buyers", "pickup", "pickups", "pick up",
              "sale", "sales", "sell", "selling", "listing", "listed")),
    ("BILLS", ("bill", "bills", "invoice", "invoices", "renewal", "renewals", "renew", "subscription",
               "subscriptions", "payment", "payments", "autopay", "refund", "reimbursement",
               "reimburse", "membership", "premium", "tax", "taxes", "fsa", "hsa")),
    ("GARAGE", ("oil change", "oil", "tire", "tires", "car", "cars", "lexus", "tesla", "land cruiser",
                "cruiser", "rx350", "chainsaw", "chainsaws", "mower", "mowers", "snowblower",
                "generator", "log splitter", "woodchipper", "chipper", "pressure washer", "vehicle",
                "vehicles", "truck", "registration", "stihl", "deere", "tractor", "garage", "garage door")),
    ("HEALTH", ("workout", "workouts", "rowing", "row", "yoga", "weigh", "weigh-in", "weigh-ins",
                "weight", "prescription", "doctor", "dentist", "dental", "medical", "lab results",
                "fasting", "back pain", "pain", "physical therapy", "checkup", "check-up", "vo2",
                "training", "gym", "nourish", "nutrition", "sleep")),
    ("COMMS", ("text", "texts", "rsvp", "rsvps", "reply", "replies", "missed call", "invitation",
               "invite", "voicemail")),
    ("YARD", ("weather", "freeze", "frost", "snow", "ice", "wind", "storm", "yard", "garden",
              "gardening", "fence", "fencing", "firewood", "lawn", "leaves", "mulch", "trees",
              "tree", "gutters", "sprinkler", "irrigation")),
    ("HOME", ("hvac", "furnace", "woodstove", "wood stove", "thermostat", "nest", "t-relay", "trelay",
              "door", "doors", "lock", "locks", "camera", "cameras", "alarm", "network", "wifi",
              "wi-fi", "power", "electric", "electrics", "electrical", "sensor", "sensors", "leak",
              "water heater", "sump", "air quality", "smoke", "filter", "filters")),
)
_KEYWORD_RES = tuple(
    (code, re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(k) for k in kws) + r")(?![a-z0-9])"))
    for code, kws in _KEYWORD_RULES
)
_TAG_RE = re.compile(r"\[\s*([A-Za-z][A-Za-z /&-]{1,20}?)\s*\]")


def normalize_category(value) -> str | None:
    """Return a category code for a code/label/alias, or None."""
    if value is None:
        return None
    key = str(value).strip().upper()
    if not key:
        return None
    return _CATEGORY_ALIASES.get(key)


def tag_category(text: str) -> str | None:
    """Category from a [PKG] / [Packages]-style tag in text, or None."""
    for m in _TAG_RE.finditer(text or ""):
        code = normalize_category(m.group(1))
        if code:
            return code
    return None


def _keyword_category(text: str) -> str | None:
    t = (text or "").lower()
    for code, rx in _KEYWORD_RES:
        if rx.search(t):
            return code
    return None


def classify_fields(text: str = "", who: str = "", source: str = "", item_id: str = "",
                   kind: str = "", labels=(), explicit: str = "") -> str:
    """Pick the domain category code for a notification.

    Order: explicit category field > [TAG] in the text > source defaults (house
    systems from Home Assistant / cameras, weather -> YARD) > inbox kind >
    keyword overrides > bot label > ADMIN.
    """
    code = normalize_category(explicit)
    if code:
        return code
    code = tag_category(text)
    if code:
        return code
    src = (source or "").lower()
    iid = item_id or ""
    if src == "weather" or iid.startswith("wx_"):
        return "YARD"
    if src in ("ha", "protect") or (not src and iid.split(":", 1)[0] in (
            "alarm_triggered", "co2_high", "pm25_warn", "pm25_caut", "ecowitt_warn", "ecowitt_caut", "snd", "det", "alarm_unavailable",
            "unlocked", "offline", "ha_disconnected")):
        return "HOME"
    if src == "inbox" or iid.startswith("inbox:"):
        code = INBOX_KIND_CATEGORY.get(kind or "")
        if code:
            return code
    code = _keyword_category(text)
    if code:
        return code
    owners = [w.strip().upper() for w in re.split(r"[/,]", who or "") if w.strip()]
    owners += [str(x).strip().upper() for x in (labels or ())]
    for o in owners:
        if o in BOT_CATEGORY:
            return BOT_CATEGORY[o]
    return "ADMIN"


def classify(it: "Item") -> str:
    return classify_fields(it.text, it.who, it.source, it.id, getattr(it, "kind", ""),
                           getattr(it, "labels", ()), getattr(it, "category", ""))


def category_info(code: str) -> dict:
    code = normalize_category(code) or "ADMIN"
    c = NOTIFICATION_CATEGORIES[code]
    r, g, b = c["rgb"]
    return {"category": code, "category_label": c["label"], "category_color": [r, g, b],
            "category_hex": "#{:02x}{:02x}{:02x}".format(r, g, b)}


def categories_table() -> list[dict]:
    return [category_info(code) for code in CATEGORY_ORDER]


# ---------------------------------------------------------------- inbox
def read_inbox(now: float, tz: ZoneInfo) -> tuple[list[Item], str]:
    """Items written by other bots. Missing file = no items."""
    try:
        raw = json.loads(INBOX_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], ""
    except Exception as exc:
        return [], f"inbox unreadable ({type(exc).__name__})"
    entries = raw.get("items", []) if isinstance(raw, dict) else raw
    out: list[Item] = []
    for i, e in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(e, dict) or e.get("resolved") is True or e.get("active") is False:
            continue
        exp = e.get("expires")
        if exp:
            try:
                if datetime.fromisoformat(str(exp).replace("Z", "+00:00")).timestamp() < now:
                    continue
            except ValueError:
                pass
        kind = str(e.get("kind", "other"))
        cat, default_level = INBOX_KINDS.get(kind, INBOX_KINDS["other"])
        try:
            level = int(e.get("level", default_level))
        except (TypeError, ValueError):
            level = default_level
        level = min(3, max(1, level))
        who = _ascii(str(e.get("who", "") or "")).upper()
        text = _ascii(str(e.get("text", "") or ""))
        if kind == "family_text":
            sender = _ascii(str(e.get("from", "") or text or "FAMILY")).upper()
            text = f"{sender}: WAITING ON A REPLY"
            who = who or "FAMILY"
        else:
            text = f"{cat}: {text}" if text else cat
        when = _ascii(str(e.get("when", "") or ""))
        if not when and e.get("due"):
            try:
                d = datetime.fromisoformat(str(e["due"]).replace("Z", "+00:00"))
                if d.tzinfo is None:
                    d = d.replace(tzinfo=tz)
                when = "DUE " + d.astimezone(tz).strftime("%a %m/%d").upper()
            except ValueError:
                when = "DUE " + str(e["due"]).upper()
        since = e.get("since")
        sort_ts = now
        if since:
            try:
                sort_ts = datetime.fromisoformat(str(since).replace("Z", "+00:00")).timestamp()
                if not when:
                    when = _age(sort_ts, now)
            except ValueError:
                pass
        explicit = ""
        for fld in ("category", "cat", "domain"):
            if e.get(fld):
                explicit = str(e.get(fld))
                break
        it = Item(id="inbox:" + str(e.get("id") or f"{kind}-{i}"), level=level, text=text,
                  who=who or "FAMILY", when=when, sort_ts=sort_ts, source="inbox",
                  episode=str(since or ""), kind=kind)
        it.category = normalize_category(explicit) or ""
        if not it.category:
            # A [PKG]-style tag in the bot's text or title also sets the category.
            it.category = tag_category(" ".join(str(e.get(k) or "") for k in ("text", "title", "from"))) or ""
        out.append(it)
    return out, ""


# ---------------------------------------------------------------- collector
_offline_since: dict[str, float] = {}
_co2_warned = False


def sunroom_fireplace_item(store, now: float, tz: ZoneInfo) -> "Item | None":
    """Level 2 alert when the sunroom is in the 70s (fireplace left on) after 8:30 PM.

    Listed when ALL of these hold:
    - local time is 20:30-23:59 or 00:00-05:59 (clears at 06:00);
    - sunroom temperature (sensor.wn1820b_indoor_temperature) >= 70.0 F (clears below 70.0);
    - it is not a warm night: outdoor temperature < 65 F. If the outdoor temperature is
      unavailable, the alert is suppressed only when the HVAC season is Summer
      (fails open, i.e. alerts, in Winter / Shoulder / unknown season).
    Stable key SUNROOM_FIREPLACE_KEY: Silence / Dismiss apply to it, and once the
    condition clears (daytime or sunroom cooled) a later night counts as a new occurrence.
    """
    if store is None:
        return None
    lt = datetime.fromtimestamp(now, tz)
    hm = (lt.hour, lt.minute)
    if not (hm >= SUNROOM_WINDOW_START or hm < SUNROOM_WINDOW_END):
        return None
    temp = store.get_float(SUNROOM_TEMP)
    if temp is None or temp < SUNROOM_FIREPLACE_F:
        return None
    outdoor = None
    for eid in OUTDOOR_TEMPS:
        outdoor = store.get_float(eid)
        if outdoor is not None:
            break
    if outdoor is not None:
        if outdoor >= SUNROOM_WARM_OUTDOOR_F:
            return None
    else:
        ctrl = _state(store, HVAC_CONTROLLER)
        season = str(((ctrl.attributes or {}).get("season") if ctrl is not None else "") or "").strip().lower()
        if season == "summer":
            return None
    return Item(SUNROOM_FIREPLACE_KEY, 2, f"SUNROOM {temp:.1f}F - TURN OFF FIREPLACE", "JUSTIN",
                "AFTER 8:30 PM", now, "ha", category="HOME")


def _ecowitt_age_text(minutes: float) -> str:
    m = max(0, int(minutes))
    if m < 60:
        return f"{m}M"
    if m < 48 * 60:
        return f"{m // 60}H{m % 60:02d}M"
    return f"{m // 1440}D"


def ecowitt_stale_status(store, now: float) -> tuple[int, str, float, int]:
    """Return (level, stale-room label, stale minutes, stale room count) for the WN1820B console.

    level 0 = fresh, 2 = caution (HA stale flag on), 3 = warning (flag on >= 15 min).
    """
    st = _state(store, ECOWITT_STALE)
    if st is None or st.state.lower() != "on":
        return 0, "", 0.0, 0
    since = st.last_changed_ts or now
    level = 3 if now - since >= ECOWITT_WARNING_AFTER_S else 2
    attrs = st.attributes or {}
    ents = attrs.get("stale_entities") or []
    if isinstance(ents, str):
        ents = [e.strip().strip("'\"") for e in ents.strip("[]").split(",") if e.strip()]
    names = [ECOWITT_ROOMS.get(str(e), str(e).replace("sensor.wn1820b_", "").upper()) for e in ents]
    if not names:
        label = "WN1820B"
    elif len(names) >= len(ECOWITT_ROOMS):
        label = "ALL ROOMS"
    elif len(names) <= 2:
        label = "+".join(names)
    else:
        label = f"{len(names)} ROOMS"
    try:
        age_min = float(attrs.get("max_age_min"))
    except (TypeError, ValueError):
        age_min = (now - since) / 60.0
    if age_min >= 1500:          # HA uses 99999 s when a sensor has never reported
        age_min = (now - since) / 60.0
    return level, label, age_min, len(names)


def ecowitt_stale_item(store, now: float) -> Item | None:
    level, label, age_min, n_stale = ecowitt_stale_status(store, now)
    if level == 0:
        return None
    st = _state(store, ECOWITT_STALE)
    since = (st.last_changed_ts if st is not None else 0) or now
    word = "WARNING" if level == 3 else "CAUTION"
    text = f"ECOWITT {word}: {label} STALE {_ecowitt_age_text(age_min)}"
    if len(text) > 36 and n_stale >= 2:
        text = f"ECOWITT {word}: {n_stale} ROOMS STALE {_ecowitt_age_text(age_min)}"
    if len(text) > 36:
        text = f"ECOWITT {word}: WN1820B STALE {_ecowitt_age_text(age_min)}"
    return Item("ecowitt_warn" if level == 3 else "ecowitt_caut", level, text, "HOME", "NOW", now, "ha",
                episode=str(int(since)), category="HOME")


def collect(store, cal, trello, tz_name: str, now: float | None = None,
            history: EventHistory | None = None) -> list[Item]:
    global _co2_warned, _last_collect_ts
    now = time.time() if now is None else now
    _last_collect_ts = time.time()
    tz = ZoneInfo(tz_name)
    today = datetime.fromtimestamp(now, tz).date()
    items: list[Item] = []

    # ---- Level 3: safety
    alarm = _state(store, ALARM)
    if alarm and alarm.state.lower() == "triggered":
        items.append(Item("alarm_triggered", 3, "INTRUSION: SECURITY ALARM TRIGGERED", "HOME",
                          _age(alarm.last_changed_ts or now, now), alarm.last_changed_ts or now, "ha",
                          episode=str(alarm.last_changed_ts)))
    co2 = store.get_float(CO2) if store is not None else None
    if co2 is not None:
        if co2 >= CO2_WARNING_PPM:
            _co2_warned = True
        elif co2 < CO2_CLEAR_PPM:
            _co2_warned = False
        if _co2_warned:
            items.append(Item("co2_high", 3, f"CO2 HIGH: MASTER BEDROOM {round(co2)} PPM", "HOME", "NOW", now, "ha"))
    for eid, room in PM25:
        v = store.get_float(eid) if store is not None else None
        if v is None:
            continue
        prev = _pm25_level.get(eid, 0)
        if v >= PM25_WARNING or (prev == 3 and v >= PM25_WARNING_CLEAR):
            lv = 3
        elif v >= PM25_CAUTION or (prev >= 2 and v >= PM25_CAUTION_CLEAR):
            lv = 2
        else:
            lv = 0
        _pm25_level[eid] = lv
        if lv == 3:
            items.append(Item(f"pm25_warn:{eid}", 3, f"PM2.5 WARNING: {room} {round(v)} UG/M3", "HOME", "NOW", now, "ha", category="HOME"))
        elif lv == 2:
            items.append(Item(f"pm25_caut:{eid}", 2, f"PM2.5 CAUTION: {room} {round(v)} UG/M3", "HOME", "NOW", now, "ha", category="HOME"))

    # Ecowitt WN1820B stale room temperatures (Dec 24, 2026, Justin)
    eco = ecowitt_stale_item(store, now)
    if eco is not None:
        items.append(eco)

    hist = history if history is not None else HISTORY
    events = list(hist.events) if hist is not None else []

    # Group camera events per (camera, type): [start, last, count]
    groups: dict[tuple[str, str], list[list[float]]] = {}
    for ts, cam, etype in events:
        gl = groups.setdefault((cam, etype), [])
        if gl and ts - gl[-1][1] <= GROUP_GAP_S:
            gl[-1][1] = ts
            gl[-1][2] += 1
        else:
            gl.append([ts, ts, 1])

    def recent(cam_types, window):
        out = []
        for (cam, etype), gl in groups.items():
            if etype not in cam_types:
                continue
            for g in gl:
                if g[1] >= now - window:
                    out.append((cam, etype, g))
        return out

    for cam, etype, g in recent(set(SOUND_WARNING_TYPES), DETECTION_WINDOW_S):
        cnt = f" (X{int(g[2])})" if g[2] > 1 else ""
        items.append(Item(f"snd:{cam}:{etype}:{int(g[0])}", 3,
                          f"{SOUND_WARNING_TYPES[etype]}{cnt} - {CAMERAS[cam]} CAMERA", "HOME",
                          _age(g[1], now), g[1], "protect"))

    # ---- Level 2: house problems
    if alarm and alarm.state.lower() in ("unavailable",):
        items.append(Item("alarm_unavailable", 2, "ALARM PANEL UNAVAILABLE", "HOME",
                          _age(alarm.last_changed_ts or now, now), alarm.last_changed_ts or now, "ha"))
    # Door locks (Dec 22, 2026, Justin: door unlock/lock changes clear after 10 min).
    # N1 has no separate "locked" event row; the only lock notification is the level 2
    # "DOOR UNLOCKED" row, which marks the change to unlocked. It used to stay listed for
    # as long as the lock stayed unlocked (indefinitely). Now it is listed only while the
    # lock is unlocked AND that change happened less than DOOR_CHANGE_WINDOW_S (10 min)
    # ago, so a door that stays unlocked stops being a nuisance alarm after 10 minutes.
    # Locking clears it immediately (as before). A later unlock is a new change
    # (new last_changed, new episode) and is listed again for 10 minutes.
    # If HA gives no change time, the row is kept (cannot tell its age).
    for eid, name in LOCKS:
        st = _state(store, eid)
        if st and st.state.lower() in ("unlocked", "open", "unlocking"):
            changed = st.last_changed_ts
            if changed and now - changed >= DOOR_CHANGE_WINDOW_S:
                continue
            items.append(Item(f"unlocked:{eid}", 2, f"DOOR UNLOCKED: {name}", "HOME",
                              _age(st.last_changed_ts or now, now), st.last_changed_ts or now, "ha",
                              episode=str(st.last_changed_ts)))
    for eid, name in OFFLINE_WATCH:
        st = _state(store, eid)
        if st is not None and st.state.lower() == "unavailable":
            since = st.last_changed_ts or now
            items.append(Item(f"offline:{eid}", 2, f"OFFLINE: {name}", "HOME", _age(since, now), since, "ha"))
    if store is not None and not store.connected:
        items.append(Item("ha_disconnected", 2, "HOME ASSISTANT CONNECTION LOST", "HOME", "NOW", now, "ha"))

    # Weather: snow / ice / freeze in the next ~48 h (daily forecast from weather.forecast_home)
    for d in (getattr(store, "weather_forecast", None) or [])[:6]:
        try:
            dt = datetime.fromisoformat(str(d.get("datetime")).replace("Z", "+00:00")).astimezone(tz)
        except (TypeError, ValueError):
            continue
        day = dt.date()
        if day < today:
            continue
        cond = str(d.get("condition", "")).lower()
        low = d.get("templow")
        label = _fmt_day(day, today)
        when = label + (f" LOW {round(low)}F" if isinstance(low, (int, float)) else "")
        if any(k in cond for k in ("snow", "hail")) or cond in ("snowy", "snowy-rainy"):
            items.append(Item(f"wx_snow:{day}", 2, f"WEATHER: {cond.replace('-', ' ').upper()} FORECAST {label}", "HOME", when, dt.timestamp(), "weather"))
        elif isinstance(low, (int, float)) and low <= FREEZE_F:
            items.append(Item(f"wx_freeze:{day}", 2, f"WEATHER: FREEZE EXPECTED {label}", "HOME", when, dt.timestamp(), "weather"))

    # Sunroom fireplace left on (Dec 22, 2026, Justin)
    fp = sunroom_fireplace_item(store, now, tz)
    if fp is not None:
        items.append(fp)

    # ---- Trello
    if trello is not None and getattr(trello, "configured", False):
        summaries = [e.summary for e in (cal.events if cal is not None else [])]
        week_end = today + timedelta(days=6)
        seen_cards: set[str] = set()
        for idx, c in enumerate(trello.cards):
            if c.list_name.strip().lower() in DONE_LISTS or c.due_complete:
                continue
            name = _ascii(c.name)
            who = _who_for_card(c)
            clabels = tuple(str(x) for x in (getattr(c, "labels", ()) or ()))
            key = f"trello:{c.list_name}:{name}"
            if key in seen_cards:
                continue
            seen_cards.add(key)
            due = _card_due(c, tz)
            cat = (c.labels[0].upper() if c.labels else c.list_name.upper())
            if due is not None:
                dt, date_only = due
                dd = dt.date()
                due_txt = _fmt_day(dd, today) + ("" if date_only else " " + dt.strftime("%H:%M"))
                if dt.timestamp() < now and not (date_only and dd == today):
                    days = (today - dd).days
                    items.append(Item(key, 2, f"OVERDUE TASK: {name}", who,
                                      f"DUE {_fmt_day(dd, today)}" + (f" ({days}D)" if days > 0 else ""),
                                      dt.timestamp(), "trello", labels=clabels))
                    continue
                if dt.timestamp() - now <= 86400:
                    items.append(Item(key, 1, f"DUE WITHIN 24H: {cat}", who, "DUE " + due_txt, dt.timestamp(), "trello", labels=clabels))
                    continue
                if dd <= week_end:
                    items.append(Item(key, 1, f"TASK DUE: {name}", who, "DUE " + due_txt, dt.timestamp(), "trello", labels=clabels))
                    continue
            if due is None:
                # No due date on the card: only flag it if it is not on the calendar either.
                if not _matches_calendar(c.name, summaries):
                    items.append(Item(key, 1, f"UNSCHEDULED: {name}", who, c.list_name.upper(), now + idx, "trello", labels=clabels))
            elif not _matches_calendar(c.name, summaries):
                items.append(Item(key, 1, f"UNSCHEDULED: {name}", who, "DUE " + due_txt, dt.timestamp(), "trello", labels=clabels))

    # ---- Camera detections (level 1)
    det_types = {"person": "PERSON DETECTED"}
    det_types.update({k: v for k, v in SOUND_NOTICE_TYPES.items()})
    for cam, etype, g in recent(set(det_types), DETECTION_WINDOW_S):
        cnt = f" (X{int(g[2])})" if g[2] > 1 else ""
        items.append(Item(f"det:{cam}:{etype}:{int(g[0])}", 1, f"CAMERA: {det_types[etype]}{cnt} - {CAMERAS[cam]}",
                          "HOME", _age(g[1], now), g[1], "protect"))

    # ---- Inbox from other bots
    inbox, err = read_inbox(now, tz)
    if err:
        log.warning("Notifications %s", err)
    items += inbox

    _update_sources(store, cal, trello, history if history is not None else HISTORY, now, bool(err))

    items.sort(key=lambda it: (-it.level, it.sort_ts if it.level >= 2 else 0, it.sort_ts))
    for it in items:
        # Category is a display attribute only: it never changes level, order or hiding.
        it.category = classify(it)
    return items


# ---------------------------------------------------------------- source availability
_sources_ok: dict[str, bool] = {}
_last_collect_ts = 0.0


def _update_sources(store, cal, trello, hist, now: float, inbox_err: bool) -> None:
    """Which notification sources are currently trustworthy.

    An item missing while its source is unavailable is NOT treated as cleared.
    """
    ha_ok = store is not None and bool(getattr(store, "connected", False))
    wx_ok = ha_ok and bool(getattr(store, "weather_forecast", None))
    tr_ok = (trello is not None and bool(getattr(trello, "configured", False))
             and bool(getattr(trello, "cards", None)) and bool(getattr(trello, "last_ok_ts", 0)))
    # Trello "unscheduled" / "not on calendar" depend on the calendar contents.
    if cal is not None and not getattr(cal, "events", None) and not getattr(cal, "last_ok_ts", 0):
        tr_ok = False
    det_ok = hist is not None and bool(getattr(hist, "last_ok_ts", 0))
    inbox_ok = not inbox_err
    _sources_ok.clear()
    _sources_ok.update(ha=ha_ok, weather=wx_ok, trello=tr_ok, protect=det_ok, inbox=inbox_ok)


def _episode_differs(a: str, b: str) -> bool:
    a, b = str(a or ""), str(b or "")
    if a == b:
        return False
    try:
        return abs(float(a) - float(b)) > EPISODE_DRIFT_S
    except ValueError:
        return True


def evaluate_hidden(items: list[Item], control: "Control | None" = None, now: float | None = None,
                    sources: dict[str, bool] | None = None) -> tuple[list[Item], list[tuple[Item, dict]]]:
    """Apply and update per-item Silence / Dismiss records.

    Returns (shown items, [(hidden item, its record)]).

    A record hides the item with the same key (id, plus episode when set). It stops
    hiding when:
    - Silence: 2 days have passed since it was silenced;
    - the condition cleared and happened again ("newly reappears"):
      * episode items: the same id is present with a different episode;
      * otherwise: the item was absent for at least CLEAR_GRACE_S while its source
        was available, and is present again.
    Absence while the source is unavailable (HA disconnected, Trello snapshot missing,
    detection history not loaded, inbox unreadable) never counts toward clearing.
    """
    c = control or CONTROL
    now = time.time() if now is None else now
    src_ok = dict(_sources_ok) if sources is None else dict(sources)
    c.load()
    hidden: dict = {k: dict(v) for k, v in (c.data.get("hidden") or {}).items()}
    before = json.dumps(c.data.get("hidden") or {}, sort_keys=True)
    legacy = dict(c.data.get("overrides") or {})
    for k, v in legacy.items():
        if k not in hidden:
            v = v or {}
            hidden[k] = {"mode": "dismiss", "ts": int(v.get("ts") or now), "by": v.get("by", ""),
                         "level": 3, "legacy_override": True, "id": k.split("|", 1)[0],
                         "episode": k.split("|", 1)[1] if "|" in k else "",
                         "last_seen": now, "absent_since": None, "cleared": False}

    by_key = {it.okey: it for it in items}
    # Record key -> key of the current item it hides. Normally identical; an episode
    # item whose last_changed drifted by <= EPISODE_DRIFT_S (e.g. HA restart) still
    # matches its record.
    match: dict[str, str] = {}
    for k, rec in hidden.items():
        if k in by_key:
            match[k] = k
            continue
        if rec.get("episode"):
            rid = rec.get("id") or k.split("|", 1)[0]
            for x in items:
                if x.id == rid and x.episode and not _episode_differs(rec.get("episode"), x.episode) \
                        and x.okey not in hidden:
                    match[k] = x.okey
                    break
    matched_items = set(match.values())
    drop: set[str] = set()
    for k, rec in hidden.items():
        it = by_key.get(match.get(k, ""))
        if it is not None:
            if rec.get("cleared"):
                # Present again after the condition had cleared: new occurrence.
                drop.add(k)
                continue
            if rec.get("absent_since") is not None or rec.get("absent_paused") is not None:
                rec["absent_since"] = None
                rec.pop("absent_paused", None)
            if now - float(rec.get("last_seen") or 0) >= SEEN_WRITE_S:
                rec["last_seen"] = now
            rec.setdefault("id", it.id)
            if it.episode and not rec.get("episode"):
                rec["episode"] = it.episode
            for fld in ("source", "text", "who", "when"):
                val = getattr(it, fld)
                if val and rec.get(fld) != val:
                    rec[fld] = val
            rec["level"] = it.level
        else:
            rid = rec.get("id") or k.split("|", 1)[0]
            # Episode items: same id present with a different episode = happened again.
            if rec.get("episode"):
                newer = [x for x in items if x.id == rid and x.episode and _episode_differs(rec.get("episode"), x.episode)]
                if newer:
                    drop.add(k)
                    continue
            src = rec.get("source") or ""
            available = bool(src_ok.get(src, True)) if src else True
            if not available:
                if rec.get("absent_since") is not None and rec.get("absent_paused") is None:
                    rec["absent_paused"] = now
                continue
            if rec.get("absent_paused") is not None:
                paused = max(0.0, now - float(rec.pop("absent_paused")))
                if rec.get("absent_since") is not None:
                    rec["absent_since"] = float(rec["absent_since"]) + paused
            if rec.get("absent_since") is None:
                start = float(rec.get("last_seen") or 0) or now
                rec["absent_since"] = min(start, now)
            if not rec.get("cleared") and now - float(rec["absent_since"]) >= CLEAR_GRACE_S:
                rec["cleared"] = True
                rec["cleared_ts"] = now
            if rec.get("cleared") and now - float(rec.get("cleared_ts") or now) > HIDDEN_KEEP_S:
                drop.add(k)
                continue
        if rec.get("mode") == "silence" and now >= float(rec.get("until") or (float(rec.get("ts") or now) + SILENCE_S)):
            drop.add(k)
    for k in drop:
        hidden.pop(k, None)

    after = json.dumps(hidden, sort_keys=True)
    if after != before or legacy:
        c.data["hidden"] = hidden
        if legacy:
            c.data["overrides"] = {}
        try:
            c.save()
        except OSError as exc:
            log.warning("Saving notifications control failed: %s", type(exc).__name__)

    shown: list[Item] = []
    hid: list[tuple[Item, dict]] = []
    for it in items:
        rec = hidden.get(it.okey)
        if rec is None and it.okey in matched_items:
            rec = next((hidden[k] for k, mk in match.items() if mk == it.okey and k in hidden), None)
        if rec is not None:
            hid.append((it, rec))
        else:
            shown.append(it)
    return shown, hid


def visible_items(items: list[Item]) -> tuple[list[Item], list[Item]]:
    """Split into (shown, hidden items). Hidden = silenced or dismissed."""
    shown, hid = evaluate_hidden(items)
    return shown, [it for it, _ in hid]


async def track_loop(server) -> None:
    """Keep silence/dismiss records up to date even when no display is showing n1."""
    while True:
        try:
            visible_items(collect(server.store, server.cal, server.trello, server.config.tz_name))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Notification hidden-state tracking failed: %s", type(exc).__name__)
        await asyncio.sleep(TRACK_TICK_S)


def is_flashing_item(it: Item) -> bool:
    """Rows that flash ECAM-style on N1: all Level 3 warnings plus PM2.5 and Ecowitt Level 2 cautions."""
    return it.level == 3 or it.id.startswith("pm25_caut:") or it.id == "ecowitt_caut"


def pm25_alert_snapshot(store, cal, trello, tz_name) -> tuple[dict[str, int], str]:
    """Return ({sensor_eid: level}, summary) for visible (not silenced/dismissed) PM2.5 alerts."""
    shown, _ = visible_items(collect(store, cal, trello, tz_name))
    levels: dict[str, int] = {}
    parts: list[str] = []
    for it in shown:
        if it.id.startswith("pm25_warn:"):
            eid = it.id.split(":", 1)[1]
            levels[eid] = 3
            parts.append(it.text)
        elif it.id.startswith("pm25_caut:"):
            eid = it.id.split(":", 1)[1]
            levels[eid] = max(levels.get(eid, 0), 2)
            parts.append(it.text)
    return levels, "; ".join(parts)


def ecowitt_alert_snapshot(store, cal, trello, tz_name) -> tuple[int, str]:
    """Return (level, text) for the visible (not silenced/dismissed) Ecowitt stale alert."""
    shown, _ = visible_items(collect(store, cal, trello, tz_name))
    for it in shown:
        if it.id in ("ecowitt_warn", "ecowitt_caut"):
            return it.level, it.text
    return 0, ""


def flashing_active(store, cal, trello, tz_name) -> bool:
    try:
        shown, _ = visible_items(collect(store, cal, trello, tz_name))
        return any(is_flashing_item(it) for it in shown)
    except Exception:
        return False


# ---------------------------------------------------------------- Home Assistant silence helper sync
HA_SILENCE_ENTITY = "input_boolean.master_warning_silence"
HA_SYNC_S = 2.0


class HASilenceSync:
    """Keep the local silence flag and HA helper input_boolean.master_warning_silence in step.

    Last-change-wins, using the helper's last_changed time and the local silenced_ts:
    - helper changed since the last sync -> local follows the helper (source "home assistant")
    - otherwise, if the two differ -> the helper is set to the local value (configurator change)
    On the first sync after the control file has no sync record, the helper wins if they differ.
    The only Home Assistant service this calls is input_boolean.turn_on/turn_off on this one helper.
    """

    def __init__(self, store, ha_url: str, ha_token: str, control: "Control | None" = None) -> None:
        self.store = store
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token
        self.control = control or CONTROL
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._last_err = ""
        self.ha_available = False

    def stop(self) -> None:
        self._stop.set()

    def _ha_state(self):
        st = self.store.get(HA_SILENCE_ENTITY) if self.store is not None else None
        if st is None or st.state not in ("on", "off"):
            return None
        return st

    async def _call(self, on: bool) -> bool:
        service = "turn_on" if on else "turn_off"
        headers = {"Authorization": f"Bearer {self.ha_token}"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.post(f"{self.ha_url}/api/services/input_boolean/{service}",
                                        json={"entity_id": HA_SILENCE_ENTITY}, headers=headers) as resp:
                    if resp.status == 200:
                        return True
                    self._warn(f"HA silence helper {service} returned HTTP {resp.status}")
        except Exception as exc:
            self._warn(f"HA silence helper {service} failed: {type(exc).__name__}")
        return False

    def _warn(self, msg: str) -> None:
        if msg != self._last_err:
            self._last_err = msg
            log.warning("%s", msg)

    async def sync_once(self) -> bool:
        """Returns True if the local silence state changed."""
        async with self._lock:
            st = self._ha_state()
            self.ha_available = st is not None
            if st is None or not self.store.connected:
                return False
            c = self.control
            c.load()
            ha_on = st.state == "on"
            ha_changed_ts = float(st.last_changed_ts or 0)
            rec = c.data.get("ha_sync")
            local_on = bool(c.data.get("silenced"))
            local_ts = float(c.data.get("silenced_ts") or 0)
            if not isinstance(rec, dict):
                # First sync: adopt the helper if it differs.
                c.data["ha_sync"] = {"ha_changed_ts": ha_changed_ts, "value": ha_on}
                if ha_on != local_on:
                    c.data.update(silenced=ha_on, silenced_ts=int(time.time()), silenced_by="home assistant")
                    c.save()
                    log.info("Master warning silence: first sync adopted Home Assistant value %s", ha_on)
                    return True
                c.save()
                return False
            seen_ts = float(rec.get("ha_changed_ts") or 0)
            if ha_changed_ts > seen_ts + 0.0005:
                # The helper changed in Home Assistant since the last sync.
                c.data["ha_sync"] = {"ha_changed_ts": ha_changed_ts, "value": ha_on}
                changed = ha_on != local_on
                if changed and local_ts > ha_changed_ts:
                    # Both changed; the local (configurator) change is newer: push it.
                    c.save()
                    if await self._call(local_on):
                        log.info("Master warning silence: configurator value %s sent to Home Assistant", local_on)
                    return False
                if changed:
                    c.data.update(silenced=ha_on, silenced_ts=int(time.time()), silenced_by="home assistant")
                    log.info("Master warning silence: Home Assistant set it to %s", ha_on)
                c.save()
                return changed
            if ha_on != local_on:
                if await self._call(local_on):
                    log.info("Master warning silence: configurator value %s sent to Home Assistant", local_on)
            return False

    async def run(self, on_change=None) -> None:
        if not self.ha_token:
            return
        while not self._stop.is_set():
            try:
                if await self.sync_once() and on_change is not None:
                    await on_change()
            except Exception as exc:
                self._warn(f"HA silence sync failed: {type(exc).__name__}")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=HA_SYNC_S)
            except asyncio.TimeoutError:
                pass


HA_SYNC: "HASilenceSync | None" = None
