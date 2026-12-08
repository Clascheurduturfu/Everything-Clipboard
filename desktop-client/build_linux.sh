#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

ARCH="$(uname -m)"
DEB_ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"

BUILD_WORK=""
cleanup() {
  if [ -n "$BUILD_WORK" ] && [ -d "$BUILD_WORK" ]; then
    rm -rf "$BUILD_WORK"
  fi
}
trap cleanup EXIT

find_python_with_tk() {
  if [ -n "${PYTHON_BIN:-}" ]; then
    echo "$PYTHON_BIN"
    return
  fi
  for candidate in python3 python3.13 python3.12 python3.11 python3.14; do
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" -c "import tkinter, venv" 2>/dev/null; then
        command -v "$candidate"
        return
      fi
    fi
  done
  if command -v uv >/dev/null 2>&1; then
    for candidate in 3.13 3.12 3.11 3.14; do
      found="$(uv python find "$candidate" 2>/dev/null || true)"
      if [ -n "$found" ] && "$found" -c "import tkinter, venv" 2>/dev/null; then
        echo "$found"
        return
      fi
    done
  fi
  return 1
}

PYTHON_BIN="$(find_python_with_tk || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "Error: could not find a Python 3.9+ interpreter with tkinter and venv support." >&2
  echo "Install python3-tk python3-venv (Debian/Ubuntu) or set PYTHON_BIN." >&2
  exit 1
fi

echo "Using Python: $PYTHON_BIN ($("$PYTHON_BIN" --version))"

BUILD_WORK="$(mktemp -d)"
if command -v uv >/dev/null 2>&1; then
  uv venv --python "$PYTHON_BIN" "$BUILD_WORK/venv"
  uv pip install --python "$BUILD_WORK/venv/bin/python" -r requirements.txt
else
  "$PYTHON_BIN" -m venv "$BUILD_WORK/venv"
  "$BUILD_WORK/venv/bin/python" -m pip install --upgrade pip >/dev/null
  "$BUILD_WORK/venv/bin/python" -m pip install -r requirements.txt
fi
BUILD_PYTHON="$BUILD_WORK/venv/bin/python"
BASE_LIB="$("$BUILD_PYTHON" -c 'import os, sys; print(os.path.join(sys.base_prefix, "lib"))')"
if [ -d "$BASE_LIB" ]; then
  export LD_LIBRARY_PATH="${BASE_LIB}${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

rm -rf build-output/linux ClipSync.spec
mkdir -p build-output/linux

"$BUILD_PYTHON" -m PyInstaller \
  --noconfirm \
  --clean \
  --name ClipSync \
  --workpath build-output/linux/_pyinstaller \
  --distpath build-output/linux \
  --specpath . \
  --add-data "assets/clipsync.png:assets" \
  --add-data "linux_prefs_gtk.py:." \
  --collect-data customtkinter \
  --collect-data certifi \
  --collect-submodules customtkinter \
  --collect-submodules dbus_fast \
  --collect-submodules Xlib \
  --hidden-import tkinter \
  --hidden-import _tkinter \
  --hidden-import linux_clipboard \
  --hidden-import linux_tray \
  --hidden-import linux_prefs_gtk \
  --hidden-import tray \
  app.py

rm -rf build-output/linux/_pyinstaller ClipSync.spec

APP_DIR="build-output/linux/ClipSync"
if [ ! -f "$APP_DIR/ClipSync" ] || [ ! -d "$APP_DIR/_internal" ]; then
  echo "BUILD FAILED: ClipSync or _internal was not produced." >&2
  exit 1
fi
if ! find "$APP_DIR/_internal" -maxdepth 4 -name "_tkinter*.so" | grep -q .; then
  echo "BUILD FAILED: _tkinter extension missing from $APP_DIR/_internal." >&2
  exit 1
fi

# Bundle a user-space installer inside the portable tarball.
cat > "$APP_DIR/install.sh" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
INSTALL_DIR="$DATA_HOME/clipsync"
BIN_LINK="$HOME/.local/bin/clipsync"
ICON_FILE="$DATA_HOME/icons/hicolor/256x256/apps/clipsync.png"
DESKTOP_FILE="$DATA_HOME/applications/clipsync.desktop"

if [ "${1:-}" = "--uninstall" ]; then
  rm -rf "$INSTALL_DIR"
  rm -f "$BIN_LINK" "$ICON_FILE" "$DESKTOP_FILE"
  echo "Removed ClipSync from $INSTALL_DIR"
  exit 0
fi

mkdir -p "$INSTALL_DIR" "$(dirname "$BIN_LINK")" "$(dirname "$ICON_FILE")" "$(dirname "$DESKTOP_FILE")"
rm -rf "$INSTALL_DIR/_internal" "$INSTALL_DIR/ClipSync" "$INSTALL_DIR/install.sh"
cp -a "$HERE/ClipSync" "$HERE/_internal" "$HERE/install.sh" "$INSTALL_DIR/"
chmod +x "$INSTALL_DIR/ClipSync" "$INSTALL_DIR/install.sh"

ln -sf "$INSTALL_DIR/ClipSync" "$BIN_LINK"
if [ -f "$INSTALL_DIR/_internal/assets/clipsync.png" ]; then
  cp -f "$INSTALL_DIR/_internal/assets/clipsync.png" "$ICON_FILE"
fi

cat > "$DESKTOP_FILE" << DESKTOP
[Desktop Entry]
Type=Application
Name=ClipSync
Comment=Encrypted cross-platform clipboard sync
Exec=$INSTALL_DIR/ClipSync
Icon=clipsync
Terminal=false
Categories=Utility;
StartupNotify=false
StartupWMClass=ClipSync
DESKTOP

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA_HOME/applications" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f "$DATA_HOME/icons/hicolor" 2>/dev/null || true

echo "Installed ClipSync to $INSTALL_DIR"
echo "Run 'clipsync' or launch ClipSync from your application menu."
EOF
chmod +x "$APP_DIR/install.sh"

# Stage on a POSIX filesystem so permissions are clean even when the repo lives on NTFS/exFAT.
TAR_STAGE="$BUILD_WORK/tar_stage"
mkdir -p "$TAR_STAGE"
cp -a "$APP_DIR/." "$TAR_STAGE/"
chmod 0755 "$TAR_STAGE/ClipSync" "$TAR_STAGE/install.sh"
find "$TAR_STAGE/_internal" -type d -exec chmod 0755 {} +
find "$TAR_STAGE/_internal" -type f ! -perm -111 -exec chmod 0644 {} +

TAR_PATH="build-output/linux/ClipSync-linux.tar.gz"
rm -f "$TAR_PATH"
tar --owner=0 --group=0 -czf "$TAR_PATH" -C "$TAR_STAGE" .

"$BUILD_PYTHON" update_manifest.py linux "$TAR_PATH"

APP_VERSION="$("$BUILD_PYTHON" -c 'import ast; tree=ast.parse(open("app.py").read()); print(next(n.value.value for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "APP_VERSION" for t in n.targets)))')"
DEB_VERSION="${APP_VERSION//-beta./~beta}"
DEB_VERSION="${DEB_VERSION//-rc./~rc}"
DEB_VERSION="${DEB_VERSION// beta /~beta}"
DEB_VERSION="${DEB_VERSION// rc /~rc}"

DEB_PATH="build-output/linux/ClipSync-linux.deb"
if command -v dpkg-deb >/dev/null 2>&1; then
  DEB_STAGE="$BUILD_WORK/deb_stage"
  mkdir -p \
    "$DEB_STAGE/DEBIAN" \
    "$DEB_STAGE/opt/clipsync" \
    "$DEB_STAGE/usr/bin" \
    "$DEB_STAGE/usr/share/applications" \
    "$DEB_STAGE/usr/share/icons/hicolor/256x256/apps"

  cp -a "$APP_DIR/ClipSync" "$APP_DIR/_internal" "$DEB_STAGE/opt/clipsync/"
  touch "$DEB_STAGE/opt/clipsync/.package-managed"
  chmod 0755 "$DEB_STAGE/opt/clipsync/ClipSync"
  chmod 0644 "$DEB_STAGE/opt/clipsync/.package-managed"
  find "$DEB_STAGE/opt/clipsync/_internal" -type d -exec chmod 0755 {} +

  ln -s /opt/clipsync/ClipSync "$DEB_STAGE/usr/bin/clipsync"
  cp -f assets/clipsync.png "$DEB_STAGE/usr/share/icons/hicolor/256x256/apps/clipsync.png"
  chmod 0644 "$DEB_STAGE/usr/share/icons/hicolor/256x256/apps/clipsync.png"

  cat > "$DEB_STAGE/usr/share/applications/clipsync.desktop" << 'DESKTOP'
[Desktop Entry]
Type=Application
Name=ClipSync
Comment=Encrypted cross-platform clipboard sync
Exec=/usr/bin/clipsync
Icon=clipsync
Terminal=false
Categories=Utility;
StartupNotify=false
StartupWMClass=ClipSync
DESKTOP
  chmod 0644 "$DEB_STAGE/usr/share/applications/clipsync.desktop"

  INSTALLED_KB="$(du -sk "$DEB_STAGE/opt/clipsync" | cut -f1)"
  cat > "$DEB_STAGE/DEBIAN/control" << CONTROL
Package: clipsync
Version: $DEB_VERSION
Architecture: $DEB_ARCH
Section: utils
Priority: optional
Installed-Size: $INSTALLED_KB
Maintainer: Everything Clipboard <support@everything-clipboard.online>
Depends: libc6, libx11-6, libxcb1, libxfixes3, libxrender1, libxext6
Recommends: python3-gi, gir1.2-gtk-3.0
Description: Encrypted clipboard sync across desktop and mobile
 Everything Clipboard (ClipSync) synchronizes text and images up to 16 MB
 across Windows, macOS, Linux, Android, and iOS with AES-256-GCM encryption.
CONTROL
  chmod 0755 "$DEB_STAGE/DEBIAN"
  chmod 0644 "$DEB_STAGE/DEBIAN/control"

  dpkg-deb --root-owner-group --build "$DEB_STAGE" "$DEB_PATH" >/dev/null
  echo "Built Debian package at $DEB_PATH"
else
  echo "Note: dpkg-deb not found; skipped .deb package generation."
fi

echo "---------------------------------------------------------------------"
echo "  tar.gz : $TAR_PATH ($(du -h "$TAR_PATH" | cut -f1))"
if [ -f "$DEB_PATH" ]; then
  echo "  deb    : $DEB_PATH ($(du -h "$DEB_PATH" | cut -f1))"
fi
echo "  arch   : $ARCH ($DEB_ARCH), version $APP_VERSION"
echo "---------------------------------------------------------------------"
echo "Built Linux app at $APP_DIR/ClipSync"
