#!/bin/sh
# No dependencies other than Python 3 and POSIX sh; no network or system modifications.
set -eu
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
python3 "$ROOT/scripts/validate_bundle.py"
python3 "$ROOT/scripts/plan_next.py" --wave W0 >/dev/null
python3 -m json.tool "$ROOT/contracts/tasks.json" >/dev/null
python3 -m json.tool "$ROOT/contracts/hardware-candidates.json" >/dev/null
printf '%s\n' 'OFFLINE_CHECK_PASS (not a production test)'
