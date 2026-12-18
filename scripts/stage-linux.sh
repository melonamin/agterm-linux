#!/usr/bin/env bash
# Stage the relocatable agterm-linux payload shared by tar, DEB, RPM, and Flatpak packaging.
# Usage: scripts/stage-linux.sh DESTINATION
set -euo pipefail

if (( $# != 1 )); then
  echo "usage: scripts/stage-linux.sh DESTINATION" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/agterm-linux"
DEST="$1"
[[ "$DEST" = /* ]] || DEST="$ROOT/$DEST"

if [[ -d "$DEST" ]] && find "$DEST" -mindepth 1 -print -quit | grep -q .; then
  echo "staging destination is not empty: $DEST" >&2
  exit 1
fi

command -v patchelf >/dev/null || { echo "patchelf is required to stage Linux binaries" >&2; exit 1; }

BIN="$APP/.build/release/AgtermLinux"
CTL="$APP/.build/release/agtermctl-linux"
APP_RESOURCES="$APP/.build/release/agterm-linux_AgtermLinux.resources"
[[ -f "$BIN" ]] || {
  echo "no agterm-linux release build found — run 'swift build -c release' in agterm-linux/ first" >&2
  exit 1
}
[[ -f "$CTL" ]] || {
  echo "no agtermctl-linux release build found — run 'swift build -c release' in agterm-linux/ first" >&2
  exit 1
}
[[ -r "$APP_RESOURCES/hud/hud.sh" ]] || {
  echo "no agterm-linux resource bundle found — run 'swift build -c release' in agterm-linux/ first" >&2
  exit 1
}

"$ROOT/scripts/verify-linux-resources.sh" "$APP/vendor/ghostty/share"
"$ROOT/scripts/verify-linux-zmx-cache.sh" "$APP/vendor/zmx"

mkdir -p "$DEST/bin" "$DEST/lib" "$DEST/share/applications" "$DEST/share/pixmaps"
install -m755 "$BIN" "$DEST/bin/agterm-linux.bin"
install -m755 "$CTL" "$DEST/bin/agtermctl.bin"
install -m755 "$APP/vendor/zmx/zmx" "$DEST/bin/zmx"
cp -R "$APP_RESOURCES" "$DEST/bin/"

# Bundle the non-system libraries that make the Swift app portable. GTK, libadwaita, and glibc remain
# host dependencies in tar/DEB/RPM.
{ ldd "$BIN"; ldd "$CTL"; } \
  | awk '/=> \// {print $3}' \
  | grep -E '/(swift|ghostty)|libghostty|swift-linux-compat' \
  | sort -u \
  | while read -r lib; do
      [[ -f "$lib" ]] && cp -L "$lib" "$DEST/lib/"
    done

# Replace Swift and Ghostty build paths only in the staged copies.
patchelf --set-rpath '$ORIGIN/../lib' "$DEST/bin/agterm-linux.bin" "$DEST/bin/agtermctl.bin"

cp -R "$APP/vendor/ghostty/share/ghostty" "$DEST/share/ghostty"
cp -R "$APP/vendor/ghostty/share/terminfo" "$DEST/share/terminfo"

[[ -d "$APP/Resources/icons" ]] && cp -R "$APP/Resources/icons" "$DEST/share/icons"
mkdir -p "$DEST/share/agterm"
cp -R "$ROOT/agterm/Resources/agent-status" "$DEST/share/agterm/agent-status"
cp -R "$ROOT/agterm/Resources/markdown" "$DEST/share/agterm/markdown"
cp -R "$ROOT/packaging/linux/licenses" "$DEST/share/agterm/licenses"
cp -R "$ROOT/plugins/agterm/skills/agterm" "$DEST/share/agterm/agent-skill"
install -m644 "$APP/vendor/zmx/LICENSE" "$DEST/share/agterm/ZMX-LICENSE"
printf '%s\n' "${AGTERM_PACKAGE_VERSION:-dev}" > "$DEST/share/agterm/VERSION"
UPSTREAM_VERSION="${AGTERM_PACKAGE_VERSION:-dev}"
UPSTREAM_VERSION="${UPSTREAM_VERSION%%+linux.*}"
if [[ -r "$ROOT/packaging/linux/server/v$UPSTREAM_VERSION.sha256" ]]; then
  install -m644 "$ROOT/packaging/linux/server/v$UPSTREAM_VERSION.sha256" "$DEST/share/agterm/agterm-server.sha256"
  printf '%s\n' "$UPSTREAM_VERSION" > "$DEST/share/agterm/UPSTREAM_VERSION"
fi
printf '%s\n' "${AGTERM_PACKAGE_COMMIT:-$(git -C "$ROOT" rev-parse HEAD)}" > "$DEST/share/agterm/COMMIT"

DESKTOP="$ROOT/packaging/linux/io.github.melonamin.agterm.desktop"
install -m644 "$DESKTOP" "$DEST/share/applications/io.github.melonamin.agterm.desktop"
# Keep the historical root copy consumed by the local Flatpak manifest and convenient for tar users.
install -m644 "$DESKTOP" "$DEST/io.github.melonamin.agterm.desktop"

ICON_SRC="$(find "$ROOT/agterm/AppIcon.icon/Assets" -maxdepth 1 -type f -name '*.png' -print -quit)"
IMAGE_CONVERTER="$(command -v magick || command -v convert || true)"
# macOS masks the icon's corners at display time, while a Linux shell shows a PNG as drawn.
rounded_icon() {
  local size="$1" out="$2" radius
  radius=$(( (size * 224 + 500) / 1000 ))
  "$IMAGE_CONVERTER" "$ICON_SRC" -resize "${size}x${size}!" -alpha set \
    \( -size "${size}x${size}" xc:none -fill white \
       -draw "roundrectangle 0,0,$((size - 1)),$((size - 1)),${radius},${radius}" \) \
    -compose DstIn -composite "$out"
}
if [[ -n "$ICON_SRC" && -n "$IMAGE_CONVERTER" ]]; then
  for size in 16 32 48 64 128 256 512; do
    ICON_DIR="$DEST/share/icons/hicolor/${size}x${size}/apps"
    mkdir -p "$ICON_DIR"
    rounded_icon "$size" "$ICON_DIR/io.github.melonamin.agterm.png"
  done
  install -m644 "$DEST/share/icons/hicolor/256x256/apps/io.github.melonamin.agterm.png" \
    "$DEST/share/pixmaps/io.github.melonamin.agterm.png"
elif [[ -n "$ICON_SRC" ]]; then
  install -m644 "$ICON_SRC" "$DEST/share/pixmaps/io.github.melonamin.agterm.png"
fi

cat > "$DEST/bin/agterm-linux" <<'LAUNCH'
#!/usr/bin/env bash
HERE="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
export LD_LIBRARY_PATH="$HERE/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
[[ -d "$HERE/share/ghostty" ]] && export AGTERM_GHOSTTY_RESOURCES="$HERE/share/ghostty"
[[ -f "$HERE/share/agterm/VERSION" ]] && export AGTERM_VERSION="$(cat "$HERE/share/agterm/VERSION")"
[[ -f "$HERE/share/agterm/COMMIT" ]] && export AGTERM_COMMIT="$(cat "$HERE/share/agterm/COMMIT")"
export AGTERM_ZMX_PATH="$HERE/bin/zmx"
exec "$HERE/bin/agterm-linux.bin" "$@"
LAUNCH
chmod 0755 "$DEST/bin/agterm-linux"

cat > "$DEST/bin/agtermctl" <<'LAUNCH'
#!/usr/bin/env bash
HERE="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
export LD_LIBRARY_PATH="$HERE/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$HERE/bin/agtermctl.bin" "$@"
LAUNCH
chmod 0755 "$DEST/bin/agtermctl"

echo "→ staged agterm-linux payload at $DEST"
