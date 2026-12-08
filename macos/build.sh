#!/bin/zsh
# Builds ClassVision.app and installs it in /Applications (or ~/Applications).
#   ./macos/build.sh
# The app runs the server from this project folder, so rebuild it if you move the folder.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(cd .. && pwd)"
APP=build/ClassVision.app

rm -rf build
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "1/4 compiling"
swiftc -O -swift-version 5 -target arm64-apple-macos14.0 -o "$APP/Contents/MacOS/ClassVision" main.swift CameraBridge.swift

echo "2/4 icon"
"$ROOT/.venv/bin/python" make_icon.py build/AppIcon.iconset
iconutil -c icns build/AppIcon.iconset -o "$APP/Contents/Resources/AppIcon.icns"

echo "3/4 Info.plist and signature (project folder: $ROOT)"
sed "s#__PROJECT_DIR__#$ROOT#" Info.plist > "$APP/Contents/Info.plist"
plutil -lint "$APP/Contents/Info.plist"
codesign --force --sign - "$APP"

echo "4/4 installing"
DEST=/Applications
[ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
rm -rf "${DEST:?}/ClassVision.app"
cp -R "$APP" "$DEST/"
touch "$DEST/ClassVision.app"  # refresh the icon in Finder and Launchpad
echo "Installed $DEST/ClassVision.app"
