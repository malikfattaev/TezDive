#!/bin/bash
# Make the Python that ships inside TezDive.app: uv's standalone CPython, the locked packages in
# requirements.lock and TezDive itself, trimmed and compiled. Called by `build.sh --release`.
#
#   app/macos/bundle-python.sh <folder to create>
#
# Needs uv, and the network the first time. Nothing outside the given folder and app/macos/build
# is changed (uv's own cache aside). The result can be moved: no file in it names this Mac.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/../.." && pwd)"
OUT="${1:?usage: bundle-python.sh <folder to create>}"
PYTHON_VERSION="3.12.13"
export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-14.0}"  # choose wheels that run there

command -v uv >/dev/null || { echo "uv is needed to build a release: https://docs.astral.sh/uv/"; exit 1; }

# our own copy of the interpreter: the one uv shares between projects is never touched
DOWNLOADS="$HERE/build/python"
uv python install "$PYTHON_VERSION" --install-dir "$DOWNLOADS" --no-bin -q
SOURCE="$DOWNLOADS/cpython-$PYTHON_VERSION-macos-aarch64-none"
[ -x "$SOURCE/bin/python3.12" ] || { echo "no Python $PYTHON_VERSION for Apple silicon in $DOWNLOADS"; exit 1; }

rm -rf "$OUT"
mkdir -p "$(dirname "$OUT")"
cp -R "$SOURCE" "$OUT"
LIB="$OUT/lib/python3.12"
SITE="$LIB/site-packages"
rm -rf "${SITE:?}"/* "$LIB/EXTERNALLY-MANAGED"

PIP=(uv pip install -q --python "$OUT/bin/python3.12" --python-platform aarch64-apple-darwin
     --link-mode copy --no-compile)
"${PIP[@]}" --only-binary :all: --require-hashes -r "$HERE/requirements.lock"
"${PIP[@]}" --no-deps --reinstall "$PROJECT"

# --- trim: what the app never runs
rm -rf "$OUT/include" "$OUT/share" "$OUT"/lib/{pkgconfig,itcl*,tcl*,tk*,thread*,libtcl*,libtk*}
rm -f "$OUT"/lib/libpython3.12.dylib  # bin/python3.12 has it built in
find "$OUT/bin" ! -type d ! -name python3 ! -name python3.12 -delete  # scripts that name this folder
rm -rf "$LIB"/{ensurepip,idlelib,lib2to3,pydoc_data,tkinter,turtledemo,turtle.py,test} "$LIB"/config-3.12-darwin
rm -f "$LIB"/lib-dynload/_tkinter*.so
sed -i '' -e "s|$SOURCE|/TezDive.app/python|g" "$LIB"/_sysconfigdata*.py
rm -rf "$SITE"/libggml*.dylib "$SITE"/libwhisper*.dylib  # second copies; pywhispercpp/.dylibs is used
rm -rf "$SITE"/pywhispercpp/examples "$SITE"/numpy/{f2py,_core/include,_core/lib} "$SITE"/tezdive/evals
find "$SITE" -type d \( -name tests -o -name __pycache__ \) -prune -exec rm -rf {} +
find "$SITE" \( -name '*.pyi' -o -name '*.a' -o -name '*.h' -o -name '*.c' \) -type f -delete
rm -rf "$SITE"/*.dist-info/{RECORD,INSTALLER,REQUESTED,direct_url.json,uv_cache.json}

# Apple silicon only: drop the Intel half of the packages that carry both
find "$OUT" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 | while IFS= read -r -d '' f; do
  if [ "$(lipo -archs "$f")" != arm64 ]; then lipo "$f" -thin arm64 -output "$f.thin"; mv "$f.thin" "$f"; fi
done

# Bytecode that never looks at file times, so it stays valid after copying and is never rewritten.
find "$LIB" -name __pycache__ -type d -prune -exec rm -rf {} +
"$OUT/bin/python3.12" -I -B -m compileall -q -j 0 --invalidation-mode unchecked-hash \
  -s "$OUT" -p /TezDive.app/python "$LIB"

LEAKS="$(grep -rlF -e "$PROJECT" -e "$HOME/" "$OUT" || true)"
[ -z "$LEAKS" ] || { echo "$LEAKS"; echo "these files name a folder of this Mac: not fit to ship"; exit 1; }
