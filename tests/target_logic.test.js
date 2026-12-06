const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../lbt_observer_app/static/app.js"), "utf8");
function evaluate(expression) {
  const sandbox = vm.createContext({ document: { addEventListener() {} }, URLSearchParams });
  vm.runInContext(source, sandbox);
  return vm.runInContext(expression, sandbox);
}

test("an OSURC night keeps its Tucson evening date across midnight", () => {
  for (const instant of ["2026-11-27T00:05:00Z", "2026-11-27T04:00:00Z", "2026-11-27T12:00:00Z"]) {
    assert.equal(evaluate(`osurcNightDate(new Date("${instant}"))`), "2026-11-26");
  }
  assert.equal(evaluate('osurcNightDate(new Date("2026-11-27T23:55:00Z"))'), "2026-11-27");
});

test("importing a timed sequence opens its observing night and first instrument", () => {
  const result = evaluate(`
    state = {
      meta: { date: "2026-12-04", selectedLocalTime: "2026-12-04T23:30",
        timezone: "TUCSON", activeView: "readmes", activeInstrument: "PEPSI",
        altitudeMode: "targets" },
      targets: [{ id: "ngc925", targetName: "N925", instrument: "LBC", status: "todo" }]
    };
    mergeImportedTargets(state.targets, []);
    importJson({
      kind: "lbt-status-exchange",
      sequenceStartUtc: "2026-12-06T02:20:00Z",
      sequence: [{ type: "overhead", id: "first", minutes: 30 }, "ngc925"]
    });
    JSON.stringify({
      meta: state.meta, selectedId, selectedUtc: selectedUtc().toISOString(),
      entries: state.sequence.length, status: getTarget("ngc925").status
    });
  `);
  assert.deepEqual(JSON.parse(result), {
    meta: {
      date: "2026-12-05", selectedLocalTime: "2026-12-05T19:20", timezone: "TUCSON",
      activeView: "planner", activeInstrument: "LBC", altitudeMode: "sequence",
      sequenceStartUtc: "2026-12-06T02:20:00Z"
    },
    selectedId: "ngc925", selectedUtc: "2026-12-06T02:20:00.000Z", entries: 2, status: "todo"
  });
});

test("asymmetric, disjoint source windows determine HA warnings and ΔT", () => {
  const result = evaluate(`
    const target = targetFromScraperRow({
      ra: "11:00:00", dec: "+20:00:00", duration: 0.5,
      visibility_link: "https://example.test/?numHALim=2&haStart1=-4&haEnd1=-2&haStart2=0.5&haEnd2=5"
    }, "PEPSI", "browser-json");
    const at = (haHours) => ({ haHours, alt: 55, airmass: 1.2 });
    state = { readmes: [] };
    metricsCache.set(target.id, at(-1));
    JSON.stringify({
      east: targetDeltaTHours(target, at(-3)),
      west: targetDeltaTHours(target, at(3.5)),
      outside: Number.isNaN(targetDeltaTHours(target, at(-1))),
      warning: targetWarnings(target).some(item => item.code === "ha"),
      manual: targetDeltaTHours({ ...target, haLimitHours: 2 }, at(1)),
      fallback: targetDeltaTHours({ ...target, visibilityLink: "" }, at(1)),
    })
  `);
  assert.deepEqual(JSON.parse(result), { east: 0.5, west: 1, outside: true, warning: true, manual: 0.5, fallback: 1.5 });
});

test("ranked targets and OSURC scores follow their own ordering", () => {
  const result = evaluate(`
    state = { meta: { sortKey: "priority", sortDir: "asc" } };
    const targets = [
      { priority: 50, prioritySource: "osurc" },
      { priority: 2, prioritySource: "manual" },
      { priority: 400, prioritySource: "osurc" },
      { priority: 300, source: "json:lbt_targets_2026_11_26.json" },
      { priority: 1, prioritySource: "readme:Example" },
      { priority: null, prioritySource: "osurc" }
    ];
    JSON.stringify(targets.sort(compareTargets).map(target => target.priority))
  `);
  assert.deepEqual(JSON.parse(result), [1, 2, 400, 300, 50, null]);
});
