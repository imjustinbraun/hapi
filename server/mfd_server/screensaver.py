from __future__ import annotations

"""HAL 9000 Mac screensaver endpoints.

Serves the HTML5 screensaver app, 24-bit PNG backgrounds/foregrounds with the HAL
animation metadata, the per-setup carousel configuration, a live camera MP4 relay for
camera views, and the macOS installer bundle.

These endpoints always render the HAL 9000 theme, regardless of the house TVs'
Party Mode switch, and never change what the Pi displays show.

GET /hal/screensaver                              the screensaver web app
GET /hal/screensaver/config/{setup}               office | downstairs: 3 carousels
GET /hal/screensaver/page/{client_id}/{page_id}.json   palette, hash, reveals, blinks
GET /hal/screensaver/fg/{client_id}/{page_id}.png  full 1920x1080 foreground (24-bit)
GET /hal/screensaver/bg/{palette}.png             1920x1080 background (24-bit)
GET /hal/screensaver/cam/{page_id}.mp4            live fragmented MP4 (c1 | c2)
GET /hal/screensaver/cam/{page_id}.jpg            latest JPEG frame (c1 | c2), for the native Mac screensaver
GET /hal/screensaver/install.sh                   macOS installer (server URL filled in)
GET /hal/screensaver/bundle.tar.gz                Swift source + installer

Access: same network restriction as the HAL image endpoints (loopback, private LAN,
Tailscale). Responses carry permissive CORS headers because the macOS .saver loads the
app from a private URL scheme; the network restriction still applies.
"""

import asyncio
import hashlib
import io
import logging
import os
import tarfile
import threading
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from . import rotations as rot
from .pages import build_page

log = logging.getLogger("mfd.screensaver")

_DIR = Path(__file__).with_name("screensaver")
_HTML_PATH = _DIR / "screensaver.html"
MACOS_DIR = _DIR / "macos"
GO2RTC_URL = os.environ.get("MFD_GO2RTC_URL", "http://127.0.0.1:1984").rstrip("/")

CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "*",
    "Cross-Origin-Resource-Policy": "cross-origin",
}

PAGE_PALETTES_NOTE = "palette comes from the renderer metadata"

_http: dict[str, aiohttp.ClientSession | None] = {"s": None}


def _etag_response(request: web.Request, body: bytes, ctype: str, cache: str) -> web.Response:
    etag = '"' + hashlib.md5(body).hexdigest()[:16] + '"'
    headers = dict(CORS)
    headers["ETag"] = etag
    headers["Cache-Control"] = cache
    headers["X-Content-Type-Options"] = "nosniff"
    inm = request.headers.get("If-None-Match", "")
    if inm and etag in [t.strip() for t in inm.split(",")]:
        return web.Response(status=304, headers=headers)
    return web.Response(body=body, content_type=ctype, headers=headers)


def _json(data, status: int = 200) -> web.Response:
    resp = web.json_response(data, status=status)
    resp.headers.update(CORS)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _carousel(screen: str) -> dict:
    pages = rot.current_pages(screen)
    return {
        "id": screen,
        "name": rot.SCREENSAVER_SCREENS[screen],
        "source": rot.source_for(screen),
        "rotation": rot.rotation_of(pages),
    }


def setup_config(setup: str) -> dict:
    bays = rot.SCREENSAVER_SETUPS[setup]
    return {
        "setup": setup,
        "name": rot.SCREENSAVER_SETUP_NAMES.get(setup, setup),
        "ts": int(time.time()),
        "bays": {bay: _carousel(screen) for bay, screen in bays.items()},
        "page_names": dict(rot.PAGE_NAMES),
    }


def _bundle_files() -> list[Path]:
    if not MACOS_DIR.is_dir():
        return []
    return sorted(p for p in MACOS_DIR.rglob("*") if p.is_file() and not p.name.startswith("."))


def build_bundle() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in _bundle_files():
            data = p.read_bytes()
            info = tarfile.TarInfo("HAL9000ScreenSaver/" + str(p.relative_to(MACOS_DIR)))
            info.size = len(data)
            info.mtime = int(p.stat().st_mtime)
            info.mode = 0o755 if p.suffix in (".sh", ".command") else 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _request_origin(request: web.Request) -> str:
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme) or "http"
    return f"{scheme}://{request.host}"


def _camera_stream_for(server, pid: str) -> str | None:
    if pid not in ("c1", "c2"):
        return None
    cams = list(server.config.cameras)
    if pid == "c2":
        return next((c.cam_id for c in cams if c.cam_id.lower() == "back_deck"), None)
    return cams[0].cam_id if cams else None


class SnapshotHub:
    """Latest JPEG frame per camera for the Mac screensaver.

    While a camera is being polled, one background thread per camera keeps the
    go2rtc fragmented-MP4 stream open and decodes frames with PyAV (go2rtc's own
    frame.jpeg needs ffmpeg, which is not installed). Decoding runs flat out so the
    stream never backs up; a JPEG is encoded at most every ENCODE_INTERVAL seconds.
    The reader stops IDLE_STOP seconds after the last request, so idle cameras cost
    nothing. Any number of screens polling share the same reader and frame.
    """

    IDLE_STOP = 6.0
    ENCODE_INTERVAL = 0.2
    MAX_AGE = 5.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frames: dict[str, tuple[bytes, float]] = {}
        self._last_req: dict[str, float] = {}
        self._threads: dict[str, threading.Thread] = {}

    def _reader(self, stream: str) -> None:
        try:
            import av  # lazy so the server still starts without PyAV
        except ImportError:
            log.warning("screensaver snapshot: PyAV not installed")
            with self._lock:
                self._threads.pop(stream, None)
            return
        url = f"{GO2RTC_URL}/api/stream.mp4?src={stream}"
        try:
            while time.monotonic() - self._last_req.get(stream, 0) < self.IDLE_STOP:
                try:
                    container = av.open(url, timeout=(8, 15))
                except Exception as exc:  # noqa: BLE001
                    log.warning("screensaver snapshot: cannot open %s stream (%s)", stream, type(exc).__name__)
                    time.sleep(1.0)
                    continue
                try:
                    last_enc = 0.0
                    for frame in container.decode(video=0):
                        if time.monotonic() - self._last_req.get(stream, 0) >= self.IDLE_STOP:
                            break
                        now = time.monotonic()
                        if now - last_enc < self.ENCODE_INTERVAL:
                            continue
                        img = frame.to_image()
                        buf = io.BytesIO()
                        img.save(buf, "JPEG", quality=82)
                        with self._lock:
                            self._frames[stream] = (buf.getvalue(), now)
                        last_enc = now
                except Exception as exc:  # noqa: BLE001
                    log.warning("screensaver snapshot: %s decode stopped (%s)", stream, type(exc).__name__)
                finally:
                    try:
                        container.close()
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            with self._lock:
                self._threads.pop(stream, None)

    async def get(self, stream: str) -> bytes | None:
        now = time.monotonic()
        self._last_req[stream] = now
        with self._lock:
            t = self._threads.get(stream)
            if t is None or not t.is_alive():
                t = threading.Thread(target=self._reader, args=(stream,), daemon=True,
                                     name=f"snap-{stream}")
                self._threads[stream] = t
                t.start()
        deadline = now + 4.0
        while True:
            with self._lock:
                item = self._frames.get(stream)
            if item is not None and time.monotonic() - item[1] < self.MAX_AGE:
                return item[0]
            if time.monotonic() > deadline:
                return None
            await asyncio.sleep(0.05)


snapshots = SnapshotHub()


def setup_screensaver(app: web.Application, server) -> None:
    from .configurator import _ip_allowed, _host_allowed

    @web.middleware
    async def guard(request: web.Request, handler):
        if not request.path.startswith("/hal/screensaver"):
            return await handler(request)
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=CORS)
        if not _ip_allowed(request) or not _host_allowed(request):
            log.warning("Screensaver refused for %s (host %r)", request.remote, request.host)
            return web.Response(status=403, text="forbidden\n", headers=CORS)
        return await handler(request)

    app.middlewares.append(guard)

    render_lock = asyncio.Lock()

    async def ensure_page(cid: str, pid: str) -> dict | None:
        from . import hal_renderer
        if cid not in rot.SCREENSAVER_SCREENS and cid not in rot.SCREENS:
            return None
        pid = rot.canonical_page_id(pid)
        if pid not in rot.PAGE_NAMES:
            return None
        try:
            _title, widgets = build_page(pid, server.store, cid, server.config.tz_name,
                                         server.config.cameras, server.cal, server.trello)
        except KeyError:
            return None
        async with render_lock:
            _png, meta = await asyncio.to_thread(hal_renderer.render_png_page, pid, widgets, cid,
                                                 server.config.tz_name)
        return meta

    async def index(request: web.Request) -> web.Response:
        html = _HTML_PATH.read_text(encoding="utf-8")
        return web.Response(text=html, content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-cache", **CORS})

    async def redirect(request: web.Request) -> web.Response:
        q = request.query_string
        raise web.HTTPFound("/hal/screensaver/" + (("?" + q) if q else ""))

    async def config(request: web.Request) -> web.Response:
        setup = request.match_info["setup"].lower()
        if setup not in rot.SCREENSAVER_SETUPS:
            return _json({"error": "unknown setup"}, status=404)
        data = setup_config(setup)
        info = getattr(server, "_pm25_alert_info", None)
        if isinstance(info, dict):
            data["alert_jump"] = dict(info)
        return _json(data)

    async def alert_status(request: web.Request) -> web.Response:
        info = getattr(server, "_pm25_alert_info", None) or {"seq": 0, "active": False, "level": 0}
        return _json(dict(info))

    async def page_meta(request: web.Request) -> web.Response:
        cid = request.match_info["client_id"]
        pid = request.match_info["page_id"]
        meta = await ensure_page(cid, pid)
        if meta is None:
            return _json({"error": "unknown client or page"}, status=404)
        out = dict(meta)
        out["client_id"] = cid
        out["fg_url"] = f"/hal/screensaver/fg/{cid}/{pid}.png?h={meta['hash']}"
        out["bg_url"] = f"/hal/screensaver/bg/{meta['palette']}.png"
        if isinstance(out.get("stages"), list):
            out["stages"] = [
                {**s, "url": f"/hal/screensaver/fg/{cid}/{pid}.png?h={meta['hash']}&stage={s['stage']}"}
                for s in out["stages"]
                if isinstance(s, dict) and s.get("stage") in (1, 2, 3, 4)
            ]
        if "video" in out and out["video"].get("stream"):
            out["video"] = dict(out["video"])
            out["video"]["url"] = f"/hal/screensaver/cam/{pid}.mp4"
            out["video"]["snapshot_url"] = f"/hal/screensaver/cam/{pid}.jpg"
            out["video"].pop("stream", None)
        return _json(out)

    async def fg_png(request: web.Request) -> web.Response:
        from . import hal_renderer, floorplan
        cid = request.match_info["client_id"]
        pid = request.match_info["page_id"]
        h = request.query.get("h")
        stage_q = request.query.get("stage")
        if stage_q is not None and floorplan.is_floorplan(pid):
            try:
                stage = max(1, min(4, int(stage_q)))
            except ValueError:
                stage = 4
            if stage < 4:
                try:
                    data, _h = await asyncio.to_thread(
                        floorplan.render_png_stage, pid, server.store, True, stage, server.config.tz_name)
                except Exception as exc:
                    log.warning("screensaver stage %s/%s failed: %s", pid, stage, exc)
                    return web.Response(status=503, text="stage unavailable\n", headers=CORS)
                return _etag_response(request, data, "image/png", "public, max-age=300")
        data = hal_renderer.get_cached_png(cid, pid, h)
        if data is None:
            meta = await ensure_page(cid, pid)
            if meta is None:
                return web.Response(status=404, text="unknown client or page\n", headers=CORS)
            data = hal_renderer.get_cached_png(cid, pid)
        if data is None:
            return web.Response(status=404, text="not rendered\n", headers=CORS)
        return _etag_response(request, data, "image/png", "no-cache")

    async def bg_png(request: web.Request) -> web.Response:
        from . import hal_renderer
        pal = request.match_info["palette"]
        if pal not in hal_renderer.PAL:
            return web.Response(status=404, text="unknown palette\n", headers=CORS)
        data = await asyncio.to_thread(hal_renderer.get_background_png, pal)
        return _etag_response(request, data, "image/png", "public, max-age=86400")

    async def cam_mp4(request: web.Request) -> web.StreamResponse:
        pid = request.match_info["page_id"]
        if pid not in ("c1", "c2"):
            return web.Response(status=404, text="unknown camera page\n", headers=CORS)
        cams = list(server.config.cameras)
        stream = None
        if pid == "c2":
            stream = next((c.cam_id for c in cams if c.cam_id.lower() == "back_deck"), None)
        elif cams:
            stream = cams[0].cam_id
        if not stream:
            return web.Response(status=404, text="camera not configured\n", headers=CORS)
        session = _http["s"]
        if session is None or session.closed:
            session = aiohttp.ClientSession()
            _http["s"] = session
        timeout = aiohttp.ClientTimeout(total=None, connect=8, sock_read=30)
        try:
            async with session.get(f"{GO2RTC_URL}/api/stream.mp4?src={stream}", timeout=timeout) as up:
                if up.status != 200:
                    return web.Response(status=502, text="stream unavailable\n", headers=CORS)
                resp = web.StreamResponse(status=200, headers={
                    "Content-Type": up.headers.get("Content-Type", "video/mp4"),
                    "Cache-Control": "no-store", **CORS})
                await resp.prepare(request)
                try:
                    async for chunk in up.content.iter_chunked(32768):
                        if chunk:
                            await resp.write(chunk)
                except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
                    pass
                return resp
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.warning("screensaver camera relay failed for %s: %s", pid, type(exc).__name__)
            return web.Response(status=502, text="stream relay unreachable\n", headers=CORS)

    async def cam_jpg(request: web.Request) -> web.Response:
        pid = request.match_info["page_id"]
        stream = _camera_stream_for(server, pid)
        if stream is None:
            return web.Response(status=404, text="unknown camera page\n", headers=CORS)
        jpeg = await snapshots.get(stream)
        if jpeg is None:
            return web.Response(status=503, text="camera frame unavailable\n",
                                headers={"Cache-Control": "no-store", **CORS})
        return web.Response(body=jpeg, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store", **CORS})

    async def install_sh(request: web.Request) -> web.Response:
        p = MACOS_DIR / "install.sh"
        if not p.is_file():
            return web.Response(status=404, text="installer not available\n")
        text = p.read_text(encoding="utf-8").replace("__MFD_SERVER_URL__", _request_origin(request))
        return web.Response(text=text, content_type="text/x-shellscript", charset="utf-8",
                            headers={"Cache-Control": "no-store"})

    async def bundle(request: web.Request) -> web.Response:
        data = await asyncio.to_thread(build_bundle)
        return web.Response(body=data, content_type="application/gzip", headers={
            "Content-Disposition": 'attachment; filename="HAL9000ScreenSaver.tar.gz"',
            "Cache-Control": "no-store"})

    async def on_cleanup(_app: web.Application) -> None:
        s = _http["s"]
        if s is not None and not s.closed:
            await s.close()

    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/hal/screensaver", redirect)
    app.router.add_get("/hal/screensaver/", index)
    app.router.add_get("/hal/screensaver/config/{setup}", config)
    app.router.add_get("/hal/screensaver/alert.json", alert_status)
    app.router.add_get("/hal/screensaver/page/{client_id}/{page_id}.json", page_meta)
    app.router.add_get("/hal/screensaver/fg/{client_id}/{page_id}.png", fg_png)
    app.router.add_get("/hal/screensaver/bg/{palette}.png", bg_png)
    app.router.add_get("/hal/screensaver/cam/{page_id}.mp4", cam_mp4)
    app.router.add_get("/hal/screensaver/cam/{page_id}.jpg", cam_jpg)
    app.router.add_get("/hal/screensaver/install.sh", install_sh)
    app.router.add_get("/hal/screensaver/bundle.tar.gz", bundle)
