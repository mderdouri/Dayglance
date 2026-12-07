#!/bin/sh
set -eu

dayglance_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
launcher="$dayglance_dir/launch-dayglance.sh"
if [ "$#" -gt 1 ]; then
  printf 'Usage: install-autostart.sh [CHROMIUM_PROFILE_DIR]\n' >&2
  exit 2
fi

install_kiosk_recovery_hook() {
  if ! command -v systemctl >/dev/null 2>&1 || ! systemctl --user cat dayglance-kiosk.service >/dev/null 2>&1; then
    printf 'No existing Dayglance kiosk user service; the desktop launcher recovery hook will be used.\n'
    return
  fi

  helper="$dayglance_dir/scripts/recover_chromium_profile_lock.py"
  if [ "$#" -eq 1 ]; then
    profile_dir=$1
  else
    data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
    profile_dir="$data_home/dayglance/chromium-profile"
  fi
  case "$profile_dir" in
    /*) ;;
    *) printf 'Chromium profile path must be absolute.\n' >&2; return 1 ;;
  esac
  if ! python3 -c 'import sys; sys.exit(1 if any(ord(character) < 32 or ord(character) == 127 for character in sys.argv[1]) else 0)' "$profile_dir"; then
    printf 'Chromium profile path cannot contain control characters.\n' >&2
    return 1
  fi
  quoted_helper=$(python3 -c 'import sys; value=sys.argv[1].replace("\\", "\\\\").replace("\"", "\\\"").replace("%", "%%"); print("\"" + value + "\"")' "$helper")
  quoted_profile=$(python3 -c 'import sys; value=sys.argv[1].replace("\\", "\\\\").replace("\"", "\\\"").replace("%", "%%"); print("\"" + value + "\"")' "$profile_dir")
  config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
  case "$config_home" in
    /*) ;;
    *) printf 'XDG_CONFIG_HOME must be absolute to install the kiosk recovery hook.\n' >&2; return 1 ;;
  esac
  unit_dir="$config_home/systemd/user/dayglance-kiosk.service.d"
  drop_in="$unit_dir/10-dayglance-profile-recovery.conf"
  mkdir -p "$unit_dir"
  original_umask=$(umask)
  umask 077
  temporary=$(mktemp "$unit_dir/.10-dayglance-profile-recovery.conf.XXXXXX")
  printf '[Service]\nExecStartPre=/usr/bin/python3 %s %s\n' "$quoted_helper" "$quoted_profile" > "$temporary"

  if [ -e "$drop_in" ] || [ -L "$drop_in" ]; then
    if [ -L "$drop_in" ] || [ ! -f "$drop_in" ] || ! cmp -s "$temporary" "$drop_in"; then
      rm -f -- "$temporary"
      printf 'Refusing to replace an existing kiosk-service recovery drop-in: %s\n' "$drop_in" >&2
      return 1
    fi
    rm -f -- "$temporary"
  else
    mv -- "$temporary" "$drop_in"
    chmod 600 "$drop_in"
  fi
  umask "$original_umask"
  systemctl --user daemon-reload
  printf 'Installed the stale-profile recovery hook for dayglance-kiosk.service.\n'
}

install_kiosk_recovery_hook "$@"

if printf '%s' "${XDG_CURRENT_DESKTOP:-}" | grep -qi labwc; then
  autostart_file="$HOME/.config/labwc/autostart"
  mkdir -p "$(dirname -- "$autostart_file")"
  if ! grep -Fq '# Dayglance managed startup' "$autostart_file" 2>/dev/null; then
    quoted_launcher=$(python3 -c 'import shlex,sys; print(shlex.quote(sys.argv[1]))' "$launcher")
    {
      [ ! -s "$autostart_file" ] || printf '\n'
      printf '\n# Dayglance managed startup\n/bin/sh %s &\n' "$quoted_launcher"
    } >> "$autostart_file"
  fi
else
  autostart_dir="$HOME/.config/autostart"
  mkdir -p "$autostart_dir"
  escaped_dayglance_dir=$(printf '%s' "$dayglance_dir" | sed 's/\\/\\\\/g; s/"/\\"/g')
  cat > "$autostart_dir/dayglance.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Dayglance
Comment=Start the Dayglance weather display at desktop login
Exec="/bin/sh" "$escaped_dayglance_dir/launch-dayglance.sh"
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
  chmod 600 "$autostart_dir/dayglance.desktop"
  autostart_file="$autostart_dir/dayglance.desktop"
fi
printf 'Installed the Dayglance desktop login entry at %s\n' "$autostart_file"
printf 'Open Dayglance Settings and enable “Start Dayglance when the desktop logs in”.\n'

