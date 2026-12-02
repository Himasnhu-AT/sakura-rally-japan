#!/usr/bin/env bash
# Export, sign, notarize and staple Sakura Rally for macOS.
#
#   tools/release/package-macos.sh              export, sign, notarize, staple
#   NOTARIZE=0 tools/release/package-macos.sh   stop after signing (local test)
#   EXPORT=0 tools/release/package-macos.sh     reuse export/Sakura Rally.app (skip the export)
#
# Env: SUMMER (the engine binary), SIGN_ID (Developer ID Application identity), NOTARY_PROFILE
#      (notarytool keychain profile), BUNDLE_ID, VERSION.
# Output: export/Sakura Rally.app (stapled) and export/Sakura-Rally-<version>-macOS.dmg (stapled).
#
# The export preset is "macOS" in export_presets.cfg: every resource, plus the files the game
# reads that are not resources (the maps' *.near, *.far, *.hrz, *.bin and *.json). The Japan
# sheets and horizon in assets/maps/japan ship in the pack; the data they are built from does
# not, so the exported game drives the sheets it ships with and bakes none.
#
# The map compiler (tools/mapgen, Python) is copied into the bundle's Resources with the props
# manifest it reads, as plain files beside the pack: the title's Circuit page runs it on a drawn
# road (scripts/world/map_compiler.gd finds it there). It needs uv on the player's Mac.
#
# Summer's macOS export template is the two engine binaries and nothing else, so the exporter
# writes the executable and the pack and this script completes the bundle: Info.plist (from
# tools/release/Info.plist), PkgInfo and the icon. AppIcon.icns is icon.svg drawn at 824 px on
# a 1024 px canvas (rsvg-convert, magick -extent, sips into an iconset, iconutil).
#
# The app is notarized and stapled first and only then put in the disk image, which is signed,
# notarized and stapled in turn: both carry a ticket, so Gatekeeper passes offline too.
set -euo pipefail
cd "$(dirname "$0")/../.."
# The folder's name as the disk has it: the engine warns about every file reached through
# another spelling of the path (documents/ for Documents/).
ROOT="$(realpath . 2>/dev/null || pwd -P)"; cd "$ROOT"
SUMMER="${SUMMER:-/Applications/Summer.app/Contents/MacOS/Summer}"
SIGN_ID="${SIGN_ID:-Developer ID Application: Himanshu . (38QXSRV6AP)}"
NOTARY_PROFILE="${NOTARY_PROFILE:-xcnotarize}"
BUNDLE_ID="${BUNDLE_ID:-com.himanshuat.sakurarally}"
VERSION="${VERSION:-0.1.0}"
BUILD="$(git rev-list --count HEAD 2>/dev/null || echo 1)"
NOTARIZE="${NOTARIZE:-1}"
EXPORT="${EXPORT:-1}"
NAME="Sakura Rally"
DIST="$ROOT/export"; APP="$DIST/$NAME.app"; DMG="$DIST/Sakura-Rally-$VERSION-macOS.dmg"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
MEMGATE=(); command -v memgate >/dev/null && MEMGATE=(memgate --)

step() { printf '\n==> %s\n' "$*"; }

notarize() { # notarize <file>: submit, wait, print Apple's log when it is not accepted
  local out id
  out="$(xcrun notarytool submit "$1" --keychain-profile "$NOTARY_PROFILE" --wait --timeout 2h)" || { echo "$out"; exit 1; }
  echo "$out"
  if ! grep -q "status: Accepted" <<<"$out"; then
    id="$(sed -n 's/^ *id: //p' <<<"$out" | head -1)"
    [ -n "$id" ] && xcrun notarytool log "$id" --keychain-profile "$NOTARY_PROFILE" || true
    echo "notarization of $(basename "$1") was not accepted" >&2
    exit 1
  fi
}

if [ "$EXPORT" = "1" ]; then
  step "Export ($NAME.app, universal)"
  mkdir -p "$DIST"; rm -rf "$APP"
  # Judged by what it wrote and by its errors, not by the exit code (docs/CONTRACTS.md).
  "${MEMGATE[@]}" "$SUMMER" --headless --summer-no-api --disable-crash-handler --path "$ROOT" \
    --export-release macOS "$APP" >"$DIST/export.log" 2>&1 || true
  grep -E "^(ERROR|SCRIPT ERROR|Parse Error)" "$DIST/export.log" | grep -v -E "AuthManager|Sparkle|SSL|TLS" | head -20 || true
fi
[ -x "$APP/Contents/MacOS/$NAME" ] || { echo "no $APP: see $DIST/export.log" >&2; exit 1; }
[ -f "$APP/Contents/Resources/$NAME.pck" ] || { echo "no game pack in $APP: see $DIST/export.log" >&2; exit 1; }

step "Bundle: version $VERSION ($BUILD), $BUNDLE_ID"
sed -e "s/__BUNDLE_ID__/$BUNDLE_ID/" -e "s/__VERSION__/$VERSION/" -e "s/__BUILD__/$BUILD/" \
  -e "s/__MIN_MACOS__/11.0/" tools/release/Info.plist >"$APP/Contents/Info.plist"
plutil -lint "$APP/Contents/Info.plist" >/dev/null
printf 'APPL????' >"$APP/Contents/PkgInfo"
cp tools/release/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"

step "Map compiler (tools/mapgen) into the bundle"
RES="$APP/Contents/Resources"
rm -rf "$RES/tools" "$RES/assets"
mkdir -p "$RES/tools/mapgen/lib" "$RES/tools/mapgen/maps" "$RES/assets/models/props"
cp tools/mapgen/*.py "$RES/tools/mapgen/"
cp tools/mapgen/lib/*.py "$RES/tools/mapgen/lib/"
cp tools/mapgen/maps/*.py "$RES/tools/mapgen/maps/"
cp assets/models/props/manifest.json "$RES/assets/models/props/manifest.json"
rmdir "$APP/Contents/Frameworks" 2>/dev/null || true

# Finder `Icon\r` files and extended attributes break the code seal.
find "$APP" -name $'Icon\r' -delete; xattr -cr "$APP"

step "Sign (hardened runtime, secure timestamp)"
codesign --force --timestamp --options runtime --sign "$SIGN_ID" "$APP"
codesign --verify --strict --deep --verbose=2 "$APP"

if [ "$NOTARIZE" != "1" ]; then
  step "Done (not notarized): $APP ($(du -sh "$APP" | cut -f1))"
  exit 0
fi

step "Notarize the app (upload, then a few minutes)"
ditto -c -k --norsrc --noextattr --keepParent "$APP" "$WORK/app.zip"
notarize "$WORK/app.zip"
rm -f "$WORK/app.zip"
xcrun stapler staple "$APP"
spctl -a -t exec -vv "$APP"

step "Disk image"
STAGE="$WORK/dmg"; mkdir -p "$STAGE"
ditto "$APP" "$STAGE/$NAME.app"
ln -s /Applications "$STAGE/Applications"
cp tools/release/Credits.txt "$STAGE/Credits.txt"
find "$STAGE" -name $'Icon\r' -delete
codesign --verify --strict --deep "$STAGE/$NAME.app"
rm -f "$DMG"
hdiutil create -volname "$NAME" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
rm -rf "$STAGE"
codesign --force --timestamp --sign "$SIGN_ID" "$DMG"

step "Notarize the disk image"
notarize "$DMG"
xcrun stapler staple "$DMG"
xcrun stapler validate "$DMG"
spctl -a -t open --context context:primary-signature -vv "$DMG"

step "Done: $DMG ($(du -h "$DMG" | cut -f1))"
