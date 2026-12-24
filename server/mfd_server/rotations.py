from __future__ import annotations

"""Per-screen rotation settings for the MFD displays.

The built-in defaults are the per-client profiles in pages.PROFILES. An optional
JSON settings file (default /var/lib/mfd-server/rotations.json, override with
MFD_ROTATIONS_FILE) written by the web configurator overrides the page list of
individual screens. If the file is missing, unreadable, or a screen's entry is
invalid, that screen falls back to its built-in default, so a bad file can never
blank a display.
"""

import copy
import json
import logging
import os
import tempfile
import threading
from pathlib import Path

log = logging.getLogger("mfd.rotations")

SETTINGS_PATH = os.environ.get("MFD_ROTATIONS_FILE", "/var/lib/mfd-server/rotations.json").strip() \
    or "/var/lib/mfd-server/rotations.json"

SCREENS: dict[str, str] = {
    "ale-office": "Ale's office TV",
    "tv-left": "Left office TV",
    "tv-right": "Right office TV",
}

# Page ids the server can build (build_page in pages.py), with friendly names.
PAGE_NAMES: dict[str, str] = {
    "h2": "House Systems",
    "c1": "Driveway camera",
    "c2": "Back Deck camera",
    "g1": "Calendar Agenda",
    "g2": "Calendar Today",
    "g3": "Calendar Week",
    "t1": "Trello List",
    "t2": "Trello Board",
    "a1": "Ale's Office Comfort",
    "h1": "House Status",
    "n1": "Notifications",
    "h3": "Floorplan Environment (H3 / HAL HS 03)",
    "h4": "Floorplan Electrical & Perimeter (H4 / HAL HS 04)",
    "row": "Rowing Preview (WHOOP + Plan)",
}

# The rowing preview slide ("row") is selectable like any other view (Dec 23, 2026).
# It is still inserted automatically on Ale's office TV around scheduled rows, unless it
# is already part of that TV's rotation. AUTO_PAGES is kept (empty) for older callers.
AUTO_PAGES: dict[str, str] = {}

# Virtual "screens" for the HAL 9000 Mac screensavers. They are not Pi clients: nothing
# connects for them, they never appear in /clients or the browser viewer's screen list,
# and they are configured in their own "Mac Screensavers" part of the web configurator.
# Each Mac setup has three carousels: left external display, right external display (or the
# right half of the 32:9 ultrawide), and the built-in laptop display.
SCREENSAVER_SCREENS: dict[str, str] = {
    "mac-office-left": "Office Mac \u00b7 Left Bay (ultrawide left half)",
    "mac-office-right": "Office Mac \u00b7 Right Bay (ultrawide right half)",
    "mac-office-laptop": "Office Mac \u00b7 Laptop Display",
    "mac-downstairs-left": "Downstairs Mac \u00b7 Left 4K",
    "mac-downstairs-right": "Downstairs Mac \u00b7 Right 4K",
    "mac-downstairs-laptop": "Downstairs Mac \u00b7 Laptop Display",
}
SCREENSAVER_SETUPS: dict[str, dict[str, str]] = {
    "office": {"left": "mac-office-left", "right": "mac-office-right", "laptop": "mac-office-laptop"},
    "downstairs": {"left": "mac-downstairs-left", "right": "mac-downstairs-right",
                   "laptop": "mac-downstairs-laptop"},
}
SCREENSAVER_SETUP_NAMES: dict[str, str] = {"office": "Office Mac", "downstairs": "Downstairs Mac"}


def _ss(seq: list[tuple[str, int]]) -> tuple[dict, ...]:
    return tuple({"id": pid, "dwell_s": d, "enabled": True, "rotate": True} for pid, d in seq)


# Defaults chosen so neighbouring bays differ in colour and content. Left and right bays use
# different dwell times so they do not change pages in lockstep. Durations include the
# ~3 s HAL print-in animation.
SCREENSAVER_DEFAULTS: dict[str, tuple[dict, ...]] = {
    "mac-office-left": _ss([("h2", 40), ("n1", 30), ("g3", 35)]),
    "mac-office-right": _ss([("g2", 33), ("t1", 37), ("t2", 31)]),
    "mac-office-laptop": _ss([("h2", 40), ("g2", 30), ("t1", 35), ("n1", 30)]),
    "mac-downstairs-left": _ss([("h2", 40), ("g3", 35), ("t2", 30)]),
    "mac-downstairs-right": _ss([("t1", 37), ("g2", 33), ("n1", 29)]),
    "mac-downstairs-laptop": _ss([("g1", 35), ("h2", 40), ("t1", 35), ("n1", 30)]),
}


def is_screensaver(screen: str) -> bool:
    return screen in SCREENSAVER_SCREENS


def all_screens() -> dict[str, str]:
    out = dict(SCREENS)
    out.update(SCREENSAVER_SCREENS)
    return out

DWELL_MIN_S = 5      # client clamps dwell to 5..600 s
DWELL_MAX_S = 600
MAX_ROTATION_ENTRIES = 15   # client keeps at most 16 (MAX_ROT); leave one for the rowing preview
MAX_LIST_ENTRIES = 32

_lock = threading.Lock()
_cache: dict = {"mtime": None, "data": None, "path": None}
_last_warn: dict[str, str] = {}


class RotationError(ValueError):
    pass


def _warn_once(key: str, msg: str) -> None:
    if _last_warn.get(key) != msg:
        _last_warn[key] = msg
        log.warning("%s", msg)


def default_pages(screen: str) -> list[dict]:
    if screen in SCREENSAVER_DEFAULTS:
        return [dict(p) for p in SCREENSAVER_DEFAULTS[screen]]
    from .pages import PROFILES
    prof = PROFILES.get(screen, PROFILES["ale-office"])
    return [dict(p) for p in prof.pages]


# Legacy page ids (Dec 23, 2026 convergence of the house pages into H1-H4):
#   d1 House Systems -> h2, fp1 Floorplan Environment -> h3, fp2 Floorplan Electrical -> h4.
# Old ids are still accepted anywhere a page id arrives (settings file, configurator
# saves, URLs, Pi requests) and are normalized to the new id.
LEGACY_PAGE_IDS: dict[str, str] = {"d1": "h2", "fp1": "h3", "fp2": "h4"}


def canonical_page_id(pid):
    """Map a legacy page id (d1/fp1/fp2) to its H1-H4 id; other ids unchanged."""
    if isinstance(pid, str):
        return LEGACY_PAGE_IDS.get(pid.strip().lower(), pid)
    return pid


def _check_entry(e, where: str) -> dict:
    if not isinstance(e, dict):
        raise RotationError(f"{where}: entry must be an object")
    pid = canonical_page_id(e.get("id"))
    if not isinstance(pid, str) or pid not in PAGE_NAMES:
        if pid in AUTO_PAGES:
            raise RotationError(f"{where}: '{pid}' is added automatically and cannot be configured")
        raise RotationError(f"{where}: unknown page id {pid!r}")
    dwell = e.get("dwell_s", 25)
    if isinstance(dwell, bool) or not isinstance(dwell, int):
        if isinstance(dwell, float) and dwell.is_integer():
            dwell = int(dwell)
        elif isinstance(dwell, str) and dwell.strip().isdigit():
            dwell = int(dwell.strip())
        else:
            raise RotationError(f"{where}: seconds must be a whole number")
    if not (DWELL_MIN_S <= dwell <= DWELL_MAX_S):
        raise RotationError(f"{where}: seconds must be between {DWELL_MIN_S} and {DWELL_MAX_S}")
    rotate = e.get("rotate", True)
    enabled = e.get("enabled", True)
    if not isinstance(rotate, bool) or not isinstance(enabled, bool):
        raise RotationError(f"{where}: rotate/enabled must be true or false")
    return {"id": pid, "dwell_s": dwell, "enabled": enabled, "rotate": rotate}


def validate_pages(pages, screen: str) -> list[dict]:
    """Validate a full page list for a screen; returns a normalized copy."""
    if screen not in SCREENS and screen not in SCREENSAVER_SCREENS:
        raise RotationError(f"unknown screen {screen!r}")
    if not isinstance(pages, list):
        raise RotationError("pages must be a list")
    if len(pages) > MAX_LIST_ENTRIES:
        raise RotationError(f"too many entries (max {MAX_LIST_ENTRIES})")
    out = [_check_entry(e, f"entry {i + 1}") for i, e in enumerate(pages)]
    rotating = [p for p in out if p["enabled"] and p["rotate"]]
    if not rotating:
        raise RotationError("a screen needs at least one view in its rotation")
    if len(rotating) > MAX_ROTATION_ENTRIES:
        raise RotationError(f"at most {MAX_ROTATION_ENTRIES} views in one rotation")
    return out


def build_pages_from_rotation(screen: str, rotation, keep_inactive_from: list[dict] | None = None) -> list[dict]:
    """Turn an ordered rotation [{id, dwell_s}] into a full page list.

    Entries that were in the previous list but not rotating (enabled with
    rotate=false, or disabled) are kept after the rotation, unless that page is
    now part of the rotation, so nothing the profiles carried is silently lost.
    """
    if not isinstance(rotation, list):
        raise RotationError("rotation must be a list")
    rot = []
    for i, e in enumerate(rotation):
        if not isinstance(e, dict):
            raise RotationError(f"entry {i + 1}: must be an object")
        rot.append(_check_entry({"id": e.get("id"), "dwell_s": e.get("dwell_s", 25),
                                 "enabled": True, "rotate": True}, f"entry {i + 1}"))
    if keep_inactive_from is not None and rot == [
        {"id": p["id"], "dwell_s": int(p.get("dwell_s", 25)), "enabled": True, "rotate": True}
        for p in keep_inactive_from if p.get("enabled", True) and p.get("rotate", False)
    ]:
        # Same rotation as now: keep the stored list exactly, including where the
        # non-rotating entries sit, so saving unchanged settings changes nothing.
        return validate_pages([dict(p) for p in keep_inactive_from], screen)
    in_rot = {p["id"] for p in rot}
    tail = []
    for p in keep_inactive_from or []:
        if not (p.get("enabled", True) and p.get("rotate", False)) and p.get("id") not in in_rot:
            tail.append(dict(p))
    return validate_pages(rot + tail, screen)


def _read_file() -> dict | None:
    path = SETTINGS_PATH
    try:
        st = os.stat(path)
    except FileNotFoundError:
        _cache.update(mtime=None, data=None, path=path)
        return None
    except OSError as exc:
        _warn_once("stat", f"Rotations file {path} not readable ({exc}); using built-in defaults")
        return None
    key = (st.st_mtime_ns, st.st_size)
    if _cache["path"] == path and _cache["mtime"] == key:
        return _cache["data"]
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not isinstance(data.get("screens", {}), dict):
            raise ValueError("expected an object with a 'screens' object")
    except Exception as exc:
        _warn_once("parse", f"Rotations file {path} invalid ({exc}); using built-in defaults")
        data = None
    _cache.update(mtime=key, data=data, path=path)
    return data


def pages_for(screen: str) -> list[dict] | None:
    """Configured page list for a known screen, or None to use the built-in default."""
    if screen not in SCREENS and screen not in SCREENSAVER_SCREENS:
        return None
    data = _read_file()
    if not data:
        return None
    entry = data.get("screens", {}).get(screen)
    if entry is None:
        return None
    pages = entry.get("pages") if isinstance(entry, dict) else entry
    try:
        return validate_pages(pages, screen)
    except RotationError as exc:
        _warn_once(f"screen:{screen}", f"Rotations file entry for {screen} invalid ({exc}); using built-in default")
        return None


def current_pages(screen: str) -> list[dict]:
    p = pages_for(screen)
    return p if p is not None else default_pages(screen)


def source_for(screen: str) -> str:
    return "settings file" if pages_for(screen) is not None else "built-in default"


def rotation_of(pages: list[dict]) -> list[dict]:
    return [{"id": p["id"], "dwell_s": int(p.get("dwell_s", 25))}
            for p in pages if p.get("enabled", True) and p.get("rotate", False)]


def inactive_of(pages: list[dict]) -> list[dict]:
    return [dict(p) for p in pages if not (p.get("enabled", True) and p.get("rotate", False))]


def save_screen(screen: str, pages: list[dict]) -> None:
    """Atomically write one screen's page list into the settings file."""
    pages = validate_pages(pages, screen)
    path = Path(SETTINGS_PATH)
    with _lock:
        data = _read_file()
        data = copy.deepcopy(data) if isinstance(data, dict) else {}
        screens = data.get("screens")
        if not isinstance(screens, dict):
            screens = {}
        # Keep other screens exactly as they resolve now only if already present;
        # absent screens keep following the built-in defaults.
        screens[screen] = {"pages": pages}
        data["version"] = 1
        data["screens"] = screens
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".rotations-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o640)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        _cache.update(mtime=None, data=None, path=None)
    log.info("Rotations saved for %s: %s", screen,
             ", ".join(f"{p['id']}/{p['dwell_s']}s" for p in rotation_of(pages)))


def reset_screen(screen: str) -> None:
    """Remove a screen's override so it follows the built-in default again."""
    if screen not in SCREENS and screen not in SCREENSAVER_SCREENS:
        raise RotationError(f"unknown screen {screen!r}")
    path = Path(SETTINGS_PATH)
    with _lock:
        data = _read_file()
        if not isinstance(data, dict):
            return
        data = copy.deepcopy(data)
        screens = data.get("screens")
        if isinstance(screens, dict):
            screens.pop(screen, None)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".rotations-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o640)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        _cache.update(mtime=None, data=None, path=None)
    log.info("Rotations reset to built-in default for %s", screen)
