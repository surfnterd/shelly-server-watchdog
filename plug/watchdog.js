// Shelly server watchdog. Runs ON the plug (Shelly Gen2 or newer, scripting engine).
//
// Power-cycles the server in this plug when the server has hung, using two signals:
//   1. heartbeat: the server calls this script's /hb page every 60 s
//   2. poll:      this script fetches a health page on the server
// Power is only cut when BOTH have been silent for DEAD_AFTER_MS. One silent signal
// means a broken timer or a crashed health page, not a dead server.
//
// Not ping: a kernel can go on answering ping while no program gets to run.
//
// Keep this file pure ASCII. The plug rejects the whole upload otherwise.

// ---- tunables -------------------------------------------------------------
let CFG = {
  // Filled in by the installer. Serve it from the host, not from a container.
  POLL_URL: "http://192.0.2.10:18080/health",

  CHECK_EVERY_MS: 60 * 1000,        // how often we evaluate the two signals
  POLL_EVERY_MS: 60 * 1000,         // how often we probe POLL_URL
  DEAD_AFTER_MS: 15 * 60 * 1000,    // a signal is "dead" after this much silence
  BOOT_GRACE_MS: 15 * 60 * 1000,    // no cycling for this long after script start
  OFF_SECONDS: 10,                  // how long power stays off during a cycle
  MAX_CYCLES_PER_HOUR: 2,           // hard cap against boot-looping a dead box
  SWITCH_ID: 0,
};

// ---- clock ----------------------------------------------------------------
// Never Date.now(). The plug's wall clock is wrong until it has reached a time
// server. When it then jumps forward by months, both signals look dead and a healthy
// server loses its power. Uptime only ever counts up, and restarts with the plug.
function nowMs() {
  let st = Shelly.getComponentStatus("sys");
  if (!st || typeof st.uptime !== "number") return 0;
  return st.uptime * 1000;
}

// ---- state ----------------------------------------------------------------
// Seeded to "now" so a freshly started script does not instantly consider both
// signals dead. BOOT_GRACE_MS is the real guard; this is belt and braces.
let startedAt = nowMs();
let lastHeartbeat = startedAt;
let lastPollOk = startedAt;
let cycling = false;
let cyclingSince = 0;

// ---- heartbeat receiver ---------------------------------------------------
// The box hits: http://<plug-ip>/script/<id>/hb
HTTPServer.registerEndpoint("hb", function (req, res) {
  lastHeartbeat = nowMs();
  res.code = 200;
  res.body = "ok";
  res.send();
});

// ---- poll leg -------------------------------------------------------------
function poll() {
  Shelly.call("HTTP.GET", { url: CFG.POLL_URL, timeout: 5 }, function (result, err) {
    // err === 0 means the RPC itself succeeded; then check the HTTP status.
    if (err === 0 && result && result.code === 200) {
      lastPollOk = nowMs();
    }
  });
}

// ---- cycle-rate limiting (survives script restart via KVS) ----------------
function withCycleBudget(cb) {
  Shelly.call("KVS.Get", { key: "wd_cycles" }, function (r, err) {
    let now = nowMs();
    let hist = [];
    if (err === 0 && r && r.value) {
      hist = JSON.parse(r.value);
    }
    // Keep only cycles inside the trailing hour.
    //
    // Timestamps are plug-uptime, not wall clock, so a plug reboot resets `now`
    // to ~0 and every stored entry becomes larger than `now`. Without the
    // `hist[i] <= now` guard, `now - hist[i]` goes negative, passes the "< 1
    // hour" test, and stale pre-reboot cycles are counted against the live
    // budget -- silently disarming the watchdog after a plug reboot.
    let recent = [];
    for (let i = 0; i < hist.length; i++) {
      if (hist[i] <= now && (now - hist[i]) < 60 * 60 * 1000) recent.push(hist[i]);
    }
    if (recent.length >= CFG.MAX_CYCLES_PER_HOUR) {
      print("watchdog: cycle budget exhausted (" + JSON.stringify(recent.length) +
            "/" + JSON.stringify(CFG.MAX_CYCLES_PER_HOUR) + " this hour) - standing down");
      cb(false);
      return;
    }
    recent.push(now);
    Shelly.call("KVS.Set", { key: "wd_cycles", value: JSON.stringify(recent) }, function () {
      cb(true);
    });
  });
}

// ---- the actual power cycle ----------------------------------------------
function cyclePower() {
  if (cycling) return;
  cycling = true;
  cyclingSince = nowMs();

  // No safety timer here. This function runs again on every check while the budget is
  // used up; one timer per run piles up until the engine stops with "Too many running
  // timers", and the watchdog is dead without a word. check() compares timestamps instead.
  withCycleBudget(function (allowed) {
    if (!allowed) {
      // Budget refused. If an earlier cycle's `on:true` was lost (dropped RPC,
      // plug reboot mid-cycle), the box is sitting dark and nothing else will
      // power it for the rest of the hour. Re-assert the relay unconditionally
      // -- harmless when it is already on.
      Shelly.call("Switch.Set", { id: CFG.SWITCH_ID, on: true });
      cycling = false;
      return;
    }

    print("watchdog: BOTH signals dead -> power cycling");
    Shelly.call("Switch.Set", { id: CFG.SWITCH_ID, on: false }, function () {
      Timer.set(CFG.OFF_SECONDS * 1000, false, function () {
        Shelly.call("Switch.Set", { id: CFG.SWITCH_ID, on: true }, function () {
          // Reset the clocks and the grace window: the box is booting, give it
          // BOOT_GRACE_MS to come back and start heartbeating before we judge again.
          let now = nowMs();
          startedAt = now;
          lastHeartbeat = now;
          lastPollOk = now;
          cycling = false;
          print("watchdog: power restored, grace window restarted");
        });
      });
    });
  });
}

// ---- wifi guard -----------------------------------------------------------
// A plug without Wi-Fi hears nothing from a perfectly healthy server. That happens
// every time the router restarts, so without this guard a router restart would cut
// the server's power. No network means no verdict.
function networkUp() {
  let w = Shelly.getComponentStatus("wifi");
  return !!(w && w.status === "got ip");
}

// ---- decision loop --------------------------------------------------------
function check() {
  let now = nowMs();

  // `cycling` is cleared inside callbacks. If one never comes back the flag would
  // stay set and the watchdog would be dead for good, so give up on it after a while.
  if (cycling && (now - cyclingSince) > (CFG.OFF_SECONDS + 25) * 1000) {
    print("watchdog: cycle did not complete in time - clearing flag, will retry");
    cycling = false;
  }

  if (now - startedAt < CFG.BOOT_GRACE_MS) return;   // still in grace
  if (cycling) return;

  if (!networkUp()) {
    // Our own wifi is down. Both signals will read dead; that tells us nothing
    // about the box. Treat the signals as fresh so we do not accumulate a false
    // "dead" streak that fires the instant wifi returns.
    lastHeartbeat = now;
    lastPollOk = now;
    print("watchdog: plug has no wifi - standing down (cannot judge the box)");
    return;
  }

  let hbDead = (now - lastHeartbeat) > CFG.DEAD_AFTER_MS;
  let pollDead = (now - lastPollOk) > CFG.DEAD_AFTER_MS;

  if (hbDead && pollDead) {
    cyclePower();
  } else if (hbDead || pollDead) {
    // Exactly one signal down = a component failed, not the box. Log, don't act.
    print("watchdog: single signal down (hb=" + JSON.stringify(!hbDead) +
          " poll=" + JSON.stringify(!pollDead) + ") - NOT cycling");
  }
}

Timer.set(CFG.POLL_EVERY_MS, true, poll);
Timer.set(CFG.CHECK_EVERY_MS, true, check);
poll();
print("watchdog: started, grace " + JSON.stringify(CFG.BOOT_GRACE_MS / 60000) + " min");
