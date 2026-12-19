# hapi

This is a vibe coded project for getting home assistant dashboards and RSTP video streams to run on legacy hardware.

hapi draws Home Assistant dashboards, calendars, task lists, and UniFi Protect camera video on small computers that struggle with a browser. The first target is a Raspberry Pi 3 with 1 GB of RAM, driving a TV over HDMI. A browser kiosk on that hardware runs out of memory and freezes. hapi replaces it with a small painter and a server that does the thinking.

## Pieces

- `server/` is a long-running service on the local network. It reads Home Assistant, a calendar, and a task board, turns them into ready-to-draw pages, and pushes those pages to each display over a websocket. Formatting, colors, thresholds, and layout are decided here.
- `client/` is a small program on each Pi. It draws lines, text, and flat rectangles straight to the screen, with no browser and no desktop. It hardware-decodes camera video from UniFi Protect and places that video beside the drawn page.

The display is meant to look like an aircraft multi-function display: black background, monospace text, a few flat colors, and live video only where video is the point.

## Status

Early. A Raspberry Pi 3 can already hardware-decode a 1280x720 H.264 stream pulled directly from UniFi Protect and show it live on the attached display. The server and the client libraries are being written now.

## Layout

| Path | Purpose |
|---|---|
| `server/` | Aggregator and websocket server |
| `client/` | Pi painter and video decode |
| `docs/ARCHITECTURE.md` | How the pieces fit, and the message protocol |
| `docs/SECURITY.md` | What must never be committed, and what the system is allowed to do |

## License

MIT. See `LICENSE`.
