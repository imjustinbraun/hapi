# mfd-server

Read-only Home Assistant aggregation server for MFD (Multi-Function Display) Pi clients.

Implements protocol v1 from `HANDOFF.md` section 9:
- Connects read-only to Home Assistant via WebSocket (`get_states`, `subscribe_events`) and REST 24-hour history (`/api/history/period/...`). Never calls any HA service.
- Builds ready-to-paint page JSON payloads (`a1` Ale's Office Comfort, `h1` House Status) on the 48x27 grid.
- Serves authenticated WebSocket clients at `/ws` with coalesced `patch` diffs, `ping`/`pong`, `time` sync, and `resync`.
- Debug HTTP endpoints: `GET /healthz`, `GET /state`, `GET /clients`, `GET /pages/<client>/<page>`, `GET /render/<page>.txt`.
- Offline `--replay <file.jsonl>` mode for testing without Home Assistant.

## Configuration

All secrets are loaded from environment variables (see `config.example.yaml`). Never commit tokens or camera stream aliases.
