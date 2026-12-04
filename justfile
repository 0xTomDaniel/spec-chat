# The gate, one tier, and why there is no fast tier: AGENTS.md Commands. The run itself: scripts/run-tests.

set positional-arguments

default:
    @just --list

# Every test file, serially, with the leftover-process check after each (CI's test job runs this).
check:
    sh scripts/run-tests

# The test files named, through the same run: just test tests/design-set.py tests/runtime-place.mjs
test +files:
    sh scripts/run-tests "$@"
