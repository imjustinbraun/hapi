from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from dataclasses import dataclass, field

from aiohttp import web, WSMsgType

from . import __version__
from .config import ServerConfig
from .ha_client import HAStore
from .pages import build_page, get_profile, render_ascii_preview
from .protocol import (
    PROTO_VERSION,
    diff_widgets,
    msg_alerts,
    msg_config,
    msg_page,
    msg_patch,
    msg_ping,
    msg_time,
    now_epoch,
)

log = logging.getLogger("mfd.server")


@dataclass
class ClientSession:
    client_id: str
    ws: web.WebSocketResponse
    connected_at: int = field(default_factory=now_epoch)
    last_seen: int = field(default_factory=now_epoch)
    build: str = ""
    display: dict = field(default_factory=dict)
    last_status: dict = field(default_factory=dict)
    page_revs: dict[str, int] = field(default_factory=dict)
    page_cache: dict[str, list[dict]] = field(default_factory=dict)


class MFDServer:
    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self.started_at = now_epoch()
        self.store = HAStore(
            ha_url=config.ha_url,
            ha_token=config.ha_token,
            history_refresh_s=config.history_refresh_s,
            on_change=self._schedule_broadcast,
        )
        self.clients: dict[str, ClientSession] = {}
        self._dirty = asyncio.Event()
        self._bg_tasks: list[asyncio.Task] = []

    async def _schedule_broadcast(self) -> None:
        self._dirty.set()

    async def on_startup(self, app: web.Application) -> None:
        if self.config.replay_path:
            self.store.load_replay(self.config.replay_path)
            log.info("Loaded replay state from %s (%d entities)", self.config.replay_path, len(self.store.states))
        else:
            await self.store.start()
        self._bg_tasks = [
            asyncio.create_task(self._broadcast_loop(), name="broadcast"),
            asyncio.create_task(self._keepalive_loop(), name="keepalive"),
            asyncio.create_task(self._time_sync_loop(), name="time-sync"),
        ]

    async def on_cleanup(self, app: web.Application) -> None:
        for t in self._bg_tasks:
            t.cancel()
        await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        for sess in list(self.clients.values()):
            await sess.ws.close()
        if not self.config.replay_path:
            await self.store.stop()

    async def _broadcast_loop(self) -> None:
        """Coalesce HA state updates to at most 2 Hz per client."""
        while True:
            await self._dirty.wait()
            await asyncio.sleep(0.5)
            self._dirty.clear()
            for sess in list(self.clients.values()):
                if sess.ws.closed:
                    continue
                try:
                    await self._push_updates(sess)
                except Exception as exc:
                    log.warning("Failed pushing update to %s: %s", sess.client_id, exc)

    async def _keepalive_loop(self) -> None:
        while True:
            await asyncio.sleep(15.0)
            payload = msg_ping()
            for sess in list(self.clients.values()):
                if sess.ws.closed:
                    continue
                try:
                    await sess.ws.send_json(payload)
                except Exception:
                    pass

    async def _time_sync_loop(self) -> None:
        while True:
            await asyncio.sleep(600.0)
            payload = msg_time(self.config.tz_name)
            for sess in list(self.clients.values()):
                if sess.ws.closed:
                    continue
                try:
                    await sess.ws.send_json(payload)
                except Exception:
                    pass

    async def _send_full_pages(self, sess: ClientSession) -> None:
        prof = get_profile(sess.client_id)
        enabled = [p for p in prof.pages if p.get("enabled", True)]
        n = len(enabled)
        for idx, p in enumerate(enabled, start=1):
            pid = p["id"]
            title, widgets = build_page(pid, self.store, sess.client_id, self.config.tz_name, idx, n)
            rev = sess.page_revs.get(pid, 0) + 1
            sess.page_revs[pid] = rev
            sess.page_cache[pid] = widgets
            await sess.ws.send_json(msg_page(pid, rev, title, widgets))

    async def _push_updates(self, sess: ClientSession) -> None:
        prof = get_profile(sess.client_id)
        enabled = [p for p in prof.pages if p.get("enabled", True)]
        n = len(enabled)
        for idx, p in enumerate(enabled, start=1):
            pid = p["id"]
            title, widgets = build_page(pid, self.store, sess.client_id, self.config.tz_name, idx, n)
            prev = sess.page_cache.get(pid)
            if prev is None:
                rev = sess.page_revs.get(pid, 0) + 1
                sess.page_revs[pid] = rev
                sess.page_cache[pid] = widgets
                await sess.ws.send_json(msg_page(pid, rev, title, widgets))
                continue
            ops = diff_widgets(prev, widgets)
            if ops is None:
                rev = sess.page_revs.get(pid, 0) + 1
                sess.page_revs[pid] = rev
                sess.page_cache[pid] = widgets
                await sess.ws.send_json(msg_page(pid, rev, title, widgets))
            elif ops:
                rev = sess.page_revs.get(pid, 0) + 1
                sess.page_revs[pid] = rev
                sess.page_cache[pid] = widgets
                await sess.ws.send_json(msg_patch(pid, rev, ops))

    # --- HTTP routes ---

    async def handle_healthz(self, request: web.Request) -> web.Response:
        now = now_epoch()
        ha_age = (now - self.store.last_event_ts) if self.store.last_event_ts else None
        ok = self.store.connected or bool(self.config.replay_path)
        body = {
            "status": "ok" if ok else "degraded",
            "version": __version__,
            "uptime_s": now - self.started_at,
            "ha_connected": self.store.connected,
            "ha_entities": len(self.store.states),
            "ha_age_s": ha_age,
            "clients": len(self.clients),
        }
        return web.json_response(body, status=200)

    async def handle_state(self, request: web.Request) -> web.Response:
        now = now_epoch()
        return web.json_response({
            "ha": {
                "connected": self.store.connected,
                "entities": len(self.store.states),
                "last_event_age_s": (now - self.store.last_event_ts) if self.store.last_event_ts else None,
                "last_history_age_s": (now - self.store.last_history_ts) if self.store.last_history_ts else None,
                "history_series": list(self.store.history.keys()),
                "last_error": self.store.last_error,
            },
            "uptime_s": now - self.started_at,
        })

    async def handle_clients(self, request: web.Request) -> web.Response:
        now = now_epoch()
        out = []
        for cid, s in self.clients.items():
            out.append({
                "client_id": cid,
                "connected_s": now - s.connected_at,
                "last_seen_age_s": now - s.last_seen,
                "build": s.build,
                "display": s.display,
                "page_revs": s.page_revs,
                "status": s.last_status,
            })
        return web.json_response({"clients": out})

    async def handle_page_json(self, request: web.Request) -> web.Response:
        client_id = request.match_info["client_id"]
        page_id = request.match_info["page_id"]
        try:
            title, widgets = build_page(page_id, self.store, client_id, self.config.tz_name)
        except KeyError:
            raise web.HTTPNotFound(text=f"unknown page: {page_id}")
        return web.json_response(msg_page(page_id, 1, title, widgets))

    async def handle_render_txt(self, request: web.Request) -> web.Response:
        page_id = request.match_info["page_id"]
        try:
            title, widgets = build_page(page_id, self.store, "preview", self.config.tz_name)
        except KeyError:
            raise web.HTTPNotFound(text=f"unknown page: {page_id}")
        return web.Response(text=render_ascii_preview(page_id, title, widgets), content_type="text/plain")

    # --- WebSocket endpoint ---

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=262144, heartbeat=None)
        await ws.prepare(request)

        # Expect hello within 10 seconds
        try:
            first = await asyncio.wait_for(ws.receive(), timeout=10.0)
        except asyncio.TimeoutError:
            await ws.close(code=4001, message=b"hello timeout")
            return ws

        if first.type != WSMsgType.TEXT:
            await ws.close(code=4002, message=b"expected text hello")
            return ws

        try:
            hello = json.loads(first.data)
        except json.JSONDecodeError:
            await ws.close(code=4003, message=b"bad json")
            return ws

        if hello.get("t") != "hello":
            await ws.close(code=4004, message=b"expected hello")
            return ws

        proto = hello.get("proto", hello.get("v", 0))
        if int(proto) != PROTO_VERSION:
            await ws.close(code=4005, message=b"unsupported proto")
            return ws

        client_id = str(hello.get("client_id", "")).strip()
        token = str(hello.get("token", ""))
        expected = self.config.client_tokens.get(client_id)
        if not client_id or not expected or not hmac.compare_digest(token, expected):
            log.warning("Rejected WS client_id=%r (auth failed)", client_id)
            await ws.close(code=4003, message=b"unauthorized")
            return ws

        # Replace any stale session for same client_id
        old = self.clients.get(client_id)
        if old and not old.ws.closed:
            await old.ws.close(code=4000, message=b"replaced")

        sess = ClientSession(
            client_id=client_id,
            ws=ws,
            build=str(hello.get("build", "")),
            display=hello.get("display") if isinstance(hello.get("display"), dict) else {},
        )
        self.clients[client_id] = sess
        log.info("Client connected: %s (build=%s)", client_id, sess.build)

        try:
            prof = get_profile(client_id)
            await ws.send_json(msg_config(
                profile=prof.profile,
                pages=list(prof.pages),
                home_page=prof.home_page,
                tz_name=self.config.tz_name,
                min_font_px=prof.min_font_px,
                max_streams=prof.max_streams,
            ))
            await self._send_full_pages(sess)
            await ws.send_json(msg_alerts([]))

            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    sess.last_seen = now_epoch()
                    try:
                        data = json.loads(msg.data)
                    except json.JSONDecodeError:
                        continue
                    mt = data.get("t")
                    if mt == "status":
                        sess.last_status = {k: v for k, v in data.items() if k not in ("v", "t", "token")}
                    elif mt == "pong":
                        pass
                    elif mt == "resync":
                        pid = str(data.get("page_id", prof.home_page))
                        try:
                            title, widgets = build_page(pid, self.store, client_id, self.config.tz_name)
                            rev = sess.page_revs.get(pid, 0) + 1
                            sess.page_revs[pid] = rev
                            sess.page_cache[pid] = widgets
                            await ws.send_json(msg_page(pid, rev, title, widgets))
                        except KeyError:
                            pass
                    elif mt == "log":
                        log.info("Client %s [%s]: %s", client_id, data.get("level", "info"), str(data.get("msg", ""))[:200])
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSED):
                    break
        finally:
            if self.clients.get(client_id) is sess:
                del self.clients[client_id]
            log.info("Client disconnected: %s", client_id)

        return ws

    def build_app(self) -> web.Application:
        app = web.Application()
        app.on_startup.append(self.on_startup)
        app.on_cleanup.append(self.on_cleanup)
        app.router.add_get("/healthz", self.handle_healthz)
        app.router.add_get("/state", self.handle_state)
        app.router.add_get("/clients", self.handle_clients)
        app.router.add_get("/pages/{client_id}/{page_id}", self.handle_page_json)
        app.router.add_get("/render/{page_id}.txt", self.handle_render_txt)
        app.router.add_get("/ws", self.handle_ws)
        return app
