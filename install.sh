#!/usr/bin/env bash
# Set up the watchdog on a Linux server with systemd.
#
#   sudo ./install.sh PLUG_IP SERVER_IP              the real thing (15 min timings)
#   sudo ./install.sh PLUG_IP SERVER_IP --rehearse   short timings, lamp in the plug
#   sudo ./install.sh --uninstall
#
# It asks for the plug's password, or reads it from $SHELLY_PLUG_PW.
# The plug is only left armed if both signals were seen working.
set -euo pipefail
cd "$(dirname "$0")"

LIB=/usr/local/lib/shelly-watchdog
NETRC=/etc/shelly-watchdog.netrc
DEFAULTS=/etc/default/shelly-watchdog
UNITS=/etc/systemd/system
PORT=18080

die() { echo "ERROR: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "run with sudo"

if [[ "${1:-}" == "--uninstall" ]]; then
  # The plug first. Taking away the heartbeat and the health page while the plug is
  # still armed would get a healthy server's power cut 15 minutes later.
  if [[ -f $LIB/plug-ctl.py ]] && ! python3 "$LIB/plug-ctl.py" remove; then
    die "could not reach the plug, so NOTHING was removed. If the plug is gone for
good, delete the script 'server-watchdog' in its web page (or factory reset it) and run:
  sudo rm $LIB/plug-ctl.py && sudo $0 --uninstall"
  fi
  systemctl disable --now shelly-watchdog.service shelly-watchdog-heartbeat.timer \
    shelly-watchdog-health.service 2>/dev/null || true
  systemctl reset-failed shelly-watchdog.service 2>/dev/null || true
  rm -rf "$LIB" "$NETRC" "$DEFAULTS" $UNITS/shelly-watchdog{,-heartbeat,-health}.service \
    $UNITS/shelly-watchdog-heartbeat.timer /run/shelly-watchdog.stamp
  systemctl daemon-reload
  echo "uninstalled"
  exit 0
fi

PLUG_IP="${1:-}" SERVER_IP="${2:-}" REHEARSE="${3:-}"
ip4='^[0-9]{1,3}(\.[0-9]{1,3}){3}$'
[[ $PLUG_IP =~ $ip4 && $SERVER_IP =~ $ip4 && $REHEARSE =~ ^(--rehearse)?$ ]] \
  || die "usage: sudo ./install.sh PLUG_IP SERVER_IP [--rehearse]"
[[ $PLUG_IP != "$SERVER_IP" ]] || die "the plug and the server have the same address"
for c in python3 curl systemctl; do command -v $c >/dev/null || die "$c is missing"; done

if [[ -f $DEFAULTS ]] && ! grep -qx "PLUG_IP=$PLUG_IP" "$DEFAULTS"; then
  die "this server is already set up with another plug. Run --uninstall first, or that
plug stays armed without a heartbeat"
fi

PW="${SHELLY_PLUG_PW:-}"
if [[ -z $PW ]]; then read -rsp "Password of the plug (it will not show): " PW; echo; fi
[[ -n $PW ]] || die "set a password on the plug first (its web page, Settings > Authentication)"
[[ $PW != *[[:space:]\"\\\#]* ]] || die "use a plug password without spaces, quotes, # or backslashes"

echo "1/4 copying files"
# Root runs these, so they live where only root can change them.
install -d -m 0755 "$LIB"
install -m 0755 server/plug-ctl.py server/box-health.py server/heartbeat.sh "$LIB/"
install -m 0644 server/shelly_rpc.py plug/watchdog.js "$LIB/"
# A new password only replaces the old one once the plug has accepted it.
NEW="$(mktemp "$NETRC.XXXXXX")"
trap 'rm -f "$NEW"' EXIT
printf 'machine %s login admin password %s\n' "$PLUG_IP" "$PW" > "$NEW"    # mktemp made it 0600
unset PW

echo "2/4 putting the script on the plug (not started yet)"
# $REHEARSE is empty or one word
# shellcheck disable=SC2086
SCRIPT_ID="$(NETRC=$NEW HEALTH_PORT=$PORT python3 "$LIB/plug-ctl.py" upload "$SERVER_IP" $REHEARSE)" \
  || die "upload failed. The plug may not be watching this server now, so fix this and
run the installer again"
mv "$NEW" "$NETRC"
printf 'PLUG_IP=%s\nSCRIPT_ID=%s\nHEALTH_BIND=%s\nHEALTH_PORT=%s\n' \
  "$PLUG_IP" "$SCRIPT_ID" "$SERVER_IP" "$PORT" > "$DEFAULTS"

cat > $UNITS/shelly-watchdog-health.service <<UNIT
[Unit]
Description=Health page for the Shelly plug watchdog
Wants=network-online.target
After=network-online.target
# keep trying for ever if the address is not up yet
StartLimitIntervalSec=0

[Service]
EnvironmentFile=$DEFAULTS
ExecStart=/usr/bin/env python3 $LIB/box-health.py
Restart=always
RestartSec=2
DynamicUser=yes

[Install]
WantedBy=multi-user.target
UNIT

cat > $UNITS/shelly-watchdog-heartbeat.service <<UNIT
[Unit]
Description=Heartbeat to the Shelly plug
After=network-online.target

[Service]
Type=oneshot
EnvironmentFile=$DEFAULTS
ExecStart=$LIB/heartbeat.sh
UNIT

cat > $UNITS/shelly-watchdog-heartbeat.timer <<UNIT
[Unit]
Description=Heartbeat to the Shelly plug every minute

[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s

[Install]
WantedBy=timers.target
UNIT

# systemd stops units in reverse order, so After=network-online.target means the
# disarm at shutdown still has a network to reach the plug with.
cat > $UNITS/shelly-watchdog.service <<UNIT
[Unit]
Description=Arm the Shelly plug watchdog at boot, disarm it at shutdown
Wants=network-online.target
After=network-online.target shelly-watchdog-health.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/env python3 $LIB/plug-ctl.py arm
ExecStop=/usr/bin/env python3 $LIB/plug-ctl.py disarm
# If the router boots slower than the server, keep trying. While this unit is failed
# the plug may be disarmed, and a clean shutdown would not disarm it either.
Restart=on-failure
RestartSec=60
# longer than arm's own retries (20 tries, each up to about 13 s)
TimeoutStartSec=300
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload

echo "3/4 checking both signals"
undo() {
  python3 "$LIB/plug-ctl.py" disarm || echo "WARNING: could not disarm the plug. Unplug the server from it." >&2
  # All three. If only the arming were left on, the next boot would arm the plug
  # against a server that sends no signals.
  systemctl disable --now shelly-watchdog.service shelly-watchdog-heartbeat.timer \
    shelly-watchdog-health.service 2>/dev/null || true
  die "$1"
}
polls() { curl -sf --max-time 5 "http://$SERVER_IP:$PORT/stats" | sed -n 's/^polls=\([0-9]*\).*/\1/p'; }

systemctl enable shelly-watchdog-health.service 2>/dev/null
systemctl restart shelly-watchdog-health.service
for _ in {1..10}; do BEFORE="$(polls || true)"; [[ -n $BEFORE ]] && break; sleep 1; done
[[ -n $BEFORE ]] || undo "the health page did not start (journalctl -u shelly-watchdog-health)"

python3 "$LIB/plug-ctl.py" arm || undo "could not start the script on the plug"
systemctl start shelly-watchdog-heartbeat.service \
  || undo "the heartbeat did not reach the plug (cat /run/shelly-watchdog.stamp)"
echo "    server -> plug: ok"
for _ in {1..20}; do NOW="$(polls || true)"; [[ ${NOW:-0} -gt $BEFORE ]] && break; sleep 1; done
[[ ${NOW:-0} -gt $BEFORE ]] || undo "the plug cannot reach this server.
Let $PLUG_IP reach TCP port $PORT in the firewall, then run this again"
echo "    plug -> server: ok"

echo "4/4 switching it on for every boot"
systemctl enable --now shelly-watchdog-heartbeat.timer shelly-watchdog.service 2>/dev/null \
  || undo "systemd did not accept the units"
python3 "$LIB/plug-ctl.py" status
if [[ -n $REHEARSE ]]; then
  echo "Rehearsal timings are on. Run this again without --rehearse before real use."
else
  echo "Now prove that the server starts by itself after a power cut (see README)."
fi
