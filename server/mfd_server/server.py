from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from dataclasses import dataclass, field

from aiohttp import WSMsgType, web

from .calendar_client import CalendarStore
from .config import ServerConfig
from .ha_client import HAStore
from . import notifications as notif_mod
from . import party_mode as party_mod
from .pages import build_alerts, build_page, get_profile, render_page_ascii, rotation_page_ids
from .rowing import ROW_CLIENTS, ROW_PAGE_ID, rotation_pages_for
from . import detections as det_mod
from .protocol import diff_widgets, msg_alerts, msg_config, msg_goto, msg_page, msg_patch, msg_ping, msg_sound, msg_time

ECAM_SOUNDS = ("ecam_caution", "ecam_warning")
from .trello_client import TrelloStore
from . import rotations as rot

log = logging.getLogger("mfd.server")


@dataclass
class ClientSession:
    client_id: str
    ws: web.WebSocketResponse
    connected_at: int
    current_page: str
    page_revs: dict[str, int] = field(default_factory=dict)
    page_cache: dict[str, list[dict]] = field(default_factory=dict)
    last_alerts: list[dict] = field(default_factory=list)
    last_status: dict = field(default_factory=dict)
    sent_rotation: tuple[str, ...] = ()
    row_in_rotation: bool = False
    display: dict = field(default_factory=dict)
    audio_caps: list[str] = field(default_factory=list)
    build: str = ""


class MFDServer:
    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self.store = HAStore(
            ha_url=config.ha_url,
            ha_token=config.ha_token,
            history_refresh_s=config.history_refresh_s,
            on_change=self.schedule_broadcast,
        )
        from . import floorplan
        floorplan.STORE = self.store
        self.store.tz_name = config.tz_name
        self.cal = CalendarStore(config.calendar_ics_urls, config.tz_name, snapshot_path=config.calendar_snapshot)
        self.trello = TrelloStore(config.trello_key, config.trello_token, config.trello_board_id,
                                 snapshot_path=config.trello_snapshot, tz_name=config.tz_name)
        self.detections = det_mod.DetectionStore(config.ha_url, config.ha_token, config.tz_name)
        det_mod.STORE = self.detections
        self.notif_history = notif_mod.EventHistory(config.ha_url, config.ha_token)
        notif_mod.HISTORY = self.notif_history
        self._flash_off = False
        self._pm25_prev_levels: dict[str, int] = {}
        self._pm25_init_done = False
        self._pm25_alert_seq = 0
        self._ecowitt_prev_level = 0
        self._ecowitt_init_done = False
        self._pm25_alert_info: dict = {
            "seq": 0, "active": False, "level": 0,
            "page_id": notif_mod.PAGE_ID, "hold_s": 0, "summary": "", "ts": 0,
        }
        self.ha_silence = notif_mod.HASilenceSync(self.store, config.ha_url, config.ha_token)
        notif_mod.HA_SYNC = self.ha_silence
        self.clients: dict[str, ClientSession] = {}
        self._broadcast_pending = False
        self._last_broadcast = 0.0
        self._bg_tasks: list[asyncio.Task] = []

    async def on_startup(self, app: web.Application) -> None:
        if self.config.replay_path:
            self.store.load_replay(self.config.replay_path)
            log.info("Loaded replay data from %s", self.config.replay_path)
        else:
            await self.store.start()
        self._bg_tasks = [
            asyncio.create_task(self._heartbeat_loop(), name="mfd-heartbeat"),
            asyncio.create_task(self.cal.run(), name="mfd-calendar"),
            asyncio.create_task(self.trello.run(), name="mfd-trello"),
            asyncio.create_task(self.detections.run(), name="mfd-detections"),
            asyncio.create_task(self._detections_page_loop(), name="mfd-detections-paging"),
            asyncio.create_task(self.notif_history.run(), name="mfd-notif-detections"),
            asyncio.create_task(self._notif_flash_loop(), name="mfd-notif-flash"),
            asyncio.create_task(self.ha_silence.run(self.schedule_broadcast), name="mfd-notif-ha-silence"),
            asyncio.create_task(notif_mod.track_loop(self), name="mfd-notif-hidden-tracking"),
        ]

    async def on_shutdown(self, app: web.Application) -> None:
        for sess in list(self.clients.values()):
            await sess.ws.close(code=1001, message=b"server shutdown")

    async def on_cleanup(self, app: web.Application) -> None:
        self.cal.stop()
        self.trello.stop()
        self.detections.stop()
        self.notif_history.stop()
        self.ha_silence.stop()
        for t in self._bg_tasks:
            t.cancel()
        await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        await self.store.stop()
        for sess in list(self.clients.values()):
            await sess.ws.close()

    async def schedule_broadcast(self) -> None:
        if self._broadcast_pending:
            return
        self._broadcast_pending = True
        delay = max(0.0, 0.5 - (time.monotonic() - self._last_broadcast))
        asyncio.create_task(self._delayed_broadcast(delay))

    async def _delayed_broadcast(self, delay: float) -> None:
        if delay > 0:
            await asyncio.sleep(delay)
        self._broadcast_pending = False
        self._last_broadcast = time.monotonic()
        await self.broadcast_updates()

    def _session_pages(self, sess: ClientSession) -> list[str]:
        """Current page plus every page in the client's local rotation (kept fresh in its cache)."""
        out = [sess.current_page]
        for pid in rotation_page_ids(get_profile(sess.client_id)):
            if pid not in out:
                out.append(pid)
        # Rowing preview: keep the row page fresh while it is in this client's rotation.
        if sess.row_in_rotation and ROW_PAGE_ID not in out:
            out.append(ROW_PAGE_ID)
        for pid in sess.page_cache:
            if pid not in out:
                out.append(pid)
        return out

    async def _build_page_for_client(self, pid: str, client_id: str) -> tuple[str, list[dict]]:
        title, widgets = build_page(
            pid, self.store, client_id, self.config.tz_name,
            self.config.cameras, self.cal, self.trello,
        )
        if party_mod.is_enabled():
            from . import hal_renderer
            widgets, _ = await asyncio.to_thread(
                hal_renderer.render_hal_page, pid, widgets, client_id, self.config.tz_name
            )
        return title, widgets

    async def apply_party_mode(self) -> list[str]:
        """Push fresh pages (HAL or normal 767) to every connected client."""
        pushed: list[str] = []
        for sess in list(self.clients.values()):
            if sess.ws.closed:
                continue
            sess.page_cache.clear()
            for pid in self._session_pages(sess):
                try:
                    await self._send_page_update(sess, pid)
                except Exception as exc:
                    log.warning("apply_party_mode %s/%s failed: %s", sess.client_id, pid, exc)
            pushed.append(sess.client_id)
        return pushed

    async def _send_page_update(self, sess: ClientSession, pid: str) -> None:
        title, widgets = await self._build_page_for_client(pid, sess.client_id)
        old = sess.page_cache.get(pid)
        background = pid != sess.current_page
        if old is None:
            rev = sess.page_revs.get(pid, 0) + 1
            sess.page_revs[pid] = rev
            sess.page_cache[pid] = widgets
            await sess.ws.send_json(msg_page(pid, rev, title, widgets, background=background))
            return
        ops = diff_widgets(old, widgets)
        if ops is None:
            rev = sess.page_revs.get(pid, 0) + 1
            sess.page_revs[pid] = rev
            sess.page_cache[pid] = widgets
            await sess.ws.send_json(msg_page(pid, rev, title, widgets, background=background))
        elif ops:
            rev = sess.page_revs.get(pid, 0) + 1
            sess.page_revs[pid] = rev
            sess.page_cache[pid] = widgets
            await sess.ws.send_json(msg_patch(pid, rev, ops))

    async def broadcast_updates(self) -> None:
        alerts = build_alerts(self.store)
        for sess in list(self.clients.values()):
            if sess.ws.closed:
                continue
            try:
                for pid in self._session_pages(sess):
                    await self._send_page_update(sess, pid)
                if alerts != sess.last_alerts:
                    sess.last_alerts = alerts
                    await sess.ws.send_json(msg_alerts(alerts))
            except Exception as exc:
                log.warning("Broadcast to %s failed: %s", sess.client_id, exc)

    async def _detections_page_loop(self) -> None:
        """Push page updates on each 10 s boundary so the camera detections list pages."""
        while True:
            now = time.time()
            await asyncio.sleep(det_mod.PAGE_S - (now % det_mod.PAGE_S) + 0.2)
            try:
                await self.broadcast_updates()
            except Exception as exc:
                log.warning("Detections paging broadcast failed: %s", exc)

    def is_warning_silenced(self) -> bool:
        """Return True if master warning chime is silenced locally or in Home Assistant."""
        if notif_mod.CONTROL.silenced:
            return True
        st = self.store.get(notif_mod.HA_SILENCE_ENTITY)
        if st is not None and str(st.state).lower() == "on":
            return True
        return False

    async def send_sound_to_client(self, sess: ClientSession, name: str) -> None:
        """Send an allowlisted ECAM chime message to one connected display client."""
        if name not in ECAM_SOUNDS:
            raise ValueError(f"unknown sound: {name}")
        await sess.ws.send_json(msg_sound(name, f"/sounds/{name}.wav"))

    async def jump_clients_to_n1(
        self, level: int, summary: str, hold_s: int = 60, play_sound: bool = True
    ) -> list[str]:
        """Immediately jump every connected carousel containing n1 to n1 on PM2.5 / Ecowitt escalation,
        and trigger the matching Airbus ECAM chime on display Pis with HDMI audio."""
        sound_name = "ecam_warning" if level >= 3 else "ecam_caution"
        silenced = self.is_warning_silenced()
        self._pm25_alert_seq += 1
        self._pm25_alert_info = {
            "seq": self._pm25_alert_seq,
            "active": True,
            "level": level,
            "page_id": notif_mod.PAGE_ID,
            "hold_s": hold_s,
            "summary": summary,
            "sound": sound_name if (play_sound and not silenced) else "",
            "silenced": silenced,
            "ts": int(time.time()),
        }
        jumped: list[str] = []
        chimed: list[str] = []
        for cid, sess in list(self.clients.items()):
            if sess.ws.closed:
                continue
            rot_pids = {pid for pid, _ in (sess.sent_rotation or ())}
            if notif_mod.PAGE_ID not in rot_pids:
                continue
            # Do not interrupt an active workout rowing slide on ale-office.
            showing = sess.last_status.get("page_id") or sess.current_page
            if showing == ROW_PAGE_ID and sess.row_in_rotation:
                continue
            try:
                self._flash_off = False
                notif_mod.FLASH_OFF = False
                title, widgets = await self._build_page_for_client(notif_mod.PAGE_ID, cid)
                rev = sess.page_revs.get(notif_mod.PAGE_ID, 0) + 1
                sess.page_revs[notif_mod.PAGE_ID] = rev
                sess.page_cache[notif_mod.PAGE_ID] = widgets
                sess.current_page = notif_mod.PAGE_ID
                await sess.ws.send_json(msg_page(notif_mod.PAGE_ID, rev, title, widgets))
                await sess.ws.send_json(msg_goto(notif_mod.PAGE_ID, hold_s))
                jumped.append(cid)
                if play_sound and not silenced:
                    await self.send_sound_to_client(sess, sound_name)
                    if sound_name in sess.audio_caps:
                        chimed.append(cid)
            except Exception as exc:
                log.warning("jump_clients_to_n1 %s failed: %s", cid, exc)
        if jumped:
            log.info(
                "ECAM L%d jump -> n1 (hold=%ds, sound=%s, silenced=%s, audio_clients=%s) on %s: %s",
                level, hold_s, sound_name if play_sound else "none", silenced, chimed, jumped, summary,
            )
        return jumped

    async def handle_sound(self, request: web.Request) -> web.Response:
        """Serve allowlisted ECAM chime WAVs to LAN/tailnet display clients."""
        from pathlib import Path as _Path
        from .configurator import _ip_allowed, _host_allowed
        if not _ip_allowed(request) or not _host_allowed(request):
            return web.Response(status=403, text="forbidden\n")
        name = request.match_info["name"]
        if name not in ("ecam_caution.wav", "ecam_warning.wav"):
            return web.Response(status=404, text="not found\n")
        sound_path = _Path(__file__).with_name("sounds") / name
        if not sound_path.is_file():
            return web.Response(status=404, text="sound missing\n")
        return web.FileResponse(sound_path, headers={"Content-Type": "audio/wav", "Cache-Control": "public, max-age=3600"})

    async def _notif_flash_loop(self) -> None:
        """Flash active Level 3 warnings & PM2.5 Level 2 cautions on n1 every second, and
        immediately jump carousels containing n1 whenever a PM2.5 sensor or the Ecowitt
        stale-temperature alert newly escalates."""
        while True:
            now = time.time()
            await asyncio.sleep(notif_mod.FLASH_PERIOD_S - (now % notif_mod.FLASH_PERIOD_S) + 0.02)
            try:
                # Track PM2.5 escalations even if no client is currently showing n1.
                levels, summary = notif_mod.pm25_alert_snapshot(
                    self.store, self.cal, self.trello, self.config.tz_name
                )
                if not self._pm25_init_done:
                    if self.store.connected or levels:
                        self._pm25_prev_levels = dict(levels)
                        self._pm25_init_done = True
                        self._pm25_alert_info["active"] = bool(levels)
                        if levels:
                            self._pm25_alert_info["level"] = max(levels.values())
                            self._pm25_alert_info["summary"] = summary
                else:
                    escalated = [lv for eid, lv in levels.items() if lv > self._pm25_prev_levels.get(eid, 0)]
                    self._pm25_prev_levels = dict(levels)
                    self._pm25_alert_info["active"] = bool(levels)
                    if escalated:
                        max_lv = max(escalated)
                        await self.jump_clients_to_n1(max_lv, summary, 60 if max_lv >= 3 else 45)
                    elif not levels and self._pm25_alert_info.get("level", 0) != 0:
                        self._pm25_alert_info["level"] = 0
                        self._pm25_alert_info["summary"] = ""

                # Ecowitt WN1820B stale temperatures: same jump + ECAM chime on escalation.
                # The baseline is seeded on the first pass with HA connected, so an alert that
                # is already active when the server (re)starts never chimes by itself.
                eco_lv, eco_text = notif_mod.ecowitt_alert_snapshot(
                    self.store, self.cal, self.trello, self.config.tz_name
                )
                if not self._ecowitt_init_done:
                    if self.store.connected:
                        self._ecowitt_prev_level = eco_lv
                        self._ecowitt_init_done = True
                        if eco_lv:
                            log.info("Ecowitt stale alert already active at startup (L%d), baseline seeded: %s",
                                     eco_lv, eco_text)
                else:
                    eco_escalated = eco_lv > self._ecowitt_prev_level
                    self._ecowitt_prev_level = eco_lv
                    if eco_escalated:
                        await self.jump_clients_to_n1(eco_lv, eco_text, 60 if eco_lv >= 3 else 45)

                # Displays whose rotation contains n1 (status page_id is only sent every 30 s).
                viewers = [v for v in self.clients.values()
                           if not v.ws.closed and (notif_mod.PAGE_ID in {pid for pid, _ in (v.sent_rotation or ())}
                                                  or (v.last_status.get("page_id") or v.current_page) == notif_mod.PAGE_ID)]
                if not viewers:
                    if self._flash_off:
                        self._flash_off = False
                        notif_mod.FLASH_OFF = False
                    continue
                active = notif_mod.flashing_active(self.store, self.cal, self.trello, self.config.tz_name)
                if not active and not self._flash_off:
                    continue
                self._flash_off = (not self._flash_off) if active else False
                notif_mod.FLASH_OFF = self._flash_off
                for sess in viewers:
                    await self._send_page_update(sess, notif_mod.PAGE_ID)
            except Exception as exc:
                log.warning("Notification flash loop failed: %s", exc)

    async def _heartbeat_loop(self) -> None:
        tick = 0
        while True:
            await asyncio.sleep(15)
            tick += 1
            if (self.cal.uses_snapshot or self.trello.uses_snapshot) and tick % 4 == 0:
                await self.broadcast_updates()
            await self._sync_rotations()
            for sess in list(self.clients.values()):
                if sess.ws.closed:
                    continue
                try:
                    await sess.ws.send_json(msg_ping())
                    if tick % 4 == 0:
                        await sess.ws.send_json(msg_time(self.config.tz_name))
                except Exception:
                    pass

    @staticmethod
    def _rotation_sig(pages: list[dict]) -> tuple:
        """Rotating pages in order with dwell, so order, membership and dwell changes are detected."""
        return tuple(
            (p["id"], int(p.get("dwell_s", 25)))
            for p in pages if p.get("enabled", True) and p.get("rotate", False)
        )

    async def apply_rotations(self) -> list[str]:
        """Reload rotation settings and push changed configs to connected clients now."""
        before = {cid: s.sent_rotation for cid, s in self.clients.items()}
        await self._sync_rotations()
        await self.broadcast_updates()
        return [cid for cid, s in self.clients.items() if before.get(cid) != s.sent_rotation]

    async def apply_workout_mode(self, active: bool) -> list[str]:
        '''Immediately push updated rotation + show/leave row on Ale's office TV.'''
        await self._sync_rotations()
        pushed: list[str] = []
        for cid in ROW_CLIENTS:
            sess = self.clients.get(cid)
            if not sess or sess.ws.closed:
                continue
            try:
                if active:
                    title, widgets = await self._build_page_for_client(ROW_PAGE_ID, cid)
                    rev = sess.page_revs.get(ROW_PAGE_ID, 0) + 1
                    sess.page_revs[ROW_PAGE_ID] = rev
                    sess.page_cache[ROW_PAGE_ID] = widgets
                    sess.current_page = ROW_PAGE_ID
                    await sess.ws.send_json(msg_page(ROW_PAGE_ID, rev, title, widgets))
                    await sess.ws.send_json(msg_goto(ROW_PAGE_ID, 0))
                    pushed.append(cid)
                else:
                    still_in = any(pid == ROW_PAGE_ID for pid, _ in (sess.sent_rotation or ()))
                    showing = (sess.last_status.get("page_id") or sess.current_page) == ROW_PAGE_ID
                    if not still_in and showing and sess.sent_rotation:
                        nxt = sess.sent_rotation[0][0]
                        title, widgets = await self._build_page_for_client(nxt, cid)
                        rev = sess.page_revs.get(nxt, 0) + 1
                        sess.page_revs[nxt] = rev
                        sess.page_cache[nxt] = widgets
                        sess.current_page = nxt
                        await sess.ws.send_json(msg_page(nxt, rev, title, widgets))
                        await sess.ws.send_json(msg_goto(nxt, 0))
                    pushed.append(cid)
            except Exception as exc:
                log.warning("apply_workout_mode %s failed: %s", cid, exc)
        return pushed

    def _rotation_pages(self, client_id: str) -> list[dict]:
        """Profile pages, plus the rowing preview page while its window is open (attic only)."""
        return rotation_pages_for(client_id, get_profile(client_id).pages, self.cal, self.config.tz_name)

    async def _sync_rotations(self) -> None:
        """Push an updated config when the rowing preview window opens or closes."""
        for sess in list(self.clients.values()):
            if sess.ws.closed:
                continue
            try:
                pages = self._rotation_pages(sess.client_id)
                sig = self._rotation_sig(pages)
                if sig == sess.sent_rotation:
                    continue
                prof = get_profile(sess.client_id)
                active = any(pid == ROW_PAGE_ID for pid, _ in sig)
                home_page = sig[0][0] if sig else (self.config.default_page or prof.home_page)
                await sess.ws.send_json(msg_config(
                    profile=prof.profile,
                    pages=pages,
                    home_page=home_page,
                    tz_name=self.config.tz_name,
                    min_font_px=prof.min_font_px,
                    max_streams=prof.max_streams,
                ))
                sess.sent_rotation = sig
                sess.row_in_rotation = active
                if active:
                    # Send the row page after the config: the client applies the new page list
                    # first (and frees cache slots of retired pages) before row arrives.
                    title, widgets = await self._build_page_for_client(ROW_PAGE_ID, sess.client_id)
                    rev = sess.page_revs.get(ROW_PAGE_ID, 0) + 1
                    sess.page_revs[ROW_PAGE_ID] = rev
                    sess.page_cache[ROW_PAGE_ID] = widgets
                    await sess.ws.send_json(msg_page(ROW_PAGE_ID, rev, title, widgets, background=True))
                log.info("Rotation updated for %s: rowing preview %s", sess.client_id, "on" if active else "off")
            except Exception as exc:
                log.warning("Rotation sync for %s failed: %s", sess.client_id, exc)

    async def handle_healthz(self, request: web.Request) -> web.Response:
        return web.json_response({
            "ok": True,
            "ha_connected": self.store.connected,
            "entities": len(self.store.states),
            "clients": len(self.clients),
            "cameras": len(self.config.cameras),
            "calendar_configured": self.cal.configured,
            "trello_configured": self.trello.configured,
            "tz": self.config.tz_name,
        })

    async def handle_state(self, request: web.Request) -> web.Response:
        return web.json_response({
            "ha_connected": self.store.connected,
            "last_event_ts": self.store.last_event_ts,
            "last_history_ts": self.store.last_history_ts,
            "entity_count": len(self.store.states),
            "history_count": len(self.store.history),
            "furnace_days": len(self.store.furnace_daily),
            "forecast_days": len(self.store.weather_forecast),
            "cameras": [c.cam_id for c in self.config.cameras],
            "calendar": {"configured": self.cal.configured, "events": len(self.cal.events)},
            "trello": {"configured": self.trello.configured, "cards": len(self.trello.cards)},
        })

    async def handle_clients(self, request: web.Request) -> web.Response:
        out = {}
        for cid, s in self.clients.items():
            out[cid] = {
                "connected_at": s.connected_at,
                "current_page": s.current_page,
                "build": s.build,
                "display": s.display,
                "audio": s.audio_caps,
                "last_status": s.last_status,
            }
        return web.json_response(out)

    async def handle_switch_page(self, request: web.Request) -> web.Response:
        cid = request.match_info["client_id"]
        pid = rot.canonical_page_id(request.match_info["page_id"])
        sess = self.clients.get(cid)
        if not sess or sess.ws.closed:
            return web.json_response({"error": "client not connected"}, status=404)
        try:
            title, widgets = await self._build_page_for_client(pid, cid)
        except KeyError:
            return web.json_response({"error": "unknown page"}, status=404)
        sess.current_page = pid
        rev = sess.page_revs.get(pid, 0) + 1
        sess.page_revs[pid] = rev
        sess.page_cache[pid] = widgets
        await sess.ws.send_json(msg_page(pid, rev, title, widgets))
        try:
            hold_s = max(0, int(request.query.get("hold_s", "0")))
        except ValueError:
            hold_s = 0
        await sess.ws.send_json(msg_goto(pid, hold_s))
        sound_param = request.query.get("sound", "").strip()
        if sound_param.endswith(".wav"):
            sound_param = sound_param[:-4]
        sound_result: dict | None = None
        if sound_param:
            if sound_param not in ECAM_SOUNDS:
                return web.json_response({"error": "unknown sound"}, status=404)
            force = request.query.get("force", "0") in ("1", "true", "yes")
            if self.is_warning_silenced() and not force:
                sound_result = {"name": sound_param, "skipped": "silenced"}
            else:
                await self.send_sound_to_client(sess, sound_param)
                sound_result = {"name": sound_param, "sent": True, "client_audio": sound_param in sess.audio_caps}
                log.info("Manual sound %s sent to %s (via page switch %s)", sound_param, cid, pid)
        resp = {"ok": True, "client_id": cid, "page_id": pid, "rev": rev, "hold_s": hold_s}
        if sound_result is not None:
            resp["sound"] = sound_result
        return web.json_response(resp)

    async def handle_play_sound(self, request: web.Request) -> web.Response:
        """Trigger an allowlisted ECAM chime directly on a connected display client."""
        from .configurator import _ip_allowed
        if not _ip_allowed(request):
            return web.json_response({"error": "forbidden"}, status=403)
        cid = request.match_info["client_id"]
        name = request.match_info["name"].strip()
        if name.endswith(".wav"):
            name = name[:-4]
        if name not in ECAM_SOUNDS:
            return web.json_response({"error": "unknown sound"}, status=404)
        sess = self.clients.get(cid)
        if not sess or sess.ws.closed:
            return web.json_response({"error": "client not connected"}, status=404)
        force = request.query.get("force", "0") in ("1", "true", "yes")
        if self.is_warning_silenced() and not force:
            log.info("Sound %s skipped on %s (master warning silence is on)", name, cid)
            return web.json_response({"ok": True, "client_id": cid, "sound": name, "sent": False, "skipped": "silenced"})
        await self.send_sound_to_client(sess, name)
        log.info("Manual sound %s sent to %s (audio_cap=%s)", name, cid, name in sess.audio_caps)
        return web.json_response({
            "ok": True, "client_id": cid, "sound": name, "sent": True,
            "client_audio": name in sess.audio_caps,
        })

    async def handle_page_json(self, request: web.Request) -> web.Response:
        cid = request.match_info["client_id"]
        pid = rot.canonical_page_id(request.match_info["page_id"])
        try:
            title, widgets = build_page(
                pid, self.store, cid, self.config.tz_name,
                self.config.cameras, self.cal, self.trello,
            )
            # Strip RTSP URLs from unauthenticated HTTP inspection endpoint
            safe_widgets = [
                {k: ("<redacted>" if k == "url" else v) for k, v in w.items()}
                for w in widgets
            ]
            return web.json_response(msg_page(pid, 1, title, safe_widgets))
        except KeyError:
            return web.json_response({"error": "unknown page"}, status=404)

    async def handle_render_txt(self, request: web.Request) -> web.Response:
        pid = rot.canonical_page_id(request.match_info["page_id"])
        cid = request.query.get("client_id", "ale-office")
        try:
            title, widgets = build_page(
                pid, self.store, cid, self.config.tz_name,
                self.config.cameras, self.cal, self.trello,
            )
            return web.Response(text=render_page_ascii(title, widgets), content_type="text/plain")
        except KeyError:
            return web.Response(text="unknown page\n", status=404)

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)

        try:
            raw = await asyncio.wait_for(ws.receive(), timeout=10)
        except asyncio.TimeoutError:
            await ws.close(code=4001, message=b"hello timeout")
            return ws

        if raw.type != WSMsgType.TEXT:
            await ws.close(code=4002, message=b"expected text hello")
            return ws

        try:
            hello = json.loads(raw.data)
        except json.JSONDecodeError:
            await ws.close(code=4003, message=b"bad json")
            return ws

        if hello.get("t") != "hello":
            await ws.close(code=4004, message=b"expected hello")
            return ws

        client_id = str(hello.get("client_id", "")).strip()
        token = str(hello.get("token", ""))
        expected = self.config.client_tokens.get(client_id)
        if not expected or not hmac.compare_digest(token, expected):
            log.warning("Rejected WS client %r (invalid token)", client_id)
            await ws.close(code=4005, message=b"unauthorized")
            return ws

        prof = get_profile(client_id)
        # A rotating client starts on the first page of its rotation; otherwise the configured default.
        cfg_pages = self._rotation_pages(client_id)
        rot_ids = [p["id"] for p in cfg_pages if p.get("enabled", True) and p.get("rotate", False)]
        home_page = rot_ids[0] if rot_ids else (self.config.default_page or prof.home_page)
        old_sess = self.clients.get(client_id)
        if old_sess and not old_sess.ws.closed:
            await old_sess.ws.close(code=4000, message=b"superseded")

        sess = ClientSession(
            client_id=client_id,
            ws=ws,
            connected_at=int(time.time()),
            current_page=home_page,
            display=hello.get("display") or {},
            audio_caps=[str(x) for x in ((hello.get("caps") or {}).get("audio") or []) if isinstance(x, str)],
            build=str(hello.get("build", "")),
            sent_rotation=self._rotation_sig(cfg_pages),
            row_in_rotation=ROW_PAGE_ID in rot_ids,
        )
        self.clients[client_id] = sess
        log.info("Client connected: %s (%s)", client_id, sess.build)

        try:
            await ws.send_json(msg_config(
                profile=prof.profile,
                pages=cfg_pages,
                home_page=home_page,
                tz_name=self.config.tz_name,
                min_font_px=prof.min_font_px,
                max_streams=prof.max_streams,
            ))
            title, widgets = await self._build_page_for_client(home_page, client_id)
            sess.page_revs[home_page] = 1
            sess.page_cache[home_page] = widgets
            await ws.send_json(msg_page(home_page, 1, title, widgets))
            # Pre-load the other rotation pages into the client's cache for local rotation.
            for pid in rot_ids:
                if pid == home_page:
                    continue
                try:
                    t2, w2 = await self._build_page_for_client(pid, client_id)
                except KeyError:
                    continue
                sess.page_revs[pid] = 1
                sess.page_cache[pid] = w2
                await ws.send_json(msg_page(pid, 1, t2, w2, background=True))
            alerts = build_alerts(self.store)
            sess.last_alerts = alerts
            await ws.send_json(msg_alerts(alerts))

            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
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
                        pid = rot.canonical_page_id(str(data.get("page_id", home_page)))
                        try:
                            title, widgets = await self._build_page_for_client(pid, client_id)
                            rev = sess.page_revs.get(pid, 0) + 1
                            sess.page_revs[pid] = rev
                            sess.page_cache[pid] = widgets
                            await ws.send_json(msg_page(pid, rev, title, widgets, background=True))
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

    def _hal_authorized(self, request: web.Request) -> bool:
        tok = request.headers.get("X-MFD-Token", "")
        if tok and any(hmac.compare_digest(tok, v) for v in self.config.client_tokens.values()):
            return True
        from .configurator import _ip_allowed
        return _ip_allowed(request)

    async def handle_hal_bg(self, request: web.Request) -> web.Response:
        if not self._hal_authorized(request):
            return web.Response(status=403, text="forbidden")
        pal = request.match_info["palette"]
        if pal == "black":
            # Solid black background for the 767 EFIS floorplan image pages.
            from . import floorplan
            data = await asyncio.to_thread(floorplan.black_background_zlib)
            return web.Response(body=data, content_type="application/octet-stream",
                                headers={"Cache-Control": "public, max-age=3600"})
        from . import hal_renderer
        data = await asyncio.to_thread(hal_renderer.get_background_zlib, pal)
        return web.Response(body=data, content_type="application/octet-stream",
                            headers={"Cache-Control": "public, max-age=3600"})

    async def handle_hal_fg(self, request: web.Request) -> web.Response:
        if not self._hal_authorized(request):
            return web.Response(status=403, text="forbidden")
        cid = request.match_info["client_id"]
        pid = rot.canonical_page_id(request.match_info["page_id"])
        from . import hal_renderer
        from . import floorplan
        if floorplan.is_floorplan(pid):
            from . import party_mode
            try:
                data, _h = await asyncio.to_thread(
                    floorplan.render_zlib, pid, self.store, party_mode.is_enabled(), self.config.tz_name)
            except Exception as exc:
                log.warning("floorplan fg %s failed: %s", pid, exc)
                return web.Response(status=503, text="floorplan unavailable")
            return web.Response(body=data, content_type="application/octet-stream",
                                headers={"Cache-Control": "no-store"})
        data = hal_renderer.get_cached_fg_zlib(cid, pid)
        if data is None:
            try:
                title, widgets = build_page(
                    pid, self.store, cid, self.config.tz_name,
                    self.config.cameras, self.cal, self.trello,
                )
                await asyncio.to_thread(hal_renderer.render_hal_page, pid, widgets, cid, self.config.tz_name)
                data = hal_renderer.get_cached_fg_zlib(cid, pid)
            except KeyError:
                return web.Response(status=404, text="unknown page")
        if data is None:
            return web.Response(status=404, text="not a hal page")
        return web.Response(body=data, content_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"})

    def build_app(self) -> web.Application:
        app = web.Application()
        app.on_startup.append(self.on_startup)
        app.on_shutdown.append(self.on_shutdown)
        app.on_cleanup.append(self.on_cleanup)
        app.router.add_get("/healthz", self.handle_healthz)
        app.router.add_get("/state", self.handle_state)
        app.router.add_get("/clients", self.handle_clients)
        app.router.add_post("/clients/{client_id}/page/{page_id}", self.handle_switch_page)
        app.router.add_post("/clients/{client_id}/sound/{name}", self.handle_play_sound)
        app.router.add_get("/pages/{client_id}/{page_id}", self.handle_page_json)
        app.router.add_get("/render/{page_id}.txt", self.handle_render_txt)
        app.router.add_get("/ws", self.handle_ws)
        app.router.add_get("/hal/bg/{palette}", self.handle_hal_bg)
        app.router.add_get("/hal/fg/{client_id}/{page_id}", self.handle_hal_fg)
        app.router.add_get("/sounds/{name}", self.handle_sound)
        from .configurator import workout_get_handler, workout_post_handler
        app.router.add_get("/api/ale-office/workout", workout_get_handler(self))
        app.router.add_post("/api/ale-office/workout", workout_post_handler(self))
        from .configurator import setup_configurator
        setup_configurator(app, self)
        from .viewer import setup_viewer
        setup_viewer(app, self)
        from .screensaver import setup_screensaver
        setup_screensaver(app, self)
        return app
