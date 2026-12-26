#!/bin/bash
# Buduje dist/Open-FM-App-macOS-<procesor>.dmg (wymaga: pip install -r requirements.txt)
set -euo pipefail
cd "$(dirname "$0")"

VERSION=$(sed -n 's/^#define AppVersion "\(.*\)"/\1/p' installer.iss | tr -d '\r')
NAME="Open FM App"
APP="dist/$NAME.app"
case "$(uname -m)" in arm64) ARCH=AppleSilicon ;; *) ARCH=Intel ;; esac
DMG="dist/Open-FM-App-macOS-$ARCH.dmg"

python3 make_icns.py
python3 -m PyInstaller --noconfirm --clean --windowed --name "$NAME" --icon openfm.icns \
  --osx-bundle-identifier io.github.adamki333.openfmapp \
  --add-data "openfm.ico:." --exclude-module tkinter openfm_gui.py

PLIST="$APP/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PLIST"
plutil -replace CFBundleVersion -string "$VERSION" "$PLIST"
plutil -replace LSMinimumSystemVersion -string "14.4" "$PLIST"  # tyle wymaga Qt z PySide6
# podpis „ad hoc” (bez certyfikatu) – po zmianie Info.plist trzeba podpisać od nowa
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
# hdiutil na runnerach CI bywa chwilowo „zajęty” – ponów kilka razy
for i in 1 2 3 4 5; do
  hdiutil create -volname "$NAME" -srcfolder "$STAGE" -ov -format UDZO "$DMG" && break
  [ "$i" = 5 ] && exit 1
  sleep 5
done
echo "Gotowe: $DMG"
