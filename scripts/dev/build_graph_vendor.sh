#!/usr/bin/env bash
# Rebuild src/gui/assets/graph3d.vendor.js, the 3D library of the Graph tab.
# Needs Node.js. The result is committed, so neither the dashboard nor Docker needs it.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

cp "$root/scripts/dev/graph3d/entry.js" "$work/"
cd "$work"
npm init -y >/dev/null
npm install --ignore-scripts --silent --save-exact \
    3d-force-graph@1.82.0 three@0.188.0 three-spritetext@1.10.0 esbuild@0.28.2

# The library only notices that the pointer went on to another link of a group if the
# links are tubes, and would keep showing the tooltip of the previous one for lines.
hover=node_modules/three-render-objects/dist/three-render-objects.mjs
tubes='topObject?.isInstancedMesh ? state.intersection?.instanceId : null'
grep -qF "$tubes" "$hover" || { echo "three-render-objects changed: check the hover fix" >&2; exit 1; }
sed -i "s/$tubes/topObject?.isLineSegments ? Math.floor(state.intersection.index \/ 2) : $tubes/" "$hover"

npx esbuild entry.js --bundle --minify --format=iife --charset=ascii --legal-comments=inline \
    --banner:js="/* 3d-force-graph 1.82.0, three.js 0.188.0, three-spritetext 1.10.0 - see THIRD_PARTY_LICENSES.md. Built by scripts/dev/build_graph_vendor.sh */" \
    --outfile="$root/src/gui/assets/graph3d.vendor.js"
