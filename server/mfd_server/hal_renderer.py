"""HAL 9000 / USS Discovery Party Mode renderer for MFD Display Server.

Renders live MFD page data (produced by pages.build_page) into 1920x1080
RGB565LE zlib-compressed buffers plus reveal/blink animation descriptors
consumed by mfd-client's hal_page widget. Normal 767 EFIS mode does not
call this module.
"""
from __future__ import annotations

import hashlib
import threading
import logging
import math
import textwrap
import time
import zlib
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("mfd.hal")

W, H = 1920, 1080
_FONTS_DIR = Path(__file__).with_name("fonts")
ALDRICH = str(_FONTS_DIR / "Aldrich-Regular.ttf")
MONO = str(_FONTS_DIR / "SpaceMono-Regular.ttf")
MONOB = str(_FONTS_DIR / "SpaceMono-Bold.ttf")

_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
_bg_img_cache: dict[str, Image.Image] = {}
_bg_z_cache: dict[str, bytes] = {}


def F(path: str, size: int) -> ImageFont.FreeTypeFont:
    k = (path, size)
    f = _font_cache.get(k)
    if f is None:
        f = ImageFont.truetype(path, size)
        _font_cache[k] = f
    return f


def hex2rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


PAL: dict[str, dict[str, str]] = {
    "teal":  dict(edge="#25597a", ctr="#4aa3d0", ink="#d6f4fb", dim="#a9dcef", plate="#e3f2f7", ptxt="#2a5f7c", line="#bfe9f5"),
    "blue":  dict(edge="#1a3a68", ctr="#5d8fd3", ink="#e9eef7", dim="#bfd0ea", plate="#e6ecf5", ptxt="#23406f", line="#c9d8ef"),
    "mauve": dict(edge="#432e46", ctr="#7d5880", ink="#efe4f0", dim="#cdb6cf", plate="#e6dde8", ptxt="#5a3c5d", line="#dcc9de"),
    "red":   dict(edge="#551224", ctr="#9a2342", ink="#fbd3de", dim="#e9a9ba", plate="#f6e3e8", ptxt="#6e1a2e", line="#f0bcc9"),
    "royal": dict(edge="#172a86", ctr="#2438ad", ink="#e2e6f6", dim="#b3bce4", plate="#e4e7f4", ptxt="#1d2f86", line="#c5cbee"),
}

# Calendar person colours (recognisable, adapted to Discovery ground)
PERSON_RGB: dict[tuple[int, int, int], str] = {
    (255, 105, 180): "#ff8cc8",  # Ale pink
    (70, 210, 90):   "#6fe08a",  # CharterCaptain green
    (90, 150, 255):  "#8fb8ff",  # JB personal blue
    (255, 220, 40):  "#ffe066",  # Ripple yellow
    (220, 80, 180):  "#f08ad0",  # Holiday
    (200, 200, 200): "#e9eef7",  # Shared
}

PERSON_NAME: dict[str, str] = {
    "ALE": "#ff8cc8",
    "CHARTERCAPTAIN": "#6fe08a",
    "CHTR CAPT": "#6fe08a",
    "JUSTIN": "#8fb8ff",
    "PERSONAL": "#8fb8ff",
    "RIPPLE": "#ffe066",
    "HOLIDAY": "#f08ad0",
}

# Trello owner chip colours (Justin's exact palette)
OWNER: dict[str, tuple[str, str]] = {
    "ELMER":     ("#f2f2f2", "#2a2a2a"),
    "CHARLES":   ("#e8453c", "#ffffff"),
    "ARTHUR":    ("#9a9a9a", "#1a1a1a"),
    "EUGENE":    ("#4f7fe8", "#ffffff"),
    "BUFORD":    ("#45c46a", "#0d2a14"),
    "LEROY":     ("#f39a2e", "#2a1a05"),
    "CLIFFORD":  ("#9a6432", "#ffffff"),
    "HENRY":     ("#a064d8", "#ffffff"),
    "ROUTINE":   ("#7fd0ff", "#0a2a3a"),
    "IMPORTANT": ("#a3122a", "#ffffff"),
    "JUSTIN":    ("#8fb8ff", "#0d1f45"),
    "ALE":       ("#ff8cc8", "#3a0f28"),
    "RIPPLE":    ("#ffe066", "#2a2405"),
    "CHARTERCAPTAIN": ("#6fe08a", "#0d2a14"),
    "JB":        ("#8fb8ff", "#0d1f45"),
}

LISTCOL: dict[str, str] = {
    "TODAY": "#7df0a0",
    "DOING": "#ffd070",
    "THIS WEEK": "#7fe8f0",
    "BLOCKED": "#ff8a8a",
    "DONE THIS WEEK": "#8fe0b8",
}

# Readable names for d1 short motion/door sensor codes
MOTION_NAMES: dict[str, str] = {
    "ALE":     "ALE OFFICE",
    "FD":      "FRONT DOOR",
    "LR":      "LIVING RM",
    "LR F":    "LR FRONT",
    "LR B":    "LR BACK",
    "DIN WIN": "DINING WIN",
    "K DR":    "KITCHEN DR",
    "COFFEE":  "COFFEE BAR",
    "OF DR":   "OFFICE DR",
    "OF WIN":  "OFFICE WIN",
    "SUN DR":  "SUNROOM DR",
}


def img_to_rgb565_zlib(img: Image.Image, level: int = 3) -> bytes:
    """Convert 1920x1080 RGB PIL image to zlib-compressed RGB565LE bytes."""
    a = np.asarray(img, dtype=np.uint16)
    rgb565 = ((a[:, :, 0] & 0xF8) << 8) | ((a[:, :, 1] & 0xFC) << 3) | (a[:, :, 2] >> 3)
    return zlib.compress(rgb565.astype("<u2").tobytes(), level)


def get_background_img(pal: str) -> Image.Image:
    im = _bg_img_cache.get(pal)
    if im is not None:
        return im
    p = PAL[pal]
    e = np.array(hex2rgb(p["edge"]), dtype=np.float32)
    c = np.array(hex2rgb(p["ctr"]), dtype=np.float32)
    # Compute smooth radial vignette at 1/4 res (480x270, <1 MB RAM) then upscale
    sw, sh = W // 4, H // 4
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    dx = (xx - sw * 0.5) / (sw * 0.62)
    dy = (yy - sh * 0.46) / (sh * 0.70)
    r = np.sqrt(dx * dx + dy * dy)
    t = np.clip(1.0 - r, 0.0, 1.0) ** 1.3
    small = np.clip(e[None, None, :] * (1.0 - t[..., None]) + c[None, None, :] * t[..., None], 0, 255).astype(np.uint8)
    im = Image.fromarray(small, "RGB").resize((W, H), Image.Resampling.BILINEAR)
    # Subtle CRT scanlines every 4 rows in uint8 (~6 MB)
    arr = np.array(im, dtype=np.uint8)
    arr[0::4] = (arr[0::4].astype(np.uint16) * 247 >> 8).astype(np.uint8)
    im = Image.fromarray(arr, "RGB")
    _bg_img_cache[pal] = im
    return im


def get_background_zlib(pal: str) -> bytes:
    if pal not in PAL:
        pal = "teal"
    z = _bg_z_cache.get(pal)
    if z is None:
        z = img_to_rgb565_zlib(get_background_img(pal), level=4)
        _bg_z_cache[pal] = z
    return z


def spaced_len(d: ImageDraw.ImageDraw, s: str, font: ImageFont.FreeTypeFont, sp: float) -> float:
    if not s:
        return 0.0
    return sum(d.textlength(ch, font=font) for ch in s) + sp * (len(s) - 1)


def stext(d: ImageDraw.ImageDraw, xy: tuple[float, float], s: str, font: ImageFont.FreeTypeFont,
          fill: Any, sp: float = 0, anchor: str = "la") -> float:
    x, y = xy
    total = spaced_len(d, s, font, sp)
    if anchor[0] == "m":
        x -= total / 2
    elif anchor[0] == "r":
        x -= total
    va = anchor[1]
    for ch in s:
        d.text((x, y), ch, font=font, fill=fill, anchor="l" + va)
        x += d.textlength(ch, font=font) + sp
    return total


def plate(d: ImageDraw.ImageDraw, box: tuple[float, float, float, float], fill: Any,
          radius: int = 10, outline: Any = None, width: int = 2) -> None:
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def plate_label(d: ImageDraw.ImageDraw, cx: float, cy: float, s: str, font: ImageFont.FreeTypeFont,
                fill: Any, txt: Any, sp: float = 3, padx: int = 18, pady: int = 8,
                radius: int = 8, anchor: str = "mm") -> tuple[int, int, int, int]:
    w = spaced_len(d, s, font, sp)
    asc, desc = font.getmetrics()
    h = asc + desc
    if anchor[0] == "m":
        x0 = cx - w / 2 - padx
    elif anchor[0] == "r":
        x0 = cx - w - 2 * padx
    else:
        x0 = cx
    if anchor[1] == "m":
        y0 = cy - h / 2 - pady
    else:
        y0 = cy
    box = (int(x0), int(y0), int(x0 + w + 2 * padx), int(y0 + h + 2 * pady))
    plate(d, box, fill, radius)
    stext(d, ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), s, font, txt, sp, "mm")
    return box


def hline(d: ImageDraw.ImageDraw, x0: float, x1: float, y: float, col: Any, w: int = 2) -> None:
    d.line((x0, y, x1, y), fill=col, width=w)


def _n1_for_chip(d: ImageDraw.ImageDraw, x: float, y: float, label: str,
                 rgb: tuple[int, int, int], h: int = 26, size: int = 15) -> float:
    """N1 FOR chip: dark fill, thin outline and text in the exact canonical colour."""
    col = "#{:02x}{:02x}{:02x}".format(*rgb)
    fill = "#{:02x}{:02x}{:02x}".format(*(v // 6 for v in rgb))
    fnt = F(ALDRICH, size)
    w = spaced_len(d, label, fnt, 2) + 22
    d.rounded_rectangle((x, y - h / 2, x + w, y + h / 2), 5, fill=fill, outline=col, width=2)
    stext(d, (x + w / 2, y), label, fnt, col, 2, "mm")
    return w


def owner_chip(d: ImageDraw.ImageDraw, x: float, y: float, label: str, h: int = 30, size: int = 18) -> float:
    bg, fg = OWNER.get(label.upper(), ("#dddddd", "#222222"))
    fnt = F(ALDRICH, size)
    w = spaced_len(d, label.upper(), fnt, 2) + 22
    d.rounded_rectangle((x, y - h / 2, x + w, y + h / 2), 6, fill=bg)
    stext(d, (x + 11, y), label.upper(), fnt, fg, 2, "lm")
    return w


def pcol(c: Any) -> str:
    if isinstance(c, (list, tuple)) and len(c) == 3:
        return PERSON_RGB.get((int(c[0]), int(c[1]), int(c[2])), "#e9eef7")
    if isinstance(c, str):
        return PERSON_NAME.get(c.upper(), "#e9eef7")
    return "#e9eef7"


def hm(m: int) -> str:
    return f"{m // 60:02d}{m % 60:02d}"


def wrap(s: str, n: int) -> list[str]:
    return textwrap.wrap(s, n, break_long_words=True) or [""]


def _rev(x: int, y: int, w: int, h: int, t0: int, dur: int, d: int = 1) -> dict:
    x = max(0, min(W - 1, int(x)))
    y = max(0, min(H - 1, int(y)))
    w = max(1, min(W - x, int(w)))
    h = max(1, min(H - y, int(h)))
    return {"x": x, "y": y, "w": w, "h": h, "t0": int(t0), "dur": int(dur), "dir": int(d)}


def _blk(box: tuple[int, int, int, int], t0: int, burst: int, period: int,
         idle_burst: int, dim: int, seed: int) -> dict:
    x0, y0, x1, y1 = box
    x0 = max(0, min(W - 1, int(x0) - 2))
    y0 = max(0, min(H - 1, int(y0) - 2))
    w = max(1, min(W - x0, int(x1 - x0) + 4))
    h = max(1, min(H - y0, int(y1 - y0) + 4))
    return {
        "x": x0, "y": y0, "w": w, "h": h,
        "t0": int(t0), "burst": int(burst), "period": int(period),
        "idle_burst": int(idle_burst), "dim": int(dim), "seed": int(seed),
    }


def _header(d: ImageDraw.ImageDraw, P: dict[str, str], caption: str, plate_txt: str,
            title: str, left1: str, right1: str, left2: str = "", right2: str = "",
            reveals: list[dict] | None = None, blinks: list[dict] | None = None,
            seed: int = 3) -> None:
    ink, dim = P["ink"], P["dim"]
    stext(d, (960, 62), caption, F(ALDRICH, 20), dim, 7, "ms")
    pbox = plate_label(d, 960, 112, plate_txt, F(ALDRICH, 34), P["plate"], P["ptxt"], sp=6, padx=22, pady=6)
    stext(d, (960, 204), title, F(ALDRICH, 84), ink, 34, "mm")
    if left1:
        stext(d, (70, 62), left1, F(MONO, 24), dim, 3, "lm")
    if left2:
        stext(d, (70, 96), left2, F(MONO, 20), dim, 3, "lm")
    if right1:
        stext(d, (1850, 62), right1, F(MONO, 24), dim, 3, "rm")
    if right2:
        stext(d, (1850, 96), right2, F(MONO, 20), dim, 3, "rm")
    if reveals is not None:
        reveals.append(_rev(0, 0, W, 248, 0, 280, 0))
    if blinks is not None:
        blinks.append(_blk(pbox, 0, 1200, 4800, 450, 25, seed))


def _footer_text(ftr: dict | None) -> str:
    if not ftr:
        return ""
    chips = ftr.get("chips") or []
    s = "   ".join(f"{c['name']} {'OK' if c.get('state') == 'ok' else str(c.get('state', '')).upper()}" for c in chips)
    right = str(ftr.get("right", "")).upper()
    return (s + "   " + right).strip()


def _local_clock_str(tz_name: str) -> str:
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        now = datetime.now(ZoneInfo(tz_name))
        return now.strftime("%a %m/%d  %H:%M %Z").upper()
    except Exception:
        return time.strftime("%a %m/%d  %H:%M").upper()


# =========================================================================
# d1: House Systems (teal)
# =========================================================================
def _render_d1(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "teal"
    P = PAL[pal]
    Wd = {w["id"]: w for w in widgets}
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    hdr = Wd.get("hdr") or {}
    out = hdr.get("outdoor") or {}
    pg = hdr.get("page") or {"i": 1, "n": 1}
    _header(
        d, P,
        "GAIA GARDENS  ·  ENVIRONMENTAL CONTROL",
        "HS 01", "HOUSE",
        "OUT " + str(out.get("value", "--")).replace("°", " "),
        _local_clock_str(tz_name),
        left2="SRC " + str(out.get("src", "")),
        right2=f"PAGE {int(pg.get('i', 1)):02d}/{int(pg.get('n', 1)):02d}",
        reveals=reveals, blinks=blinks, seed=11,
    )

    rooms = [Wd[f"rm_{i}"] for i in range(12) if f"rm_{i}" in Wd]
    pwr = [Wd[f"pwr_{i}"] for i in range(11) if f"pwr_{i}" in Wd]
    st_list = [Wd[k] for k in ("st_furnace", "st_hum", "st_lock") if k in Wd]

    # Left: Room readout table
    x0, x1 = 70, 645
    top = 280
    stext(d, (x0, top), "ZONE TEMPERATURE / HUMIDITY", F(MONO, 22), dim, 3, "lm")
    hline(d, x0, x1, top + 22, line, 2)
    cols_x = [470, 560]
    stext(d, (cols_x[0], top + 44), "TEMP", F(MONO, 18), dim, 2, "rm")
    stext(d, (cols_x[1], top + 44), "RH%", F(MONO, 18), dim, 2, "rm")
    stext(d, (x1, top + 44), "AIR", F(MONO, 18), dim, 2, "rm")
    reveals.append(_rev(x0 - 4, top - 16, x1 - x0 + 10, 74, 350, 260, 1))

    y = top + 76
    rh_pitch = 31
    for i, r in enumerate(rooms):
        lab = f"{i + 1:02d} {r.get('label', '')}"
        tcol = "#ffe2a6" if r.get("color") == "amber" else ink
        hcol = "#ffe2a6" if r.get("color2") == "amber" else ink
        stext(d, (x0, y), lab, F(MONO, 25), ink, 2, "lm")
        stext(d, (cols_x[0], y), str(r.get("val", "--")), F(MONO, 25), tcol, 2, "rm")
        stext(d, (cols_x[1], y), str(r.get("val2", "")).rstrip("%"), F(MONO, 25), hcol, 2, "rm")
        if r.get("sub"):
            sub = str(r["sub"]).replace("ug", "").replace("CO2 ", "C")
            stext(d, (x1, y), sub, F(MONO, 15), dim, 1, "rm")
        reveals.append(_rev(x0 - 4, y - 15, x1 - x0 + 10, 31, 650 + i * 140, 200, 1))
        y += rh_pitch
    hline(d, x0, x1, y + 4, line, 2)
    reveals.append(_rev(x0, y + 2, x1 - x0 + 2, 6, 650 + len(rooms) * 140, 220, 1))

    # Centre: Gaia House Schematic
    R = {r.get("label", ""): r for r in rooms}
    cx0, cx1 = 710, 1235
    stext(d, ((cx0 + cx1) // 2, 280), "GAIA  HOUSE  SCHEMATIC", F(MONO, 22), dim, 3, "mm")
    floors = [
        ("ATTIC", 322, 392, [("ATTIC", cx0 + 120, cx1 - 120)]),
        ("UPPER", 404, 522, [("SW GUEST", cx0, cx0 + 130), ("UP BATH", cx0 + 130, cx0 + 245), ("MASTER BED", cx0 + 245, cx0 + 390), ("SE GUEST", cx0 + 390, cx1)]),
        ("MAIN",  534, 652, [("LIVING RM", cx0, cx0 + 114), ("DINING", cx0 + 114, cx0 + 216), ("KITCHEN", cx0 + 216, cx0 + 318), ("OFFICE", cx0 + 318, cx0 + 420), ("SUNROOM", cx0 + 420, cx1)]),
        ("LOWER", 664, 770, [("BASEMENT", cx0, cx0 + 335), ("GARAGE", cx0 + 335, cx1)]),
    ]
    d.line((cx0 - 20, 322, (cx0 + cx1) // 2, 296), fill=line, width=2)
    d.line(((cx0 + cx1) // 2, 296, cx1 + 20, 322), fill=line, width=2)
    for _, y0, y1, cells in floors:
        d.rectangle((cx0, y0, cx1, y1), outline=line, width=2)
        for _, a, _ in cells[1:]:
            d.line((a, y0, a, y1), fill=line, width=2)
        for lab, a, b in cells:
            r = R.get(lab)
            if not r:
                continue
            mx = (a + b) / 2
            my = (y0 + y1) / 2
            stext(d, (mx, my - 26), lab, F(ALDRICH, 14), dim, 2, "mm")
            tcol = "#ffe2a6" if r.get("color") == "amber" else ink
            stext(d, (mx, my + 2), str(r.get("val", "--")), F(MONO, 26), tcol, 2, "mm")
            hcol = "#ffe2a6" if r.get("color2") == "amber" else dim
            stext(d, (mx, my + 30), str(r.get("val2", "")), F(MONO, 17), hcol, 2, "mm")
    reveals.append(_rev(cx0 - 24, 262, cx1 - cx0 + 48, 516, 1100, 1500, 2))

    # Right: Power Distribution
    rx0, rx1 = 1295, 1850
    stext(d, (rx0, top), "POWER DISTRIBUTION", F(MONO, 22), dim, 3, "lm")
    hline(d, rx0, rx1, top + 22, line, 2)
    stext(d, (rx1, top + 44), "WATTS", F(MONO, 18), dim, 2, "rm")
    reveals.append(_rev(rx0 - 4, top - 16, rx1 - rx0 + 10, 74, 350, 260, 1))
    y = top + 76
    for i, p in enumerate(pwr):
        v = str(p.get("val", "0")).replace(",", "")
        col = ink if p.get("color") != "gray" else dim
        stext(d, (rx0, y), f"P{i:02d} {p.get('label', '')}", F(MONO, 25), ink, 2, "lm")
        stext(d, (rx1, y), v, F(MONO, 25), col, 2, "rm")
        reveals.append(_rev(rx0 - 4, y - 15, rx1 - rx0 + 10, 31, 650 + i * 140, 200, 1))
        y += rh_pitch
    hline(d, rx0, rx1, y + 4, line, 2)
    reveals.append(_rev(rx0, y + 2, rx1 - rx0 + 2, 6, 650 + len(pwr) * 140, 220, 1))

    # System Status annunciator plates
    ys = y + 26
    stext(d, (rx0, ys), "SYSTEM STATUS", F(MONO, 22), dim, 3, "lm")
    reveals.append(_rev(rx0 - 4, ys - 14, 320, 28, 2400, 200, 1))
    for j, s in enumerate(st_list):
        yy = ys + 32 + j * 42
        on = s.get("state") == "on"
        lab = f"{s.get('text', '')}  {s.get('text2', '')}".strip()
        fnt = F(ALDRICH, 24)
        pbox = plate_label(d, rx0, yy, lab, fnt, P["plate"], P["ptxt"], sp=3, padx=14, pady=3, anchor="lm")
        stext(d, (rx1, yy), "ON" if on else "OFF", F(MONO, 24), ink if on else dim, 3, "rm")
        t0 = 2600 + j * 220
        reveals.append(_rev(rx0 - 4, yy - 22, rx1 - rx0 + 10, 44, t0, 180, 0))
        blinks.append(_blk(pbox, t0, 1400, 5200 + j * 1300, 500, 25, 20 + j))

    # Bottom left: DOORS / MOTION with readable names
    dx0 = 70
    stext(d, (dx0, 796), "DOORS / MOTION", F(MONO, 20), dim, 2, "lm")
    reveals.append(_rev(dx0 - 4, 782, 320, 28, 3000, 220, 1))
    mot: list[dict] = []
    for w in widgets:
        if w.get("type") == "motionstack":
            mot.extend(w.get("items") or [])
    for j, m in enumerate(mot[:12]):
        col_i = j % 3
        row_i = j // 3
        xx = dx0 + col_i * 198
        yy = 830 + row_i * 34
        active = m.get("state") != "clear"
        raw_name = str(m.get("text", "")).upper()
        name = MOTION_NAMES.get(raw_name, raw_name)
        stext(d, (xx, yy), name, F(MONO, 17), "#ffe2a6" if active else dim, 1, "lm")
        stext(d, (xx + 184, yy), "ACT" if active else "CLR", F(MONO, 17), "#ffe2a6" if active else dim, 1, "rm")
        reveals.append(_rev(xx - 2, yy - 14, 190, 28, 3200 + j * 80, 160, 1))

    # Bottom centre: Furnace thin line plot
    fc = Wd.get("furnace_chart")
    if fc and fc.get("bars"):
        gx0, gx1, gy0, gy1 = 700, 1235, 1008, 862
        stext(d, (gx0, 796), str(fc.get("title", "GAS FURNACE USE")), F(MONO, 20), dim, 2, "lm")
        d.line((gx0, gy0, gx1, gy0), fill=line, width=2)
        d.line((gx0, gy0, gx0, gy1), fill=line, width=2)
        bars = fc["bars"]
        vmax = max(0.5, max(float(b.get("v", 0)) for b in bars) * 1.15)
        pts = []
        n_b = max(1, len(bars) - 1)
        for i, b in enumerate(bars):
            x = gx0 + 20 + i * (gx1 - gx0 - 30) / n_b
            y_pt = gy0 - float(b.get("v", 0)) / vmax * (gy0 - gy1)
            pts.append((x, y_pt, b))
        for i in range(len(pts) - 1):
            d.line((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]), fill=ink, width=2)
        for i, (x, y_pt, b) in enumerate(pts):
            col = "#ffe2a6" if b.get("c") == "amber" else ink
            d.ellipse((x - 4, y_pt - 4, x + 4, y_pt + 4), outline=col, width=2)
            if b.get("c") == "amber" or i == len(pts) - 1:
                stext(d, (x, y_pt - 12), f"{float(b.get('v', 0)):.1f}", F(MONO, 15), col, 1, "ms")
            if i % 2 == 0:
                stext(d, (x, gy0 + 8), str(b.get("label", "")), F(MONO, 14), dim, 0, "ma")
        stext(d, (gx0 - 8, gy1), f"{vmax:.0f}H", F(MONO, 14), dim, 0, "rm")
        reveals.append(_rev(gx0 - 46, 780, gx1 - gx0 + 60, 260, 3200, 1100, 1))

    # Bottom right: 6-Day Weather Forecast
    wx = Wd.get("wx_fc")
    if wx and wx.get("days"):
        wx0 = 1295
        stext(d, (wx0, 888), "6-DAY WEATHER FORECAST", F(MONO, 20), dim, 2, "lm")
        cw = 93
        for i, dy in enumerate(wx["days"][:6]):
            x = wx0 + i * cw
            col = "#ffe2a6" if dy.get("c") == "amber" else ink
            stext(d, (x, 920), str(dy.get("day", "")), F(ALDRICH, 23), col, 3, "lm")
            stext(d, (x, 950), str(dy.get("cond", ""))[:9], F(MONO, 14), dim, 0, "lm")
            stext(d, (x, 978), "HI" + str(dy.get("hi", "")).replace("°", ""), F(MONO, 23), col, 2, "lm")
            stext(d, (x, 1008), str(dy.get("lo", "")).replace("°", "").replace("LO ", "LO"), F(MONO, 19), col, 1, "lm")
            reveals.append(_rev(x - 2, 874, cw, 152, 3400 + i * 130, 220, 1))

    ft = _footer_text(Wd.get("ftr"))
    if ft:
        stext(d, (1850, 1056), ft, F(MONO, 17), dim, 2, "rm")
        reveals.append(_rev(900, 1038, 960, 38, 4200, 300, 1))
    return img, pal, reveals, blinks


# =========================================================================
# g1: Calendar Agenda (blue)
# =========================================================================
def _render_g1(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "blue"
    P = PAL[pal]
    Wd = {w["id"]: w for w in widgets}
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    hdr = Wd.get("hdr") or {}
    out = hdr.get("outdoor") or {}
    pg = hdr.get("page") or {"i": 1, "n": 1}
    _header(
        d, P,
        "GAIA GARDENS  ·  CALENDAR",
        "CAL 01", "AGENDA",
        "OUT " + str(out.get("value", "--")).replace("°", " "),
        _local_clock_str(tz_name),
        right2=f"PAGE {int(pg.get('i', 1)):02d}/{int(pg.get('n', 1)):02d}",
        reveals=reveals, blinks=blinks, seed=13,
    )

    tbl = Wd.get("cal_tbl") or {}
    x0, x1 = 80, 1840
    y = 282
    stext(d, (x0, y), str(tbl.get("title", "NEXT 7 DAYS")), F(MONO, 21), dim, 2, "lm")
    hline(d, x0, x1, y + 20, line, 2)
    stext(d, (x0, y + 44), "NO", F(MONO, 18), dim, 2, "lm")
    stext(d, (x0 + 68, y + 44), "DATE", F(MONO, 18), dim, 2, "lm")
    stext(d, (x0 + 260, y + 44), "TIME", F(MONO, 18), dim, 2, "lm")
    stext(d, (x0 + 505, y + 44), "EVENT", F(MONO, 18), dim, 2, "lm")
    stext(d, (x1, y + 44), "CAL", F(MONO, 18), dim, 2, "rm")
    reveals.append(_rev(x0 - 4, y - 16, x1 - x0 + 10, 74, 350, 260, 1))

    rows = tbl.get("rows") or []
    yy = y + 80
    pitch = 37
    for i, r in enumerate(rows[:18]):
        cells = r.get("cells") or {}
        day_t = str((cells.get("day") or {}).get("t", "")).upper()
        day_c = "#7df0a0" if (cells.get("day") or {}).get("c") == "green" else dim
        time_t = str((cells.get("time") or {}).get("t", "")).upper()
        title_t = str((cells.get("title") or {}).get("t", "")).upper()[:46]
        cal_cell = cells.get("cal") or {}
        cal_t = str(cal_cell.get("t", "")).upper()
        # CAL name in its exact canonical calendar colour (pages.g1_cal_color sends "rgb").
        rgb = cal_cell.get("rgb")
        if isinstance(rgb, (list, tuple)) and len(rgb) == 3:
            cal_col = "#{:02x}{:02x}{:02x}".format(*(int(v) for v in rgb))
        else:
            cal_col = pcol(cal_t)

        stext(d, (x0, yy), f"{i + 1:02d}", F(MONO, 22), dim, 2, "lm")
        stext(d, (x0 + 68, yy), day_t, F(ALDRICH, 20), day_c, 3, "lm")
        stext(d, (x0 + 260, yy), time_t, F(MONO, 22), "#ffe2a6" if time_t != "ALL DAY" else dim, 1, "lm")
        d.rounded_rectangle((x0 + 480, yy - 11, x0 + 492, yy + 11), 3, fill=cal_col)
        stext(d, (x0 + 505, yy), title_t, F(MONO, 22), ink, 1, "lm")
        parts = cal_cell.get("parts")
        if isinstance(parts, list) and len(parts) > 1:
            # Shared item on several calendars: "ALE/JUSTIN", each name in its own
            # calendar colour, "/" dim (same idea as the N1 FOR column).
            fnt = F(ALDRICH, 19)
            items = []
            for pt in parts:
                name = str(pt.get("t", "")).upper()
                rgb = pt.get("rgb")
                col = "#{:02x}{:02x}{:02x}".format(*(int(v) for v in rgb)) if isinstance(rgb, (list, tuple)) and len(rgb) == 3 else dim
                if name:
                    items.append((name, col))
            sep_w = spaced_len(d, "/", fnt, 3)
            total = sum(spaced_len(d, n, fnt, 3) for n, _ in items) + sep_w * max(0, len(items) - 1)
            cx = x1 - total
            for k, (name, col) in enumerate(items):
                if k:
                    stext(d, (cx, yy), "/", fnt, dim, 3, "lm")
                    cx += sep_w
                stext(d, (cx, yy), name, fnt, col, 3, "lm")
                cx += spaced_len(d, name, fnt, 3)
        else:
            stext(d, (x1, yy), cal_t, F(ALDRICH, 19), cal_col, 3, "rm")
        reveals.append(_rev(x0 - 4, yy - 17, x1 - x0 + 10, 35, 650 + i * 160, 220, 1))
        yy += pitch

    hline(d, x0, x1, yy - 2, line, 2)
    reveals.append(_rev(x0, yy - 4, x1 - x0 + 2, 6, 650 + len(rows[:18]) * 160, 220, 1))
    ft = _footer_text(Wd.get("ftr"))
    if ft:
        stext(d, (x1, 1054), ft, F(MONO, 17), dim, 2, "rm")
        reveals.append(_rev(900, 1036, 960, 38, 3800, 280, 1))
    return img, pal, reveals, blinks


# =========================================================================
# g2: Calendar Today (blue) — with short titles in timeline lanes!
# =========================================================================
def _render_g2(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "blue"
    P = PAL[pal]
    w = widgets[0]
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    _header(
        d, P,
        "GAIA GARDENS  ·  CALENDAR",
        "CAL 02", "TODAY",
        _local_clock_str(tz_name)[:9],
        str(w.get("footer_right", "")).split("·")[0].strip() or _local_clock_str(tz_name),
        reveals=reveals, blinks=blinks, seed=17,
    )

    # Legend
    lx = 70
    for it in w.get("columns") or []:
        c = pcol(it.get("color"))
        d.rounded_rectangle((lx, 249, lx + 34, 275), 5, fill=c)
        lab = str(it.get("label", ""))
        stext(d, (lx + 46, 262), lab, F(ALDRICH, 20), ink, 3, "lm")
        lx += 46 + int(spaced_len(d, lab, F(ALDRICH, 20), 3)) + 44
    reveals.append(_rev(66, 244, 1200, 38, 320, 260, 1))

    # Left: Chronological log
    # The same item on more than one calendar (same title and time) is logged once,
    # with a gray marker like the shared blocks on the Week view (Dec 24, 2026, Justin).
    # The person lanes on the right keep drawing it in each owner's lane.
    evs = []
    _log_seen: dict[tuple, dict] = {}
    for e in sorted(w.get("events") or [], key=lambda e: e.get("start_min", 0)):
        key = (" ".join(str(e.get("title", "")).lower().replace("–", "-").split()),
               e.get("start_min"), e.get("end_min"))
        if key in _log_seen:
            prev = _log_seen[key]
            if prev.get("color") != e.get("color"):
                prev["color"] = [200, 200, 200]
            continue
        e = dict(e)
        _log_seen[key] = e
        evs.append(e)
    x0 = 70
    y = 320
    stext(d, (x0, y), "CHRONOLOGICAL LOG", F(MONO, 22), dim, 3, "lm")
    hline(d, x0, x0 + 810, y + 20, line, 2)
    reveals.append(_rev(x0 - 4, y - 16, 820, 42, 450, 240, 1))

    f = F(MONO, 25)
    yy = y + 56
    for idx, e in enumerate(evs):
        if yy > 990:
            break
        lines = wrap(f"{idx + 1:02d} " + str(e.get("title", "")).upper(), 27)
        s = f"{hm(e['start_min'])}-{hm(e['end_min'])}"
        stext(d, (x0, yy), s, f, dim, 2, "lm")
        d.rounded_rectangle((x0 + 245, yy - 12, x0 + 257, yy + 12), 3, fill=pcol(e.get("color")))
        for k, ln in enumerate(lines[:2]):
            stext(d, (x0 + 276, yy + k * 30), ln, f, ink, 2, "lm")
        row_h = 30 * min(2, len(lines)) + 14
        reveals.append(_rev(x0 - 4, yy - 16, 820, row_h, 750 + idx * 190, 220, 1))
        yy += row_h

    if not evs:
        stext(d, (x0, yy), "NO SCHEDULED EVENTS TODAY", F(MONO, 24), dim, 2, "lm")
        reveals.append(_rev(x0 - 4, yy - 16, 600, 34, 800, 220, 1))

    # Right: vertical day scale + person lanes WITH short titles!
    tx = 985
    top, bot = 330, 1000
    s0 = int(w.get("start_min", 240))
    s1 = int(w.get("end_min", 1380))
    span = max(60, s1 - s0)

    def Y(m: int) -> float:
        return top + (m - s0) / span * (bot - top)

    d.line((tx, top, tx, bot), fill=line, width=2)
    for h in range(4, 24, 2):
        m = h * 60
        if s0 <= m <= s1:
            yy2 = Y(m)
            d.line((tx - 10, yy2, tx, yy2), fill=line, width=2)
            stext(d, (tx - 18, yy2), f"{h:02d}00", F(MONO, 17), dim, 1, "rm")
    reveals.append(_rev(tx - 80, top - 16, 90, bot - top + 32, 900, 750, 2))

    cols = w.get("columns") or []
    lane_w = 212
    for ci, c in enumerate(cols[:4]):
        lx = tx + 46 + ci * lane_w
        lab = {"CHARTERCAPTAIN": "CHTR CAPT", "PERSONAL": "PERSONAL"}.get(str(c.get("label", "")), str(c.get("label", "")))
        fnt = F(ALDRICH, 19)
        pw = spaced_len(d, lab, fnt, 3) + 26
        cc = pcol(c.get("color"))
        d.rounded_rectangle((lx, 284, lx + pw, 318), 6, outline=cc, width=2)
        stext(d, (lx + 13, 301), lab, fnt, cc, 3, "lm")
        if c.get("empty"):
            stext(d, (lx, 350), "----", F(MONO, 20), dim, 2, "la")
        reveals.append(_rev(lx - 2, 282, lane_w, 86, 1300 + ci * 140, 240, 1))

    # Track last label Y per lane to avoid overlapping short titles
    lane_last_y: dict[int, float] = {}
    for j, e in enumerate(evs):
        ci = int(e.get("col", 0))
        if ci >= 4:
            continue
        lx = tx + 46 + ci * lane_w
        y0, y1 = Y(e["start_min"]), max(Y(e["start_min"]) + 10, Y(e["end_min"]))
        cc = pcol(e.get("color"))
        d.line((lx, y0, lx, y1), fill=cc, width=5)
        d.line((lx - 8, y0, lx + 8, y0), fill=cc, width=2)
        d.line((lx - 8, y1, lx + 8, y1), fill=cc, width=2)
        # Show short title right beside the span (fixing round-2 weak spot!)
        ly = max(y0 - 2, lane_last_y.get(ci, -100.0) + 18)
        short = str(e.get("title", "")).upper()[:15]
        stext(d, (lx + 12, ly), f"{j + 1:02d} {short}", F(MONO, 14), cc, 0, "la")
        lane_last_y[ci] = ly
        reveals.append(_rev(lx - 10, int(min(y0, ly)) - 4, lane_w - 4, int(max(y1, ly + 18) - min(y0, ly)) + 10, 1800 + j * 140, 280, 2))

    stext(d, (1850, 1052), str(w.get("footer_right", "")), F(MONO, 17), dim, 2, "rm")
    reveals.append(_rev(1200, 1034, 660, 38, 3200, 250, 1))
    return img, pal, reveals, blinks


# =========================================================================
# g3: Calendar Week (royal) — improved wrapping & zero column collisions!
# =========================================================================
def _render_g3(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "royal"
    P = PAL[pal]
    w = widgets[0]
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    cols = w.get("columns") or []
    rng_txt = f"{cols[0]['label']} - {cols[-1]['label']}" if len(cols) >= 2 else _local_clock_str(tz_name)[:9]
    _header(
        d, P,
        "GAIA GARDENS  ·  CALENDAR",
        "CAL 03", "WEEK",
        rng_txt,
        str(w.get("footer_right", "")).split("·")[0].strip() or _local_clock_str(tz_name),
        reveals=reveals, blinks=blinks, seed=19,
    )

    lx = 70
    for it in w.get("legend") or []:
        c = pcol(it.get("color"))
        d.rounded_rectangle((lx, 249, lx + 34, 275), 5, fill=c)
        lab = str(it.get("label", ""))
        stext(d, (lx + 46, 262), lab, F(ALDRICH, 20), ink, 3, "lm")
        lx += 46 + int(spaced_len(d, lab, F(ALDRICH, 20), 3)) + 44
    reveals.append(_rev(66, 244, 1200, 38, 320, 260, 1))

    x0, x1 = 46, 1874
    cw = (x1 - x0) / 7.0
    top = 300
    div_col = mix(hex2rgb(P["edge"]), hex2rgb(line), 0.35)
    for ci, c in enumerate(cols[:7]):
        cx = x0 + ci * cw
        lab = str(c.get("label", ""))
        fnt = F(ALDRICH, 25)
        if c.get("today"):
            tbox = plate_label(d, cx + cw / 2, 318, lab, fnt, P["plate"], P["ptxt"], sp=4, padx=16, pady=4)
            blinks.append(_blk(tbox, 500, 1100, 6000, 400, 25, 41))
        else:
            stext(d, (cx + cw / 2, 318), lab, fnt, ink, 4, "mm")
        if ci > 0:
            d.line((cx, top + 40, cx, 1015), fill=div_col, width=1)
    hline(d, x0, x1, top + 42, line, 2)
    reveals.append(_rev(x0 - 4, top - 8, x1 - x0 + 8, 56, 420, 320, 1))

    ally: dict[int, list[dict]] = {}
    for a in w.get("allday") or []:
        ally.setdefault(int(a.get("col", 0)), []).append(a)

    for ci in range(min(7, len(cols))):
        cx = x0 + ci * cw
        yy = top + 60
        k = 0
        for a in ally.get(ci, []):
            cc = pcol(a.get("color"))
            d.rounded_rectangle((cx + 8, yy - 4, cx + cw - 8, yy + 26), 5, outline=cc, width=2)
            t_txt = str(a.get("title", "")).upper().replace(" (COMPANY-WIDE)", " CO.")[:21]
            stext(d, (cx + 15, yy + 11), t_txt, F(MONO, 14), cc, 0, "lm")
            reveals.append(_rev(int(cx + 6), int(yy - 6), int(cw - 10), 36, 800 + ci * 110 + k * 100, 200, 1))
            yy += 36
            k += 1
        if ally.get(ci):
            yy += 6

        evs = sorted([e for e in (w.get("events") or []) if int(e.get("col", -1)) == ci],
                     key=lambda e: (e.get("start_min", 0), e.get("x0", 0)))
        for e in evs:
            if yy > 985:
                break
            cc = pcol(e.get("color"))
            stext(d, (cx + 8, yy), hm(e["start_min"]), F(MONO, 18), dim, 0, "lm")
            d.rounded_rectangle((cx + 58, yy - 9, cx + 66, yy + 9), 3, fill=cc)
            tx = cx + 74
            # Wrap to 18 chars at 14px SpaceMono (~154px) so it NEVER overflows cw=261px
            lines = wrap(str(e.get("title", "")).upper(), 18)
            shown_lines = lines[:3]
            for li, ln in enumerate(shown_lines):
                stext(d, (tx, yy + li * 18), ln, F(MONO, 14), ink, 0, "lm")
            half = (e.get("x1", 1.0) - e.get("x0", 0.0)) < 0.99
            if half:
                stext(d, (tx, yy + 18 * len(shown_lines) + 1), "TO " + hm(e["end_min"]) + " +", F(MONO, 13), dim, 0, "lm")
            row_h = 18 * len(shown_lines) + (17 if half else 0) + 15
            reveals.append(_rev(int(cx + 4), int(yy - 12), int(cw - 6), row_h, 900 + ci * 110 + k * 120, 210, 1))
            yy += row_h
            k += 1
        if not evs and not ally.get(ci):
            stext(d, (cx + cw / 2, yy + 10), "--------", F(MONO, 20), dim, 2, "mm")
            reveals.append(_rev(int(cx + 20), int(yy - 4), int(cw - 40), 30, 1100 + ci * 110, 200, 1))

    stext(d, (1865, 1052), f"{w.get('footer_right', '')}   ·   {w.get('footer', '')}".strip(" ·"), F(MONO, 17), dim, 2, "rm")
    reveals.append(_rev(900, 1034, 980, 38, 3200, 280, 1))
    return img, pal, reveals, blinks


# =========================================================================
# t1: Trello List (mauve)
# =========================================================================
def _render_t1(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "mauve"
    P = PAL[pal]
    w = widgets[0]
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    sub = str(w.get("subtitle", "")).split("·")[-1].strip()
    _header(
        d, P,
        "GAIA GARDENS  ·  BRAUN FAMILY TASKS",
        "TSK 01", "TASKS",
        sub or "TASKS",
        str(w.get("footer_right", "")) or _local_clock_str(tz_name),
        reveals=reveals, blinks=blinks, seed=23,
    )

    x0, x1 = 90, 1830
    y = 286
    stext(d, (x0, y), "NO", F(MONO, 20), dim, 2, "lm")
    stext(d, (x0 + 70, y), "LIST", F(MONO, 20), dim, 2, "lm")
    stext(d, (x0 + 290, y), "TASK", F(MONO, 20), dim, 2, "lm")
    stext(d, (1330, y), "ASSIGNED", F(MONO, 20), dim, 2, "lm")
    stext(d, (x1, y), "DUE", F(MONO, 20), dim, 2, "rm")
    hline(d, x0, x1, y + 18, line, 2)
    reveals.append(_rev(x0 - 4, y - 16, x1 - x0 + 10, 40, 350, 260, 1))

    rows = w.get("rows") or []
    yy = y + 54
    pitch = 40
    prev = None
    f = F(MONO, 25)
    for i, r in enumerate(rows[:16]):
        if r.get("list") != prev and prev is not None:
            yy += 8
        prev = r.get("list")
        lc = LISTCOL.get(str(r.get("list", "")), ink)
        stext(d, (x0, yy), f"{i + 1:02d}", f, dim, 2, "lm")
        stext(d, (x0 + 70, yy), str(r.get("list", "")), F(ALDRICH, 21), lc, 3, "lm")
        stext(d, (x0 + 290, yy), str(r.get("task", "")).upper()[:46], f, ink, 1, "lm")
        cx = 1330
        who_list = r.get("who") or []
        for who in who_list:
            cx += owner_chip(d, cx, yy, str(who.get("label", ""))) + 10
        if not who_list:
            stext(d, (1330, yy), "------", F(MONO, 22), dim, 2, "lm")
        due = str(r.get("due", "--"))
        stext(d, (x1, yy), due if due != "--" else "----", F(MONO, 23), ink if due != "--" else dim, 2, "rm")
        reveals.append(_rev(x0 - 4, yy - 19, x1 - x0 + 10, 39, 650 + i * 190, 220, 1))
        yy += pitch

    hline(d, x0, x1, min(yy - 4, 992), line, 2)
    reveals.append(_rev(x0, min(yy - 6, 990), x1 - x0 + 2, 6, 650 + len(rows[:16]) * 190, 220, 1))

    ly = 1024
    stext(d, (x0, ly), "OWNERS", F(MONO, 18), dim, 2, "lm")
    cx = x0 + 130
    for name in ("ELMER", "CHARLES", "ARTHUR", "EUGENE", "BUFORD", "LEROY", "CLIFFORD", "HENRY", "ROUTINE", "IMPORTANT"):
        cx += owner_chip(d, cx, ly, name, h=26, size=15) + 10
    stext(d, (960, 1062), str(w.get("footer", "")), F(MONO, 15), dim, 1, "mm")
    reveals.append(_rev(x0 - 4, 1004, x1 - x0 + 10, 74, 3800, 300, 1))
    return img, pal, reveals, blinks


# =========================================================================
# t2: Trello Board (mauve) — 5 Discovery swim-lane columns
# =========================================================================
def _render_t2(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "mauve"
    P = PAL[pal]
    w = widgets[0]
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    lanes = w.get("lanes") or []
    # Preferred Discovery order: TODAY, DOING, THIS WEEK, BLOCKED, DONE THIS WEEK
    order = {"TODAY": 0, "DOING": 1, "THIS WEEK": 2, "BLOCKED": 3, "DONE THIS WEEK": 4}
    lanes_sorted = sorted(lanes, key=lambda ln: order.get(str(ln.get("title", "")).upper(), 99))

    total_cards = sum(len(ln.get("cards") or []) for ln in lanes_sorted)
    _header(
        d, P,
        "GAIA GARDENS  ·  BRAUN FAMILY TASKS",
        "TSK 02", "BOARD",
        f"{total_cards} CARDS",
        str(w.get("footer_right", "")) or _local_clock_str(tz_name),
        reveals=reveals, blinks=blinks, seed=29,
    )

    x0, x1 = 56, 1864
    n_lanes = max(1, min(5, len(lanes_sorted)))
    lw = (x1 - x0) / n_lanes
    top = 278
    div_col = mix(hex2rgb(P["edge"]), hex2rgb(line), 0.35)

    for li, ln in enumerate(lanes_sorted[:5]):
        lx = x0 + li * lw
        title = str(ln.get("title", "")).upper()
        cards = ln.get("cards") or []
        lc = LISTCOL.get(title, ink)
        if title == "TODAY":
            pbox = plate_label(d, lx + lw / 2, top + 16, f"{title} ({len(cards)})", F(ALDRICH, 20), P["plate"], P["ptxt"], sp=3, padx=14, pady=4)
            blinks.append(_blk(pbox, 500, 1000, 5800, 400, 25, 43))
        else:
            stext(d, (lx + lw / 2, top + 16), f"{title} ({len(cards)})", F(ALDRICH, 20), lc, 3, "mm")
        hline(d, lx + 12, lx + lw - 12, top + 40, lc, 2)
        if li > 0:
            d.line((lx, top + 40, lx, 1006), fill=div_col, width=1)
        reveals.append(_rev(int(lx + 4), top - 4, int(lw - 8), 50, 400 + li * 100, 220, 1))

        yy = top + 64
        for ci, card in enumerate(cards):
            if yy > 965:
                stext(d, (lx + 16, 986), f"+{len(cards) - ci} MORE", F(MONO, 16), dim, 2, "lm")
                break
            lines = wrap(f"{ci + 1:02d} " + str(card.get("task", "")).upper(), 23)
            shown = lines[:3]
            for k, tln in enumerate(shown):
                stext(d, (lx + 14, yy + k * 21), tln, F(MONO, 16), ink if k > 0 else ink, 0, "lm")
            cy = yy + len(shown) * 21 + 10
            who_list = card.get("who") or []
            due = str(card.get("due", "")).strip()
            if who_list or due:
                cx = lx + 14
                for who in who_list[:3]:
                    cx += owner_chip(d, cx, cy, str(who.get("label", "")), h=22, size=13) + 6
                if due:
                    stext(d, (lx + lw - 14, cy), due, F(MONO, 14), "#ffe2a6", 1, "rm")
                card_h = len(shown) * 21 + 36
            else:
                card_h = len(shown) * 21 + 16
            hline(d, lx + 14, lx + lw - 14, yy + card_h - 6, div_col, 1)
            reveals.append(_rev(int(lx + 8), int(yy - 10), int(lw - 14), card_h + 4, 750 + li * 130 + ci * 130, 210, 1))
            yy += card_h + 4

    ly = 1028
    stext(d, (x0, ly), "OWNERS", F(MONO, 16), dim, 2, "lm")
    cx = x0 + 115
    for name in ("ELMER", "CHARLES", "ARTHUR", "EUGENE", "BUFORD", "LEROY", "CLIFFORD", "HENRY", "ROUTINE", "IMPORTANT"):
        cx += owner_chip(d, cx, ly, name, h=24, size=14) + 9
    stext(d, (1864, 1062), str(w.get("footer", "")), F(MONO, 15), dim, 1, "rm")
    reveals.append(_rev(x0 - 4, 1010, x1 - x0 + 10, 68, 3600, 300, 1))
    return img, pal, reveals, blinks


# =========================================================================
# c1 / c2: Cameras (teal) — LIVE RTSP VIDEO inside HAL optical frame!
# =========================================================================
# Video widget grid rect: 48x27 grid (40x40px cells on 1920x1080, matching mfd_render.c)
# rect [2, 7, 31, 17] => x=80..1320 (1240px), y=280..960 (680px)
CAM_VIDEO_RECT = [2, 7, 31, 17]


def _render_cam(page_id: str, widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "teal"
    P = PAL[pal]
    Wd = {w["id"]: w for w in widgets}
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    is_c1 = (page_id == "c1")
    plate_code = "CAM 01" if is_c1 else "CAM 02"
    title = "DRIVEWAY" if is_c1 else "BACK DECK"
    hdr = Wd.get("hdr") or {}
    out = hdr.get("outdoor") or {}
    pg = hdr.get("page") or {"i": 1, "n": 1}

    _header(
        d, P,
        "GAIA GARDENS  ·  OPTICAL SURVEILLANCE",
        plate_code, title,
        "OUT " + str(out.get("value", "--")).replace("°", " "),
        _local_clock_str(tz_name),
        left2="LIVE RTSP",
        right2=f"PAGE {int(pg.get('i', 1)):02d}/{int(pg.get('n', 1)):02d}",
        reveals=reveals, blinks=blinks, seed=31 if is_c1 else 37,
    )

    # Optical frame around the live video rect (48x27 grid, 40x40px cells)
    vx0 = CAM_VIDEO_RECT[0] * (W // 48)
    vy0 = CAM_VIDEO_RECT[1] * (H // 27)
    vx1 = (CAM_VIDEO_RECT[0] + CAM_VIDEO_RECT[2]) * (W // 48)
    vy1 = (CAM_VIDEO_RECT[1] + CAM_VIDEO_RECT[3]) * (H // 27)
    # Dark interior so before first RTSP frame arrives it looks like an optical aperture
    d.rectangle((vx0, vy0, vx1, vy1), fill="#081620", outline=line, width=2)
    # Corner discovery reticles around the video frame
    cl = 22
    for cx, cy, sx, sy in ((vx0 - 8, vy0 - 8, 1, 1), (vx1 + 8, vy0 - 8, -1, 1),
                           (vx0 - 8, vy1 + 8, 1, -1), (vx1 + 8, vy1 + 8, -1, -1)):
        d.line((cx, cy, cx + sx * cl, cy), fill=ink, width=3)
        d.line((cx, cy, cx, cy + sy * cl), fill=ink, width=3)
    note = (Wd.get("cam_note") or {}).get("text", "DIRECT PROTECT RTSP · 1280x720")
    stext(d, (vx0, vy1 + 22), str(note).upper(), F(MONO, 18), dim, 2, "lm")
    stext(d, (vx1, vy1 + 22), "SIGNAL LIVE", F(ALDRICH, 18), "#7df0a0", 3, "rm")
    reveals.append(_rev(vx0 - 12, vy0 - 12, vx1 - vx0 + 24, vy1 - vy0 + 56, 350, 450, 0))

    # Right column: Detections log + Security annunciators
    rx0, rx1 = 1385, 1855
    roster = Wd.get("cam_roster") or {}
    stext(d, (rx0, 272), str(roster.get("title", "DETECTIONS · 24H")).upper()[:26], F(MONO, 20), dim, 2, "lm")
    hline(d, rx0, rx1, 294, line, 2)
    reveals.append(_rev(rx0 - 4, 256, rx1 - rx0 + 10, 44, 420, 240, 1))

    rows = roster.get("rows") or []
    yy = 328
    for i, r in enumerate(rows[:10]):
        cell = (r.get("cells") or {}).get("ln") or {}
        txt = str(cell.get("t", "")).upper()[:28]
        col = "#ffe2a6" if cell.get("c") == "amber" else ("#7df0a0" if cell.get("c") == "green" else ink)
        stext(d, (rx0, yy), f"{i + 1:02d}", F(MONO, 20), dim, 1, "lm")
        stext(d, (rx0 + 44, yy), txt, F(MONO, 20), col, 1, "lm")
        reveals.append(_rev(rx0 - 4, yy - 15, rx1 - rx0 + 10, 32, 700 + i * 160, 200, 1))
        yy += 38
    if not rows:
        stext(d, (rx0, yy), "NO RECENT DETECTIONS", F(MONO, 20), dim, 2, "lm")
        reveals.append(_rev(rx0 - 4, yy - 15, rx1 - rx0 + 10, 32, 700, 200, 1))

    hline(d, rx0, rx1, 742, line, 2)
    stext(d, (rx0, 774), "SECURITY STATUS", F(MONO, 20), dim, 2, "lm")
    reveals.append(_rev(rx0 - 4, 738, rx1 - rx0 + 10, 52, 2200, 220, 1))

    for j, k in enumerate(("cam_alarm", "cam_doors")):
        ann = Wd.get(k)
        if not ann:
            continue
        ay = 824 + j * 58
        lab = f"{ann.get('text', '')}  {ann.get('text2', '')}".strip().upper()
        pbox = plate_label(d, rx0, ay, lab, F(ALDRICH, 22), P["plate"], P["ptxt"], sp=3, padx=14, pady=5, anchor="lm")
        reveals.append(_rev(rx0 - 4, ay - 26, rx1 - rx0 + 10, 52, 2450 + j * 220, 180, 0))
        blinks.append(_blk(pbox, 2450 + j * 220, 1200, 5400 + j * 1100, 450, 25, 51 + j))

    ft = _footer_text(Wd.get("ftr"))
    if ft:
        stext(d, (1855, 1054), ft, F(MONO, 17), dim, 2, "rm")
        reveals.append(_rev(900, 1036, 965, 38, 3000, 260, 1))
    return img, pal, reveals, blinks


# =========================================================================
# n1: Notifications (red)
# =========================================================================
def _render_n1(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "red"
    P = PAL[pal]
    Wd = {w["id"]: w for w in widgets}
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    hdr = Wd.get("hdr") or {}
    out = hdr.get("outdoor") or {}
    pg = hdr.get("page") or {"i": 1, "n": 1}
    _header(
        d, P,
        "GAIA GARDENS  ·  NOTIFICATIONS",
        "NTF 01", "ALERTS",
        "OUT " + str(out.get("value", "--")).replace("°", " "),
        _local_clock_str(tz_name),
        right2=f"PAGE {int(pg.get('i', 1)):02d}/{int(pg.get('n', 1)):02d}",
        reveals=reveals, blinks=blinks, seed=59,
    )

    w = Wd.get("notif_tbl") or {}
    x0, x1 = 90, 1830
    y = 280
    stext(d, (x0, y), str(w.get("title", "NEEDS ATTENTION")), F(MONO, 21), dim, 2, "lm")
    hline(d, x0, x1, y + 20, line, 2)
    # CAT (domain category chip, Dec 22, 2026) sits between the LVL severity badge and ITEM.
    cols = [(x0, "NO"), (x0 + 70, "LVL"), (x0 + 196, "CAT"), (x0 + 350, "ITEM"), (1330, "FOR"), (x1, "DUE / AGE")]
    for cx, lab in cols:
        stext(d, (cx, y + 44), lab, F(MONO, 18), dim, 2, "rm" if lab == "DUE / AGE" else "lm")
    reveals.append(_rev(x0 - 4, y - 16, x1 - x0 + 10, 74, 350, 260, 1))

    rows = w.get("rows") or []
    yy = y + 80
    pitch = 37
    for i, r in enumerate(rows[:18]):
        c = r.get("cells") or {}
        f_off = bool(r.get("flash_off"))
        f_kind = str(r.get("flash_kind") or "")
        is_pm25 = f_kind in ("pm25_warn", "pm25_caut", "ecowitt_warn", "ecowitt_caut")
        lvl_raw = str((c.get("lvl") or {}).get("t", "")).upper()
        lvl = lvl_raw if lvl_raw else ("WARN" if f_kind in ("pm25_warn", "ecowitt_warn") else ("CAUT" if f_kind in ("pm25_caut", "ecowitt_caut") else "ADVS"))

        # ECAM-style row highlight band for flashing PM2.5 caution/warning alerts
        if is_pm25:
            rbox = (int(x0 - 10), int(yy - 18), int(x1 + 10), int(yy + 18))
            if f_kind in ("pm25_warn", "ecowitt_warn"):
                if not f_off:
                    d.rounded_rectangle(rbox, 5, fill="#3c0e11", outline="#ff4a4a", width=2)
                else:
                    d.rounded_rectangle(rbox, 5, outline="#6e2326", width=1)
            else:
                if not f_off:
                    d.rounded_rectangle(rbox, 5, fill="#362409", outline="#ffb028", width=2)
                else:
                    d.rounded_rectangle(rbox, 5, outline="#6b4b16", width=1)

        stext(d, (x0, yy), f"{i + 1:02d}", F(MONO, 23), dim, 2, "lm")
        fnt = F(ALDRICH, 19)
        pw = spaced_len(d, lvl, fnt, 3) + 20
        lbox = (int(x0 + 70), int(yy - 15), int(x0 + 70 + pw), int(yy + 15))
        if is_pm25:
            if f_kind in ("pm25_warn", "ecowitt_warn"):
                if not f_off:
                    d.rounded_rectangle(lbox, 5, fill="#ff4a4a")
                    stext(d, (x0 + 80, yy), lvl, fnt, "#140606", 3, "lm")
                else:
                    d.rounded_rectangle(lbox, 5, outline="#8a3030", width=2)
                    stext(d, (x0 + 80, yy), lvl, fnt, "#a05555", 3, "lm")
            else:
                if not f_off:
                    d.rounded_rectangle(lbox, 5, fill="#ffb028")
                    stext(d, (x0 + 80, yy), lvl, fnt, "#1a1104", 3, "lm")
                else:
                    d.rounded_rectangle(lbox, 5, outline="#8a601b", width=2)
                    stext(d, (x0 + 80, yy), lvl, fnt, "#a37b36", 3, "lm")
        elif lvl == "ADVS":
            d.rounded_rectangle(lbox, 5, outline=line, width=2)
            stext(d, (x0 + 80, yy), lvl, fnt, ink, 3, "lm")
        else:
            d.rounded_rectangle(lbox, 5, fill=P["plate"])
            stext(d, (x0 + 80, yy), lvl, fnt, P["ptxt"], 3, "lm")
            blinks.append(_blk(lbox, 650 + i * 160, 2200, 3400, 750, 15, 70 + i))

        # Category chip: thin coloured outline + coloured code on the dark panel, so it
        # reads differently from the filled/!outlined LVL severity badge.
        cc = c.get("cat") or {}
        cat_t = str(cc.get("t", "")).upper()
        if cat_t and ((c.get("lvl") or {}).get("c") != "black" or is_pm25):
            rgb = cc.get("rgb")
            cat_col = "#{:02x}{:02x}{:02x}".format(*(int(v) for v in rgb)) if isinstance(rgb, (list, tuple)) and len(rgb) == 3 else ink
            cfnt = F(ALDRICH, 16)
            cw = spaced_len(d, cat_t, cfnt, 2) + 18
            cbox = (int(x0 + 196), int(yy - 13), int(x0 + 196 + max(cw, 92)), int(yy + 13))
            d.rounded_rectangle(cbox, 4, outline=cat_col, width=2)
            stext(d, ((cbox[0] + cbox[2]) / 2, yy), cat_t, cfnt, cat_col, 2, "mm")

        item_t = str((c.get("item") or {}).get("t", "")).upper()[:40]
        if is_pm25:
            if f_kind in ("pm25_warn", "ecowitt_warn"):
                item_col = "#ffd6d6" if not f_off else "#b07a7a"
            else:
                item_col = "#ffe6b3" if not f_off else "#a88d5c"
        else:
            item_col = ink
        stext(d, (x0 + 350, yy), item_t, F(MONO, 22), item_col, 1, "lm")
        who_cell = c.get("who") or {}
        who = str(who_cell.get("t", "")).upper()
        # FOR chips in the exact canonical person/bot colours (Dec 23, 2026, Justin),
        # same outlined style as the standard N1. Colours come from pages.n1_for_parts.
        if who and (who_cell.get("c") != "black" or is_pm25):
            parts = who_cell.get("parts")
            if not (isinstance(parts, list) and parts):
                rgb0 = who_cell.get("rgb")
                parts = [{"t": who, "rgb": rgb0 if who_cell.get("chip") else None}]
            cx = 1330
            for pt in parts:
                name = str(pt.get("t", "")).upper()
                rgb = pt.get("rgb")
                if not name:
                    continue
                if isinstance(rgb, (list, tuple)) and len(rgb) == 3:
                    cx += _n1_for_chip(d, cx, yy, name, tuple(int(v) for v in rgb)) + 6
                else:
                    stext(d, (cx, yy), name, F(ALDRICH, 18), dim, 3, "lm")
                    cx += spaced_len(d, name, F(ALDRICH, 18), 3) + 12
        wc = c.get("when") or {}
        wcol = item_col if is_pm25 else ("#ffd9a0" if wc.get("c") == "amber" else ink)
        stext(d, (x1, yy), str(wc.get("t", "")).upper(), F(MONO, 21), wcol, 1, "rm")
        reveals.append(_rev(x0 - 4, yy - 17, x1 - x0 + 10, 35, 650 + i * 160, 200, 1))
        yy += pitch

    hline(d, x0, x1, yy - 4, line, 2)
    reveals.append(_rev(x0, yy - 6, x1 - x0 + 2, 6, 650 + len(rows[:18]) * 160, 220, 1))
    ft = _footer_text(Wd.get("ftr"))
    if ft:
        stext(d, (x1, 1052), ft, F(MONO, 17), dim, 2, "rm")
        reveals.append(_rev(900, 1034, 960, 38, 3800, 280, 1))
    return img, pal, reveals, blinks


# =========================================================================
# a1: Ale's Office Comfort (blue) - added Dec 22, 2026
# =========================================================================
def _a1_col(P: dict[str, str], c: Any, fallback: str | None = None) -> str:
    """Map a 767 widget colour name to a HAL ink colour."""
    return {
        "amber": "#ffe2a6", "red": "#ffb3b3", "green": P["ink"], "cyan": P["ink"],
        "magenta": "#f3c6ff", "white": P["ink"], "gray": P["dim"],
    }.get(str(c or ""), fallback or P["ink"])


def _render_a1(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "blue"
    P = PAL[pal]
    Wd = {w["id"]: w for w in widgets}
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    hdr = Wd.get("hdr") or {}
    out = hdr.get("outdoor") or {}
    pg = hdr.get("page") or {"i": 1, "n": 1}
    _header(
        d, P,
        "GAIA GARDENS  \u00b7  ENVIRONMENTAL CONTROL",
        "AC 01", "ALE OFFICE",
        "OUT " + str(out.get("value", "--")).replace("\u00b0", " "),
        _local_clock_str(tz_name),
        left2="SRC " + str(out.get("src", "")),
        right2=f"PAGE {int(pg.get('i', 1)):02d}/{int(pg.get('n', 1)):02d}",
        reveals=reveals, blinks=blinks, seed=17,
    )

    def vtext(wid: str) -> str:
        return str((Wd.get(wid) or {}).get("value", "--"))

    # ---- Left: hero attic temperature -------------------------------------
    hero = Wd.get("temp_hero") or {}
    x0, x1 = 70, 760
    top = 272
    stext(d, (x0, top), "ATTIC  /  ALE'S OFFICE  TEMPERATURE", F(MONO, 22), dim, 3, "lm")
    hline(d, x0, x1, top + 22, line, 2)
    hv = str(hero.get("value", "--"))
    hcol = _a1_col(P, hero.get("color"))
    big = F(MONOB, 190)
    tw = d.textlength(hv, font=big)
    cx = (x0 + x1) / 2
    d.text((cx - tw / 2 - 30, 455), hv, font=big, fill=hcol, anchor="lm")
    stext(d, (cx + tw / 2 - 10, 400), "DEG F", F(ALDRICH, 30), dim, 4, "lm")
    trend = str(hero.get("trend") or "")
    if trend in ("up", "down"):
        tx = cx + tw / 2 + 70
        if trend == "up":
            d.polygon([(tx, 520), (tx + 36, 520), (tx + 18, 486)], fill=hcol)
        else:
            d.polygon([(tx, 486), (tx + 36, 486), (tx + 18, 520)], fill=hcol)
    sub = str(hero.get("sub") or "")
    if sub:
        stext(d, (cx, 590), sub.replace("\u00b0", " "), F(MONO, 34), _a1_col(P, hero.get("sub_color")), 4, "mm")
    reveals.append(_rev(x0 - 4, top - 16, x1 - x0 + 10, 360, 350, 420, 1))

    # Status annunciators under the hero
    stats = [("a1_alarm", "ALARM"), ("a1_doors", "DOORS"), ("a1_furnace", "FURNACE"), ("a1_blower", "BLOWER")]
    bw = (x1 - x0 - 3 * 16) / 4
    by0, by1 = 640, 742
    for i, (wid, lab) in enumerate(stats):
        w = Wd.get(wid) or {}
        bx0 = x0 + i * (bw + 16)
        bx1 = bx0 + bw
        on = w.get("state") == "on"
        col = _a1_col(P, w.get("color"), dim) if on else dim
        d.rounded_rectangle((bx0, by0, bx1, by1), 8, outline=col if on else line, width=2)
        stext(d, ((bx0 + bx1) / 2, by0 + 26), str(w.get("text") or lab), F(ALDRICH, 18), dim, 3, "mm")
        t2 = str(w.get("text2") or "--")
        size = 26 if len(t2) <= 9 else 20
        stext(d, ((bx0 + bx1) / 2, by0 + 66), t2, F(MONOB, size), col, 2, "mm")
        reveals.append(_rev(bx0 - 2, by0 - 2, bw + 4, by1 - by0 + 4, 800 + i * 90, 220, 1))

    # ---- Right: comfort readouts ------------------------------------------
    rx0, rx1 = 830, 1850
    stext(d, (rx0, top), "COMFORT  READOUTS", F(MONO, 22), dim, 3, "lm")
    hline(d, rx0, rx1, top + 22, line, 2)
    rows = [
        ("TARGET", "a1_target", "DEG F"),
        ("HUMIDITY", "a1_rh", "%"),
        ("DEW POINT", "a1_dew", "DEG F"),
        ("HOUSE AVG", "a1_house", "DEG F"),
        ("NEST SET", "a1_nest", "DEG F"),
    ]
    y = top + 66
    pitch = 66
    for i, (lab, wid, unit) in enumerate(rows):
        w = Wd.get(wid) or {}
        stext(d, (rx0, y), lab, F(MONO, 30), ink, 3, "lm")
        note = str(w.get("sub") or "").replace("\u00b0", " ")
        if note:
            stext(d, (rx0 + 330, y), note, F(MONO, 22), dim, 2, "lm")
        stext(d, (rx1 - 120, y), str(w.get("value", "--")), F(MONOB, 44),
              _a1_col(P, w.get("color")), 2, "rm")
        stext(d, (rx1, y + 6), unit, F(ALDRICH, 20), dim, 2, "rm")
        reveals.append(_rev(rx0 - 4, y - pitch / 2 + 2, rx1 - rx0 + 10, pitch - 4, 500 + i * 120, 220, 1))
        y += pitch
    hline(d, rx0, rx1, y - pitch / 2 + 4, line, 2)

    # Humidity bar
    bar = Wd.get("rh_bar") or {}
    bary = y + 6
    stext(d, (rx0, bary), "ATTIC RH", F(MONO, 22), dim, 3, "lm")
    bx0, bx1 = rx0 + 170, rx1 - 150
    try:
        bv = float(bar.get("value") or 0)
    except (TypeError, ValueError):
        bv = 0.0
    bmin = float(bar.get("min", 0) or 0)
    bmax = float(bar.get("max", 100) or 100)
    frac = max(0.0, min(1.0, (bv - bmin) / (bmax - bmin if bmax > bmin else 1)))
    d.rectangle((bx0, bary - 14, bx1, bary + 14), outline=line, width=2)
    if frac > 0 and str(bar.get("value_text", "--")) != "--":
        d.rectangle((bx0 + 3, bary - 11, bx0 + 3 + (bx1 - bx0 - 6) * frac, bary + 11),
                    fill=_a1_col(P, bar.get("fill")))
    for tk in bar.get("ticks") or []:
        try:
            tf = (float(tk.get("at")) - bmin) / (bmax - bmin)
        except (TypeError, ValueError):
            continue
        txp = bx0 + (bx1 - bx0) * tf
        d.line((txp, bary + 14, txp, bary + 24), fill=line, width=2)
        stext(d, (txp, bary + 40), str(tk.get("label", "")), F(MONO, 16), dim, 1, "mm")
    stext(d, (rx1, bary), str(bar.get("value_text", "--")), F(MONOB, 34), ink, 2, "rm")
    reveals.append(_rev(rx0 - 4, bary - 20, rx1 - rx0 + 10, 76, 1150, 260, 1))

    # ---- Bottom: 24h attic temperature chart ------------------------------
    sp = Wd.get("attic_spark") or {}
    gx0, gx1 = 150, 1850
    gy0, gy1 = 800, 975
    stext(d, (70, 772), "ALE'S OFFICE TEMP  -  24H", F(MONO, 22), dim, 3, "lm")
    last = (sp.get("last") or {}).get("text")
    if last:
        stext(d, (1850, 772), "NOW " + str(last).replace("\u00b0", " "), F(MONO, 22),
              _a1_col(P, (sp.get("last") or {}).get("color")), 3, "rm")
    yobj = sp.get("y") or {}
    ymin = float(yobj.get("min", 60))
    ymax = float(yobj.get("max", 80))
    if ymax <= ymin:
        ymax = ymin + 1

    def Y(v: float) -> float:
        v = max(ymin, min(ymax, v))
        return gy1 - (v - ymin) / (ymax - ymin) * (gy1 - gy0)

    for k in range(3):
        yy = gy0 + (gy1 - gy0) * k / 2
        d.line((gx0, yy, gx1, yy), fill=line if k == 2 else P["edge"], width=2 if k == 2 else 1)
        stext(d, (gx0 - 16, yy), f"{ymax - (ymax - ymin) * k / 2:.1f}", F(MONO, 18), dim, 1, "rm")
    d.line((gx0, gy0, gx0, gy1), fill=line, width=2)
    for ln in sp.get("lines") or []:
        try:
            ly = float(ln.get("y"))
        except (TypeError, ValueError):
            continue
        if not (ymin <= ly <= ymax):
            continue
        yy = Y(ly)
        xx = gx0
        while xx < gx1:
            d.line((xx, yy, min(xx + 14, gx1), yy), fill="#f3c6ff", width=3)
            xx += 26
        lbl = str(ln.get("label") or "")
        if lbl:
            # Right end of the chart: the left end carries the -24h trace.
            ly_lbl = yy - 16 if yy - 16 - 10 > gy0 else yy + 16
            stext(d, (gx1 - 12, ly_lbl), lbl, F(MONO, 18), "#f3c6ff", 2, "rm")
    vals = ((sp.get("series") or {}).get("v")) or []
    n = len(vals)
    if n > 1:
        prev = None
        for i, v in enumerate(vals):
            if not isinstance(v, (int, float)):
                prev = None
                continue
            px = gx0 + i / (n - 1) * (gx1 - gx0)
            py = Y(float(v))
            if prev is not None:
                d.line((prev[0], prev[1], px, py), fill=ink, width=3)
            prev = (px, py)
    labels = ((sp.get("axis") or {}).get("labels")) or []
    for i, lab in enumerate(labels):
        if len(labels) < 2:
            break
        px = gx0 + i / (len(labels) - 1) * (gx1 - gx0)
        d.line((px, gy1, px, gy1 + 8), fill=line, width=2)
        anch = "lm" if i == 0 else ("rm" if i == len(labels) - 1 else "mm")
        stext(d, (px, gy1 + 26), str(lab).upper(), F(MONO, 18), dim, 1, anch)
    reveals.append(_rev(60, 756, 1800, 262, 1300, 520, 1))

    ft = _footer_text(Wd.get("ftr"))
    if ft:
        stext(d, (960, 1050), ft, F(MONO, 18), dim, 2, "mm")
    return img, pal, reveals, blinks


# =========================================================================
# h1: House Status (teal, same ground as d1 House Systems)
# =========================================================================
def _h1_f(s: str) -> str:
    return str(s).replace("F", "", 1) if str(s).endswith("F") and str(s)[:-1].replace(".", "", 1).replace("-", "", 1).isdigit() else str(s)


def _render_h1(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "teal"
    P = PAL[pal]
    Wd = {w["id"]: w for w in widgets}
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line = P["ink"], P["dim"], P["line"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    hdr = Wd.get("hdr") or {}
    out = hdr.get("outdoor") or {}
    pg = hdr.get("page") or {"i": 1, "n": 1}
    _header(
        d, P,
        "GAIA GARDENS  \u00b7  ENVIRONMENTAL CONTROL",
        "HS 02", "HOUSE STATUS",
        "OUT " + str(out.get("value", "--")).replace("\u00b0", " "),
        _local_clock_str(tz_name),
        left2="SRC " + str(out.get("src", "")),
        right2=f"PAGE {int(pg.get('i', 1)):02d}/{int(pg.get('n', 1)):02d}",
        reveals=reveals, blinks=blinks, seed=23,
    )

    # ---- Left: room table ---------------------------------------------------
    tbl = Wd.get("rooms_tbl") or {}
    x0, x1 = 70, 1180
    top = 272
    stext(d, (x0, top), "ZONE  TEMPERATURES  \u00b7  WORST DEFICIT FIRST", F(MONO, 22), dim, 3, "lm")
    hline(d, x0, x1, top + 22, line, 2)
    c_now, c_tgt, c_dlt = 800, 985, 1170
    hy = top + 52
    stext(d, (x0, hy), "ZONE", F(MONO, 20), dim, 2, "lm")
    stext(d, (c_now, hy), "NOW", F(MONO, 20), dim, 2, "rm")
    stext(d, (c_tgt, hy), "TARGET", F(MONO, 20), dim, 2, "rm")
    stext(d, (c_dlt, hy), "DELTA", F(MONO, 20), dim, 2, "rm")
    reveals.append(_rev(x0 - 4, top - 16, x1 - x0 + 10, 92, 350, 260, 1))

    rows = tbl.get("rows") or []
    y = top + 104
    pitch = 66
    for i, r in enumerate(rows[:9]):
        cells = r.get("cells") or {}
        room = str((cells.get("room") or {}).get("t", ""))
        stext(d, (x0, y), f"{i + 1:02d}", F(MONO, 24), dim, 2, "lm")
        stext(d, (x0 + 60, y), room, F(MONO, 32), ink, 2, "lm")
        for key, cx, dflt in (("now", c_now, ink), ("tgt", c_tgt, "#f3c6ff"), ("delta", c_dlt, ink)):
            cell = cells.get(key) or {}
            t = _h1_f(str(cell.get("t", "--")))
            cc = str(cell.get("c", ""))
            if t in ("N/A", "--"):
                col = dim
            elif key == "tgt":
                col = "#f3c6ff"
            elif cc == "red":
                col = "#ffb3b3"
            elif cc == "amber":
                col = "#ffe2a6"
            elif cc == "gray":
                col = dim
            else:
                col = dflt
            stext(d, (cx, y), t, F(MONOB if key == "now" else MONO, 34), col, 2, "rm")
        if i < len(rows) - 1:
            d.line((x0, y + pitch / 2, x1, y + pitch / 2), fill=P["edge"], width=1)
        reveals.append(_rev(x0 - 4, y - pitch / 2 + 2, x1 - x0 + 10, pitch - 4, 650 + i * 110, 200, 1))
        y += pitch
    hline(d, x0, x1, y - pitch / 2 + 4, line, 2)
    stext(d, (x0, y - pitch / 2 + 30), "TEMPERATURES IN DEG F   \u00b7   N/A = NO TARGET SET", F(MONO, 17), dim, 2, "lm")
    reveals.append(_rev(x0 - 4, y - pitch / 2 + 10, x1 - x0 + 10, 40, 650 + len(rows) * 110, 200, 1))

    # ---- Right: security + HVAC status -------------------------------------
    rx0, rx1 = 1250, 1850
    stext(d, (rx0, top), "SECURITY  /  HVAC  STATUS", F(MONO, 22), dim, 3, "lm")
    hline(d, rx0, rx1, top + 22, line, 2)
    reveals.append(_rev(rx0 - 4, top - 16, rx1 - rx0 + 10, 44, 350, 260, 1))

    def annun(wid: str, lab: str, bx0: float, bx1: float, by0: float, by1: float, t0: int, lab_size: int = 18, val_size: int = 30) -> None:
        w = Wd.get(wid) or {}
        on = w.get("state") == "on"
        col = _a1_col(P, w.get("color"), dim) if on else dim
        if on and str(w.get("color")) == "red":
            col = "#ffb3b3"
        d.rounded_rectangle((bx0, by0, bx1, by1), 8, outline=col if on else line, width=2)
        stext(d, ((bx0 + bx1) / 2, by0 + (by1 - by0) * 0.30), str(w.get("text") or lab), F(ALDRICH, lab_size), dim, 3, "mm")
        t2 = str(w.get("text2") or "--")
        size = val_size if len(t2) <= 10 else max(18, val_size - 8)
        stext(d, ((bx0 + bx1) / 2, by0 + (by1 - by0) * 0.68), t2, F(MONOB, size), col, 2, "mm")
        reveals.append(_rev(bx0 - 2, by0 - 2, bx1 - bx0 + 4, by1 - by0 + 4, t0, 220, 1))

    annun("h1_alarm", "ALARM", rx0, rx1, 326, 432, 700, 20, 36)
    annun("h1_doors", "DOORS", rx0, rx1, 448, 554, 820, 20, 36)

    # HVAC mode plate
    mode = Wd.get("h1_mode") or {}
    my0, my1 = 570, 722
    d.rounded_rectangle((rx0, my0, rx1, my1), 8, outline=line, width=2)
    stext(d, ((rx0 + rx1) / 2, my0 + 28), "HVAC MODE", F(ALDRICH, 20), dim, 4, "mm")
    mv = str(mode.get("value", "--"))
    mbox = plate_label(d, (rx0 + rx1) / 2, my0 + 80, mv, F(ALDRICH, 40), P["plate"], P["ptxt"], sp=8, padx=26, pady=6)
    sub = str(mode.get("sub") or "")
    if sub:
        stext(d, ((rx0 + rx1) / 2, my1 - 24), sub.replace("\u00b7", " ").replace("  ", "   "), F(MONO, 22), ink, 3, "mm")
    reveals.append(_rev(rx0 - 2, my0 - 2, rx1 - rx0 + 4, my1 - my0 + 4, 940, 260, 1))
    blinks.append(_blk(mbox, 1200, 1400, 5200, 500, 25, 31))

    gap = 16
    half = (rx1 - rx0 - gap) / 2
    annun("h1_furnace", "FURNACE", rx0, rx0 + half, 738, 838, 1060, 18, 30)
    annun("h1_blower", "BLOWER", rx0 + half + gap, rx1, 738, 838, 1140, 18, 30)

    for i, (wid, lab) in enumerate((("h1_house", "HOUSE AVG"), ("h1_bsmt", "BASEMENT"))):
        bx0 = rx0 + i * (half + gap)
        bx1 = bx0 + half
        by0, by1 = 854, 968
        w = Wd.get(wid) or {}
        d.rounded_rectangle((bx0, by0, bx1, by1), 8, outline=line, width=2)
        stext(d, ((bx0 + bx1) / 2, by0 + 28), lab, F(ALDRICH, 18), dim, 3, "mm")
        v = str(w.get("value", "--"))
        tw = d.textlength(v, font=F(MONOB, 40))
        cxm = (bx0 + bx1) / 2
        d.text((cxm - tw / 2 - 22, (by0 + by1) / 2 + 18), v, font=F(MONOB, 40), fill=ink if v != "--" else dim, anchor="lm")
        stext(d, (cxm + tw / 2 - 14, (by0 + by1) / 2 + 10), "DEG F", F(ALDRICH, 15), dim, 2, "lm")
        reveals.append(_rev(bx0 - 2, by0 - 2, half + 4, by1 - by0 + 4, 1220 + i * 80, 220, 1))

    ft = _footer_text(Wd.get("ftr"))
    if ft:
        stext(d, (960, 1050), ft, F(MONO, 18), dim, 2, "mm")
        reveals.append(_rev(400, 1032, 1120, 38, 2400, 300, 1))
    return img, pal, reveals, blinks


# =========================================================================
# row: Rowing Preview (mauve) - crew conditioning / life-functions style
# =========================================================================
_ROW_ZONE_COL = {"green": "#8ff0b0", "amber": "#ffd98a", "red": "#ffb3b3"}


def _row_zone_col(P: dict[str, str], c: Any) -> str:
    return _ROW_ZONE_COL.get(str(c or ""), P["dim"])


def _row_txt(v: Any, dflt: str = "--") -> str:
    s = "" if v is None else str(v)
    return s if s else dflt


def _render_row(widgets: list[dict], tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    pal = "mauve"
    P = PAL[pal]
    Wd = {w["id"]: w for w in widgets}
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    ink, dim, line, edge = P["ink"], P["dim"], P["line"], P["edge"]
    reveals: list[dict] = []
    blinks: list[dict] = []

    goal = Wd.get("goal") or {}
    gtitle = str(goal.get("title", ""))
    # "TODAY'S SESSION \u00b7 THU 24 DEC \u00b7 08:00-08:30 CT"
    parts = [x.strip() for x in gtitle.split("\u00b7")]
    sess_kind = parts[0] if parts and parts[0] else "SESSION"
    sess_when = "   \u00b7   ".join(parts[1:]) if len(parts) > 1 else ""
    _header(
        d, P,
        "GAIA GARDENS  \u00b7  CREW CONDITIONING",
        "RW 01", "ROWING PREVIEW",
        sess_kind, _local_clock_str(tz_name),
        left2=sess_when.replace("\u00b7", " ").replace("  ", " "),
        right2="WHOOP  \u00b7  TRAINING PLAN",
        reveals=reveals, blinks=blinks, seed=29,
    )

    top = 272

    def section(x0: float, x1: float, title: str, t0: int = 350) -> None:
        stext(d, (x0, top), title, F(MONO, 22), dim, 3, "lm")
        hline(d, x0, x1, top + 22, line, 2)
        reveals.append(_rev(x0 - 4, top - 16, x1 - x0 + 10, 44, t0, 260, 1))

    def box(bx0, by0, bx1, by1, col=None) -> None:
        d.rounded_rectangle((bx0, by0, bx1, by1), 8, outline=col or line, width=2)

    # ---- Left: session ------------------------------------------------------
    x0, x1 = 70, 900
    section(x0, x1, "NEXT SESSION" if sess_kind.startswith("NEXT") else "SESSION PLAN")
    name = _row_txt((Wd.get("g1") or {}).get("text"))
    nsize = 52 if len(name) <= 20 else (42 if len(name) <= 26 else 32)
    stext(d, ((x0 + x1) / 2, 336), name, F(ALDRICH, nsize), "#ffe2a6", 8 if nsize > 32 else 4, "mm")
    reveals.append(_rev(x0 - 4, 306, x1 - x0 + 8, 62, 600, 300, 1))
    chk = _row_txt((Wd.get("g2") or {}).get("text"), "")
    if chk:
        stext(d, ((x0 + x1) / 2, 386), chk, F(MONO, 22), ink, 4, "mm")
    reveals.append(_rev(x0 - 4, 370, x1 - x0 + 8, 32, 800, 240, 1))

    gap = 16
    half = (x1 - x0 - gap) / 2
    for i, wid in enumerate(("a1", "a2")):
        w = Wd.get(wid) or {}
        bx0 = x0 + i * (half + gap)
        bx1 = bx0 + half
        by0, by1 = 412, 524
        col = _row_zone_col(P, w.get("color")) if w.get("state") == "on" else dim
        box(bx0, by0, bx1, by1, col if w.get("state") == "on" else None)
        stext(d, ((bx0 + bx1) / 2, by0 + 34), _row_txt(w.get("text"), ""), F(ALDRICH, 20), dim, 3, "mm")
        t2 = _row_txt(w.get("text2"))
        stext(d, ((bx0 + bx1) / 2, by0 + 78), t2, F(MONOB, 32 if len(t2) <= 14 else 24), col, 2, "mm")
        reveals.append(_rev(bx0 - 2, by0 - 2, bx1 - bx0 + 4, by1 - by0 + 4, 950 + i * 120, 240, 1))

    warm = _row_txt((Wd.get("g3") or {}).get("text"), "")
    if warm:
        lines = [warm] if len(warm) <= 44 else wrap(warm, 44)[:2]
        size = 22 if len(lines) == 1 else 20
        for li, ln in enumerate(lines):
            ly = 556 if len(lines) == 1 else 545 + li * 25
            stext(d, ((x0 + x1) / 2, ly), ln, F(MONO, size), ink, 2, "mm")
        reveals.append(_rev(x0 - 4, 530, x1 - x0 + 8, 52, 1180, 240, 1))

    a3 = Wd.get("a3") or {}
    ry0, ry1 = 590, 706
    rcol = _row_zone_col(P, a3.get("color")) if a3.get("state") == "on" else dim
    box(x0, ry0, x1, ry1, rcol if a3.get("state") == "on" else None)
    stext(d, ((x0 + x1) / 2, ry0 + 34), _row_txt(a3.get("text"), "RECOVERY"), F(ALDRICH, 20), dim, 4, "mm")
    rtxt = _row_txt(a3.get("text2"))
    rbox = plate_label(d, (x0 + x1) / 2, ry0 + 80, rtxt, F(ALDRICH, 34), P["plate"], P["ptxt"], sp=6, padx=24, pady=4)
    reveals.append(_rev(x0 - 2, ry0 - 2, x1 - x0 + 4, ry1 - ry0 + 4, 1300, 260, 1))
    blinks.append(_blk(rbox, 1600, 1400, 5200, 500, 25, 33))

    # ---- Right: latest WHOOP ------------------------------------------------
    rx0, rx1 = 980, 1850
    rdy = Wd.get("rdy") or {}
    section(rx0, rx1, str(rdy.get("title") or "LATEST WHOOP").replace("\u00b7", "  "))
    vgap = 16
    vw = (rx1 - rx0 - vgap) / 2
    cells = (("v1", 0, 0), ("v2", 1, 0), ("v3", 0, 1), ("v4", 1, 1))
    for k, (wid, cx, cy) in enumerate(cells):
        w = Wd.get(wid) or {}
        bx0 = rx0 + cx * (vw + vgap)
        bx1 = bx0 + vw
        by0 = 310 + cy * 204
        by1 = by0 + 188
        box(bx0, by0, bx1, by1)
        stext(d, ((bx0 + bx1) / 2, by0 + 28), str(w.get("title", "")), F(ALDRICH, 20), dim, 4, "mm")
        val = _row_txt(w.get("value"))
        unit = str(w.get("unit", ""))
        vcol = _row_zone_col(P, w.get("color")) if wid == "v1" else (dim if val == "--" else ink)
        vf = F(MONOB, 72)
        tw = d.textlength(val, font=vf)
        uf = F(ALDRICH, 22)
        uw = spaced_len(d, unit, uf, 2) + 12 if unit else 0
        vx = (bx0 + bx1) / 2 - (tw + uw) / 2
        d.text((vx, by0 + 100), val, font=vf, fill=vcol, anchor="lm")
        if unit:
            stext(d, (vx + tw + 12, by0 + 112), unit, uf, dim, 2, "lm")
        sub = str(w.get("sub") or "")
        if sub:
            scol = _row_zone_col(P, w.get("sub_color")) if wid == "v1" else dim
            stext(d, ((bx0 + bx1) / 2, by1 - 26), sub.replace("\u00b7", "  "), F(MONO, 22), scol, 3, "mm")
        reveals.append(_rev(bx0 - 2, by0 - 2, vw + 4, by1 - by0 + 4, 650 + k * 140, 260, 1))

    # ---- Bottom left: recent rows ------------------------------------------
    tbl = Wd.get("rows") or {}
    bx0_, bx1_ = 70, 1100
    btop = 748
    stext(d, (bx0_, btop), str(tbl.get("title") or "RECENT ROWS"), F(MONO, 22), dim, 3, "lm")
    hline(d, bx0_, bx1_, btop + 22, line, 2)
    reveals.append(_rev(bx0_ - 4, btop - 16, bx1_ - bx0_ + 10, 44, 1500, 260, 1))
    cols = tbl.get("columns") or []
    # column right edges spread across the panel; first column left aligned
    n = max(1, len(cols))
    # DATE START DURATION AVG HR MAX HR STRAIN: spread so DATE and START do not crowd
    fr = [0.0, 0.20, 0.42, 0.62, 0.81, 1.0]
    if n == 6:
        xs = [bx0_ + (bx1_ - bx0_) * f for f in fr]
    else:
        xs = [bx0_ + (bx1_ - bx0_) * (i / (n - 1)) if n > 1 else bx0_ for i in range(n)]
    hy = btop + 50
    for i, c in enumerate(cols):
        if i == 0:
            stext(d, (xs[i], hy), str(c.get("title", "")), F(MONO, 19), dim, 2, "lm")
        else:
            stext(d, (xs[i], hy), str(c.get("title", "")), F(MONO, 19), dim, 2, "rm")
    reveals.append(_rev(bx0_ - 4, hy - 16, bx1_ - bx0_ + 10, 32, 1650, 220, 1))
    trows = tbl.get("rows") or []
    pitch = 40
    y = hy + 44
    for j, r in enumerate(trows[:5]):
        cells_ = r.get("cells") or {}
        for i, c in enumerate(cols):
            cell = cells_.get(c.get("key")) or {}
            t = _row_txt(cell.get("t"), "")
            cc = str(cell.get("c", ""))
            col = {"cyan": ink, "amber": "#ffe2a6", "green": "#8ff0b0", "red": "#ffb3b3"}.get(cc, ink)
            fnt = F(MONOB if c.get("key") == "d" else MONO, 28)
            if i == 0:
                stext(d, (xs[i], y), t, fnt, col, 2, "lm")
            else:
                stext(d, (xs[i], y), t, fnt, col, 2, "rm")
        if j < len(trows[:5]) - 1:
            d.line((bx0_, y + pitch / 2, bx1_, y + pitch / 2), fill=edge, width=1)
        reveals.append(_rev(bx0_ - 4, y - pitch / 2 + 2, bx1_ - bx0_ + 10, pitch - 4, 1760 + j * 110, 200, 1))
        y += pitch
    if not trows:
        stext(d, (bx0_, y), "NO ROWS RECORDED", F(MONO, 26), dim, 3, "lm")
        reveals.append(_rev(bx0_ - 4, y - 18, bx1_ - bx0_ + 10, 36, 1760, 200, 1))

    # ---- Bottom right: 7-day recovery chart ---------------------------------
    ch = Wd.get("rec") or {}
    cx0, cx1 = 1180, 1850
    stext(d, (cx0, btop), str(ch.get("title") or "RECOVERY  LAST 7 DAYS").replace("\u00b7", " "), F(MONO, 22), dim, 3, "lm")
    hline(d, cx0, cx1, btop + 22, line, 2)
    reveals.append(_rev(cx0 - 4, btop - 16, cx1 - cx0 + 10, 44, 1500, 260, 1))
    bars = ch.get("bars") or []
    base_y = 968
    chart_top = 812
    maxv = float(ch.get("max") or 100) or 100.0
    d.line((cx0, base_y, cx1, base_y), fill=line, width=2)
    nb = max(1, len(bars))
    slot = (cx1 - cx0) / nb
    bw = slot * 0.56
    for i, b in enumerate(bars):
        v = float(b.get("v") or 0)
        col = _row_zone_col(P, b.get("c"))
        mx = cx0 + slot * i + slot / 2
        bh = (base_y - chart_top) * max(0.0, min(1.0, v / maxv))
        if v > 0:
            d.rectangle((mx - bw / 2, base_y - bh, mx + bw / 2, base_y), outline=col, width=2)
            d.rectangle((mx - bw / 2 + 4, base_y - bh + 4, mx + bw / 2 - 4, base_y - 1), fill=mix(hex2rgb(col), hex2rgb(P["ctr"]), 0.55))
            stext(d, (mx, base_y - bh - 16), str(int(round(v))), F(MONOB, 22), col, 1, "mm")
        else:
            stext(d, (mx, base_y - 16), "--", F(MONO, 20), dim, 1, "mm")
        stext(d, (mx, base_y + 22), str(b.get("label", "")), F(MONO, 18), dim, 1, "mm")
        reveals.append(_rev(int(mx - slot / 2), chart_top - 34, int(slot), int(base_y + 40 - chart_top + 34), 1700 + i * 120, 420, 2))

    ft = _footer_text(Wd.get("ftr"))
    if ft:
        stext(d, (960, 1050), ft, F(MONO, 18), dim, 2, "mm")
        reveals.append(_rev(300, 1032, 1320, 38, 2700, 300, 1))
    return img, pal, reveals, blinks


# =========================================================================
# Public entry point + cache
# =========================================================================
HAL_PAGES = {"h2", "g1", "g2", "g3", "t1", "t2", "c1", "c2", "n1", "a1", "h1", "row"}

# Cache rendered fg zlib bytes by (client_id, page_id) -> (raw_sig, hal_widgets, zbytes)
_fg_cache: dict[tuple[str, str], tuple[str, list[dict], bytes]] = {}


def _widgets_sig(widgets: list[dict], tz_name: str) -> str:
    import json as _json
    def strip(obj):
        if isinstance(obj, dict):
            return {k: strip(v) for k, v in obj.items() if k not in ("ts", "age_s")}
        if isinstance(obj, list):
            return [strip(v) for v in obj]
        return obj
    minute_bucket = int(time.time() // 60)
    raw = _json.dumps([minute_bucket, tz_name, strip(widgets)], sort_keys=True, separators=(",", ":"))
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def render_hal_page(
    page_id: str,
    widgets: list[dict],
    client_id: str,
    tz_name: str,
) -> tuple[list[dict], Image.Image | None]:
    """Render a HAL party-mode page and return (hal_widgets, fg_img).

    If page_id is not one of the 9 HAL pages, returns (widgets, None) so the
    normal 767 widgets are used as a safe fallback.
    """
    if page_id not in HAL_PAGES:
        return widgets, None

    sig = _widgets_sig(widgets, tz_name)
    cached = _fg_cache.get((client_id, page_id))
    if cached is not None and cached[0] == sig:
        return cached[1], None

    if page_id == "h2":
        img, pal, reveals, blinks = _render_d1(widgets, tz_name)
    elif page_id == "g1":
        img, pal, reveals, blinks = _render_g1(widgets, tz_name)
    elif page_id == "g2":
        img, pal, reveals, blinks = _render_g2(widgets, tz_name)
    elif page_id == "g3":
        img, pal, reveals, blinks = _render_g3(widgets, tz_name)
    elif page_id == "t1":
        img, pal, reveals, blinks = _render_t1(widgets, tz_name)
    elif page_id == "t2":
        img, pal, reveals, blinks = _render_t2(widgets, tz_name)
    elif page_id in ("c1", "c2"):
        img, pal, reveals, blinks = _render_cam(page_id, widgets, tz_name)
    elif page_id == "n1":
        img, pal, reveals, blinks = _render_n1(widgets, tz_name)
    elif page_id == "a1":
        img, pal, reveals, blinks = _render_a1(widgets, tz_name)
    elif page_id == "h1":
        img, pal, reveals, blinks = _render_h1(widgets, tz_name)
    elif page_id == "row":
        img, pal, reveals, blinks = _render_row(widgets, tz_name)
    else:
        return widgets, None

    zbytes = img_to_rgb565_zlib(img, level=3)
    rev_hash = hashlib.md5(zbytes).hexdigest()[:10]
    # cached below

    hal_w: dict[str, Any] = {
        "id": "hal",
        "type": "hal_page",
        "bg_url": f"/hal/bg/{pal}",
        "fg_url": f"/hal/fg/{client_id}/{page_id}?h={rev_hash}",
        "reveals": reveals,
        "blinks": blinks,
    }
    out_widgets: list[dict] = [hal_w]
    # For camera pages, keep the live RTSP video widget positioned inside the HAL optical frame!
    if page_id in ("c1", "c2"):
        for w in widgets:
            if w.get("type") == "video":
                vw = dict(w)
                vw["rect"] = list(CAM_VIDEO_RECT)
                out_widgets.append(vw)
                break
    _fg_cache[(client_id, page_id)] = (sig, out_widgets, zbytes)
    return out_widgets, img


def get_cached_fg_zlib(client_id: str, page_id: str) -> bytes | None:
    entry = _fg_cache.get((client_id, page_id))
    return entry[2] if entry else None


# =========================================================================
# Mac screensaver support: 24-bit PNG output (no RGB565 banding) + metadata
# =========================================================================
# The Pi client composites a full 1920x1080 foreground image (background + readouts)
# over the background using the reveal rectangles, so the screensaver does the same
# with PNG versions of both images. Entries are keyed by content signature and kept
# small: at most PNG_CACHE_MAX foregrounds.
import io as _io

PNG_CACHE_MAX = 16
_png_cache: "dict[tuple[str, str], tuple[str, bytes, dict]]" = {}
_bg_png_cache: dict[str, bytes] = {}


def _png_bytes(img: Image.Image) -> bytes:
    buf = _io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def get_background_png(pal: str) -> bytes:
    if pal not in PAL:
        pal = "teal"
    z = _bg_png_cache.get(pal)
    if z is None:
        z = _png_bytes(get_background_img(pal))
        _bg_png_cache[pal] = z
    return z


def palette_for_page(page_id: str) -> str:
    return {"h2": "teal", "g1": "blue", "g2": "blue", "g3": "royal", "t1": "mauve",
            "t2": "mauve", "c1": "teal", "c2": "teal", "n1": "red", "a1": "blue", "h1": "teal",
            "row": "mauve"}.get(page_id, "teal")


def _fallback_page(page_id: str, client_id: str, tz_name: str) -> tuple[Image.Image, str, list[dict], list[dict]]:
    """HAL-styled placeholder for views that have no HAL 9000 rendering."""
    pal = "blue"
    P = PAL[pal]
    img = get_background_img(pal).copy()
    d = ImageDraw.Draw(img)
    reveals: list[dict] = []
    blinks: list[dict] = []
    _header(d, P, "GAIA GARDENS  \u00b7  DISPLAY TERMINAL", "SYS 00", page_id.upper(),
            "", _local_clock_str(tz_name), reveals=reveals, blinks=blinks, seed=11)
    stext(d, (960, 520), "VIEW NOT AVAILABLE", F(ALDRICH, 64), P["ink"], 24, "mm")
    stext(d, (960, 610), "IN HAL 9000 MODE", F(ALDRICH, 40), P["dim"], 16, "mm")
    reveals.append(_rev(300, 460, 1320, 200, 350, 500, 1))
    return img, pal, reveals, blinks


def render_png_page(page_id: str, widgets: list[dict], client_id: str, tz_name: str) -> tuple[bytes, dict]:
    """Return (foreground PNG bytes, metadata) for the screensaver.

    Metadata: palette, hash, reveals, blinks, and for camera pages the video
    rectangle in pixels plus the camera stream id (never the RTSP URL).
    """
    from . import floorplan as _fp
    if _fp.is_floorplan(page_id):
        # Mac HAL 9000 screensavers always use the HAL look.
        png, h = _fp.render_png(page_id, _fp.STORE, True, tz_name)
        page_id = _fp.canonical_floorplan_id(page_id)
        pal = "teal" if page_id == "h3" else "royal"
        meta = {"page_id": page_id, "palette": pal, "hash": h, "w": W, "h": H,
                     "reveals": _fp.hal_reveals("hal"),
                     "stages": _fp.hal_stage_meta(page_id),
                     "blinks": [], "hal": True}
        key = (client_id, page_id)
        if len(_png_cache) >= PNG_CACHE_MAX and key not in _png_cache:
            _png_cache.pop(next(iter(_png_cache)))
        _png_cache[key] = (h, png, meta)
        return png, meta

    sig = _widgets_sig(widgets, tz_name) + ("|fb" if page_id not in HAL_PAGES else "")
    key = (client_id, page_id)
    hit = _png_cache.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1], hit[2]

    if page_id == "h2":
        img, pal, reveals, blinks = _render_d1(widgets, tz_name)
    elif page_id == "g1":
        img, pal, reveals, blinks = _render_g1(widgets, tz_name)
    elif page_id == "g2":
        img, pal, reveals, blinks = _render_g2(widgets, tz_name)
    elif page_id == "g3":
        img, pal, reveals, blinks = _render_g3(widgets, tz_name)
    elif page_id == "t1":
        img, pal, reveals, blinks = _render_t1(widgets, tz_name)
    elif page_id == "t2":
        img, pal, reveals, blinks = _render_t2(widgets, tz_name)
    elif page_id in ("c1", "c2"):
        img, pal, reveals, blinks = _render_cam(page_id, widgets, tz_name)
    elif page_id == "n1":
        img, pal, reveals, blinks = _render_n1(widgets, tz_name)
    elif page_id == "a1":
        img, pal, reveals, blinks = _render_a1(widgets, tz_name)
    elif page_id == "h1":
        img, pal, reveals, blinks = _render_h1(widgets, tz_name)
    elif page_id == "row":
        img, pal, reveals, blinks = _render_row(widgets, tz_name)
    else:
        img, pal, reveals, blinks = _fallback_page(page_id, client_id, tz_name)

    png = _png_bytes(img)
    meta: dict[str, Any] = {
        "page_id": page_id,
        "palette": pal,
        "hash": hashlib.md5(png).hexdigest()[:12],
        "w": W,
        "h": H,
        "reveals": reveals,
        "blinks": blinks,
        "hal": page_id in HAL_PAGES,
    }
    if page_id in ("c1", "c2"):
        gx, gy = W // 48, H // 27
        x0 = CAM_VIDEO_RECT[0] * gx
        y0 = CAM_VIDEO_RECT[1] * gy
        x1 = (CAM_VIDEO_RECT[0] + CAM_VIDEO_RECT[2]) * gx
        y1 = (CAM_VIDEO_RECT[1] + CAM_VIDEO_RECT[3]) * gy
        stream = None
        for w in widgets:
            if w.get("type") == "video" and w.get("stream_id"):
                stream = str(w.get("stream_id"))
                break
        meta["video"] = {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0, "stream": stream}
    if len(_png_cache) >= PNG_CACHE_MAX and key not in _png_cache:
        _png_cache.pop(next(iter(_png_cache)))
    _png_cache[key] = (sig, png, meta)
    return png, meta


def get_cached_png(client_id: str, page_id: str, h: str | None = None) -> bytes | None:
    hit = _png_cache.get((client_id, page_id))
    if hit is None:
        return None
    if h and hit[2].get("hash") != h:
        return None
    return hit[1]
