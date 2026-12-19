# Architecture

## Why this split

A Raspberry Pi 3 has 1 GB of RAM and a slow 2.4 GHz Wi-Fi radio. A browser showing a Home Assistant dashboard with many history graphs uses too much of that memory. hapi keeps the Pi as a painter.

The server holds the data sources and decides what a page looks like. The client draws exactly what it is told, caches the last good pages, and keeps rotating if the link drops.

## Data flow

1. The server subscribes to Home Assistant state. It does not call services and does not change anything.
2. The server polls the calendar and the task board on a timer, and keeps the last good copy if a poll fails.
3. The server builds pages as JSON: widgets with positions, text, colors, and values already formatted.
4. Each client opens one websocket, identifies itself, and receives a full page, then small patches.
5. Camera video does not pass through Home Assistant or through the server. The client opens the UniFi Protect RTSP stream itself and decodes it in hardware.

## Video

UniFi Protect offers more than one resolution per camera. On a Pi 3, the useful streams are 1280x720 and 640x360. A 3840x2160 stream is beyond what the Pi 3 hardware decoder can allocate memory for, and a failed decode can flood the console with allocation errors.

Protect publishes a secure RTSP URL and a plain RTSP URL. A minimal Pi image may have an ffmpeg built without TLS. In that case the plain RTSP port is the one that works. The secure URL fails with "protocol not found".

The hardware decoder produces planar YUV frames. Showing them means converting to the screen's pixel format. If the local ffmpeg was built without its scaler, that conversion has to be done by the client.

## Protocol

One websocket per client. JSON text frames of the form `{"v":1,"t":"<type>", ...}`.

Clients ignore unknown fields and unknown message types. The server rejects a client whose protocol major version it does not support.

Client to server:

| Type | Purpose |
|---|---|
| `hello` | Identify the client, its display size, and its capabilities |
| `status` | Periodic health: memory, page, video state |
| `resync` | Ask for a full page after a missed revision |
| `log` | Rare client log line |
| `pong` | Answer a server ping |

Server to client:

| Type | Purpose |
|---|---|
| `config` | Pages, dwell times, clock, and display limits |
| `page` | Replace one page |
| `patch` | Update widgets on a page |
| `series_append` | Add buckets to a sparkline |
| `alerts` | Replace the active alert set |
| `goto` | Show a page and pause rotation |
| `interrupt_start` | Start a camera takeover |
| `interrupt_end` | End a camera takeover |
| `time` | Resync the clock |
| `ping` | Liveness |
| `reload` | Restart the client |

Each page has a revision number. A patch must be exactly one revision ahead of the page the client has. If it is not, the client asks to resync and the server sends the full page.

Rotation is local to the client, so the display keeps changing pages when the server is unreachable. A short disconnect leaves the last page on screen and marks it stale.

## Display rules

- Read only. The displays do not switch devices or change setpoints.
- No browser, no image libraries, no gradients.
- The client should stay small in memory, boot straight into the display, and recover from a lost link or a reboot without someone logging in.
