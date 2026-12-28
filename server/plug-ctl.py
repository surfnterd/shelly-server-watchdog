#!/usr/bin/env python3
"""Control the watchdog script on the plug that feeds this server. Run as root.

  plug-ctl.py upload SERVER_IP [--rehearse]   put watchdog.js on the plug, NOT started
  plug-ctl.py arm        start watching (runs at every boot)
  plug-ctl.py disarm     stop watching (runs at every clean shutdown)
  plug-ctl.py status
  plug-ctl.py remove     stop it and delete it from the plug

Why arm and disarm exist: without them you could never switch the server off. The
plug would see silence, cut the power 15 minutes later, and the BIOS would boot it
again. A server that HANGS never runs its shutdown hook, so the plug stays armed.
"""
import os
import re
import sys
import time
import urllib.error
from pathlib import Path

# Imported from this script's own folder, which must be writable by root only.
from shelly_rpc import Shelly

NAME = "server-watchdog"
NETRC = os.environ.get("NETRC", "/etc/shelly-watchdog.netrc")
SCRIPT = Path(__file__).resolve().parent / "watchdog.js"
CHUNK = 1024                       # Script.PutCode takes about 1 KB per call

# After a power cut the router may boot slower than the server. One failed attempt
# would leave the plug disarmed with nobody told, so keep trying.
ARM_TRIES, ARM_DELAY = 20, 3


def connect():
    if not os.path.exists(NETRC):
        sys.exit("%s does not exist (run as root, or set NETRC)" % NETRC)
    for line in open(NETRC):
        p = line.split()
        if "machine" in p and "password" in p:
            return Shelly(p[p.index("machine") + 1], p[p.index("password") + 1])
    sys.exit("no plug password in %s" % NETRC)


def script_id(s):
    for sc in s.call("Script.List")["scripts"]:
        if sc["name"] == NAME:
            return sc["id"]
    return None


def need_id(s):
    sid = script_id(s)
    if sid is None:
        raise RuntimeError("no script called %r on %s, run the installer" % (NAME, s.host))
    return sid


def check_plug(s):
    """Refuse plugs on which the watchdog would be useless or dangerous."""
    info = s.call("Shelly.GetDeviceInfo")
    if info.get("gen", 1) < 2:
        sys.exit("this plug cannot run scripts (needs Shelly Gen2 or newer)")
    if not info.get("auth_en"):
        sys.exit("the plug has no password, so anybody on the network could switch the "
                 "server off. Set one on its web page (Settings > Authentication)")
    if s.call("Wifi.GetStatus").get("status") != "got ip":
        sys.exit("the plug is not on Wi-Fi. The watchdog stands down without Wi-Fi, "
                 "so on a wired-only device it would never fire.")
    # Many plugs ship with 'off': the server would stay dark after a plug reboot.
    s.call("Switch.SetConfig", {"id": 0, "config": {"initial_state": "on"}})
    if s.call("Switch.GetConfig", {"id": 0}).get("initial_state") != "on":
        sys.exit("could not set the plug's power-on default to 'on'")


def sub1(pattern, repl, code):
    code, n = re.subn(pattern, lambda m: repl, code)
    if n != 1:
        sys.exit("watchdog.js: expected exactly one %s, found %d" % (pattern, n))
    return code


def upload(s, server_ip, rehearse):
    code = SCRIPT.read_text(encoding="ascii")     # the plug rejects non-ASCII code
    port = os.environ.get("HEALTH_PORT", "18080")
    code = sub1(r'POLL_URL: "[^"]*"',
                'POLL_URL: "http://%s:%s/health"' % (server_ip, port), code)
    if rehearse:
        # Must stay well above the 60 s heartbeat, or a healthy server looks dead.
        code = sub1(r"DEAD_AFTER_MS: [^,]+", "DEAD_AFTER_MS: 150 * 1000", code)
        code = sub1(r"BOOT_GRACE_MS: [^,]+", "BOOT_GRACE_MS: 30 * 1000", code)
    check_plug(s)
    remove(s)
    sid = s.call("Script.Create", {"name": NAME})["id"]
    for i in range(0, len(code), CHUNK):
        s.call("Script.PutCode", {"id": sid, "code": code[i:i + CHUNK], "append": i > 0})
    # Not enabled yet: a plug that reboots now must not start watching a server
    # that is not sending heartbeats.
    s.call("Script.SetConfig", {"id": sid, "config": {"enable": False}})
    return sid


def arm(s):
    sid = need_id(s)
    s.call("Script.SetConfig", {"id": sid, "config": {"enable": True}})
    s.call("Script.Start", {"id": sid})
    if not s.call("Script.GetStatus", {"id": sid})["running"]:
        raise RuntimeError("the plug accepted the start, but the script is not running")


def disarm(s):
    sid = need_id(s)
    s.call("Script.Stop", {"id": sid})
    # Otherwise a plug that reboots while the server is off starts watching again.
    s.call("Script.SetConfig", {"id": sid, "config": {"enable": False}})


def remove(s):
    sid = script_id(s)
    if sid is None:
        return
    disarm(s)
    s.call("Script.Delete", {"id": sid})


def retry(fn):
    for i in range(1, ARM_TRIES + 1):
        try:
            return fn()
        except Exception as e:                      # noqa: BLE001
            if i == ARM_TRIES:
                sys.exit("FAILED after %d tries: %r" % (i, e))
            print("try %d/%d failed (%s)" % (i, ARM_TRIES, type(e).__name__), flush=True)
            time.sleep(ARM_DELAY)


def main():
    args = [a for a in sys.argv[1:] if a != "--rehearse"]
    action = args[0] if args else "status"
    s = connect()
    if action == "upload" and len(args) == 2:
        print(upload(s, args[1], "--rehearse" in sys.argv))
    elif action == "arm":
        retry(lambda: arm(s))
        print("ARMED: %s is watching this server" % s.host)
    elif action == "disarm":
        disarm(s)                                   # one try: shutdown cannot wait
        print("DISARMED: %s will not cut the power" % s.host)
    elif action == "remove":
        remove(s)
        print("removed from %s" % s.host)
    elif action == "status":
        st = s.call("Script.GetStatus", {"id": need_id(s)})
        sw = s.call("Switch.GetStatus", {"id": 0})
        print("plug %s: armed=%s relay_on=%s draw=%sW"
              % (s.host, st["running"], sw["output"], sw.get("apower")))
        sys.exit(0 if st["running"] else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        sys.exit("the plug refused the password" if e.code == 401 else "plug error: %s" % e)
    except OSError as e:
        sys.exit("cannot reach the plug: %s" % e)
    except RuntimeError as e:
        sys.exit(str(e))
