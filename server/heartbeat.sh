#!/usr/bin/env bash
# One heartbeat: this server -> the script running on its Shelly plug.
#
# The password is read from a root-only netrc file, so it never shows up in `ps`.
# The stamp file is there so that a heartbeat which has quietly stopped can be seen.
# It lives in /run, which is emptied at boot, so an old "ok" cannot fool you.
set -euo pipefail

: "${PLUG_IP:?not set, see /etc/default/shelly-watchdog}"
SCRIPT_ID="${SCRIPT_ID:-1}"
NETRC="${NETRC:-/etc/shelly-watchdog.netrc}"
STAMP="${STAMP:-/run/shelly-watchdog.stamp}"

if curl -sf --max-time 10 --digest --netrc-file "$NETRC" \
     -o /dev/null "http://${PLUG_IP}/script/${SCRIPT_ID}/hb"; then
  printf 'ok %s\n' "$(date -Is)" > "$STAMP"
else
  rc=$?
  printf 'FAIL(%d) %s\n' "$rc" "$(date -Is)" > "$STAMP"
  exit "$rc"
fi
