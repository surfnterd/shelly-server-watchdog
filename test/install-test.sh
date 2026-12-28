#!/usr/bin/env bash
# Runs the real installer, with real systemd, against the pretend plug.
# It installs services, so it only runs on a throwaway machine such as a CI runner:
#   sudo CI=true test/install-test.sh
set -euo pipefail
[[ ${CI:-} == true && $EUID -eq 0 ]] || { echo "only for throwaway machines, see the top of this file"; exit 1; }
cd "$(dirname "$0")/.."

PLUG=127.0.0.1 SERVER=127.0.0.2 LIB=/usr/local/lib/shelly-watchdog
export SHELLY_PLUG_PW=a-test-password

plug() {      # start a fresh pretend plug, with the given faults
  systemctl stop fake-plug 2>/dev/null || true
  systemctl reset-failed fake-plug 2>/dev/null || true
  systemd-run -q --unit=fake-plug python3 "$PWD/test/fake_plug.py" 80 "$SHELLY_PLUG_PW" "$@"
  for _ in {1..20}; do curl -sf $PLUG/state >/dev/null && return; sleep 0.2; done
  echo "the pretend plug did not start"; exit 1
}
is() {        # is "what" EXPECTED ACTUAL
  if [[ $2 == "$3" ]]; then echo "ok   - $1"; else echo "FAIL - $1: expected '$2', got '$3'"; exit 1; fi
}
armed() { curl -s $PLUG/state | python3 -c '
import json, sys
print(" ".join("%s/%s" % (s["running"], s["enable"]) for s in json.load(sys.stdin)["scripts"].values()) or "no script")'; }
install() { if ./install.sh $PLUG $SERVER >/tmp/install.log 2>&1; then echo ok; else echo refused; fi; }
units() { systemctl is-enabled shelly-watchdog shelly-watchdog-health shelly-watchdog-heartbeat.timer 2>/dev/null | sort -u | xargs; }

plug
is "installs" ok "$(install)"
is "the plug is armed" True/True "$(armed)"
is "the services start at boot" enabled "$(units)"
is "the password file is private" 600 "$(stat -c %a /etc/shelly-watchdog.netrc)"
systemctl stop shelly-watchdog
is "a clean shutdown disarms the plug" False/False "$(armed)"
systemctl start shelly-watchdog
is "a boot arms it again" True/True "$(armed)"
is "a wrong password is refused" refused "$(SHELLY_PLUG_PW=wrong install)"
is "and the plug is still armed" True/True "$(armed)"

systemctl stop fake-plug
if ./install.sh --uninstall >/dev/null 2>&1; then R=ok; else R=refused; fi
is "no uninstall while the plug can't be reached" refused "$R"
is "and the services stay" enabled "$(units)"

plug no-poll
is "refuses if the plug can't reach the server" refused "$(install)"
is "and leaves the plug disarmed" False/False "$(armed)"
is "and nothing starts at boot" disabled "$(units)"

plug no-heartbeat
is "refuses if the heartbeat doesn't arrive" refused "$(install)"
is "and leaves the plug disarmed" False/False "$(armed)"

for fault in no-wifi gen1 no-password; do
  plug $fault
  is "refuses a plug with: $fault" refused "$(install)"
  is "and puts nothing on it" "no script" "$(armed)"
done

plug
is "installs again after all that" ok "$(install)"
./install.sh --uninstall >/dev/null
is "uninstall takes the script off the plug" "no script" "$(armed)"
is "uninstall removes the files" gone "$([[ -e $LIB || -e /etc/shelly-watchdog.netrc ]] && echo there || echo gone)"
systemctl stop fake-plug
echo "all good"
