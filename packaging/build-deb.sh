#!/usr/bin/env bash
# Usage: build-deb.sh [--boomrunner] [output-dir]
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
PRODUCT=winebundle
APP_ID="io.github.jacobm36.Winebundle"
if [[ "${1:-}" == --boomrunner ]]; then
  PRODUCT=boomrunner
  APP_ID="io.github.jacobm36.Boomrunner"
  shift
fi
VERSION="${VERSION:-$(tr -d '[:space:]' < "$ROOT/VERSION")}"
OUTPUT="$(mkdir -p "${1:-$ROOT/dist}" && cd "${1:-$ROOT/dist}" && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

PACKAGE="$STAGE/$PRODUCT"
SHARE="$PACKAGE/usr/share/$PRODUCT"
mkdir -p "$SHARE" "$PACKAGE/DEBIAN" "$PACKAGE/usr/bin" \
  "$PACKAGE/usr/share/applications" "$PACKAGE/usr/share/metainfo" \
  "$PACKAGE/usr/share/icons/hicolor/scalable/apps" "$PACKAGE/usr/share/doc/$PRODUCT"

if [[ "$PRODUCT" == boomrunner ]]; then
  mkdir -p "$SHARE/bin" "$SHARE/data"
  cp "$ROOT/bin/boomrunner" "$SHARE/bin/"
  cp "$ROOT/data/$APP_ID.svg" "$SHARE/data/"
  cp -r "$ROOT/gui" "$ROOT/lib" "$SHARE/"
else
  mkdir -p "$SHARE/worker"
  cp -r "$ROOT/bin" "$ROOT/data" "$ROOT/gui" "$ROOT/lib" "$ROOT/guest" "$SHARE/"
  cp -r "$ROOT/worker/winebundle" "$ROOT/worker/lib" "$ROOT/worker/smoke-tests" "$SHARE/worker/"
fi
cp "$ROOT/VERSION" "$SHARE/"
find "$SHARE" \( -name __pycache__ -o -name '*.pyc' \) -prune -exec rm -rf {} +
ln -s "../share/$PRODUCT/bin/$PRODUCT" "$PACKAGE/usr/bin/$PRODUCT"

python3 - "$ROOT" "$PACKAGE/usr/share/applications/$APP_ID.desktop" "$PRODUCT" <<'PYTHON'
import sys
sys.path.insert(0, sys.argv[1] + "/gui")
import winebundle_app as app
if sys.argv[3] == "boomrunner":
    app.configure_boomrunner()
with open(sys.argv[2], "w") as entry:
    entry.write(app.desktop_entry("/usr/bin/" + sys.argv[3]))
PYTHON
cp "$ROOT/data/$APP_ID.svg" "$PACKAGE/usr/share/icons/hicolor/scalable/apps/"
cp "$ROOT/data/$APP_ID.metainfo.xml" "$PACKAGE/usr/share/metainfo/"
if [[ "$PRODUCT" == boomrunner ]]; then
  cp "$ROOT/docs/BOOMRUNNER.md" "$PACKAGE/usr/share/doc/$PRODUCT/"
else
  cp "$ROOT/README.md" "$ROOT/LOCAL-SETUP-TUTORIAL.md" "$ROOT/docs/UBUNTU.md" "$PACKAGE/usr/share/doc/$PRODUCT/"
fi
cat > "$PACKAGE/usr/share/doc/$PRODUCT/copyright" <<COPYRIGHT
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: $PRODUCT
Source: https://github.com/jacobm36/winebundle-orchestrator

Files: *
Copyright: 2026 Momentum Studios
License: Expat
COPYRIGHT
sed 's/^$/./; s/^/ /' "$ROOT/LICENSE" | tail -n +3 >> "$PACKAGE/usr/share/doc/$PRODUCT/copyright"

find "$PACKAGE" -type d -exec chmod 755 {} +
find "$PACKAGE" -type f -exec chmod 644 {} +
find "$ROOT/bin" "$ROOT/gui" "$ROOT/guest" "$ROOT/lib" "$ROOT/worker/winebundle" \
  "$ROOT/worker/lib" "$ROOT/worker/smoke-tests" -type f -perm -u+x -printf '%P\t%p\n' |
  while IFS=$'\t' read -r _ source; do
    target="$SHARE/${source#"$ROOT/"}"
    if [[ -f "$target" ]]; then chmod 755 "$target"; fi
  done

cat > "$PACKAGE/DEBIAN/control" <<CONTROL
Package: $PRODUCT
Version: $VERSION
Architecture: all
Maintainer: jacobm36 <11908255+jacobm36@users.noreply.github.com>
Installed-Size: $(du -sk --exclude=DEBIAN "$PACKAGE" | cut -f1)
Depends: python3 (>= 3.10), python3-gi, gir1.2-webkit-6.0 | gir1.2-webkit2-4.1
Section: games
Priority: optional
Homepage: https://github.com/jacobm36/winebundle-orchestrator
Description: install and play Windows games with Wine
 Winebundle guides you through installing a Windows game on Linux, gives
 each game its own Wine environment, tests it before saving it to your
 library, and adds application menu and desktop shortcuts.
 .
 Its System check explains anything else this computer needs, such as
 Wine's 32-bit support or Vulkan drivers.
 .
 Boomrunner, included, keeps just the game data from Doom, Quake, Quake II,
 Quake III Arena and Duke Nukem 3D releases and can add the games to the
 library, to play with an engine that's already installed.
CONTROL
if [[ "$PRODUCT" == boomrunner ]]; then
  sed -i '/^Description:/,$d' "$PACKAGE/DEBIAN/control"
  cat >> "$PACKAGE/DEBIAN/control" <<'CONTROL'
Recommends: innoextract, 7zip | p7zip-full
Description: import and play classic Doom, Quake and Duke Nukem 3D games
 Extract game data from installers, disc images, archives and game folders.
 Play with native source ports already installed on your computer.
 Wine is not required. Original game data must be supplied by the user.
CONTROL
else
  echo "Recommends: wine, winetricks, innoextract, 7zip | p7zip-full" >> "$PACKAGE/DEBIAN/control"
fi

DEB="$OUTPUT/${PRODUCT}_${VERSION}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "$PACKAGE" "$DEB" >/dev/null
echo "$DEB"
