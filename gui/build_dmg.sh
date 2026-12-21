#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_BUNDLE="$ROOT_DIR/build/Capcut2DaVinci.app"
DIST_DIR="$ROOT_DIR/dist"
VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP_BUNDLE/Contents/Info.plist" 2>/dev/null || echo '0.3.0')"
DMG_NAME="Capcut2DaVinci-${VERSION}.dmg"
DMG_OUT="$DIST_DIR/$DMG_NAME"
STAGE_DIR="$ROOT_DIR/build/dmg_stage"

if [[ ! -d "$APP_BUNDLE" ]]; then
  echo "App bundle not found, running build_app.sh first..."
  "$SCRIPT_DIR/build_app.sh"
fi

rm -rf "$STAGE_DIR" "$DMG_OUT"
mkdir -p "$STAGE_DIR" "$DIST_DIR"

echo "1. Staging Capcut2DaVinci.app and /Applications symlink..."
cp -R "$APP_BUNDLE" "$STAGE_DIR/Capcut2DaVinci.app"
ln -s /Applications "$STAGE_DIR/Applications"

echo "2. Building compressed DMG installer: $DMG_OUT"
hdiutil create \
  -volname "Capcut2DaVinci ${VERSION}" \
  -srcfolder "$STAGE_DIR" \
  -ov \
  -format UDZO \
  -imagekey zlib-level=9 \
  "$DMG_OUT"

rm -rf "$STAGE_DIR"

echo "3. Verifying DMG checksum..."
hdiutil verify "$DMG_OUT"
echo "DMG ready: $DMG_OUT"
ls -lh "$DMG_OUT"
