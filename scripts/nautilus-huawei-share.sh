#!/usr/bin/env bash
# Nautilus Scripts entry: selected files are passed as arguments.
set -euo pipefail
exec "@PROJECT@/bin/huawei-share" request-send -- "$@"
