#!/bin/sh
# Own the terminal review control state. Raw watchers are detection-only.
# usage:
#   review-control.sh yielded REVIEW_ROOT CURSOR_NAME [TIMEOUT_S] [POLL_S]
#   review-control.sh manual
set -eu

MODE=${1:-}
SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
WATCH="$SCRIPT_DIR/watch-specs.sh"
CONTROL="$SCRIPT_DIR/../assets/control.py"

case "$MODE" in
  manual)
    [ "$#" -eq 1 ] || {
      echo "review-control: manual takes no additional arguments" >&2
      exit 2
    }
    echo "control=manual-resume final=allowed; new human chat message required"
    exit 0
    ;;
  yielded)
    [ "$#" -ge 3 ] && [ "$#" -le 5 ] || {
      echo "usage: review-control.sh yielded REVIEW_ROOT CURSOR_NAME [TIMEOUT_S] [POLL_S]" >&2
      exit 2
    }
    ROOT=$(CDPATH= cd "$2" && pwd)
    CURSOR=$3
    TIMEOUT=${4:-3600}
    POLL=${5:-3}
    # The claim (assets/control.py) is held by this process, the watcher it runs, for the loop's life.
    SPEC_CHAT_WATCH_OWNER=turn-yielded exec python3 "$CONTROL" claim "$ROOT" "$CURSOR" \
      sh -c 'echo "control=turn-yielded final=forbidden wake-owner=same-turn"; exec "$@"' sh \
      "$WATCH" "$ROOT" "$CURSOR" "$TIMEOUT" "$POLL"
    ;;
  *)
    echo "usage: review-control.sh yielded|manual ..." >&2
    exit 2
    ;;
esac
