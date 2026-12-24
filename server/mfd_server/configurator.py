from __future__ import annotations

"""Web configurator for the MFD display rotations (home network / Tailscale only).

GET  /configurator            the editor page
GET  /configurator/api/rotations   current rotations, page catalog, client status
POST /configurator/api/rotations   {"screen": ..., "rotation": [{"id","dwell_s"}, ...]}
                                   or {"screen": ..., "reset": true}
GET  /configurator/api/notifications  silence state and current notification items
POST /configurator/api/notifications  {"action": "silence" | "unsilence"   (master chime)
                                   | "item_silence" (key) | "item_dismiss" (key, level 1/2)
                                   | "dismiss_arm" (key, level 3) |
                                   "dismiss_confirm" (token, confirm=true) | "item_restore" (key)}
                                   Old names override_arm / override_confirm / override_restore
                                   still work and mean level 3 dismiss / show again.

Access: only clients on loopback, private LAN ranges, or the Tailscale range.
Requests are refused if the Host header is not an IP literal or a local name
(blocks DNS rebinding), and API calls must carry the X-MFD-Configurator header
and, when a browser sends Origin, a same-origin Origin (blocks cross-site posts).
"""

import ipaddress
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import rotations as rot

log = logging.getLogger("mfd.configurator")

HEADER = "X-MFD-Configurator"
MAX_BODY = 64 * 1024

_ALLOWED_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "100.64.0.0/10",            # Tailscale (CGNAT range)
    "::1/128", "fc00::/7", "fe80::/10",
)]
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".ts.net", ".internal")

_HTML_PATH = Path(__file__).with_name("configurator.html")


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
async def configurator_guard(request: web.Request, handler):
    if not request.path.startswith("/configurator"):
        return await handler(request)
    if not _ip_allowed(request) or not _host_allowed(request):
        log.warning("Configurator refused for %s (host %r)", request.remote, request.host)
        return web.Response(status=403, text="forbidden\n")
    if request.path.startswith("/configurator/api/"):
        if request.headers.get(HEADER) != "1" or not _origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
    resp = await handler(request)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _screen_state(server, screen: str) -> dict:
    pages = rot.current_pages(screen)
    sess = server.clients.get(screen)
    connected = bool(sess and not sess.ws.closed)
    return {
        "id": screen,
        "name": rot.SCREENS[screen],
        "source": rot.source_for(screen),
        "rotation": rot.rotation_of(pages),
        "inactive": rot.inactive_of(pages),
        "default_rotation": rot.rotation_of(rot.default_pages(screen)),
        "connected": connected,
        "current_page": (sess.last_status.get("page_id") or sess.current_page) if connected else None,
        "sent_rotation": list(sess.sent_rotation) if connected else None,
    }


def _screensaver_state(screen: str) -> dict:
    pages = rot.current_pages(screen)
    return {
        "id": screen,
        "name": rot.SCREENSAVER_SCREENS[screen],
        "source": rot.source_for(screen),
        "rotation": rot.rotation_of(pages),
        "inactive": [],
        "default_rotation": rot.rotation_of(rot.default_pages(screen)),
        "screensaver": True,
    }


def _all_state(server) -> dict:
    return {
        "screens": [_screen_state(server, s) for s in rot.SCREENS],
        "screensavers": [_screensaver_state(s) for s in rot.SCREENSAVER_SCREENS],
        "screensaver_setups": {k: dict(v) for k, v in rot.SCREENSAVER_SETUPS.items()},
        "pages": [{"id": pid, "name": name} for pid, name in rot.PAGE_NAMES.items()],
        "dwell_min_s": rot.DWELL_MIN_S,
        "dwell_max_s": rot.DWELL_MAX_S,
        "max_entries": rot.MAX_ROTATION_ENTRIES,
    }


def _fmt_local(ts, tz_name: str) -> str:
    if not ts:
        return ""
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        return datetime.fromtimestamp(float(ts), ZoneInfo(tz_name)).strftime("%a %m/%d %I:%M %p").replace(" 0", " ")
    except Exception:
        return ""


def _notif_state(server) -> dict:
    from . import notifications as notif
    tz_name = server.config.tz_name
    items = notif.collect(server.store, server.cal, server.trello, tz_name)
    shown, hid = notif.evaluate_hidden(items)

    def _who_parts(who):
        # FOR assignment colours (Dec 22, 2026): same palette as the displays.
        from .pages import n1_for_parts
        return [{"name": n, "hex": ("#{:02x}{:02x}{:02x}".format(*c) if c else None)}
                for n, c in n1_for_parts(who)]

    def row(it, rec=None):
        d = {"key": it.okey, "level": it.level, "item": it.text, "who": it.who, "when": it.when,
             "hidden": rec is not None, "overridden": rec is not None}
        d.update(notif.category_info(getattr(it, "category", "") or notif.classify(it)))
        d["who_parts"] = _who_parts(it.who)
        if rec is not None:
            mode = rec.get("mode") or "dismiss"
            d["mode"] = mode
            d["hidden_ts"] = rec.get("ts")
            d["hidden_at"] = _fmt_local(rec.get("ts"), tz_name)
            if mode == "silence":
                d["until"] = rec.get("until")
                d["until_text"] = _fmt_local(rec.get("until"), tz_name)
        return d

    hidden_rows = [row(it, rec) for it, rec in hid]
    # Hidden records whose condition is not active right now (still remembered).
    active_keys = {it.okey for it in items}
    inactive = []
    for k, rec in sorted(notif.CONTROL.hidden().items(), key=lambda kv: -float((kv[1] or {}).get("ts") or 0)):
        if k in active_keys:
            continue
        mode = rec.get("mode") or "dismiss"
        d = {"key": k, "level": int(rec.get("level") or 1), "item": rec.get("text") or k,
             "who": rec.get("who") or "", "when": "", "hidden": True, "overridden": True,
             "inactive": True, "mode": mode, "cleared": bool(rec.get("cleared")),
             "hidden_at": _fmt_local(rec.get("ts"), tz_name)}
        d["who_parts"] = _who_parts(d["who"])
        d.update(notif.category_info(notif.classify_fields(
            str(rec.get("text") or ""), str(rec.get("who") or ""), str(rec.get("source") or ""),
            str(rec.get("id") or k.split("|", 1)[0]))))
        if mode == "silence":
            d["until_text"] = _fmt_local(rec.get("until"), tz_name)
        inactive.append(d)
    return {
        "silenced": notif.CONTROL.silenced,
        "silenced_ts": notif.CONTROL.data.get("silenced_ts", 0),
        "silenced_by": notif.CONTROL.data.get("silenced_by", ""),
        "chime_available": False,
        "items": [row(it) for it in shown] + hidden_rows,
        "inactive_hidden": inactive,
        "silence_hours": notif.SILENCE_S // 3600,
        "clear_grace_s": notif.CLEAR_GRACE_S,
        "inbox_present": notif.INBOX_PATH.is_file(),
        "ha_silence_entity": notif.HA_SILENCE_ENTITY,
        "ha_silence_available": bool(getattr(notif.HA_SYNC, "ha_available", False)),
        "confirm_window_s": notif.CONFIRM_WINDOW_S,
        "categories": notif.categories_table(),
    }


def _workout_state(server) -> dict:
    from . import rowing
    st = rowing.get_workout_state()
    cid = rowing.ROW_CLIENTS[0]
    pages = rot.current_pages(cid)
    configured = any(
        isinstance(p, dict) and p.get("id") == rowing.ROW_PAGE_ID
        and p.get("enabled", True) and p.get("rotate", False)
        for p in pages
    )
    auto_on = rowing.auto_preview_active(cid, server.cal, server.config.tz_name)
    sess = server.clients.get(cid)
    connected = bool(sess and not sess.ws.closed)
    st.update({
        "client_id": cid,
        "row_in_rotation": bool(st["active"] or auto_on or configured),
        "configured_in_rotation": configured,
        "auto_preview_active": auto_on,
        "connected": connected,
        "started_text": _fmt_local(st["started_at"], server.config.tz_name),
        "expires_text": _fmt_local(st["expires_at"], server.config.tz_name),
    })
    return st


def workout_get_handler(server):
    async def _get(request: web.Request) -> web.Response:
        if not _ip_allowed(request) or not _host_allowed(request):
            return web.json_response({"error": "forbidden"}, status=403)
        return web.json_response(_workout_state(server))
    return _get


def workout_post_handler(server):
    async def _post(request: web.Request) -> web.Response:
        from . import rowing
        if not _ip_allowed(request) or not _host_allowed(request) or not _origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        if request.content_length and request.content_length > MAX_BODY:
            return web.json_response({"error": "request too large"}, status=413)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "body must be JSON"}, status=400)
        if not isinstance(body, dict) or not isinstance(body.get("active"), bool):
            return web.json_response({"error": "body must include boolean active"}, status=400)
        dur = body.get("duration_s", rowing.WORKOUT_DURATION_S)
        try:
            dur = int(dur)
        except (TypeError, ValueError):
            return web.json_response({"error": "duration_s must be an integer"}, status=400)
        try:
            rowing.set_workout_active(body["active"], duration_s=dur)
        except OSError as exc:
            log.error("Saving workout mode failed: %s", exc)
            return web.json_response({"error": "could not write workout mode file"}, status=500)
        pushed = await server.apply_workout_mode(body["active"])
        st = _workout_state(server)
        st["applied_to"] = pushed
        return web.json_response(st)
    return _post


def setup_configurator(app: web.Application, server) -> None:
    async def page(request: web.Request) -> web.Response:
        return web.Response(text=_HTML_PATH.read_text(encoding="utf-8"), content_type="text/html", charset="utf-8")

    async def redirect(request: web.Request) -> web.Response:
        raise web.HTTPFound("/configurator/")

    async def get_rotations(request: web.Request) -> web.Response:
        return web.json_response(_all_state(server))

    async def post_rotations(request: web.Request) -> web.Response:
        if request.content_length and request.content_length > MAX_BODY:
            return web.json_response({"error": "request too large"}, status=413)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "body must be JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "body must be a JSON object"}, status=400)
        screen = body.get("screen")
        if screen not in rot.SCREENS and screen not in rot.SCREENSAVER_SCREENS:
            return web.json_response({"error": f"unknown screen {screen!r}"}, status=400)
        try:
            if body.get("reset") is True:
                rot.reset_screen(screen)
            else:
                pages = rot.build_pages_from_rotation(screen, body.get("rotation"), rot.current_pages(screen))
                rot.save_screen(screen, pages)
        except rot.RotationError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            log.error("Saving rotations failed: %s", exc)
            return web.json_response({"error": "could not write settings file"}, status=500)
        pushed = await server.apply_rotations()
        out = _all_state(server)
        out["applied_to"] = pushed
        return web.json_response(out)

    async def get_notifications(request: web.Request) -> web.Response:
        try:
            return web.json_response(_notif_state(server))
        except Exception as exc:
            log.warning("Notifications state failed: %s", exc)
            return web.json_response({"error": "notifications unavailable"}, status=500)

    async def post_notifications(request: web.Request) -> web.Response:
        from . import notifications as notif
        if request.content_length and request.content_length > MAX_BODY:
            return web.json_response({"error": "request too large"}, status=413)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "body must be JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "body must be a JSON object"}, status=400)
        action = body.get("action")
        try:
            if action == "silence":
                notif.CONTROL.set_silenced(True, "configurator")
            elif action == "unsilence":
                notif.CONTROL.set_silenced(False, "configurator")
            elif action in ("item_silence", "item_dismiss"):
                key = str(body.get("key", ""))
                items = notif.collect(server.store, server.cal, server.trello, server.config.tz_name)
                target = next((it for it in items if it.okey == key), None)
                if target is None:
                    return web.json_response({"error": "no active notification with that key"}, status=400)
                if action == "item_silence":
                    notif.CONTROL.hide_item(target, "silence", "configurator")
                elif target.level == 3:
                    return web.json_response({"error": "level 3 warnings need the two-step dismiss confirmation"}, status=400)
                else:
                    notif.CONTROL.hide_item(target, "dismiss", "configurator")
            elif action in ("override_arm", "dismiss_arm"):
                key = str(body.get("key", ""))
                items = notif.collect(server.store, server.cal, server.trello, server.config.tz_name)
                target = next((it for it in items if it.okey == key and it.level == 3), None)
                if target is None:
                    return web.json_response({"error": "no active level 3 warning with that key"}, status=400)
                tok = notif.CONTROL.arm_override(key, "configurator", target.level, target)
                out = _notif_state(server)
                out["confirm_token"] = tok
                out["confirm_item"] = target.text
                return web.json_response(out)
            elif action in ("override_confirm", "dismiss_confirm"):
                if body.get("confirm") is not True:
                    return web.json_response({"error": "second confirmation required"}, status=400)
                okey = notif.CONTROL.confirm_override(str(body.get("token", "")), "configurator")
                if okey is None:
                    return web.json_response({"error": "confirmation expired or not started; start the dismiss again"}, status=400)
            elif action in ("override_restore", "item_restore"):
                notif.CONTROL.show_again(str(body.get("key", "")))
            else:
                return web.json_response({"error": f"unknown action {action!r}"}, status=400)
        except OSError as exc:
            log.error("Saving notifications control failed: %s", exc)
            return web.json_response({"error": "could not write control file"}, status=500)
        if action in ("silence", "unsilence") and getattr(server, "ha_silence", None) is not None:
            try:
                await server.ha_silence.sync_once()
            except Exception as exc:
                log.warning("HA silence sync after configurator change failed: %s", type(exc).__name__)
        await server.broadcast_updates()
        log.info("Notifications control: %s (configurator)", action)
        return web.json_response(_notif_state(server))

    async def get_party(request: web.Request) -> web.Response:
        from . import party_mode
        return web.json_response(party_mode.get_state())

    async def post_party(request: web.Request) -> web.Response:
        from . import party_mode
        if request.content_length and request.content_length > MAX_BODY:
            return web.json_response({"error": "request too large"}, status=413)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "body must be JSON"}, status=400)
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            return web.json_response({"error": "body must include boolean enabled"}, status=400)
        try:
            st = party_mode.set_enabled(body["enabled"])
        except OSError as exc:
            log.error("Saving party mode failed: %s", exc)
            return web.json_response({"error": "could not write party mode file"}, status=500)
        pushed = await server.apply_party_mode()
        st["applied_to"] = pushed
        return web.json_response(st)

    app.middlewares.append(configurator_guard)
    app.router.add_get("/configurator", redirect)
    app.router.add_get("/configurator/", page)
    app.router.add_get("/configurator/api/rotations", get_rotations)
    app.router.add_post("/configurator/api/rotations", post_rotations)
    app.router.add_get("/configurator/api/notifications", get_notifications)
    app.router.add_post("/configurator/api/notifications", post_notifications)
    app.router.add_get("/configurator/api/party", get_party)
    app.router.add_post("/configurator/api/party", post_party)
    app.router.add_get("/configurator/api/workout", workout_get_handler(server))
    app.router.add_post("/configurator/api/workout", workout_post_handler(server))
