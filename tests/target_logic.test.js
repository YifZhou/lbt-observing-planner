const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = ["app.js", "planning.js"].map(file =>
  fs.readFileSync(path.join(__dirname, "../lbt_observer_app/static", file), "utf8")).join("\n");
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

const fixture = `
  state = {
    meta: { sequenceStartUtc: "2026-12-10T11:33:00Z", timezone:"UTC", activeInstrument:"PEPSI" },
    targets: [{ id:"one", instrument:"PEPSI", targetName:"Star", programName:"Demo",
      raDeg:100, decDeg:25, visitHours:0.4716666666666667, visitSource:"manual", status:"" }],
    readmes:[], plans:[], observingLog:[], sequence:["one"]
  };
  renderAndSave = () => {};
`;

test("repeated visits are moved, completed and undone independently", () => {
  const result = evaluate(fixture + `
    sequenceAction(0,"repeat");
    state.sequence.splice(1,0,{type:"overhead",label:"Switch",minutes:3,id:"switch"});
    const end = sequenceSchedule().at(-1).end.toISOString();
    sequenceAction(2,"done");
    const intermediate = [state.sequence.length, state.targets[0].status, state.meta.sequenceStartUtc];
    undoEdit();
    const text = scheduleText();
    sequenceAction(0,"done");
    JSON.stringify([end, intermediate, text.includes("Switch"), state.meta.sequenceStartUtc, state.sequence[1]])
  `);
  assert.deepEqual(JSON.parse(result), ["2026-12-10T12:32:36.000Z",
    [2,"partial","2026-12-10T11:33:00Z"], true, "2026-12-10T12:01:18.000Z", "one"]);
});

test("exchange restores corrected durations, alternative plans, repeats and log across IDs", () => {
  const result = evaluate(fixture + `
    state.meta.cutoffMode = "custom";
    state.meta.cutoffUtc = "2026-12-10T13:12:00Z";
    state.sequence.push("one");
    state.plans.push({name:"Clouds",...planSnapshot()});
    state.observingLog.push({id:"v1",targetId:"one",exposures:2});
    const data = JSON.parse(JSON.stringify(makeStatusExport()));
    state.targets[0] = {...state.targets[0], id:"new",visitHours:0.41, visitSource:""};
    state.plans = []; state.observingLog = []; state.sequence = [];
    importJson(data);
    importJson(data);
    JSON.stringify([state.plans.length,state.plans[0].sequence,state.observingLog.length,
      state.observingLog[0].targetId,sequenceSchedule().at(-1).end,cutoffDate()])
  `);
  assert.deepEqual(JSON.parse(result), [1,["new","new"],1,"new",
    "2026-12-10T12:29:36.000Z","2026-12-10T13:12:00.000Z"]);
});

test("HA flags include insufficient time and the gap between windows", () => {
  assert.equal(evaluate(fixture + `
    const t = state.targets[0];
    const start = sequenceStartUtc();
    t.raDeg = localSiderealTime(start,LBT.lonDeg);
    t.visibilityLink = "?numHALim=2&haStart1=-1&haEnd1=0.1&haStart2=0.3&haEnd2=2";
    metricsCache.set(t.id, computeCurrentTargetMetric(t,currentObservingContext(start)));
    passesFlagFilter(t, "ha") && !passesFlagFilter(t,"none")
      && assessVisit(t,start,sequenceSchedule()[0].end).flags.includes("HA window")
  `), true);
});

test("interval finder ranks feasible visits and excludes expired or unknown slots", () => {
  const result = evaluate(fixture + `
    const start = sequenceStartUtc(), end = new Date(+start + 3600000);
    const base = {...state.targets[0],raDeg:localSiderealTime(start,LBT.lonDeg),decDeg:5};
    const targets = [{...base,priority:3}, {...base,priority:1}, {...base,visitHours:2},
      {...base,visitHours:null}, {...base,absentFromSnapshot:true}, {...base,status:"observed"},
      {...base,haLimitHours:0.1}];
    JSON.stringify(findFits(targets,start,end,-18).map(t=>t.target.priority))
  `);
  assert.deepEqual(JSON.parse(result), [1,3]);
});

test("observed and skip filters take precedence over Hide done, threshold is configurable", () => {
  const result = evaluate(fixture + `
    els.hideDone = {checked:true};
    els.statusFilter = {value:"observed"};
    state.targets[0].status = "observed";
    const observed = visibleTargets().length;
    els.statusFilter.value = state.targets[0].status = "skip";
    const skipped = visibleTargets().length;
    els.upOnly = {checked:true};
    state.meta.upAltitude = 25;
    metricsCache.set("one",{alt:24});
    JSON.stringify([observed, skipped, visibleTargets().length])
  `);
  assert.deepEqual(JSON.parse(result), [1,1,0]);
});

test("a short visit keeps its duration, and selection time cannot move a scheduled slot", () => {
  assert.equal(evaluate(fixture + `
    state.targets[0].visitHours = 1/60;
    state.meta.selectedLocalTime = "2026-12-10T12:00";
    const text = scheduleText();
    state.meta.selectedLocalTime = "2026-12-11T12:00";
    text === scheduleText() && text.includes("11:34:00")
  `), true);
});

test("OSURC and exchange scores cannot replace program ranks or observer edits", () => {
  const result = evaluate(fixture + `
    state.readmes = [{id:"r", filename:"Demo.readme", instrument:"PEPSI", targetPriorities:{star:2}}];
    const t = state.targets[0];
    Object.assign(t,{priority:300,prioritySource:"osurc",readmeId:"r"});
    applyProgramPriorities();
    const incoming = {statuses:[{...t, priority:400, prioritySource:"osurc"}]};
    importJson(incoming);
    const rank = t.priority;
    Object.assign(t,{prioritySource:"manual",priority:7});
    importJson(incoming);
    JSON.stringify([rank,t.priority,t.osurcScore])
  `);
  assert.deepEqual(JSON.parse(result), [2,7,300]);
});

test("Up uses 30 degrees by default and keeps a saved threshold", () => {
  const result = evaluate(fixture + `
    els.upOnly = {checked:true};
    metricsCache.set("one",{alt:26});
    const count = visibleTargets().length;
    state.meta.upAltitude = 20;
    JSON.stringify([count,visibleTargets().length])
  `);
  assert.deepEqual(JSON.parse(result), [0,1]);
});
