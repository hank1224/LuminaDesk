#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
MAC_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$MAC_DIR/../.." && pwd)"
APP_DIR="$MAC_DIR/build/LuminaDesk.app"
CONTENTS="$APP_DIR/Contents"

SWIFT="${SWIFT:-$(command -v swift || true)}"
if [[ -z "$SWIFT" && -x "/Library/Developer/CommandLineTools/usr/bin/swift" ]]; then
  SWIFT="/Library/Developer/CommandLineTools/usr/bin/swift"
fi
if [[ -z "$SWIFT" || ! -x "$SWIFT" ]]; then
  echo "ERROR: swift toolchain not found. Install Xcode or run 'xcode-select --install'." >&2
  exit 1
fi

HOST_ARCH="$(uname -m)"
SDK_VER="$(xcrun --show-sdk-version 2>/dev/null || echo unknown)"
echo "== Building LuminaDesk (release · arch=${HOST_ARCH} · macOS SDK ${SDK_VER}) =="
if [[ "$HOST_ARCH" != "arm64" ]]; then
  echo "NOTE: LuminaDesk macOS is designed and verified primarily for Apple Silicon (arm64); building for ${HOST_ARCH} as best-effort."
fi
cd "$MAC_DIR"
"$SWIFT" build -c release

BIN_PATH="$("$SWIFT" build -c release --show-bin-path)/LuminaDesk"
if [[ ! -x "$BIN_PATH" ]]; then
  echo "ERROR: Built binary not found at $BIN_PATH" >&2
  exit 1
fi
BIN_ARCHS="$(lipo -archs "$BIN_PATH" 2>/dev/null || echo "$HOST_ARCH")"
echo "Binary archs: $BIN_ARCHS"

echo "== Packaging $APP_DIR =="
rm -rf "$APP_DIR"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources/fonts" "$CONTENTS/Resources/demo/photos"

cp "$BIN_PATH" "$CONTENTS/MacOS/LuminaDesk"
cp "$REPO_ROOT/assets/shaders/luminadesk.metal" "$CONTENTS/Resources/luminadesk.metal"
cp "$REPO_ROOT/assets/fonts/"*.ttf "$CONTENTS/Resources/fonts/"
cp "$REPO_ROOT/assets/demo/photos/"* "$CONTENTS/Resources/demo/photos/"

# Pre-1.0 local build metadata; 1.0.0 is reserved for the formal packaged release
cat > "$CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>LuminaDesk</string>
    <key>CFBundleDisplayName</key>
    <string>LuminaDesk</string>
    <key>CFBundleIdentifier</key>
    <string>com.luminadesk.macos</string>
    <key>CFBundleVersion</key>
    <string>0.1.0</string>
    <key>CFBundleShortVersionString</key>
    <string>0.1.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>LuminaDesk</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSPhotoLibraryUsageDescription</key>
    <string>LuminaDesk reads your synced Photos library locally to render your live HDR desktop photo wall. Photos never leave your Mac.</string>
    <key>NSAppleEventsUsageDescription</key>
    <string>LuminaDesk reads the currently playing track from Apple Music or Spotify for the desktop Now Playing widget.</string>
</dict>
</plist>
PLIST

echo "== Ad-hoc codesigning bundle =="
codesign --force --deep --sign - "$APP_DIR"
echo "Built: $APP_DIR"
