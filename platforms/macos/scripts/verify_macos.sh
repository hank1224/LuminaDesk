#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
MAC_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SWIFT="/Library/Developer/CommandLineTools/usr/bin/swift"

cd "$MAC_DIR"
echo "== Step 1: Swift unit tests =="
"$SWIFT" test

echo "== Step 2: Build release .app bundle =="
bash "$SCRIPT_DIR/build_app.sh"

echo "== Step 3: Metal GPU shader + 3-mood offscreen verification =="
"$MAC_DIR/build/LuminaDesk.app/Contents/MacOS/LuminaDesk" --verify
