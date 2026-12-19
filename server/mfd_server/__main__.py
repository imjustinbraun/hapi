from __future__ import annotations

import argparse
import logging
import sys

from aiohttp import web

from .config import ServerConfig
from .server import MFDServer


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="MFD display aggregation server")
    parser.add_argument("--replay", default=None, help="Path to JSON/JSONL of HA states for offline testing")
    parser.add_argument("--host", default=None, help="Override bind host")
    parser.add_argument("--port", type=int, default=None, help="Override bind port")
    parser.add_argument("--log-level", default="INFO", help="Logging level")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )

    cfg = ServerConfig.from_env(replay_path=args.replay)
    if args.host:
        cfg = ServerConfig(**{**cfg.__dict__, "bind_host": args.host})
    if args.port:
        cfg = ServerConfig(**{**cfg.__dict__, "bind_port": args.port})

    if not cfg.replay_path and not cfg.ha_token:
        logging.getLogger("mfd").error("MFD_HA_TOKEN (or HA_TOKEN) is required unless --replay is set")
        sys.exit(2)

    srv = MFDServer(cfg)
    app = srv.build_app()
    web.run_app(app, host=cfg.bind_host, port=cfg.bind_port, print=None)


if __name__ == "__main__":
    main()
