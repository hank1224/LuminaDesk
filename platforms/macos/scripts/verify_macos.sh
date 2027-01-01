#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
MAC_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SWIFT="${SWIFT:-$(command -v swift || true)}"
if [[ -z "$SWIFT" && -x "/Library/Developer/CommandLineTools/usr/bin/swift" ]]; then
  SWIFT="/Library/Developer/CommandLineTools/usr/bin/swift"
fi
if [[ -z "$SWIFT" || ! -x "$SWIFT" ]]; then
  echo "ERROR: swift toolchain not found. Install Xcode or run 'xcode-select --install'." >&2
  exit 1
fi

cd "$MAC_DIR"
echo "== Step 1: Swift unit tests =="
"$SWIFT" test

echo "== Step 2: Build release .app bundle =="
bash "$SCRIPT_DIR/build_app.sh"

echo "== Step 3: Metal GPU shader + 3-mood offscreen verification =="
"$MAC_DIR/build/LuminaDesk.app/Contents/MacOS/LuminaDesk" --verify
