#!/usr/bin/env bash
# Build ComfyBatch.app: a double-clickable macOS app for comfybatch.
#
#   ./make-app.sh          build ./ComfyBatch.app
#   ./make-app.sh --open   build it and open it
#
# The app runs this folder's copy of comfybatch.py. If you move the folder,
# run this script again. Drag ComfyBatch.app to /Applications to keep it.
set -euo pipefail
cd "$(dirname "$0")"
REPO="$(pwd)"
NAME="comfybatch"
DISPLAY="ComfyBatch"
BUNDLE="com.quanti.$NAME"
MODE="terminal"
APP="$REPO/$DISPLAY.app"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# Icon: assets/icon.png -> AppIcon.icns, with 1x and 2x sizes for Retina.
if [ -f "$REPO/assets/icon.png" ] && command -v iconutil >/dev/null 2>&1; then
  TMP="$(mktemp -d)"
  mkdir -p "$TMP/AppIcon.iconset"
  while IFS=: read -r px out; do
    sips -z "$px" "$px" "$REPO/assets/icon.png" \
      --out "$TMP/AppIcon.iconset/$out" >/dev/null 2>&1 || true
  done <<'SIZES'
16:icon_16x16.png
32:icon_16x16@2x.png
32:icon_32x32.png
64:icon_32x32@2x.png
128:icon_128x128.png
256:icon_128x128@2x.png
256:icon_256x256.png
512:icon_256x256@2x.png
512:icon_512x512.png
1024:icon_512x512@2x.png
SIZES
  iconutil -c icns "$TMP/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns" >/dev/null 2>&1 || true
  rm -rf "$TMP"
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$DISPLAY</string>
  <key>CFBundleDisplayName</key><string>$DISPLAY</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>$NAME</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSUIElement</key><false/>
</dict>
</plist>
PLIST

printf 'APPL????' > "$APP/Contents/PkgInfo"

# run.command is what Terminal opens. It always runs the tool in this folder.
cat > "$REPO/run.command" <<RUNNER
#!/bin/bash
cd "$REPO" || exit 1
exec /usr/bin/env python3 "$REPO/$NAME.py" "\$@"
RUNNER
chmod +x "$REPO/run.command"

if [ "$MODE" = "gui" ]; then
  cat > "$APP/Contents/MacOS/$NAME" <<LAUNCH
#!/bin/bash
cd "$REPO" || exit 1
exec /usr/bin/env python3 "$REPO/$NAME.py" --gui
LAUNCH
else
  cat > "$APP/Contents/MacOS/$NAME" <<LAUNCH
#!/bin/bash
open -a Terminal "$REPO/run.command"
LAUNCH
fi
chmod +x "$APP/Contents/MacOS/$NAME"

echo "built $APP"
echo "run it:  open \"$APP\""
echo "keep it: drag it to /Applications"
if [ "${1:-}" = "--open" ]; then
  open "$APP"
fi
