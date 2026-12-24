from __future__ import annotations

"""Browser viewer for the MFD displays (home network / Tailscale only).

GET /viewer                 the browser renderer page
GET /viewer/                same
GET /viewer/api/screens     available displays, rotation, Pi connection status
GET /viewer/ws              read-only WebSocket mirroring a display's pages
GET /viewer/stream/mp4      local proxy to go2rtc fragmented-MP4 camera stream

Access: matches /configurator/ (loopback, private LAN, Tailscale CGNAT,
local Host header, and same-origin Origin on API/WS/stream endpoints).
Raw RTSP URLs are stripped before widgets are sent to the browser.
"""

import asyncio
import ipaddress
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import WSMsgType, web

from . import rotations as rot
from .pages import build_alerts, build_page, get_profile
from .protocol import diff_widgets, msg_alerts, msg_config, msg_page, msg_patch, msg_time
from .rowing import ROW_PAGE_ID

log = logging.getLogger("mfd.viewer")

GO2RTC_URL = os.environ.get("MFD_GO2RTC_URL", "http://127.0.0.1:1984").rstrip("/")
_HTML_PATH = Path(__file__).with_name("viewer.html")

_ALLOWED_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "100.64.0.0/10",            # Tailscale (CGNAT range)
    "::1/128", "fc00::/7", "fe80::/10",
)]
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".ts.net", ".internal")


def _client_ip(request: web.Request):
    peer = request.remote
    if not peer:
        return None
    try:
        ip = ipaddress.ip_address(peer.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def _ip_allowed(request: web.Request) -> bool:
    ip = _client_ip(request)
    return ip is not None and any(ip in n for n in _ALLOWED_NETS)


def _host_allowed(request: web.Request) -> bool:
    host = request.host or ""
    name = host
    if name.startswith("["):
        name = name[1:].split("]", 1)[0]
    elif name.count(":") == 1:
        name = name.rsplit(":", 1)[0]
    name = name.lower().rstrip(".")
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    return name == "localhost" or ("." not in name) or name.endswith(_LOCAL_SUFFIXES)


def _origin_ok(request: web.Request) -> bool:
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    try:
        o = urlsplit(origin)
    except ValueError:
        return False
    return o.scheme in ("http", "https") and o.netloc.lower() == (request.host or "").lower()


@web.middleware
async def viewer_guard(request: web.Request, handler):
    p = request.path
    if not (p == "/viewer" or p.startswith("/viewer/")):
        return await handler(request)
    if not _ip_allowed(request) or not _host_allowed(request):
        log.warning("Viewer refused for %s (host %r)", request.remote, request.host)
        return web.Response(status=403, text="forbidden\n")
    if p.startswith(("/viewer/api/", "/viewer/ws", "/viewer/stream/")):
        if not _origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
    resp = await handler(request)
    if isinstance(resp, web.StreamResponse) and not resp.prepared:
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _sanitize_widgets(widgets: list[dict], cam_ids: set[str]) -> list[dict]:
    """Strip raw RTSP URLs from video widgets and attach local proxy stream path."""
    out: list[dict] = []
    for w in widgets:
        if w.get("type") == "video":
            nw = {k: v for k, v in w.items() if k != "url"}
            sid = str(nw.get("stream_id") or "")
            if sid and sid in cam_ids and nw.get("status") != "unavailable":
                nw["stream_url"] = f"/viewer/stream/mp4?src={sid}"
            out.append(nw)
        else:
            out.append(w)
    return out


def _pi_status(server, screen: str) -> tuple[bool, str | None]:
    sess = server.clients.get(screen)
    if not sess or sess.ws.closed:
        return False, None
    pi_page = None
    if isinstance(sess.last_status, dict):
        pi_page = sess.last_status.get("page_id")
    if not pi_page:
        pi_page = sess.current_page
    return True, str(pi_page) if pi_page else None


def setup_viewer(app: web.Application, server) -> None:
    app.middlewares.append(viewer_guard)
    http_session: dict[str, aiohttp.ClientSession | None] = {"s": None}

    async def _get_http() -> aiohttp.ClientSession:
        s = http_session["s"]
        if s is None or s.closed:
            s = aiohttp.ClientSession()
            http_session["s"] = s
        return s

    async def _on_cleanup(_app: web.Application) -> None:
        s = http_session["s"]
        if s is not None and not s.closed:
            await s.close()

    app.on_cleanup.append(_on_cleanup)

    async def handle_index(_request: web.Request) -> web.Response:
        return web.Response(text=_HTML_PATH.read_text(encoding="utf-8"), content_type="text/html")

    async def handle_screens(_request: web.Request) -> web.Response:
        screens = []
        for sid, name in rot.SCREENS.items():
            connected, pi_page = _pi_status(server, sid)
            pages = server._rotation_pages(sid)
            rotation = [
                {
                    "id": p["id"],
                    "label": getattr(rot, "PAGE_NAMES", {}).get(p["id"], p["id"].upper()),
                    "dwell_s": int(p.get("dwell_s", 25)),
                }
                for p in pages
                if p.get("enabled", True) and p.get("rotate", False)
            ]
            screens.append({
                "id": sid,
                "name": name,
                "connected": connected,
                "pi_page": pi_page,
                "rotation": rotation,
            })
        return web.json_response({
            "screens": screens,
            "cameras": [
                {"id": c.cam_id, "title": c.title, "codec": c.codec}
                for c in server.config.cameras
            ],
            "tz": server.config.tz_name,
        })

    async def handle_stream_mp4(request: web.Request) -> web.StreamResponse:
        cam_id = (request.query.get("src") or "").strip()
        cam_ids = {c.cam_id for c in server.config.cameras}
        if not cam_id or cam_id not in cam_ids:
            return web.Response(status=404, text="unknown stream\n")

        upstream_url = f"{GO2RTC_URL}/api/stream.mp4?src={cam_id}"
        session = await _get_http()
        timeout = aiohttp.ClientTimeout(total=None, connect=8, sock_read=30)
        try:
            async with session.get(upstream_url, timeout=timeout) as up:
                if up.status != 200:
                    return web.Response(status=502, text="stream unavailable\n")
                resp = web.StreamResponse(
                    status=200,
                    headers={
                        "Content-Type": up.headers.get("Content-Type", "video/mp4"),
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
                await resp.prepare(request)
                try:
                    async for chunk in up.content.iter_chunked(32768):
                        if not chunk:
                            continue
                        await resp.write(chunk)
                except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
                    pass
                return resp
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.warning("go2rtc proxy failed for %s: %s", cam_id, exc)
            return web.Response(status=502, text="stream relay unreachable\n")

    async def handle_ws(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)

        default_screen = "tv-right" if "tv-right" in rot.SCREENS else next(iter(rot.SCREENS))
        req_screen = (request.query.get("screen") or default_screen).strip()
        if req_screen not in rot.SCREENS:
            req_screen = default_screen

        cam_ids = {c.cam_id for c in server.config.cameras}
        state = {
            "screen": req_screen,
            "extra_pages": set(),
            "reset": True,
        }
        wake = asyncio.Event()

        async def _reader() -> None:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except json.JSONDecodeError:
                        continue
                    mt = data.get("t")
                    if mt == "subscribe":
                        sc = str(data.get("screen") or "").strip()
                        if sc in rot.SCREENS and sc != state["screen"]:
                            state["screen"] = sc
                            state["extra_pages"] = set()
                            state["reset"] = True
                            wake.set()
                    elif mt == "request_page":
                        pid = rot.canonical_page_id(str(data.get("page_id") or "").strip())
                        if pid:
                            state["extra_pages"].add(pid)
                            wake.set()
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSED):
                    break

        async def _pusher() -> None:
            page_revs: dict[str, int] = {}
            page_cache: dict[str, list[dict]] = {}
            last_alerts: list[dict] | None = None
            last_sig: tuple | None = None
            last_mirror: tuple | None = None
            last_time_s = 0.0

            while not ws.closed:
                screen = state["screen"]
                if state["reset"]:
                    state["reset"] = False
                    page_revs.clear()
                    page_cache.clear()
                    last_alerts = None
                    last_sig = None
                    last_mirror = None

                prof = get_profile(screen)
                cfg_pages = server._rotation_pages(screen)
                sig = server._rotation_sig(cfg_pages)
                rot_ids = [p["id"] for p in cfg_pages if p.get("enabled", True) and p.get("rotate", False)]
                pi_conn, pi_page = _pi_status(server, screen)
                home_page = rot_ids[0] if rot_ids else (server.config.default_page or prof.home_page)
                initial_page = pi_page if (pi_page and (pi_page in rot_ids or not rot_ids)) else home_page

                if sig != last_sig:
                    await ws.send_json(msg_config(
                        profile=prof.profile,
                        pages=cfg_pages,
                        home_page=initial_page,
                        tz_name=server.config.tz_name,
                        min_font_px=prof.min_font_px,
                        max_streams=prof.max_streams,
                    ))
                    last_sig = sig

                # Ordered unique pages to keep fresh
                wanted: list[str] = []
                for pid in [initial_page, *rot_ids, *sorted(state["extra_pages"])]:
                    if pid and pid not in wanted:
                        wanted.append(pid)

                for pid in wanted:
                    try:
                        title, raw_widgets = build_page(
                            pid, server.store, screen, server.config.tz_name,
                            server.config.cameras, server.cal, server.trello,
                        )
                    except KeyError:
                        continue
                    widgets = _sanitize_widgets(raw_widgets, cam_ids)
                    old = page_cache.get(pid)
                    background = pid != initial_page and old is None
                    if old is None:
                        rev = page_revs.get(pid, 0) + 1
                        page_revs[pid] = rev
                        page_cache[pid] = widgets
                        await ws.send_json(msg_page(pid, rev, title, widgets, background=background))
                    else:
                        ops = diff_widgets(old, widgets)
                        if ops is None:
                            rev = page_revs.get(pid, 0) + 1
                            page_revs[pid] = rev
                            page_cache[pid] = widgets
                            await ws.send_json(msg_page(pid, rev, title, widgets, background=True))
                        elif ops:
                            rev = page_revs.get(pid, 0) + 1
                            page_revs[pid] = rev
                            page_cache[pid] = widgets
                            await ws.send_json(msg_patch(pid, rev, ops))

                alerts = build_alerts(server.store)
                if alerts != last_alerts:
                    last_alerts = alerts
                    await ws.send_json(msg_alerts(alerts))

                mirror = (screen, pi_conn, pi_page)
                if mirror != last_mirror:
                    last_mirror = mirror
                    await ws.send_json({
                        "v": 1,
                        "t": "mirror_state",
                        "screen": screen,
                        "pi_connected": pi_conn,
                        "pi_page": pi_page,
                    })

                now_m = time.monotonic()
                if now_m - last_time_s >= 60.0:
                    last_time_s = now_m
                    await ws.send_json(msg_time(server.config.tz_name))

                wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), timeout=1.5)
                except asyncio.TimeoutError:
                    pass

        reader_task = asyncio.create_task(_reader())
        pusher_task = asyncio.create_task(_pusher())
        try:
            done, pending = await asyncio.wait(
                {reader_task, pusher_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, (ConnectionResetError, asyncio.CancelledError)):
                    log.warning("Viewer WS error: %s", exc)
        finally:
            if not ws.closed:
                await ws.close()
        return ws

    app.router.add_get("/viewer", handle_index)
    app.router.add_get("/viewer/", handle_index)
    app.router.add_get("/viewer/api/screens", handle_screens)
    app.router.add_get("/viewer/ws", handle_ws)
    app.router.add_get("/viewer/stream/mp4", handle_stream_mp4)

    async def handle_floorplan_png(request: web.Request) -> web.Response:
        pid = request.match_info["page_id"]
        from . import floorplan
        if not floorplan.is_floorplan(pid):
            return web.Response(status=404, text="unknown floorplan page" + chr(10))
        from . import party_mode
        style = request.query.get("s")
        party = party_mode.is_enabled() if style not in ("767", "hal") else style == "hal"
        try:
            stage = int(request.query.get("stage", "4"))
        except ValueError:
            stage = 4
        stage = max(1, min(4, stage))
        try:
            png, h = await asyncio.to_thread(
                floorplan.render_png_stage, pid, server.store, party, stage, server.config.tz_name)
        except Exception:
            return web.Response(status=503, text="floorplan unavailable" + chr(10))
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "no-store"})

    app.router.add_get("/viewer/floorplan/{page_id}.png", handle_floorplan_png)
