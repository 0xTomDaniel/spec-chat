#!/bin/sh
# A qc.toml browser demo: runs the browser test it is given under node (AGENTS.md, Browser tests), playwright-core at
# PLAYWRIGHT_CORE, else the box's install at the pinned release beside the kit's headless Chromium shell, outside any
# repo and cache, so the qc sandbox reaches it. Exits 77, not run here, when neither resolves.
# usage: sh tests/fixtures/browser-demo.sh tests/<name>.mjs
set -eu
: "${PLAYWRIGHT_CORE:=${XDG_DATA_HOME:-$HOME/.local/share}/octo-feather/node/playwright-core@1.64.1/node_modules/playwright-core}"
export PLAYWRIGHT_CORE
if ! node -e 'require.resolve(process.env.PLAYWRIGHT_CORE)' 2>/dev/null; then
  echo "playwright-core not found at $PLAYWRIGHT_CORE: install it (AGENTS.md, Browser tests)" >&2
  exit 77
fi
exec node "$@"
