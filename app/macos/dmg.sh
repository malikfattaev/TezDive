#!/bin/bash
# Put the release build into a disk image with a link to Applications. Opens no windows.
#
#   app/macos/build.sh --release && app/macos/dmg.sh     # -> app/macos/build/release/Tandem-<version>.dmg
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
BUILD="$HERE/build/release"
APP="$BUILD/Tandem.app"
[ -x "$APP/Contents/Resources/python/bin/python3" ] || { echo "no release build: run app/macos/build.sh --release first"; exit 1; }
codesign --verify --deep --strict "$APP"
VERSION="$(plutil -extract CFBundleShortVersionString raw "$APP/Contents/Info.plist")"
DMG="$BUILD/Tandem-$VERSION.dmg"

FOLDER="$(mktemp -d "$BUILD/dmg.XXXXXX")"
MOUNT="$(mktemp -d "$BUILD/mount.XXXXXX")"
trap 'hdiutil detach -quiet "$MOUNT" 2>/dev/null || true; rm -rf "$FOLDER"; rmdir "$MOUNT" 2>/dev/null || true' EXIT
ditto "$APP" "$FOLDER/Tandem.app"
ln -s /Applications "$FOLDER/Applications"
rm -f "$DMG"
hdiutil create -quiet -volname Tandem -srcfolder "$FOLDER" -fs HFS+ -format ULFO "$DMG"

IDENTITY="$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: [^"]*\)".*/\1/p' | head -1)"
if [ -n "$IDENTITY" ]; then
  codesign --force --sign "$IDENTITY" --timestamp "$DMG" 2>/dev/null \
    || { codesign --force --sign "$IDENTITY" --timestamp=none "$DMG"; echo "WARNING: no time stamp (offline?)"; }
fi

# what a person who opens it gets
hdiutil attach -quiet -nobrowse -readonly -noautoopen -mountpoint "$MOUNT" "$DMG"
codesign --verify --deep --strict "$MOUNT/Tandem.app"
[ "$(readlink "$MOUNT/Applications")" = /Applications ]
echo "built: $DMG ($(du -h "$DMG" | cut -f1 | tr -d ' '))"
