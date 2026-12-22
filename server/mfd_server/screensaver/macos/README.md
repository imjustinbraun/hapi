# HAL 9000 screensaver for macOS

A native macOS screen saver that plays the HAL 9000 / USS Discovery pages rendered by
mfd-server. Version 1.1 draws everything itself with Core Graphics and loads the page
JSON and 24-bit PNGs with URLSession. It does not use WebKit: inside the sandboxed
legacyScreenSaver host on recent macOS, a WKWebView is not composited and the screen
stays black.

It is independent of the house displays' Party Mode switch.

## Install

On the Mac, in Terminal (replace HOST with the display server's name or address):

    curl -fsSL http://HOST:8765/hal/screensaver/install.sh -o /tmp/hal9000-install.sh
    bash /tmp/hal9000-install.sh --downstairs     # or: --office

The installer builds HAL9000.saver with the Xcode Command Line Tools (it offers to install
them if missing), writes this Mac's setup and the display server address into the bundle's
Info.plist (HAL9000DefaultSetup, HAL9000DefaultServer) before signing it ad hoc, copies it
to ~/Library/Screen Savers, and restarts the screen saver host. The server address defaults
to the host the installer was downloaded from, so --server is optional.

Then open System Settings > Screen Saver (on recent macOS: Wallpaper > Screen Saver) and
pick "HAL 9000". No Options changes are needed: the setup and server are built in.
Options can still override them (stored with ScreenSaverDefaults).

Uninstall: bash /tmp/hal9000-install.sh --uninstall

## Displays

Each display picks its carousel automatically:

| Display                                   | Carousel                                   |
|-------------------------------------------|--------------------------------------------|
| Ultrawide, aspect ratio 2.6 or wider      | Left + Right bays side by side             |
| Built-in MacBook display                  | Laptop                                     |
| Leftmost external display (2 or more)     | Left                                       |
| Other external displays                   | Right                                      |
| System Settings preview thumbnail         | Left (both bays if the preview is ultrawide) |

The six carousels (Office Mac left/right/laptop, Downstairs Mac left/right/laptop) are
edited in the mfd-server web configurator under "Mac Screensavers" and are re-read every
30 seconds.

## Animation

Same compositor as the HAL web app and the Pi client: the background PNG, then the
foreground PNG printed through the reveal rectangles in page.json (instant,
left-to-right or top-to-bottom), then randomized annunciator plate flicker from the
blink rectangles. Pages change after their dwell time, with a short clear to the
background between pages. The 1920x1080 page is aspect-fit, so 16:9 and 32:9 displays
are full-bleed and 16:10 laptop displays are letterboxed in black.

Camera pages show their rendered HAL frame (live camera video is not played by the
native renderer).

## Offline

Fetched JSON and PNGs are cached in the screen saver's caches folder. When the display
server cannot be reached, the cached pages keep playing and a small CACHED label is
shown. Before the first page arrives the screen shows "GAIA GARDENS · CONNECTING...";
if the server is unreachable and nothing is cached yet, it shows the server URL and the
error instead of a blank screen.

## Endpoints

- /hal/screensaver/?setup=office|downstairs&bay=auto|dual|left|right|laptop (browser preview)
- /hal/screensaver/config/{setup}
- /hal/screensaver/page/{client}/{page}.json
- /hal/screensaver/fg/{client}/{page}.png, /hal/screensaver/bg/{palette}.png (24-bit PNG)
- /hal/screensaver/install.sh, /hal/screensaver/bundle.tar.gz
