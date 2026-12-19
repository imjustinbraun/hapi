from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CameraConfig:
    cam_id: str
    title: str
    rtsp_url: str
    src_w: int = 1280
    src_h: int = 720
    codec: str = "h264"


@dataclass(frozen=True)
class ServerConfig:
    bind_host: str = "0.0.0.0"
    bind_port: int = 8765
    ha_url: str = "http://homeassistant.local:8123"
    ha_token: str = ""
    client_tokens: dict[str, str] = field(default_factory=dict)
    tz_name: str = "America/Chicago"
    history_refresh_s: int = 300
    replay_path: str | None = None
    cameras: tuple[CameraConfig, ...] = ()
    calendar_ics_urls: tuple[str, ...] = ()
    trello_key: str = ""
    trello_token: str = ""
    trello_board_id: str = ""
    default_page: str = "d1"
    calendar_snapshot: str = "/var/lib/mfd-server/calendar.json"
    trello_snapshot: str = "/var/lib/mfd-server/trello.json"

    @classmethod
    def from_env(cls, replay_path: str | None = None) -> "ServerConfig":
        raw_tokens = os.environ.get("MFD_CLIENT_TOKENS", "").strip()
        tokens: dict[str, str] = {}
        if raw_tokens:
            for item in raw_tokens.split(","):
                item = item.strip()
                if not item or ":" not in item:
                    continue
                cid, tok = item.split(":", 1)
                cid, tok = cid.strip(), tok.strip()
                if cid and tok:
                    tokens[cid] = tok

        # Parse MFD_CAMERAS: semicolon-separated "id|title|rtsp_url[|codec]" entries (never logged)
        cameras: list[CameraConfig] = []
        raw_cams = os.environ.get("MFD_CAMERAS", "").strip()
        if raw_cams:
            for entry in raw_cams.split(";"):
                entry = entry.strip()
                if not entry:
                    continue
                # Optional 4th field: codec (h264 default, or hevc). Never logged.
                parts = entry.split("|", 3)
                if len(parts) >= 3 and parts[0].strip() and parts[2].strip():
                    codec = parts[3].strip().lower() if len(parts) == 4 and parts[3].strip() else "h264"
                    cameras.append(CameraConfig(
                        cam_id=parts[0].strip(),
                        title=parts[1].strip() or parts[0].strip().upper(),
                        rtsp_url=parts[2].strip(),
                        codec=codec if codec in ("h264", "hevc", "h265") else "h264",
                    ))

        raw_ics = os.environ.get("MFD_CALENDAR_ICS_URLS", "").strip()
        ics_urls = tuple(u.strip() for u in raw_ics.split(",") if u.strip()) if raw_ics else ()

        return cls(
            bind_host=os.environ.get("MFD_BIND_HOST", "0.0.0.0"),
            bind_port=int(os.environ.get("MFD_BIND_PORT", "8765")),
            ha_url=os.environ.get("MFD_HA_URL", "http://homeassistant.local:8123").rstrip("/"),
            ha_token=os.environ.get("MFD_HA_TOKEN", "").strip(),
            client_tokens=tokens,
            tz_name=os.environ.get("MFD_TZ", "America/Chicago"),
            history_refresh_s=int(os.environ.get("MFD_HISTORY_REFRESH_S", "300")),
            replay_path=replay_path,
            cameras=tuple(cameras),
            calendar_ics_urls=ics_urls,
            trello_key=os.environ.get("MFD_TRELLO_KEY", "").strip(),
            trello_token=os.environ.get("MFD_TRELLO_TOKEN", "").strip(),
            trello_board_id=os.environ.get("MFD_TRELLO_BOARD_ID", "").strip(),
            default_page=os.environ.get("MFD_DEFAULT_PAGE", "d1").strip() or "d1",
            calendar_snapshot=os.environ.get("MFD_CALENDAR_SNAPSHOT", "/var/lib/mfd-server/calendar.json").strip(),
            trello_snapshot=os.environ.get("MFD_TRELLO_SNAPSHOT", "/var/lib/mfd-server/trello.json").strip(),
        )
