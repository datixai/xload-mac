#!/bin/sh
# Builds dist/Xload.app and dist/Xload-mac-<arch>.dmg (run on a Mac).
set -e
cd "$(dirname "$0")/.."
VERSION=$(python3 -c "import xload; print(xload.__version__)")
ARCH=$(uname -m)

# macOS icon set from the 256 px PNG
rm -rf build/xload.iconset && mkdir -p build/xload.iconset
for s in 16 32 64 128 256; do
  sips -z $s $s assets/xload.png --out build/xload.iconset/icon_${s}x${s}.png >/dev/null
  d=$((s * 2)); [ $d -le 256 ] && sips -z $d $d assets/xload.png --out build/xload.iconset/icon_${s}x${s}@2x.png >/dev/null
done
iconutil -c icns build/xload.iconset -o build/xload.icns

python3 -m PyInstaller --noconfirm --clean --windowed --onedir --name Xload \
  --icon build/xload.icns --osx-bundle-identifier ai.datix.xload \
  --add-data "assets:assets" --add-data "extension:extension" Xload.pyw

# version and copyright in the app's Info.plist
PL=dist/Xload.app/Contents/Info.plist
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$PL" || true
/usr/libexec/PlistBuddy -c "Add :NSHumanReadableCopyright string 'Developed by Datix AI (datixai.com)'" "$PL" || true

# disk image with a shortcut to Applications
rm -rf build/dmg && mkdir -p build/dmg
cp -R dist/Xload.app build/dmg/
ln -s /Applications build/dmg/Applications
hdiutil create -volname "Xload" -srcfolder build/dmg -ov -format UDZO "dist/Xload-mac-${ARCH}.dmg"
ls -la dist
