#!/bin/bash
# Build dist/StorageLens.app: a small app bundle whose launcher runs the
# StorageLens server with the Mac's own Python 3 and opens it in the browser.
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' storagelens/__init__.py)
APP=dist/StorageLens.app
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"

# Python package (without caches)
cp -R storagelens "$APP/Contents/Resources/app/"
find "$APP" -name __pycache__ -prune -exec rm -rf {} +
cp assets/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>StorageLens</string>
  <key>CFBundleDisplayName</key><string>StorageLens</string>
  <key>CFBundleIdentifier</key><string>io.github.minulo.storagelens</string>
  <key>CFBundleVersion</key><string>${VERSION}</string>
  <key>CFBundleShortVersionString</key><string>${VERSION}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>StorageLens</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.utilities</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

cat > "$APP/Contents/MacOS/StorageLens" <<'LAUNCHER'
#!/bin/bash
# StorageLens launcher. Starts the local server (127.0.0.1:8765) and opens
# the explorer in your default browser. Quit from the page's Quit button or
# from the Dock. Log: ~/Library/Logs/StorageLens.log
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
LOG="$HOME/Library/Logs/StorageLens.log"
mkdir -p "$(dirname "$LOG")"

PY=""
for c in /usr/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if [ -x "$c" ] && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  /usr/bin/osascript -e 'display alert "StorageLens needs Python 3.9 or newer" message "Install Apple'"'"'s Command Line Tools by running  xcode-select --install  in Terminal, then open StorageLens again."'
  exit 1
fi

# Run from inside the bundle so nothing in the current folder can shadow the package.
cd "$RES/app"
echo "--- $(date) starting with $PY" >>"$LOG"
exec "$PY" -m storagelens serve --open >>"$LOG" 2>&1
LAUNCHER
chmod +x "$APP/Contents/MacOS/StorageLens"

# Ad-hoc signature (no Apple Developer ID). Optional; skipped off macOS.
if command -v codesign >/dev/null 2>&1; then
  codesign --force --deep --sign - "$APP" >/dev/null 2>&1 && echo "ad-hoc signed" || echo "codesign skipped"
fi
if command -v plutil >/dev/null 2>&1; then
  plutil -lint "$APP/Contents/Info.plist"
fi
echo "Built $APP (version $VERSION)"
