# shelly-server-watchdog

[![tests](https://github.com/surfnterd/shelly-server-watchdog/actions/workflows/test.yml/badge.svg)](https://github.com/surfnterd/shelly-server-watchdog/actions/workflows/test.yml)

Your home server hangs while you are out. Nothing answers, and the only cure is to pull the plug and put it back. This makes a Shelly smart plug do that by itself: no cloud, no phone, no second computer.

I built it for my own server and NAS, and it has run on both since July 2026. That month the server froze solid on three different nights around 3 am. Each time the plug noticed and cut the power, and about 16 minutes after the freeze the server was running again. Nobody touched it.

## How it decides

A small script runs on the plug itself and watches two signals:

| Signal | Direction | What silences it |
|---|---|---|
| Heartbeat, every minute | server → plug | a hang, or just a broken timer |
| Health page, every minute | plug → server | a hang, or just a crashed web process |

It only cuts the power when **both** have been silent for 15 minutes. If one goes quiet, that is a broken part and not a dead server, so it leaves the power alone.

```mermaid
%%{init: {"sequence": {"mirrorActors": false}}}%%
sequenceDiagram
    participant S as Server
    participant P as Shelly plug
    Note over S,P: All well
    S->>P: heartbeat, every minute
    P->>S: health page? every minute
    S-->>P: alive
    Note over S,P: One signal stops
    S--xP: no heartbeat
    P->>S: health page?
    S-->>P: alive
    Note over P: power stays on
    Note over S,P: The server hangs
    S--xP: no heartbeat
    P-xS: health page? no answer
    Note over P: both silent for 15 minutes
    P->>S: power off, 10 seconds, power on
    Note over S: boots
```

It doesn't use ping. A kernel can go on answering ping when no program gets to run any more, which is exactly the hang you want to catch.

It also:

- **does nothing while the plug has no Wi-Fi**, so restarting your router doesn't cut the server's power
- **switches itself off when you shut the server down properly**, so the server stays off, and back on at the next boot. A server that hangs never gets to do that, so the plug stays on guard.
- **waits 15 minutes after each power cycle**, and does at most 2 per hour
- **ignores the plug's clock**, which can be months wrong until it has found a time server

## What you need

- A Shelly plug that can run scripts: Gen2 or newer, on Wi-Fi. I use the Plus Plug UK, on firmware 1.4.4 and later 2.0.0. Others should work, but I haven't tried them.
- A password set on the plug (its web page, Settings > Authentication). Without one, anybody on your network can switch your server off.
- Fixed IP addresses for the plug and the server.
- A Linux server with systemd, Python 3 and curl. For TrueNAS see below.
- **A server that starts by itself when the power comes back.** In the BIOS this is usually called "Restore on AC Power Loss", and you want "Power On". Without it, this tool turns a hang into a server that is off until you get home. To test it: shut the server down, then switch the plug off and on again on its web page. The server should start.

One plug per server, and only that server's heartbeat goes to it.

## Rehearse with a lamp first

Leave the server in its normal socket and put a lamp in the plug. Give the installer the plug's IP address first, then the server's:

```sh
git clone https://github.com/surfnterd/shelly-server-watchdog
cd shelly-server-watchdog
sudo ./install.sh 192.168.1.50 192.168.1.10 --rehearse
```

`--rehearse` uses short timings: 2.5 minutes of silence instead of 15.

1. Stop one signal. The lamp must **stay on**. Give it 5 minutes.
   ```sh
   sudo systemctl stop shelly-watchdog-heartbeat.timer
   ```
2. Stop the other one too. The lamp should go off within about 4 minutes, and on again 10 seconds later.
   ```sh
   sudo systemctl stop shelly-watchdog-health
   ```

With both signals stopped the lamp goes on blinking off, up to twice an hour, until you run the installer again.

## Use it for real

Run the installer again without `--rehearse`, shut the server down, move it to the plug, and start it:

```sh
sudo ./install.sh 192.168.1.50 192.168.1.10
```

The installer only leaves the plug armed if it has seen both signals work. If your firewall blocks the plug, it says so, and stops with the plug disarmed. (The plug needs to reach TCP port 18080 on the server.)

Check on it at any time:

```sh
sudo /usr/local/lib/shelly-watchdog/plug-ctl.py status    # armed? relay on? watts?
cat /run/shelly-watchdog.stamp                            # last heartbeat
curl http://192.168.1.10:18080/stats                      # last time the plug asked
```

If one signal breaks and you don't notice, you are down to a single signal, and then any hiccup in that one can cut the power. Point whatever monitoring you have at those three.

To switch it off for a while, `sudo systemctl stop shelly-watchdog`, and `start` to switch it on again. If you change the plug's password, run the installer again.

To remove it: `sudo ./install.sh --uninstall`. It takes the script off the plug first, and refuses to go on if it can't reach the plug.

## Know this before you rely on it

- **It is a hard power cut.** Anything not yet written to disk is lost, and databases don't enjoy it. It is meant for a server that is already gone.
- **It can't tell a hung server from a cut cable.** If the plug has Wi-Fi but can't reach the server for 15 minutes (a dead switch, an access point that lost its cable, a bad firewall change), it cuts the power of a healthy server, and again up to twice an hour until the network is back.
- **The server has to be up within 15 minutes.** If yours can take longer, for example to check big disks after a power cut, raise `BOOT_GRACE_MS` in `plug/watchdog.js` before you install, or it gets cut again half-way.
- **Stop it before you repair the server.** The plug can't know that you are running a memory test or booting from a USB stick. If the server is already down, stop the script on the plug's web page.
- **It never gives up.** A server that can't boot gets up to 2 power cuts an hour until you step in. After a rescue, find out why it hung.
- **If you switch the relay off in the Shelly app, the watchdog may switch it on again** once 15 minutes have passed. To keep a server off, shut it down properly, or stop the script on the plug. The shutdown tells the plug once: if the plug can't be reached at that moment, it stays armed and starts the server again.
- **It sleeps during a clean restart**, from shutdown until the server is up again. If the server gets stuck in between, nothing rescues it.
- **If a UPS shuts your server down, the plug is disarmed too.** Should the power return before the UPS switches its output off, the server never sees a power cut and stays off.
- **Don't use it on a machine that sleeps or hibernates.** A sleeping server looks exactly like a dead one.
- **It won't catch a server that is only half stuck.** As long as either signal gets through, the server counts as alive. The health page runs from memory, so it can go on answering after the system disk has died.

## TrueNAS

TrueNAS replaces its system files on every update, so the installer isn't for it. My NAS runs the same parts from the web interface (System > Advanced Settings). This is an outline and not a tested recipe:

Put the files from `server/` and `plug/watchdog.js` in one folder on a pool, writable by root only. Here that is `/mnt/tank/watchdog`. Add a file `netrc` (mode 600) with `machine PLUG_IP login admin password PLUG_PASSWORD`. Then, as root:

```sh
cd /mnt/tank/watchdog
NETRC=$PWD/netrc ./plug-ctl.py upload SERVER_IP     # prints the script's id
```

Add these three, with your own addresses and that id:

- post-init command, timeout 300:
  ```sh
  systemd-run --unit=watchdog-health -p Restart=always /mnt/tank/watchdog/box-health.py; systemd-run --unit=watchdog-arm -p Restart=on-failure -p RestartSec=60 --setenv=NETRC=/mnt/tank/watchdog/netrc /mnt/tank/watchdog/plug-ctl.py arm
  ```
  The second part keeps trying if your router starts slower than the NAS.
- shutdown command:
  ```sh
  NETRC=/mnt/tank/watchdog/netrc /mnt/tank/watchdog/plug-ctl.py disarm
  ```
- cron job, every minute, as root:
  ```sh
  NETRC=/mnt/tank/watchdog/netrc PLUG_IP=192.168.1.51 SCRIPT_ID=1 /mnt/tank/watchdog/heartbeat.sh
  ```

Nothing checks the two signals for you here, so look at `/run/shelly-watchdog.stamp` and the `/stats` page yourself before you put the NAS in the plug.

## What has been tested

- The plug script is, apart from its comments, the one running on my own plugs. The July rescues were by a slightly older version of it.
- `test/watchdog.test.js` runs that script against a simulated plug and clock: `node --test test/watchdog.test.js`.
- `test/install-test.sh` runs the real installer against a pretend plug (`test/fake_plug.py`), including a wrong password, a blocked firewall and a plug that can't be reached. It installs services, so it only runs on a throwaway machine. GitHub runs it on Ubuntu after every change, and I ran it on Debian 13.
- The installer is a tidied-up version of my own setup and has **not yet been run against a real plug**, so do the lamp rehearsal. If something is off, please open an issue.

## Something else you may want

For a router instead of a server, look at [shelly-defibrillator](https://github.com/westlund/shelly-defibrillator) or Shelly's own [router-watchdog](https://github.com/ALLTERCO/shelly-script-examples/blob/main/networking/router-watchdog.shelly.js) example. They need nothing installed on the other side.

## Licence

MIT. Not connected to Shelly.
