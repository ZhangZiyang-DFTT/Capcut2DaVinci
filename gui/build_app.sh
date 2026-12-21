#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_SRC="$SCRIPT_DIR/Capcut2DaVinciApp/Sources"
APP_OUT="$ROOT_DIR/build/Capcut2DaVinci.app"
CONTENTS="$APP_OUT/Contents"

rm -rf "$APP_OUT"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources/src"

echo "1. Generating AppIcon.icns..."
ICONSET_DIR="$ROOT_DIR/build/AppIcon.iconset"
rm -rf "$ICONSET_DIR"
swift "$SCRIPT_DIR/make_icon.swift" "$ICONSET_DIR"
iconutil -c icns "$ICONSET_DIR" -o "$CONTENTS/Resources/AppIcon.icns"
rm -rf "$ICONSET_DIR"

echo "2. Compiling Capcut2DaVinci SwiftUI binary..."
swiftc -parse-as-library -O \
  -target arm64-apple-macosx14.0 \
  "$APP_SRC/Models.swift" \
  "$APP_SRC/ConverterService.swift" \
  "$APP_SRC/AppViewModel.swift" \
  "$APP_SRC/TimelinePreviewView.swift" \
  "$APP_SRC/RelinkView.swift" \
  "$APP_SRC/ContentView.swift" \
  "$APP_SRC/App.swift" \
  -o "$CONTENTS/MacOS/Capcut2DaVinci"

echo "3. Bundling Info.plist and Python engine..."
cat > "$CONTENTS/Info.plist" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_CN</string>
    <key>CFBundleDisplayName</key>
    <string>Capcut2DaVinci</string>
    <key>CFBundleExecutable</key>
    <string>Capcut2DaVinci</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>com.capcut2davinci.app</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>Capcut2DaVinci</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>0.3.1</string>
    <key>CFBundleVersion</key>
    <string>4</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
EOF

cp -R "$ROOT_DIR/src/capcut2davinci" "$CONTENTS/Resources/src/"
AAF2_DIR="$(python3 -c 'import aaf2, pathlib; print(pathlib.Path(aaf2.__file__).parent)')"
cp -R "$AAF2_DIR" "$CONTENTS/Resources/src/aaf2"
find "$CONTENTS/Resources/src" -name "__pycache__" -type d -exec rm -rf {} +

if [[ -x "$ROOT_DIR/tools/jydecrypt/bin/jydecrypt" ]]; then
  mkdir -p "$CONTENTS/Resources/tools/jydecrypt/bin"
  cp "$ROOT_DIR/tools/jydecrypt/bin/jydecrypt" "$CONTENTS/Resources/tools/jydecrypt/bin/jydecrypt"
  chmod +x "$CONTENTS/Resources/tools/jydecrypt/bin/jydecrypt"
fi

codesign --force --deep --sign - "$APP_OUT"
echo "Built macOS app bundle: $APP_OUT"
