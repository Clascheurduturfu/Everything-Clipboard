#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  if [ -x "/usr/local/bin/python3" ]; then
    PYTHON_BIN="/usr/local/bin/python3"
  else
    PYTHON_BIN="python3"
  fi
fi

TARGET_ARCH="${MACOS_ARCH:-universal2}"

BUILD_PYTHON="$PYTHON_BIN"
BUILD_WORK=""
cleanup() {
  if [ -n "$BUILD_WORK" ] && [ -d "$BUILD_WORK" ]; then
    rm -rf "$BUILD_WORK"
  fi
}
trap cleanup EXIT

if [ "$TARGET_ARCH" = "universal2" ]; then
  PY_ARCHS="$(lipo -archs "$("$PYTHON_BIN" -c 'import sys; print(sys.executable)')" 2>/dev/null || true)"
  if [[ "$PY_ARCHS" != *"x86_64"* || "$PY_ARCHS" != *"arm64"* ]]; then
    echo "Error: $PYTHON_BIN must be a universal2 Python binary (got: $PY_ARCHS)." >&2
    exit 1
  fi

  BUILD_WORK="$(mktemp -d)"
  "$PYTHON_BIN" -m venv "$BUILD_WORK/venv_arm"
  arch -x86_64 "$PYTHON_BIN" -m venv "$BUILD_WORK/venv_x86"

  # Resolve versions on x86_64 first so packages like cryptography stay on
  # versions that still publish x86_64/universal2 macOS wheels.
  arch -x86_64 "$BUILD_WORK/venv_x86/bin/python" -m pip install --quiet --only-binary=:all: -r requirements.txt
  arch -x86_64 "$BUILD_WORK/venv_x86/bin/python" -m pip freeze > "$BUILD_WORK/locked.txt"
  "$BUILD_WORK/venv_arm/bin/python" -m pip install --quiet --only-binary=:all: -r "$BUILD_WORK/locked.txt"

  "$PYTHON_BIN" - "$BUILD_WORK/venv_arm/bin/python" "$BUILD_WORK/venv_x86/bin/python" << 'PYEOF'
import os
import subprocess
import sys

arm_sp = subprocess.check_output(
    [sys.argv[1], "-c", "import site; print(site.getsitepackages()[0])"], text=True
).strip()
x86_sp = subprocess.check_output(
    [sys.argv[2], "-c", "import site; print(site.getsitepackages()[0])"], text=True
).strip()

MACHO_MAGICS = {
    b"\xcf\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
}

def find_machos(root):
    res = {}
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            path = os.path.join(dirpath, fn)
            if os.path.islink(path):
                continue
            with open(path, "rb") as f:
                if f.read(4) in MACHO_MAGICS:
                    res[os.path.relpath(path, root)] = path
    return res

arm_machos = find_machos(arm_sp)
x86_machos = find_machos(x86_sp)
only_arm = sorted(set(arm_machos) - set(x86_machos))
only_x86 = sorted(set(x86_machos) - set(arm_machos))
if only_arm or only_x86:
    raise SystemExit(f"Mach-O mismatch between arm64 and x86_64 wheels: only_arm={only_arm}, only_x86={only_x86}")

for rel in sorted(arm_machos):
    arm_path = arm_machos[rel]
    x86_path = x86_machos[rel]
    archs = subprocess.check_output(["lipo", "-archs", arm_path], text=True).split()
    if "arm64" in archs and "x86_64" in archs:
        continue
    merged = arm_path + ".universal"
    subprocess.check_call(["lipo", "-create", arm_path, x86_path, "-output", merged])
    os.replace(merged, arm_path)
PYEOF

  BUILD_PYTHON="$BUILD_WORK/venv_arm/bin/python"
else
  "$PYTHON_BIN" -m pip install -r requirements.txt
fi

rm -rf build-output/macos ClipSync.spec

"$BUILD_PYTHON" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --target-architecture "$TARGET_ARCH" \
  --name ClipSync \
  --workpath build-output/macos/_pyinstaller \
  --distpath build-output/macos \
  --specpath . \
  --osx-bundle-identifier com.clipsync.app \
  --icon assets/clipsync.icns \
  --add-data "assets/clipsync.icns:assets" \
  --collect-data customtkinter \
  --collect-data certifi \
  --collect-submodules customtkinter \
  app.py

rm -rf build-output/macos/_pyinstaller

# Start as a menu-bar-only (accessory) app so no Dock icon flashes at launch.
# app.py promotes the process to a regular app at runtime when a window is
# open or when the user turns "Hide Dock icon" off.
APP_BUNDLE="build-output/macos/ClipSync.app"
plutil -replace LSUIElement -bool YES "$APP_BUNDLE/Contents/Info.plist"
APP_VERSION="$("$BUILD_PYTHON" -c 'import ast; tree=ast.parse(open("app.py").read()); print(next(n.value.value for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "APP_VERSION" for t in n.targets)))')"
CORE_VERSION="${APP_VERSION%%-*}"
BUILD_VERSION="${APP_VERSION##*.}"
plutil -replace CFBundleShortVersionString -string "$CORE_VERSION" "$APP_BUNDLE/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$BUILD_VERSION" "$APP_BUNDLE/Contents/Info.plist"
plutil -replace CFBundleGetInfoString -string "ClipSync $APP_VERSION" "$APP_BUNDLE/Contents/Info.plist"
# Editing Info.plist invalidates PyInstaller's ad-hoc signature; re-sign so
# the bundle still launches on Apple Silicon.
codesign --force --deep --sign - "$APP_BUNDLE"

if [ "$TARGET_ARCH" = "universal2" ]; then
  BUNDLE_ARCHS="$(lipo -archs "$APP_BUNDLE/Contents/MacOS/ClipSync")"
  if [[ "$BUNDLE_ARCHS" != *"x86_64"* || "$BUNDLE_ARCHS" != *"arm64"* ]]; then
    echo "Error: expected universal2 ClipSync binary, got: $BUNDLE_ARCHS" >&2
    exit 1
  fi
fi

echo "Built macOS app ($TARGET_ARCH) at build-output/macos/ClipSync.app"
rm -f ClipSync.spec
