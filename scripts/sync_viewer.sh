#!/bin/sh
# Copy the viewer + cursor + extension modules from SpaceCloud (the source of truth) into the package.
# Run after the viewer changes upstream. Usage: scripts/sync_viewer.sh [path/to/SpaceCloud]
set -e
SRC="${1:-${SPACECLOUD_DIR:?set SPACECLOUD_DIR or pass the SpaceCloud folder}}"   # maintainers only
DST="$(dirname "$0")/../dart_spaces/vendor"
mkdir -p "$DST"
for f in viewer.html agent.js agent_pad.html agent_api.py objtask_api.py web-loaders/loaders.js; do cp "$SRC/$f" "$DST/"; done
echo "synced from $SRC ($(cd "$SRC" && git rev-parse --short HEAD 2>/dev/null || echo no-git)) -> $DST"
