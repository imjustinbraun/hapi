# HAL 9000 screensaver for macOS

A native macOS screen saver (Swift ScreenSaverView + WKWebView) that plays the HAL 9000 /
USS Discovery pages rendered by mfd-server. It is independent of the house displays'
Party Mode switch.

## Install

On the Mac, in Terminal (replace HOST with the display server's name or address):

    curl -fsSL http://HOST:8765/hal/screensaver/install.sh -o /tmp/hal9000-install.sh
    bash /tmp/hal9000-install.sh --office        # or: --downstairs

The installer builds HAL9000.saver with the Xcode Command Line Tools (it offers to install
them if missing), signs it ad hoc, copies it to ~/Library/Screen Savers, stores the setup
and server address, and restarts the screen saver host. Then open System Settings >
Screen Saver (on recent macOS: Wallpaper > Screen Saver), pick "HAL 9000", and use Options
to change the setup or server address.

Uninstall: bash /tmp/hal9000-install.sh --uninstall

## Displays

Each display picks its carousel automatically:

| Display                                   | Carousel                                   |
|-------------------------------------------|--------------------------------------------|
| Ultrawide, aspect ratio 2.6 or wider      | Left + Right bays side by side (bay=dual)  |
| Built-in MacBook display                  | Laptop                                     |
| Leftmost external display (2 or more)     | Left                                       |
| Other external displays                   | Right                                      |

The six carousels (Office Mac left/right/laptop, Downstairs Mac left/right/laptop) are
edited in the mfd-server web configurator under "Mac Screensavers".

## Endpoints

- /hal/screensaver/?setup=office|downstairs&bay=auto|dual|left|right|laptop
- /hal/screensaver/config/{setup}
- /hal/screensaver/page/{client}/{page}.json
- /hal/screensaver/fg/{client}/{page}.png, /hal/screensaver/bg/{palette}.png (24-bit PNG)
- /hal/screensaver/cam/c1.mp4, /hal/screensaver/cam/c2.mp4 (live camera, if a camera view is in a carousel)
- /hal/screensaver/install.sh, /hal/screensaver/bundle.tar.gz

The web app caches the latest pages in IndexedDB, so the bundled copy inside the .saver
keeps playing the last pages when the display server cannot be reached.

If the Command Line Tools cannot be installed, a third-party web-view screen saver such as
WebViewScreenSaver can load the /hal/screensaver/ URL instead, but it cannot tell displays
apart, so add &bay=... to the URL for each screen.
