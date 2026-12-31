#!/bin/bash
# Build "Amp Console.app" for the kind of Mac this runs on (Apple silicon or Intel).
# Usage: ./build-mac.sh [python] [output folder]
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
python="${1:-python3}"
out="${2:-$here/dist}"
arch="$("$python" -c 'import platform; print(platform.machine())')"
name="Amp Console"
zip="$out/amp-console-mac-$arch.zip"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

"$python" "$here/third_party_licences.py" "$work/THIRD-PARTY-LICENCES.txt"
assets=(--add-data "$work/THIRD-PARTY-LICENCES.txt:.")
for asset in index.html app.js device.js measure.js phone.js phone-mic.html dsp-graphs.js style.css amp-console.ico; do
    assets+=(--add-data "$here/$asset:.")
done
"$python" -m PyInstaller --onedir --windowed --noconfirm --name "$name" \
    --icon "$here/amp-console.ico" --osx-bundle-identifier com.startwebcast.ampconsole \
    --distpath "$work/dist" --workpath "$work/build" --specpath "$work" \
    --hidden-import webview.platforms.cocoa "${assets[@]}" "$here/desktop_app.py"

app="$work/dist/$name.app"
plist="$app/Contents/Info.plist"
# macOS shows these sentences when it asks for permission. Without the first, it closes the app.
plutil -replace NSMicrophoneUsageDescription -string \
    "Amp Console records the measurement microphone during a sweep, and the input you choose for test music." "$plist"
plutil -replace NSLocalNetworkUsageDescription -string \
    "Amp Console finds, tunes and monitors amplifiers on your network." "$plist"
plutil -replace CFBundleShortVersionString -string "$(date +%Y.%-m.%-d)" "$plist"
# NumPy's builds for recent Macs need macOS 14.
plutil -replace LSMinimumSystemVersion -string 14.0 "$plist"
plutil -replace LSApplicationCategoryType -string "public.app-category.music" "$plist"
# Editing Info.plist breaks PyInstaller's signature, so sign again. "-" is a local signature
# with no Apple account. Set CODESIGN_IDENTITY to a Developer ID to sign for other Macs.
codesign --force --deep --sign "${CODESIGN_IDENTITY:--}" "$app"
codesign --verify --deep --strict "$app"

# The newest build is always in the output folder. The one it replaces moves to archive.
mkdir -p "$out"
if [ -e "$zip" ]; then
    mkdir -p "$out/archive"
    mv "$zip" "$out/archive/amp-console-mac-$arch-$(date -r "$zip" +%Y%m%d-%H%M%S).zip"
fi
ditto -c -k --keepParent "$app" "$zip"
echo "Built $zip"
