#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
test_dir=$(mktemp -d /tmp/dayglance-config-launch.XXXXXX)
test_project="$test_dir/project with spaces"
mock_bin="$test_dir/bin"
mkdir -p "$test_project" "$mock_bin"
cp "$project_dir/launch-dayglance.sh" "$project_dir/install-autostart.sh" "$project_dir/server.py" "$project_dir/weather_station.py" "$test_project/"
mkdir -p "$test_project/scripts"
cp "$project_dir/scripts/recover_chromium_profile_lock.py" "$test_project/scripts/"
test_log="$test_dir/browser-args.txt"

cleanup() {
  case "$test_dir" in /tmp/dayglance-config-launch.*) rm -rf -- "$test_dir" ;; esac
}
trap cleanup EXIT HUP INT TERM

if python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8080/api/device-settings", timeout=1)' >/dev/null 2>&1; then
  printf 'PORT_8080_ALREADY_IN_USE\n' >&2
  exit 2
fi

cat > "$mock_bin/chromium" <<'MOCK'
#!/bin/sh
printf '%s\n' "$@" > "$DAYGLANCE_TEST_ARGS"
python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8080/api/device-settings", timeout=2)'
MOCK
chmod 700 "$mock_bin/chromium"

cat > "$mock_bin/systemctl" <<'MOCK'
#!/bin/sh
case "$*" in
  "--user cat dayglance-kiosk.service") [ "${DAYGLANCE_TEST_KIOSK_UNIT:-false}" = true ] ;;
  "--user daemon-reload") printf 'reloaded\n' >> "$DAYGLANCE_TEST_SYSTEMCTL_LOG" ;;
  *) printf 'UNEXPECTED_SYSTEMCTL_CALL: %s\n' "$*" >&2; exit 2 ;;
esac
MOCK
chmod 700 "$mock_bin/systemctl"

run_launcher() {
  rm -f "$test_log"
  env PATH="$mock_bin:$PATH" XDG_STATE_HOME="$test_dir/state" XDG_DATA_HOME="$test_dir/data" DAYGLANCE_TEST_ARGS="$test_log" sh "$test_project/launch-dayglance.sh"
}

wait_for_server_to_stop() {
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if ! python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8080/api/device-settings", timeout=1)' >/dev/null 2>&1; then
      return
    fi
    sleep 1
  done
  printf 'TEST_SERVER_DID_NOT_STOP\n' >&2
  exit 1
}

printf '{"defaultLocation":null,"locations":[],"preferences":{},"startup":{"autoStart":false,"kiosk":true}}\n' > "$test_project/config.json"
run_launcher
[ ! -e "$test_log" ]
printf 'CONFIG_AUTO_START_DISABLED_OK\n'

printf '{"defaultLocation":null,"locations":[],"preferences":{},"startup":{"autoStart":true,"kiosk":false}}\n' > "$test_project/config.json"
test_profile="$test_dir/data/dayglance/chromium-profile"
mkdir -p "$test_profile"
for singleton_name in SingletonCookie SingletonSocket SingletonLock; do
  ln -s old-host-1234 "$test_profile/$singleton_name"
done
run_launcher
grep -Fx -- '--start-maximized' "$test_log" >/dev/null
for singleton_name in SingletonCookie SingletonSocket SingletonLock; do
  [ ! -L "$test_profile/$singleton_name" ]
done
if grep -Fx -- '--kiosk' "$test_log" >/dev/null; then
  printf 'KIOSK_FLAG_PRESENT_IN_CONFIG_WINDOWED_MODE\n' >&2
  exit 1
fi
printf 'CONFIG_WINDOWED_START_OK\n'
wait_for_server_to_stop

printf '{"autoStart":true,"kiosk":true}\n' > "$test_project/device-settings.json"
run_launcher
grep -Fx -- '--kiosk' "$test_log" >/dev/null
printf 'DEVICE_OVERRIDE_KIOSK_START_OK\n'
wait_for_server_to_stop

printf '{"autoStart":false,"kiosk":false}\n' > "$test_project/device-settings.json"
run_launcher
[ ! -e "$test_log" ]
printf 'DEVICE_OVERRIDE_AUTO_START_OFF_OK\n'

test_home="$test_dir/install-home"
test_config="$test_dir/install-config"
systemctl_log="$test_dir/systemctl-calls.txt"
env PATH="$mock_bin:$PATH" HOME="$test_home" XDG_CONFIG_HOME="$test_config" XDG_CURRENT_DESKTOP=labwc DAYGLANCE_TEST_KIOSK_UNIT=true DAYGLANCE_TEST_SYSTEMCTL_LOG="$systemctl_log" sh "$test_project/install-autostart.sh" >/dev/null
recovery_drop_in="$test_config/systemd/user/dayglance-kiosk.service.d/10-dayglance-profile-recovery.conf"
grep -F -- 'ExecStartPre=/usr/bin/python3' "$recovery_drop_in" >/dev/null
grep -F -- "$test_project/scripts/recover_chromium_profile_lock.py" "$recovery_drop_in" >/dev/null
if command -v systemd-analyze >/dev/null 2>&1; then
  kiosk_unit="$test_config/systemd/user/dayglance-kiosk.service"
  cat > "$kiosk_unit" <<'UNIT'
[Unit]
Description=Dayglance kiosk recovery test
[Service]
Type=simple
ExecStart=/usr/bin/sleep infinity
UNIT
  systemd-analyze --user verify "$kiosk_unit"
  printf 'SYSTEMD_KIOSK_RECOVERY_DROP_IN_SYNTAX_OK\n'
fi
env PATH="$mock_bin:$PATH" HOME="$test_home" XDG_CONFIG_HOME="$test_config" XDG_CURRENT_DESKTOP=labwc DAYGLANCE_TEST_KIOSK_UNIT=true DAYGLANCE_TEST_SYSTEMCTL_LOG="$systemctl_log" sh "$test_project/install-autostart.sh" >/dev/null
[ "$(grep -c '^ExecStartPre=' "$recovery_drop_in")" -eq 1 ]
[ "$(wc -l < "$systemctl_log")" -eq 2 ]
printf 'KIOSK_SERVICE_RECOVERY_HOOK_INSTALLS_IDEMPOTENTLY_OK\n'

custom_profile="$test_dir/custom chromium profile"
custom_config="$test_dir/custom-config"
env PATH="$mock_bin:$PATH" HOME="$test_home" XDG_CONFIG_HOME="$custom_config" XDG_CURRENT_DESKTOP=labwc DAYGLANCE_TEST_KIOSK_UNIT=true DAYGLANCE_TEST_SYSTEMCTL_LOG="$systemctl_log" sh "$test_project/install-autostart.sh" "$custom_profile" >/dev/null
custom_drop_in="$custom_config/systemd/user/dayglance-kiosk.service.d/10-dayglance-profile-recovery.conf"
grep -F -- "\"$custom_profile\"" "$custom_drop_in" >/dev/null
if command -v systemd-analyze >/dev/null 2>&1; then
  custom_unit="$custom_config/systemd/user/dayglance-kiosk.service"
  cat > "$custom_unit" <<'UNIT'
[Unit]
Description=Dayglance custom-profile kiosk recovery test
[Service]
Type=simple
ExecStart=/usr/bin/sleep infinity
UNIT
  systemd-analyze --user verify "$custom_unit"
fi
printf 'KIOSK_SERVICE_RECOVERY_HOOK_QUOTES_CUSTOM_PROFILE_OK\n'

newline_config="$test_dir/newline-config"
newline_profile="$test_dir/profile
ExecStartPre=/bin/false"
if env PATH="$mock_bin:$PATH" HOME="$test_home" XDG_CONFIG_HOME="$newline_config" XDG_CURRENT_DESKTOP=labwc DAYGLANCE_TEST_KIOSK_UNIT=true DAYGLANCE_TEST_SYSTEMCTL_LOG="$systemctl_log" sh "$test_project/install-autostart.sh" "$newline_profile" >/dev/null 2>&1; then
  printf 'KIOSK_RECOVERY_HOOK_ACCEPTED_PROFILE_CONTROL_CHARACTER\n' >&2
  exit 1
fi
[ ! -e "$newline_config/systemd/user/dayglance-kiosk.service.d/10-dayglance-profile-recovery.conf" ]
printf 'KIOSK_SERVICE_RECOVERY_HOOK_REJECTS_CONTROL_CHARACTERS_OK\n'

conflict_home="$test_dir/conflict-home"
conflict_config="$test_dir/conflict-config"
conflict_dir="$conflict_config/systemd/user/dayglance-kiosk.service.d"
mkdir -p "$conflict_dir"
conflict_drop_in="$conflict_dir/10-dayglance-profile-recovery.conf"
printf 'Existing=keep\n' > "$conflict_drop_in"
if env PATH="$mock_bin:$PATH" HOME="$conflict_home" XDG_CONFIG_HOME="$conflict_config" XDG_CURRENT_DESKTOP=labwc DAYGLANCE_TEST_KIOSK_UNIT=true DAYGLANCE_TEST_SYSTEMCTL_LOG="$systemctl_log" sh "$test_project/install-autostart.sh" >/dev/null 2>&1; then
  printf 'KIOSK_RECOVERY_HOOK_OVERWROTE_EXISTING_DROP_IN\n' >&2
  exit 1
fi
[ "$(cat "$conflict_drop_in")" = 'Existing=keep' ]
printf 'KIOSK_SERVICE_RECOVERY_HOOK_PRESERVES_CONFLICTING_DROP_IN_OK\n'

no_service_home="$test_dir/no-service-home"
no_service_config="$test_dir/no-service-config"
env PATH="$mock_bin:$PATH" HOME="$no_service_home" XDG_CONFIG_HOME="$no_service_config" XDG_CURRENT_DESKTOP=labwc DAYGLANCE_TEST_KIOSK_UNIT=false DAYGLANCE_TEST_SYSTEMCTL_LOG="$systemctl_log" sh "$test_project/install-autostart.sh" >/dev/null
[ ! -e "$no_service_config/systemd/user/dayglance-kiosk.service.d/10-dayglance-profile-recovery.conf" ]
printf 'NO_KIOSK_SERVICE_SKIPS_RECOVERY_DROP_IN_OK\n'
