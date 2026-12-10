#!/bin/bash
# Build a versioned, ad-hoc signed ZIP. Run with a Python environment containing
# requirements.txt and PyInstaller. Set PYTHON and OUTPUT_DIR to override defaults.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
version=${1:-0.1.0}
if [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    printf 'Expected a version such as 0.1.0\n' >&2
    exit 2
fi
python=${PYTHON:-python3}
output=${OUTPUT_DIR:-"$root/dist"}
arch=$("$python" -c 'import platform; print(platform.machine())')
scratch=$(mktemp -d "${TMPDIR:-/tmp}/lbt-planner-build.XXXXXXXX")
trap 'rm -rf "$scratch"' EXIT
export MACOSX_DEPLOYMENT_TARGET=13.0
unset PYTHONPATH PYTHONHOME

cd "$root"
"$python" -m PyInstaller --noconfirm --onedir --name planner-backend \
    --paths "$root" --add-data "$root/lbt_observer_app/static:lbt_observer_app/static" \
    --hidden-import selenium.webdriver.chrome.webdriver \
    --recursive-copy-metadata selenium --recursive-copy-metadata requests --copy-metadata PyInstaller \
    --distpath "$scratch/backend" --workpath "$scratch/work" --specpath "$scratch" \
    macos/backend.py

app="$scratch/LBT Observing Planner.app"
contents="$app/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources" "$output"
ditto "$scratch/backend/planner-backend" "$contents/Resources/backend"
ditto macos/CPython-LICENSE.txt "$contents/Resources/CPython-LICENSE.txt"

xcrun swiftc -swift-version 5 -parse-as-library -O -target "$arch-apple-macos13.0" \
    -module-cache-path "$scratch/swift-cache" macos/Planner.swift -o "$contents/MacOS/Planner"
xcrun swiftc -swift-version 5 -O -module-cache-path "$scratch/swift-cache" \
    macos/MakeIcon.swift -o "$scratch/make-icon"
"$scratch/make-icon" "$scratch/Planner.iconset"
iconutil -c icns "$scratch/Planner.iconset" -o "$contents/Resources/Planner.icns"

cat > "$contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>org.yifzhou.lbt-observing-planner</string>
    <key>CFBundleName</key><string>LBT Observing Planner</string>
    <key>CFBundleExecutable</key><string>Planner</string>
    <key>CFBundleIconFile</key><string>Planner</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>$version</string>
    <key>CFBundleVersion</key><string>$version</string>
    <key>LSMinimumSystemVersion</key><string>$MACOSX_DEPLOYMENT_TARGET</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsLocalNetworking</key><true/>
    </dict>
</dict>
</plist>
EOF

codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
archive="LBT-Observing-Planner-$version-macOS-$arch.zip"
ditto -c -k --sequesterRsrc --keepParent "$app" "$scratch/$archive"
ditto "$scratch/$archive" "$output/$archive"
(
    cd "$output"
    shasum -a 256 "$archive" > "$archive.sha256"
)
printf 'Created %s/%s\n' "$output" "$archive"
