#!/bin/bash
# Build TezDive.app: a menu-bar app that owns the permissions and the shortcut, and runs the
# TezDive core.
#
#   app/macos/build.sh                # for development: runs the core from this project's .venv;
#                                     # builds and installs to /Applications/TezDive.app
#   APP=~/Applications/TezDive.app app/macos/build.sh
#   app/macos/build.sh --no-install   # the same, left in app/macos/build/TezDive.app
#   app/macos/build.sh --release      # for other Macs: Python and TezDive are inside the app, which
#                                     # is left in app/macos/build/release/TezDive.app (not installed)
#
# Signed with your "Developer ID Application" or "Apple Development" certificate when there is one, so
# macOS keeps the permissions across rebuilds; otherwise ad-hoc signed (permissions must be granted again after
# each rebuild). A release is also signed for notarization: hardened runtime and time stamp.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/../.." && pwd)"
APP="${APP:-/Applications/TezDive.app}"
BUNDLE_ID="${TEZDIVE_BUNDLE_ID:-app.tezdive.TezDive}"
BUILD="$HERE/build"
MIN_MACOS=14.0
RELEASE=0
INSTALL=1
for arg in "$@"; do
  case "$arg" in
    --release) RELEASE=1; INSTALL=0; BUILD="$HERE/build/release" ;;
    --no-install) INSTALL=0 ;;
    *) echo "usage: build.sh [--release | --no-install]"; exit 2 ;;
  esac
done

if [ $RELEASE = 0 ]; then
  [ -x "$PROJECT/.venv/bin/tezdive" ] || { echo "no $PROJECT/.venv/bin/tezdive: install the project first (see README)"; exit 1; }
fi

mkdir -p "$BUILD"
# Without a target, swiftc builds for the macOS of this Mac only.
ARCH="$([ $RELEASE = 1 ] && echo arm64 || uname -m)"  # the bundled Python is Apple silicon only
SWIFT=(swiftc -O -swift-version 5 -target "$ARCH-apple-macos$MIN_MACOS" -file-prefix-map "$PROJECT=.")
"${SWIFT[@]}" -o "$BUILD/TezDive" "$HERE"/Sources/*.swift \
  -framework AppKit -framework AVFoundation -framework Carbon -framework ApplicationServices -framework Security
"${SWIFT[@]}" -o "$BUILD/tezdive-mic" "$HERE"/Mic/main.swift -framework AVFoundation
HELPERS=(tezdive-mic)
if [ -f "$HERE/Speech/main.swift" ]; then  # Apple's own speech recognition
  "${SWIFT[@]}" -o "$BUILD/tezdive-ear" "$HERE"/Speech/*.swift -framework AVFoundation -framework Speech
  HELPERS+=(tezdive-ear)
fi

STAGE="$BUILD/TezDive.app"
rm -rf "$STAGE"
mkdir -p "$STAGE/Contents/MacOS" "$STAGE/Contents/Resources"
for exe in TezDive "${HELPERS[@]}"; do cp "$BUILD/$exe" "$STAGE/Contents/MacOS/$exe"; done
[ ! -d "$HERE/Resources" ] || cp -R "$HERE/Resources/." "$STAGE/Contents/Resources/"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$PROJECT/pyproject.toml" | head -1)"
EXTRA=""
if [ $RELEASE = 0 ]; then EXTRA="<key>TezDiveProjectDir</key><string>$PROJECT</string>"; fi
if [ -f "$STAGE/Contents/Resources/AppIcon.icns" ]; then
  EXTRA="$EXTRA<key>CFBundleIconFile</key><string>AppIcon</string>"
fi
cat > "$STAGE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>TezDive</string>
  <key>CFBundleDisplayName</key><string>TezDive</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleExecutable</key><string>TezDive</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>${TEZDIVE_BUILD_NUMBER:-1}</string>
  <key>LSMinimumSystemVersion</key><string>$MIN_MACOS</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>TezDive слушает, что тебе нужно сделать, пока он включён.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>TezDive превращает твою речь в текст прямо на этом Маке.</string>
  $EXTRA
</dict>
</plist>
PLIST
plutil -lint -s "$STAGE/Contents/Info.plist"
[ $RELEASE = 0 ] || "$HERE/bundle-python.sh" "$STAGE/Contents/Resources/python"

KIND="Developer ID Application"
IDENTITY="$(security find-identity -v -p codesigning | sed -n "s/.*\"\($KIND: [^\"]*\)\".*/\1/p" | head -1)"
if [ $RELEASE = 0 ] && [ -z "$IDENTITY" ]; then  # good enough for this Mac, and keeps the permissions too
  KIND="Apple Development"
  IDENTITY="$(security find-identity -v -p codesigning | sed -n "s/.*\"\($KIND: [^\"]*\)\".*/\1/p" | head -1)"
fi
SIGN=(codesign --force --sign "${IDENTITY:--}")
ENTITLED=()
if [ $RELEASE = 1 ] && [ -n "$IDENTITY" ]; then
  # Apple's time stamp is needed for notarization; without a network the build still works
  if "${SIGN[@]}" --timestamp "$BUILD/tezdive-mic" 2>/dev/null; then SIGN+=(--timestamp)
  else SIGN+=(--timestamp=none); echo "WARNING: no time stamp (offline?): this build cannot be notarized"; fi
  SIGN+=(--options runtime)
  ENTITLED=(--entitlements "$HERE/Entitlements/microphone.entitlements")
fi
# From the inside out: each signature covers what is already signed below it.
if [ $RELEASE = 1 ]; then
  PY="$STAGE/Contents/Resources/python"
  find "$PY" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 | xargs -0 "${SIGN[@]}" 2> "$BUILD/codesign.log" \
    || { cat "$BUILD/codesign.log"; exit 1; }
  "${SIGN[@]}" ${ENTITLED[@]+"${ENTITLED[@]}"} --identifier "$BUNDLE_ID.core" "$PY/bin/python3.12"
fi
for exe in "${HELPERS[@]}"; do
  "${SIGN[@]}" ${ENTITLED[@]+"${ENTITLED[@]}"} --identifier "$BUNDLE_ID.${exe#tezdive-}" "$STAGE/Contents/MacOS/$exe"
done
"${SIGN[@]}" ${ENTITLED[@]+"${ENTITLED[@]}"} --identifier "$BUNDLE_ID" "$STAGE"
codesign --verify --deep --strict "$STAGE"
if [ -n "$IDENTITY" ]; then echo "signed with: $KIND"; else echo "ad-hoc signed (no certificate found)"; fi

if [ $INSTALL = 0 ]; then echo "built: $STAGE ($(du -sh "$STAGE" | cut -f1 | tr -d ' '))"; exit 0; fi
if pgrep -xq TezDive; then osascript -e 'tell application id "'"$BUNDLE_ID"'" to quit' >/dev/null 2>&1 || pkill -x TezDive || true; sleep 1; fi
rm -rf "$APP"
cp -R "$STAGE" "$APP"
echo "installed: $APP"
