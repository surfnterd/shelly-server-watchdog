// Runs plug/watchdog.js against a simulated plug and a simulated clock.
//   node --test test/watchdog.test.js
// It tests the decisions, not the hardware. Do the rehearsal in the README for that.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const CODE = fs.readFileSync(path.join(__dirname, "../plug/watchdog.js"), "utf8");
const MIN = 60;

function plug(opts = {}) {
  const p = {
    now: opts.uptime || 5, kvs: opts.kvs || {}, wifi: "got ip",
    beating: true, serving: true, relay: true, cuts: [], restores: [],
    drop: () => false, timers: [], maxTimers: 0, hb: null,
  };
  const call = (method, params, cb) => {
    let result = {}, err = 0;
    if (method === "HTTP.GET") {
      if (p.serving) result = { code: 200 }; else { result = null; err = -114; }
    } else if (method === "KVS.Get") {
      if (params.key in p.kvs) result = { value: p.kvs[params.key] }; else { result = null; err = -105; }
    } else if (method === "KVS.Set") {
      p.kvs[params.key] = params.value;
    } else if (method === "Switch.Set") {
      if (p.drop(params)) return;                 // the call is lost, no callback
      if (p.relay && !params.on) p.cuts.push(p.now);
      if (!p.relay && params.on) p.restores.push(p.now);
      p.relay = params.on;
    } else throw new Error("unexpected call " + method);
    if (cb) cb(result, err);
  };
  vm.runInNewContext(CODE, {
    print() {}, JSON,
    Date: { now() { throw new Error("the wall clock must not be used"); } },
    Shelly: {
      call,
      getComponentStatus: (c) => (c === "sys" ? { uptime: p.now } : { status: p.wifi }),
    },
    HTTPServer: { registerEndpoint: (name, fn) => { p.hb = fn; } },
    Timer: {
      set(ms, repeat, fn) {
        p.timers.push({ at: p.now + ms / 1000, every: ms / 1000, repeat, fn });
        p.maxTimers = Math.max(p.maxTimers, p.timers.length);
      },
    },
  });
  p.run = (seconds) => {
    for (const end = p.now + seconds; p.now < end;) {
      p.now += 1;
      if (p.beating && p.now % 60 === 0) p.hb({}, { send() {} });
      for (const t of p.timers.slice()) {
        if (t.at > p.now) continue;
        if (t.repeat) t.at += t.every; else p.timers.splice(p.timers.indexOf(t), 1);
        t.fn();
      }
    }
  };
  p.hang = () => { p.beating = p.serving = false; };
  return p;
}

test("a healthy server is left alone", () => {
  const p = plug(); p.run(24 * 60 * MIN);
  assert.equal(p.cuts.length, 0);
});

test("a dead heartbeat alone does not cut the power", () => {
  const p = plug(); p.run(20 * MIN); p.beating = false; p.run(6 * 60 * MIN);
  assert.equal(p.cuts.length, 0);
});

test("a dead health page alone does not cut the power", () => {
  const p = plug(); p.run(20 * MIN); p.serving = false; p.run(6 * 60 * MIN);
  assert.equal(p.cuts.length, 0);
});

test("a hung server is power-cycled after about 15 minutes, off for 10 seconds", () => {
  const p = plug(); p.run(60 * MIN); p.hang();
  const hungAt = p.now; p.run(18 * MIN);
  assert.equal(p.cuts.length, 1);
  assert.ok(p.cuts[0] - hungAt > 14 * MIN && p.cuts[0] - hungAt <= 17 * MIN);
  assert.equal(p.restores[0] - p.cuts[0], 10);
  assert.equal(p.relay, true);
});

test("a server that comes back is not cut again", () => {
  const p = plug(); p.run(60 * MIN); p.hang(); p.run(18 * MIN);
  p.beating = p.serving = true; p.run(12 * 60 * MIN);
  assert.equal(p.cuts.length, 1);
});

test("a server that never comes back gets at most 2 cuts in any hour", () => {
  const p = plug(); p.run(20 * MIN); p.hang(); p.run(24 * 60 * MIN);
  for (const c of p.cuts) {
    assert.ok(p.cuts.filter((x) => x >= c && x < c + 60 * MIN).length <= 2);
  }
  assert.ok(p.cuts.length > 24, "it keeps trying");
  assert.equal(p.relay, true);
});

test("nothing happens while the plug has no Wi-Fi, nor the moment it returns", () => {
  const p = plug(); p.run(60 * MIN);
  p.wifi = "disconnected"; p.hang(); p.run(3 * 60 * MIN);
  assert.equal(p.cuts.length, 0);
  p.wifi = "got ip"; p.run(10 * MIN);
  assert.equal(p.cuts.length, 0);
  p.beating = p.serving = true; p.run(60 * MIN);
  assert.equal(p.cuts.length, 0);
});

test("a hang during a Wi-Fi outage is still caught afterwards", () => {
  const p = plug(); p.run(60 * MIN);
  p.wifi = "disconnected"; p.hang(); p.run(60 * MIN);
  p.wifi = "got ip"; p.run(18 * MIN);
  assert.equal(p.cuts.length, 1);
});

test("old entries from before a plug reboot do not use up the budget", () => {
  const p = plug({ kvs: { wd_cycles: "[900000000,900000001]" } });
  p.hang(); p.run(20 * MIN);
  assert.equal(p.cuts.length, 1);
});

test("the relay is switched back on quickly even if both allowed 'on' calls got lost", () => {
  const p = plug(); let lost = 0;
  p.drop = (s) => s.on && ++lost <= 2;
  p.hang(); p.run(40 * MIN);
  assert.ok(lost > 2);
  assert.equal(p.relay, true);
});

test("timers do not pile up during a long outage", () => {
  const p = plug(); p.hang(); p.run(48 * 60 * MIN);
  assert.ok(p.maxTimers <= 3, "had " + p.maxTimers);
});

test("the file is pure ASCII, the plug rejects anything else", () => {
  assert.ok(/^[\x00-\x7f]*$/.test(CODE));
});
