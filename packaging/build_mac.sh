#!/bin/bash
# Builds "Slide Label Renamer 3.app" and a .dmg to hand out, with Python, the
# OCR engine, a small Java runtime and Bio-Formats all inside it. Lab users
# then need nothing else installed.
#
# Needs, on the Mac that builds it (not on the Macs that use it):
#   * Python 3.10+ with Tkinter     (set PYTHON=/path/to/python to choose one)
#   * a Java JDK 17+ (for jlink)    (Temurin from https://adoptium.net)
#   * bftools                       (~/bftools, or set BFTOOLS=/path/to/bftools)
#
# Run:   ./packaging/build_mac.sh
# Out:   packaging/dist/Slide Label Renamer 3.app
#        packaging/dist/Slide-Label-Renamer-3-mac-<arch>.dmg
#
# The app runs only on Macs with the same processor type as the one that
# built it (Apple silicon = arm64, Intel = x86_64).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="Slide Label Renamer 3"
ARCH="$(uname -m)"
BUILD="$HERE/build"
DIST="$HERE/dist"
VENV="$HERE/.buildenv"

say() { printf '\n==> %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- tools
PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
    for p in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
        if command -v "$p" >/dev/null && "$p" -c "import tkinter" 2>/dev/null; then
            PYTHON="$(command -v "$p")"; break
        fi
    done
fi
[ -n "$PYTHON" ] || die "No Python with Tkinter found. Install Python from python.org."

if [ -z "${JAVA_HOME:-}" ]; then
    JAVA_HOME="$(/usr/libexec/java_home 2>/dev/null || true)"
    if [ -z "$JAVA_HOME" ]; then
        JAVA_HOME="$(ls -d /Library/Java/JavaVirtualMachines/*/Contents/Home 2>/dev/null | sort -V | tail -1)"
    fi
fi
[ -x "$JAVA_HOME/bin/jlink" ] || die "No Java JDK found (jlink is missing). Install Temurin JDK from https://adoptium.net."

BFTOOLS="${BFTOOLS:-$HOME/bftools/bftools}"
[ -f "$BFTOOLS/bioformats_package.jar" ] || BFTOOLS="$HOME/bftools"
[ -f "$BFTOOLS/bioformats_package.jar" ] || die "bioformats_package.jar not found. Download bftools.zip from https://www.openmicroscopy.org/bio-formats/downloads/ and unzip it to ~/bftools, or set BFTOOLS."

say "Python:  $PYTHON ($("$PYTHON" -c 'import sys; print(sys.version.split()[0])'))"
say "Java:    $JAVA_HOME"
say "bftools: $BFTOOLS"

# ---------------------------------------------------------------- python env
if [ ! -x "$VENV/bin/python" ]; then
    say "Creating the build environment"
    "$PYTHON" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet -r "$HERE/../requirements.txt" pyinstaller

# ---------------------------------------------------------------- java + bio-formats
rm -rf "$BUILD"
mkdir -p "$BUILD/bftools"
say "Making a small Java runtime"
"$JAVA_HOME/bin/jlink" \
    --add-modules java.base,java.desktop,java.xml,java.logging,java.management,java.naming,java.sql,java.scripting,java.prefs,java.net.http,jdk.unsupported,jdk.zipfs,jdk.crypto.ec \
    --strip-debug --no-header-files --no-man-pages --compress zip-6 \
    --output "$BUILD/runtime"
cp "$BFTOOLS/bioformats_package.jar" "$BUILD/bftools/"
[ -f "$BFTOOLS/logback.xml" ] && cp "$BFTOOLS/logback.xml" "$BUILD/bftools/"

# ---------------------------------------------------------------- app
say "Building the app (a few minutes)"
rm -rf "$DIST" "$HERE/work"
"$VENV/bin/python" -m PyInstaller --noconfirm --clean --log-level WARN \
    --distpath "$DIST" --workpath "$HERE/work" "$HERE/label_renamer3.spec"

APP="$DIST/$NAME.app"
[ -d "$APP" ] || die "PyInstaller did not produce the app."

# The Java runtime goes in as-is (not through PyInstaller), so its own
# folder layout, links and permissions stay intact.
say "Adding the Java runtime"
ditto "$BUILD/runtime" "$APP/Contents/Resources/runtime"
ln -s ../Resources/runtime "$APP/Contents/Frameworks/runtime"

say "Signing (ad-hoc)"
codesign --force --deep --sign - "$APP" 2>/dev/null || codesign --force --deep --sign - "$APP"

say "Checking the bundled Java"
"$APP/Contents/Frameworks/runtime/bin/java" -version 2>&1 | grep -v JAVA_TOOL | head -1

# ---------------------------------------------------------------- dmg
say "Making the disk image"
STAGE="$HERE/work/dmg"
rm -rf "$STAGE" && mkdir -p "$STAGE"
ditto "$APP" "$STAGE/$NAME.app"
ln -s /Applications "$STAGE/Applications"
cp "$HERE/INSTALL.md" "$STAGE/How to install.txt" 2>/dev/null || true
DMG="$DIST/Slide-Label-Renamer-3-mac-$ARCH.dmg"
hdiutil create -quiet -volname "$NAME" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
rm -rf "$HERE/work"

say "Done"
du -sh "$APP" "$DMG"
