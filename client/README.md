# mfd-client

Zero-dependency pure-C99 MFD client and drawing libraries for Raspberry Pi (Buildroot aarch64).

## Modules

- `mfd_fb`: Double-buffered RGB565LE Linux framebuffer (`/dev/fb0`) + software PPM backend for headless testing and screenshots. Primitives: lines, rectangles, dashed lines, filled triangles, MFD color palette.
- `mfd_font`: Pre-rasterized 1-bit monospace bitmap font baked at all 6 spec sizes (28, 32, 40, 56, 88, 120 px) with UTF-8 support (`° μ ³ ² ± · — …`). Zero runtime font library dependencies.
- `mfd_json`: Lightweight JSON parser and object merger (for protocol `patch` ops).
- `mfd_ws`: Pure-C RFC 6455 WebSocket client over POSIX TCP sockets with automatic Ping/Pong and reconnect backoff.
- `mfd_render`: Protocol v1 widget painter on the 48x27 grid (`header`, `footer`, `annunciator`, `value`, `bar`, `sparkline`, `table`, `label`, `frame`, `divider`, `banner`) with stale detection.

## Build

```sh
make native   # x86_64 native binary + PPM test harness
make test     # Run PPM render test
make aarch64  # Cross-compile for Buildroot aarch64 Pi
```
