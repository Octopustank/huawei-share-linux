#!/usr/bin/env bash
# Nautilus Scripts entry: selected files are passed relative to the folder.
set -euo pipefail
args=()
for item in "$@"; do
    resolved="$(realpath -- "$item" 2>/dev/null || printf '%s' "$item")"
    args+=("$resolved")
done
exec "@PROJECT@/bin/huawei-share" request-send -- "${args[@]}"
