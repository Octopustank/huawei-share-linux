#!/usr/bin/env bash
# Install the Nautilus script and optionally the user service/DBus activation.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WITH_SERVICE=0
DRY_RUN=0
for argument in "$@"; do
    case "$argument" in
        --with-service) WITH_SERVICE=1 ;;
        --dry-run) DRY_RUN=1 ;;
        -h|--help)
            echo "usage: $0 [--with-service] [--dry-run]"
            exit 0
            ;;
        *) echo "unknown argument: $argument" >&2; exit 2 ;;
    esac
done

if [ -z "${HOME:-}" ]; then
    echo "HOME is not set" >&2
    exit 1
fi

locale="${LANGUAGE:-}${LC_ALL:-}${LC_MESSAGES:-}${LANG:-}"
case "$locale" in
    zh*|*zh_*) script_name="华为分享" ;;
    *) script_name="Huawei Share" ;;
esac

scripts_dir="${XDG_DATA_HOME:-$HOME/.local/share}/nautilus/scripts"
target="$scripts_dir/$script_name"
timestamp="$(date +%Y%m%d-%H%M%S)"

run() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf 'dry-run: %s\n' "$*"
    else
        "$@"
    fi
}

run mkdir -p "$scripts_dir"
if [ -e "$target" ]; then
    run cp -a "$target" "$target.bak.$timestamp"
fi
tmp="$(mktemp)"
trap 'rm -f "${tmp:-}" "${unit_tmp:-}" "${dbus_tmp:-}"' EXIT
sed "s|@PROJECT@|$ROOT|g" "$ROOT/scripts/nautilus-huawei-share.sh" > "$tmp"
run install -m 755 "$tmp" "$target"
echo "Nautilus script installed: $target"

if [ "$WITH_SERVICE" -eq 1 ]; then
    user_unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    dbus_dir="${XDG_DATA_HOME:-$HOME/.local/share}/dbus-1/services"
    command_dir="$HOME/.local/bin"
    run mkdir -p "$user_unit_dir" "$dbus_dir" "$command_dir"
    python_bin="$(command -v python3)"
    host_name="$(hostname)"
    unit_tmp="$(mktemp)"
    dbus_tmp="$(mktemp)"
    command_tmp="$(mktemp)"
    printf '#!/usr/bin/env bash\nexec %q "$@"\n' "$ROOT/bin/huawei-share" > "$command_tmp"
    trap 'rm -f "${tmp:-}" "${unit_tmp:-}" "${dbus_tmp:-}" "${command_tmp:-}"' EXIT
    sed -e "s|@PROJECT@|$ROOT|g" -e "s|@PYTHON@|$python_bin|g" -e "s|@NAME@|$host_name|g" \
        "$ROOT/systemd/huawei-share.service.in" > "$unit_tmp"
    sed -e "s|@PROJECT@|$ROOT|g" "$ROOT/dbus/io.github.octopustank.HuaweiShare.service.in" > "$dbus_tmp"
    run install -m 644 "$unit_tmp" "$user_unit_dir/huawei-share.service"
    run install -m 644 "$dbus_tmp" "$dbus_dir/io.github.octopustank.HuaweiShare.service"
    run install -m 755 "$command_tmp" "$command_dir/huawei-share"
    if [ "$DRY_RUN" -eq 0 ]; then
        systemctl --user daemon-reload || true
        systemctl --user enable huawei-share.service || true
        systemctl --user restart huawei-share.service || true
    fi
    echo "User service installed: $user_unit_dir/huawei-share.service"
    echo "Command wrapper installed: $command_dir/huawei-share (make sure $command_dir is in PATH)"
fi
