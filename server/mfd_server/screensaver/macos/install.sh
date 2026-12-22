#!/bin/bash
# HAL 9000 screensaver installer for macOS (Apple Silicon or Intel).
#
# Builds HAL9000.saver from the included Swift source with the Xcode Command Line
# Tools, writes the Mac setup and display server address into the bundle,
# signs it ad hoc, installs it to ~/Library/Screen Savers, and restarts the screen saver host so it shows
# up in System Settings > Screen Saver.
#
# Usage:
#   ./install.sh --office                 Office Mac (7680x2160 ultrawide + laptop display)
#   ./install.sh --downstairs             Downstairs Mac (2 x 4K + laptop display)
#   ./install.sh --office --server http://HOST:8765
#   ./install.sh --uninstall
set -euo pipefail

SETUP=""
SERVER="__MFD_SERVER_URL__"
UNINSTALL=0
HERE="$(cd "$(dirname "$0")" && pwd)"

while [ $# -gt 0 ]; do
  case "$1" in
    --office) SETUP="office" ;;
    --downstairs) SETUP="downstairs" ;;
    --server) SERVER="$2"; shift ;;
    --server=*) SERVER="${1#--server=}" ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

DEST="$HOME/Library/Screen Savers/HAL9000.saver"
DOMAIN="com.gaiagardens.screensaver.hal9000"

refresh_hosts() {
  killall legacyScreenSaver WallpaperAgent >/dev/null 2>&1 || true
}

if [ "$UNINSTALL" = 1 ]; then
  rm -rf "$DEST"
  defaults delete "$DOMAIN" >/dev/null 2>&1 || true
  refresh_hosts
  echo "HAL 9000 screensaver removed."
  exit 0
fi

if [ "$(uname -s)" != "Darwin" ]; then
  echo "This installer only runs on macOS." >&2
  exit 1
fi

case "$SERVER" in
  "__MFD_""SERVER_URL__"|"")
    echo "Display server address is not set. Re-run with:  --server http://HOST:8765" >&2
    exit 2
    ;;
esac
SERVER="${SERVER%/}"

if [ -z "$SETUP" ]; then
  echo "Which Mac is this?"
  echo "  1) Office Mac      (7680x2160 ultrawide + laptop display)"
  echo "  2) Downstairs Mac  (2 x 4K displays + laptop display)"
  printf "Choose 1 or 2: "
  read -r ans || ans=""
  case "$ans" in
    1) SETUP="office" ;;
    2) SETUP="downstairs" ;;
    *) echo "Please re-run with --office or --downstairs." >&2; exit 2 ;;
  esac
fi

if ! xcrun --find swiftc >/dev/null 2>&1; then
  echo "The Xcode Command Line Tools are needed to build the screensaver."
  echo "A macOS dialog should now offer to install them. When it finishes, run this installer again."
  xcode-select --install >/dev/null 2>&1 || true
  exit 1
fi

SRC="$HERE"
if [ ! -f "$SRC/HAL9000View.swift" ]; then
  TMP="$(mktemp -d)"
  echo "Downloading screensaver source from $SERVER ..."
  curl -fsSL "$SERVER/hal/screensaver/bundle.tar.gz" | tar -xz -C "$TMP"
  SRC="$TMP/HAL9000ScreenSaver"
fi

BUILD="$(mktemp -d)"
APP="$BUILD/HAL9000.saver"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$SRC/Info.plist" "$APP/Contents/Info.plist"
cp "$SRC/screensaver.html" "$APP/Contents/Resources/screensaver.html"

ARCH="$(uname -m)"
echo "Building HAL9000.saver for $ARCH ..."
xcrun swiftc -O -swift-version 5 -module-name HAL9000 \
  -target "${ARCH}-apple-macos12.0" \
  -emit-library -Xlinker -bundle \
  -framework ScreenSaver -framework AppKit -framework CoreGraphics -framework ImageIO \
  -o "$APP/Contents/MacOS/HAL9000" \
  "$SRC/HAL9000View.swift"

# Bake this Mac's setup and the display server address into the bundle itself.
# The sandboxed screen saver host on recent macOS does not see defaults written by
# "defaults write" from Terminal, but it always reads its own Info.plist.
# Options in System Settings can still override these through ScreenSaverDefaults.
PB=/usr/libexec/PlistBuddy
set_plist() {
  "$PB" -c "Set :$1 \"$2\"" "$APP/Contents/Info.plist" >/dev/null 2>&1 || \
    "$PB" -c "Add :$1 string \"$2\"" "$APP/Contents/Info.plist" >/dev/null
}
set_plist HAL9000DefaultSetup "$SETUP"
set_plist HAL9000DefaultServer "$SERVER"
"$PB" -c "Set :CFBundleShortVersionString 1.1.2" "$APP/Contents/Info.plist" >/dev/null 2>&1 || true
xattr -cr "$APP" >/dev/null 2>&1 || true

codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true
xattr -dr com.apple.quarantine "$APP" >/dev/null 2>&1 || true

mkdir -p "$HOME/Library/Screen Savers"
rm -rf "$DEST"
cp -R "$APP" "$DEST"

# Best effort only; the authoritative defaults are in the bundle's Info.plist.
defaults write "$DOMAIN" setup -string "$SETUP" >/dev/null 2>&1 || true
defaults write "$DOMAIN" serverURL -string "$SERVER" >/dev/null 2>&1 || true
BAKED_SETUP="$("$PB" -c "Print :HAL9000DefaultSetup" "$DEST/Contents/Info.plist" 2>/dev/null || echo "?")"
BAKED_SERVER="$("$PB" -c "Print :HAL9000DefaultServer" "$DEST/Contents/Info.plist" 2>/dev/null || echo "?")"
refresh_hosts
rm -rf "$BUILD"

echo
echo "Installed: $DEST"
echo "Setup: $BAKED_SETUP    Display server: $BAKED_SERVER    (built into the screensaver)"
echo
echo "Next: open System Settings > Screen Saver (or Wallpaper > Screen Saver),"
echo "choose \"HAL 9000\". The setup and server address above are already built in."
echo "Options is only needed if you want to change them."
echo "Each display picks its carousel automatically: ultrawide = two bays side by side,"
echo "left/right external displays = Left/Right carousels, laptop display = Laptop carousel."
