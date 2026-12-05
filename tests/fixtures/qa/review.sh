#!/bin/sh
# The review service on the QA fixture, the one definition qa.toml's services.review and qc.toml's services.review both
# run: the real review-serve.py on reset.sh's review registry, Jev answered by the rules test's fake provider (serve.py).
# Box state isolated: HOME, XDG state and config under $QA_ROOT, no Herdr socket, so no provider file or records, but for
# reset.sh's fake wake provider: every owner is present, and each wake is a line in $QA_ROOT/wakes.log.
# Reads QA_ROOT, the state root reset.sh wrote, and PORT; runs from the repo holding this file.
set -eu
mkdir -p "$QA_ROOT/home" "$QA_ROOT/state" "$QA_ROOT/config"
cd "$(dirname "$0")/../../.."
exec env -u HERDR_SOCKET_PATH HOME="$QA_ROOT/home" XDG_STATE_HOME="$QA_ROOT/state" XDG_CONFIG_HOME="$QA_ROOT/config" python3 tests/fixtures/qa/serve.py "$QA_ROOT/serve/registry.toml" "$PORT"
