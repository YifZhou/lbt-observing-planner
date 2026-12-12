function progressLabel(target) {
  const rows = state.observingLog.filter(r => r.targetId === target.id);
  if (!rows.length) return target.status || "—";
  const last = rows.at(-1);
  const exposures = rows.reduce((sum, row) => sum + Number(row.exposures || 0), 0);
  return `${exposures} exposures · ${last.remaining ?? "?"} visits left · ${last.configuration || "—"}`;
}

function openRecord(item) {
  const target = item?.target || getTarget(selectedId);
  if (!target) return;
  const current = state.observingLog.find(r => r.targetId === target.id && !r.end);
  if (current) {
    item = sequenceSchedule().find(s => s.target?.id === target.id && s.start.toISOString() === current.plannedStart);
  }
  const now = new Date().toISOString().slice(0, 19);
  const planned = current?.plannedStart || item?.start.toISOString();
  const expected = current?.plannedEnd || item?.end.toISOString();
  const repeats = state.sequence.filter(e => sequenceEntryTargetId(e) === target.id).length;
  openTools(`Log visit · ${target.targetName}`, `
    <p>${planned ? `Planned ${escapeHtml(planned)} – ${escapeHtml(expected)}` : "Unscheduled visit"} · All times UT</p>
    <form id="visitForm" class="toolForm">
      <label>Actual start UT<input type="datetime-local" id="actualStart" step="1" required value="${escapeHtml(current?.start?.slice(0,19) || now)}"></label>
      <label>Actual end UT<input type="datetime-local" id="actualEnd" step="1" value="${current ? now : ""}"></label>
      <label>Completed exposures<input type="number" id="exposures" min="0" value="${Number(current?.exposures || 0)}"></label>
      <label>Visits remaining<input type="number" id="remaining" min="0" placeholder="Optional" value="${current?.remaining == null ? "" : Number(current.remaining)}"></label>
      <label class="wide">Setup and unfinished configurations<input id="configuration" value="${escapeHtml(current?.configuration || "")}"></label>
      <div class="wide rowTools">
        <button value="start">Save in progress</button>
        <button value="partial">Partial</button><button value="observed" class="primaryBtn">Complete visit</button>
      </div>
      <p class="wide">Partial keeps the visit queued. Complete removes only this visit. Later repeats stay queued. In progress saves the start only.</p>
    </form>`);
  $("visitForm").onsubmit = event => {
    event.preventDefault();
    const mode = event.submitter?.value || "start";
    const start = new Date($("actualStart").value + "Z");
    const end = mode === "start" ? null : new Date($("actualEnd").value + "Z");
    const endInput = $("actualEnd");
    if (end && !(end > start)) {
      endInput.setCustomValidity("Enter a finish after the start.");
      endInput.reportValidity();
      endInput.setCustomValidity("");
      return;
    }
    const remaining = $("remaining").value === "" ? (mode === "observed" ? Math.max(0, repeats - (item ? 1 : 0)) : null) : Number($("remaining").value);
    const row = {
      id: current?.id || crypto.randomUUID(), targetId:target.id,
      name:target.targetName, program:target.programName, instrument:target.instrument,
      plannedStart:planned, plannedEnd:expected, start:start.toISOString(), end:end?.toISOString(),
      status:mode, configuration:$("configuration").value.trim(), exposures:Number($("exposures").value), remaining
    };
    checkpoint(target);
    state.observingLog = state.observingLog.filter(r => r !== current).concat(row);
    if (mode === "observed" && item) {
      state.sequence.splice(item.index, 1);
      if (!state.sequence.length) state.meta.sequenceStartUtc = "";
      else if (!item.index) state.meta.sequenceStartUtc = item.end.toISOString();
    }
    target.status = mode === "observed" && !remaining && !isTargetQueued(target.id) ? "observed" : "partial";
    target.observedAt = end?.toISOString() || "";
    $("toolsDialog").close();
    renderAndSave();
  };
}

function openLog() {
  openTools("Observing log · UT", `<p>Actual times are observer entries. Done changes status only.</p>
    <div class="toolList">${state.observingLog.map((row, index) => {
      const duration = row.end ? (Date.parse(row.end) - Date.parse(row.start)) / 60000 : null;
      const planned = (Date.parse(row.plannedEnd) - Date.parse(row.plannedStart)) / 60000;
      const delta = duration != null && Number.isFinite(planned) ? ` · Δ duration ${fmt(duration - planned)} min` : "";
      return `<div><strong>${escapeHtml(row.name)} · ${escapeHtml(row.program)} · ${escapeHtml(row.instrument)}</strong>
        <br>Planned ${escapeHtml(row.plannedStart || "—")} – ${escapeHtml(row.plannedEnd || "—")}
        <br>Actual ${escapeHtml(row.start)} – ${escapeHtml(row.end || "in progress")}${delta}
        <br>${escapeHtml(row.status)} · ${Number(row.exposures)} exposures · ${escapeHtml(String(row.remaining ?? "?"))} visits left · ${escapeHtml(row.configuration || "")}
        ${!row.end && getTarget(row.targetId) ? `<button data-resume="${index}">Resume</button>` : ""}</div>`;
    }).reverse().join("") || "No logged visits."}</div>`);
  for (const button of $("toolsBody").querySelectorAll("[data-resume]")) {
    button.onclick = () => {
      const row = state.observingLog[button.dataset.resume];
      const item = sequenceSchedule().find(s => s.target?.id === row.targetId && s.start.toISOString() === row.plannedStart);
      selectedId = row.targetId;
      openRecord(item);
    };
  }
}

function findFits(targets, start, end, maxSun) {
  const contexts = new Map();
  function contextAt(date) {
    if (!contexts.has(+date)) contexts.set(+date, currentObservingContext(date));
    return contexts.get(+date);
  }
  const fits = [];
  for (const target of targets) {
    if (isDone(target) || !(target.visitHours > 0) || target.absentFromSnapshot) continue;
    const duration = Math.round(visitHours(target) * 3600000);
    const last = +end - duration;
    // Try the first available minute and include the exact last possible start.
    for (let t = +start; t <= last; t = Math.min(t + 60000, last)) {
      const begin = new Date(t);
      const finish = new Date(t + duration);
      const check = assessVisit(target, begin, finish, {maxSun, contextAt, fast:true});
      if (!check.blocked) {
        fits.push({target, begin, finish, ...check});
        break;
      }
      if (t === last) break;
    }
  }
  function rank(target) {
    if (!Number.isFinite(target.priority)) return [2, 0];
    return isOsurcScore(target) ? [1, -target.priority] : [0, target.priority];
  }
  return fits.sort((a, b) => {
    const x = rank(a.target), y = rank(b.target);
    return x[0] - y[0] || x[1] - y[1] || a.flags.length - b.flags.length || b.low - a.low;
  });
}

function openFinder() {
  const start = selectedUtc();
  const cutoff = cutoffDate();
  const end = cutoff && cutoff > start && cutoff - start <= 86400000 ? cutoff : new Date(+start + 3600000);
  openTools(`Find targets · ${state.meta.activeInstrument}`, `
    <form class="toolForm" id="findForm">
      <label>From UT<input id="fitFrom" type="datetime-local" required value="${localInput(start,"UTC")}"></label>
      <label>Until UT<input id="fitUntil" type="datetime-local" required value="${localInput(end,"UTC")}"></label>
      <label>Maximum solar altitude<select id="fitSun"><option value="-18">−18°</option><option value="-12">−12°</option><option value="-6">−6°</option><option value="90">No limit</option></select></label>
      <button class="primaryBtn">Find visits</button>
    </form>
    <p>Active targets · 30–85° · X ≤ 2 · HA window or +3 h default · parsed Moon limit. First fit at one-minute steps, ranked by priority, warnings and minimum altitude. Check seeing, setup, overheads and README separately.</p>
    <div class="toolList" id="fits"></div>`);
  $("findForm").onsubmit = event => {
    event.preventDefault();
    const from = new Date($("fitFrom").value + "Z");
    const until = new Date($("fitUntil").value + "Z");
    if (!(until > from) || until - from > 86400000) {
      $("fits").textContent = "Choose a positive interval of up to 24 hours.";
      return;
    }
    const rows = findFits(instrumentTargets(), from, until, Number($("fitSun").value));
    $("fits").innerHTML = rows.map(({target, begin, finish, low, flags}, i) => `
      <div><button data-fit="${i}">${escapeHtml(target.targetName)}</button>
        ${escapeHtml(target.programName)} · ${isOsurcScore(target) ? "Score " : "P"}${escapeHtml(String(target.priority ?? "—"))}
        · ${ut(begin)} – ${ut(finish)} UT · min ${fmt(low)}° ${flags.join(" · ")}
        ${isTargetQueued(target.id) ? " · queued" : ""}</div>`).join("") || "No eligible visits in this interval.";
    for (const button of $("fits").querySelectorAll("button")) {
      button.onclick = () => {
        const row = rows[button.dataset.fit];
        const parts = localPartsFromUtc(row.begin, state.meta.timezone);
        $("followNow").checked = false;
        setSelectedLocalParts(parts.date, parts.time);
        state.meta.activeView = "planner";
        selectedId = row.target.id;
        $("toolsDialog").close();
        els.clearFiltersBtn.click();
        renderAndSave();
        els.targetTable.querySelector(".selected")?.scrollIntoView({block:"nearest"});
      };
    }
  };
}

// Shared calculations for the queue, interval search and clipboard.
function visitHours(target) {
  return Number(target.visitHours) > 0 ? Number(target.visitHours) : 0.25;
}

function minuteValue(target) {
  return target.visitHours > 0 ? Number((target.visitHours * 60).toFixed(4)) : "";
}

function visitTitle(target) {
  if (!(target.visitHours > 0)) return "Unset (15 min assumed)";
  const source = target.visitSource === "legacy" ? "legacy override"
    : target.visitSource === "exchange" ? "exchange override"
    : target.visitSource ? "manual override" : target.source === "manual" ? "manual" : "catalog";
  return `${minuteValue(target)} min · ${source}`;
}

function editVisit(target, input) {
  if (!target) return;
  if (input.valueAsNumber > 0 && input.valueAsNumber <= 1440) {
    updateTarget(target.id, {visitHours: input.valueAsNumber / 60, visitSource: "manual"});
  } else {
    input.value = minuteValue(target);
    setStateStamp("Enter a duration greater than 0 and at most 1440 min.");
  }
}

function cutoffDate() {
  const {cutoffMode, cutoffUtc} = state.meta;
  if (cutoffMode === "custom" && validSequenceStart(cutoffUtc)) return new Date(cutoffUtc);
  if (["astroDawn", "nauticalDawn"].includes(cutoffMode)) {
    return solarEventsForSelectedNight(sequenceStartUtc())[cutoffMode];
  }
  return null;
}

function localInput(date, zone = state.meta.timezone) {
  const {date: day, time} = localPartsFromUtc(date, zone);
  return `${day}T${time}`;
}

function ut(date) {
  return date.toISOString().slice(11, 19);
}

function datedUt(date) {
  return date.toISOString().slice(0, 19).replace("T", " ");
}

// HA advances at the sidereal rate. Require one continuous allowed window.
function assessVisit(target, start, end, options = {}) {
  const flags = new Set();
  let blocked = false;
  let low = Infinity, high = -Infinity, maxX = 0;
  let initial, final;
  const limit = moonLimitForTarget(target);
  const windows = hourAngleWindows(target);
  const duration = end - start;
  const steps = clamp(Math.ceil(duration / 60000), 1, 1440);
  function flag(text, hard = true) {
    flags.add(text);
    if (hard) blocked = true;
  }
  if (!(target.visitHours > 0)) flag("15 min assumed");
  if (target.priorityNote && target.prioritySource !== "manual") flag("Check README rank", false);
  if (target.absentFromSnapshot) flag("Absent from latest catalog");
  if (target.raDeg == null || target.decDeg == null) {
    return {blocked:true, flags:["Missing coordinates"], altitude:"—"};
  }
  for (let i = 0; i <= steps; i++) {
    const date = new Date(+start + Math.round(i * duration / steps));
    const context = options.contextAt ? options.contextAt(date) : currentObservingContext(date);
    const m = computeCurrentTargetMetric(target, context);
    if (!i) {
      initial = m.alt;
      const haEnd = hourAngleEnd(windows, m.haHours);
      if (!Number.isFinite(haEnd) || m.haHours + duration / 3600000 * 1.00273791 > haEnd) {
        flag(windows.length ? "HA window" : "HA > +3 h (default)");
      }
    }
    final = m.alt;
    low = Math.min(low, m.alt);
    high = Math.max(high, m.alt);
    maxX = Math.max(maxX, m.airmass);
    if (m.alt <= 0) flag("Below horizon");
    else if (m.alt < 30 || m.airmass > 2) flag("Low altitude");
    if (m.alt > 85) flag("Near zenith");
    if (m.moonAlt > -6 && m.moonSep < limit) flag("Moon limit");
    else if (m.moonAlt > -6 && m.moonSep < limit + 2.5) flag("Verify Moon limit", false);
    else if (moonRisk(target, m, limit).level) flag("Moon risk", false);
    if (m.sunAlt > -18) flag(m.sunAlt > -6 ? "Day / civil" : m.sunAlt > -12 ? "Nautical twilight" : "Astro twilight", false);
    if (m.sunAlt > options.maxSun) flag("Sun limit");
    if (options.fast && blocked) break;
  }
  return {blocked, flags:[...flags], low, high, maxX, altitude:`${fmt(initial)}° → ${fmt(final)}°`};
}

function scheduleRows() {
  const lines = [["Start UT", "End UT", "Instrument", "Program", "Target / activity", "Min", "Altitude", "Max X", "Checks"]];
  for (const {entry, target, start, end, durationHours} of sequenceSchedule()) {
    const checks = target && assessVisit(target, start, end);
    lines.push([datedUt(start), datedUt(end), target?.instrument, target?.programName,
      target?.targetName || entry.label || "Overhead", fmt(durationHours * 60, 2),
      checks?.altitude, checks ? fmt(checks.maxX, 2) : "", checks?.flags.join(", ")]);
  }
  return lines;
}

function openSchedule() {
  const html = scheduleRows().map((row, index) => {
    const tag = index ? "td" : "th";
    return "<tr>" + row.map(value => `<${tag}>${escapeHtml(String(value ?? ""))}</${tag}>`).join("") + "</tr>";
  }).join("");
  openTools("Schedule · UT", `<p>${escapeHtml($("scheduleSummary").textContent)}</p>
    <div class="scheduleTable"><table>${html}</table></div>
    <p>Altitudes at start and end. Maximum airmass and warnings use samples at most one minute apart for visits up to 24 h.</p>`);
}

function scheduleText() {
  const lines = scheduleRows().map(row => row.map(v => String(v ?? "").replace(/[\t\n\r]/g, " ")).join("\t"));
  const cutoff = cutoffDate();
  if (cutoff) lines.push(`Cutoff UT\t${datedUt(cutoff)}`);
  return lines.join("\n");
}

function renderScheduleSummary(schedule) {
  const cutoff = cutoffDate();
  const summary = $("scheduleSummary");
  const end = schedule.at(-1)?.end;
  $("scheduleBtn").disabled = !end;
  $("copyScheduleBtn").disabled = !end;
  els.clearSequenceBtn.disabled = !end;
  summary.classList.toggle("overrun", Boolean(end && cutoff && end > cutoff));
  summary.textContent = end ? `Finish ${datedUt(end)} UT` : "Select a target and press Q to queue it.";
  if (cutoff) {
    summary.textContent += ` · Cutoff ${datedUt(cutoff)} UT`;
    if (end) {
      const minutes = (cutoff - end) / 60000;
      summary.textContent += ` · ${fmt(Math.abs(minutes), 1)} min ${minutes < 0 ? "overrun" : "left"}`;
    }
  }
  $("undoBtn").disabled = !undoStack.length;
}

function renderVisitRow(li, item, order, count) {
  const {entry, target, start, end} = item;
  const checks = target && assessVisit(target, start, end);
  const targetLine = target ? `
    <input class="seqOrder" type="number" min="1" max="${count}" step="1" value="${order}"
      aria-label="Queue position for ${escapeHtml(target.targetName)}" title="Edit position and press Enter to move">
    <strong>${escapeHtml(target.targetName)}</strong>
    <span class="seqProgram">${escapeHtml(target.instrument)} · ${escapeHtml(target.programName || "")}</span>`
    : `<input class="overheadLabel" list="overheadTypes" aria-label="Activity" placeholder="Overhead" value="${escapeHtml(entry.label || "")}">`;
  const warning = checks?.flags.length ? `<span class="scheduledFlags ${checks.blocked ? "overrun" : ""}">${checks.flags.join(" · ")}</span>` : "";
  const details = checks ? `Altitude ${fmt(checks.low)}–${fmt(checks.high)}° · max X ${fmt(checks.maxX, 2)}` : "";
  li.innerHTML = `<div class="seqName">${targetLine}</div>
    <div class="visitTimes" title="${datedUt(start)} – ${datedUt(end)} UT">
      <span>${ut(start)} – ${ut(end)} UT</span>
      <label class="inline"><input type="number" min="${target ? "0.001" : "1"}" step="any"
        class="${target ? "visitInput" : "overheadMinutes"}" aria-label="Visit minutes"
        value="${target ? minuteValue(target) : Number(entry.minutes)}"
        title="${target ? visitTitle(target) + ". Applies to all visits." : "Overhead minutes"}"> min</label>
      <span class="seqVisit" title="${details}">${checks?.altitude || ""}</span>
    </div>${warning}
    <div class="seqActions">
      <button data-act="up">Up</button><button data-act="down">Down</button>
      ${target ? '<button data-act="repeat">Repeat</button><button data-act="log">Log visit</button><button data-act="done">Done</button>' : ""}
      <button data-act="remove">Remove</button>
    </div>`;
  li.querySelector(".visitInput")?.addEventListener("change", e => editVisit(target, e.target));
  li.querySelector(".overheadLabel")?.addEventListener("change", e => {
    checkpoint();
    entry.label = e.target.value.trim();
    renderAndSave();
  });
}

// Undo only queue and observer edits, leaving notes and server revisions intact.
const undoStack = [];
const planKeys = ["sequenceStartUtc", "cutoffMode", "cutoffUtc"];

function planSnapshot() {
  const plan = {sequence: state.sequence.map(e => isOverheadEntry(e) ? {...e} : e)};
  for (const key of planKeys) plan[key] = state.meta[key] || "";
  return plan;
}

function checkpoint(target) {
  const fields = ["status", "observedAt", "priority", "prioritySource", "visitHours", "visitSource"];
  const changes = target && Object.fromEntries(fields.map(key => [key, target[key]]));
  undoStack.push({
    plan: planSnapshot(), id:target?.id, changes,
    plans: state.plans.slice(), log: state.observingLog.slice()
  });
  if (undoStack.length > 40) undoStack.shift();
}

function restorePlan(plan) {
  state.sequence = normalizeSequence(plan.sequence);
  for (const key of planKeys) state.meta[key] = plan[key] || "";
}

function undoEdit() {
  const before = undoStack.pop();
  if (!before) return;
  restorePlan(before.plan);
  state.plans = before.plans;
  state.observingLog = before.log;
  if (before.id) Object.assign(getTarget(before.id), before.changes);
  renderAndSave();
}

function importObservingData(data, idMap) {
  for (const plan of data.plans || []) {
    const sequence = normalizeSequence(plan.sequence, idMap);
    if (sequence.length !== plan.sequence.length) throw new Error("A saved plan has unknown targets.");
    const incoming = {...plan, sequence};
    if (state.plans.some(p => JSON.stringify(p) === JSON.stringify(incoming))) continue;
    let n = 2;
    while (state.plans.some(p => p.name === incoming.name)) incoming.name = `${plan.name} (${n++})`;
    state.plans.push(incoming);
  }
  for (const row of data.observingLog || []) {
    const index = state.observingLog.findIndex(r => r.id === row.id);
    const record = {...row, targetId:idMap.get(row.targetId) ?? row.targetId};
    if (index < 0) state.observingLog.push(record);
    else if (!state.observingLog[index].end && row.end) state.observingLog[index] = record;
  }
}

function openTools(title, html) {
  $("toolsTitle").textContent = title;
  $("toolsBody").innerHTML = html;
  if (!$("toolsDialog").open) $("toolsDialog").showModal();
  protectPreview();
}

function openPlans() {
  openTools("Alternative plans", `
    <p>Save a copy of the queue, start and cutoff. All plans use the current target durations. Loading replaces the queue and can be undone.</p>
    <form id="savePlan" class="rowTools">
      <input aria-label="Plan name" id="planName" maxlength="90" placeholder="Plan name" required>
      <button class="primaryBtn" ${state.sequence.length ? "" : "disabled"}>Save current queue</button>
    </form>
    <div class="toolList">${state.plans.map((plan, i) => `
      <div><b>${escapeHtml(plan.name)}</b> · ${plan.sequence.length} entries · ${escapeHtml(plan.sequenceStartUtc)}
        <button data-plan="${i}">Load</button></div>`).join("")}</div>`);
  $("savePlan").onsubmit = event => {
    event.preventDefault();
    const name = $("planName").value.trim();
    if (!name) return;
    const index = state.plans.findIndex(p => p.name === name);
    if (index !== -1 && !confirm(`Replace plan “${name}”?`)) return;
    checkpoint();
    const plan = {name, ...planSnapshot()};
    if (index === -1) state.plans.push(plan);
    else state.plans[index] = plan;
    renderAndSave();
    openPlans();
  };
  for (const btn of $("toolsBody").querySelectorAll("[data-plan]")) {
    btn.onclick = () => {
      checkpoint();
      restorePlan(state.plans[btn.dataset.plan]);
      $("followNow").checked = false;
      if (validSequenceStart(state.meta.sequenceStartUtc)) {
        const parts = localPartsFromUtc(sequenceStartUtc(), state.meta.timezone);
        setSelectedLocalParts(parts.date, parts.time);
      }
      state.meta.activeView = "planner";
      state.meta.altitudeMode = "sequence";
      const first = sequenceTargets()[0];
      if (first) {
        selectedId = first.id;
        state.meta.activeInstrument = first.instrument;
      }
      $("toolsDialog").close();
      renderAndSave();
    };
  }
}

function applyColumns() {
  const hidden = new Set(state.meta.hiddenColumns || []);
  const keys = Array.from(els.targetTable.tHead.rows[0].cells, th => th.dataset.sort || "flags");
  for (const row of els.targetTable.rows) {
    if (row.cells.length < 3) continue;
    for (let i = 2; i < keys.length; i++) row.cells[i].hidden = hidden.has(keys[i]);
  }
}

function openColumns() {
  const headers = Array.from(els.targetTable.tHead.rows[0].cells).slice(2);
  openTools("Visible target columns", '<div class="toolForm">' + headers.map(th => {
    const key = th.dataset.sort || "flags";
    return `<label class="check"><input type="checkbox" value="${key}" ${th.hidden ? "" : "checked"}>${th.textContent}</label>`;
  }).join("") + "</div>");
  for (const input of $("toolsBody").querySelectorAll("input")) {
    input.onchange = () => {
      state.meta.hiddenColumns = Array.from($("toolsBody").querySelectorAll("input:not(:checked)"), el => el.value);
      applyColumns();
      scheduleSave();
    };
  }
}

function syncPlanning() {
  $("undoBtn").disabled = !undoStack.length;
  $("upAltitude").value = state.meta.upAltitude ?? 30;
  $("togglePlots").textContent = state.meta.plotsCollapsed ? "Show plots" : "Hide plots";
  $("togglePlots").disabled = state.meta.activeView !== "planner";
  els.plannerPlots.classList.toggle("hidden", !!state.meta.plotsCollapsed);
  $("plotDivider").classList.toggle("hidden", !!state.meta.plotsCollapsed);
  document.querySelector(".mainArea").style.setProperty("--plots", state.meta.plotHeight ? state.meta.plotHeight + "px" : "34vh");
  $("cutoffMode").value = state.meta.cutoffMode || "none";
  $("customCutoffLabel").hidden = $("cutoffMode").value !== "custom";
  $("customCutoff").value = validSequenceStart(state.meta.cutoffUtc) ? localInput(new Date(state.meta.cutoffUtc)) : "";
  const snapshot = state.catalogSnapshot;
  const absent = state.targets.filter(t => t.absentFromSnapshot).length;
  const overrides = state.targets.filter(t => t.visitSource).length;
  const priorities = state.targets.filter(t => t.prioritySource === "manual").length;
  const date = snapshot?.source?.match(/\d{4}_\d{2}_\d{2}/)?.[0].replaceAll("_", "-");
  $("catalogInfo").textContent = [
    date ? `OSURC evening ${date}` : "OSURC date unknown",
    validSequenceStart(snapshot?.fetchedAt) ? `Fetched ${datedUt(new Date(snapshot.fetchedAt))} UT` : "",
    `${absent} absent · ${overrides} visit overrides · ${priorities} manual ranks`
  ].filter(Boolean).join("\n");
}

function wirePlanning() {
  $("retryLock").onclick = () => location.reload();
  $("scheduleBtn").onclick = openSchedule;
  $("plansBtn").onclick = openPlans;
  $("fitBtn").onclick = openFinder;
  $("logBtn").onclick = openLog;
  $("columnsBtn").onclick = openColumns;
  $("closeTools").onclick = () => $("toolsDialog").close();
  $("recordBtn").onclick = () => openRecord(sequenceSchedule().find(item => item.target?.id === selectedId));
  $("undoBtn").onclick = undoEdit;
  $("targetMinutes").onchange = event => editVisit(getTarget(selectedId), event.target);
  $("resetVisit").onclick = () => updateTarget(selectedId, {
    visitHours:getTarget(selectedId).catalogVisitHours, visitSource:""
  });
  $("copyScheduleBtn").onclick = async () => {
    try {
      const text = scheduleText();
      const nativeCopy = window.webkit?.messageHandlers?.copyQueue;
      if (nativeCopy) await nativeCopy.postMessage(text);
      else await navigator.clipboard.writeText(text);
      els.sequenceCopyStatus.textContent = "Schedule copied";
    } catch {
      els.sequenceCopyStatus.textContent = "Copy failed";
    }
  };
  $("cutoffMode").onchange = () => {
    checkpoint();
    state.meta.cutoffMode = $("cutoffMode").value;
    if (state.meta.cutoffMode === "custom" && !validSequenceStart(state.meta.cutoffUtc)) {
      state.meta.cutoffUtc = solarEventsForSelectedNight(sequenceStartUtc()).astroDawn.toISOString().slice(0,16) + ":00Z";
    }
    renderAndSave();
  };
  $("customCutoff").onchange = event => {
    if (!event.target.value) return syncPlanning();
    checkpoint();
    state.meta.cutoffUtc = zonedLocalToUtc(event.target.value, state.meta.timezone).toISOString();
    renderAndSave();
  };
  $("upAltitude").onchange = event => {
    state.meta.upAltitude = event.target.value ? clamp(Number(event.target.value), 0, 90) : 30;
    renderAndSave();
  };
  $("togglePlots").onclick = () => {
    state.meta.plotsCollapsed = !state.meta.plotsCollapsed;
    renderAndSave();
  };
  const divider = $("plotDivider");
  function resize(height) {
    if (els.plannerPlots.dataset.expanded) {
      const size = clamp(height, 160, Math.max(160, window.innerHeight - 380));
      document.querySelector(".mainArea").style.setProperty("--fullPlots", size + "px");
      return;
    }
    state.meta.plotHeight = clamp(height, 160, Math.max(160, window.innerHeight - 380));
    syncPlanning();
    scheduleSave();
  }
  divider.onpointerdown = e => divider.setPointerCapture(e.pointerId);
  divider.onpointermove = e => {
    if (divider.hasPointerCapture(e.pointerId)) resize(e.clientY - els.plannerPlots.getBoundingClientRect().top);
  };
  divider.onkeydown = e => {
    if (!["ArrowUp", "ArrowDown"].includes(e.key)) return;
    e.preventDefault();
    resize(els.plannerPlots.offsetHeight + (e.key === "ArrowUp" ? -20 : 20));
  };
  const stop = () => { $("followNow").checked = false; };
  for (const input of [els.dateInput, els.timeInput, els.timeSlider]) input.addEventListener("input", stop);
  for (const btn of [els.timePlusBtn, els.timeMinusBtn]) btn.addEventListener("click", stop);
  function tick() {
    if (!$("followNow").checked || refreshTask || $("toolsDialog").open || isTypingTarget(document.activeElement)) return;
    const parts = localPartsFromUtc(new Date(), state.meta.timezone);
    if (state.meta.selectedLocalTime === parts.date + "T" + parts.time) return;
    setSelectedLocalParts(parts.date, parts.time);
    renderTimeChange();
  }
  $("followNow").onchange = () => { if ($("followNow").checked) els.nowBtn.click(); };
  setInterval(tick, 10000);
}
