from __future__ import annotations

import os
from dataclasses import dataclass, field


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
        return cls(
            bind_host=os.environ.get("MFD_BIND_HOST", "0.0.0.0"),
            bind_port=int(os.environ.get("MFD_BIND_PORT", "8765")),
            ha_url=os.environ.get("MFD_HA_URL", os.environ.get("HA_URL", "http://homeassistant.local:8123")).rstrip("/"),
            ha_token=os.environ.get("MFD_HA_TOKEN", os.environ.get("HA_TOKEN", "")),
            client_tokens=tokens,
            tz_name=os.environ.get("MFD_TZ", "America/Chicago"),
            history_refresh_s=int(os.environ.get("MFD_HISTORY_REFRESH_S", "300")),
            replay_path=replay_path,
        )
