"use strict";

// ---------------------------------------------------------------------------
// Helpers shared by app.js, device.js and measure.js
// ---------------------------------------------------------------------------
const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const clone = value => JSON.parse(JSON.stringify(value));
const clamp = dspGraph.clamp;
const num = (value, digits = 5) => Number.isFinite(Number(value)) ? String(Number(Number(value).toFixed(digits))) : "0";
const signed = db => (db > 0 ? "+" : db < 0 ? "−" : "") + Math.abs(db).toFixed(1);
const level = db => (db < 0 ? "−" : "") + Math.abs(db).toFixed(1) + " dB";
const ipPattern = /^\d{1,3}(\.\d{1,3}){3}$/;

function make(tag, props = {}, ...children) {
  const element = Object.assign(document.createElement(tag), props);
  element.append(...children);
  return element;
}

async function post(path, body) {
  const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The request failed.");
  return data;
}

function toast(message, kind = "") {
  const item = make("div", {className: "toast " + kind, textContent: message});
  $("#toasts").append(item);
  if (kind !== "busy") setTimeout(() => item.remove(), kind === "error" ? 9000 : 4500);
  return item;
}

// One dialog for every question. Resolves to the chosen button's value, or null.
function ask({title, body = [], buttons = [["OK", "ok", "primary"]], onChoose}) {
  const dialog = $("#dialog");
  dialog.querySelector("h2").textContent = title;
  dialog.querySelector(".dialog-body").replaceChildren(...[body].flat().map(item => typeof item === "string" ? make("p", {textContent: item}) : item));
  const error = dialog.querySelector(".dialog-error");
  error.textContent = "";
  return new Promise(resolve => {
    const finish = value => { dialog.onclose = null; dialog.close(); resolve(value); };
    dialog.querySelector(".row").replaceChildren(...buttons.map(([text, value, className = ""]) => {
      const button = make("button", {type: value === null || className !== "primary" ? "button" : "submit", className, textContent: text});
      button.addEventListener("click", async event => {
        event.preventDefault();
        if (value === null || !onChoose) return finish(value);
        const all = [...dialog.querySelectorAll("button")];
        all.forEach(item => { item.disabled = true; });
        error.textContent = "";
        try {
          if (await onChoose(value) !== false) finish(value);
        } catch (problem) { error.textContent = problem.message; }
        finally { all.forEach(item => { item.disabled = false; }); }
      });
      return button;
    }));
    dialog.onclose = () => { dialog.onclose = null; resolve(null); };
    dialog.showModal();
  });
}
const confirmAsk = (title, body, action, danger = false) =>
  ask({title, body, buttons: [["Cancel", null], [action, true, danger ? "danger" : "primary"]]});

function download(filename, content, mime = "text/plain") {
  const url = URL.createObjectURL(content instanceof Blob ? content : new Blob([content], {type: mime}));
  make("a", {href: url, download: filename}).click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
function readBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.onerror = () => reject(new Error("The file could not be read."));
    reader.readAsDataURL(file);
  });
}
function remember(key, value) { try { localStorage.setItem(key, value); } catch { /* private mode */ } }
function recall(key) { try { return localStorage.getItem(key); } catch { return null; } }

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
let speakers = [];
let current = null;          // the selected speaker entry
let tuning = null;           // current.tuning, being edited
let view = "tune";
let block = "eq";
let busy = false;
let clipboard = null;        // {name, tuning}
let preview = null;
let previewTimer, previewRequest = 0, saveTimer, historyTimer;
let undoStack = [], redoStack = [], settled = "";
let selectedBand = 0;
let lastType = {};           // filter type to return to when a band is switched back on
const states = new Map();    // ip -> last status
const sources = new Map();   // ip -> Dante source text
const levels = new Map();    // ip -> output-level readback with its baseline

const TYPES = {
  22: "Parametric", 21: "Low shelf", 20: "High shelf", 2: "High-pass 12 dB", 3: "High-pass 6 dB", 0: "Low-pass 12 dB", 1: "Low-pass 6 dB",
  18: "High-pass LR", 15: "Low-pass LR", 17: "High-pass Bessel", 14: "Low-pass Bessel", 19: "High-pass Cheby", 16: "Low-pass Cheby",
  11: "Notch", 10: "Band-pass", 12: "All-pass", 4: "Treble boost", 5: "Treble cut", 6: "Bass boost", 7: "Bass cut", 8: "Peak boost", 9: "Peak cut",
  23: "Invert", 24: "Custom", 30: "Mute",
};
const GAIN_TYPES = new Set([4, 5, 6, 7, 8, 9, 20, 21, 22]);
const BYPASS = 13;
const FLAT_FIR = () => [1, ...Array(127).fill(0)];
const isFlatFir = taps => taps.every((value, i) => Math.abs(value - (i ? 0 : 1)) < 1e-9);
const thresholdIndex = db => clamp(Math.round((Number(db) + 95.8125) / 0.1875), 0, 639);
const thresholdDb = index => -95.8125 + 0.1875 * Number(index);

const getPath = (object, path) => path.split(".").reduce((value, key) => value?.[key], object);
function setPath(object, path, value) {
  const keys = path.split("."), last = keys.pop();
  keys.reduce((target, key) => target[key], object)[last] = value;
}
function stageOn(name) {
  const stored = tuning.stages?.[name];
  if (stored !== undefined) return stored;
  return name === "dynamics" ? tuning.mbdrc.bands.slice(0, 3).some(band => band.enabled) : tuning.postprocessor.bands[0].enabled;
}
// What gets sent. Labels and editor-only fields do not count as changes.
function fingerprint(value) {
  const {name, notes, sample_rate, device_rate, woofer, ...rest} = value;
  return JSON.stringify(rest, (key, item) => key === "off_type" || key === "lift" ? undefined : item);
}
const shortHash = text => { let h = 5381; for (let i = 0; i < text.length; i++) h = (h * 33 ^ text.charCodeAt(i)) >>> 0; return h.toString(36); };
const signature = value => shortHash(fingerprint(value));

// ---------------------------------------------------------------------------
// Speakers
// ---------------------------------------------------------------------------
async function loadSpeakers() {
  speakers = (await (await fetch("/api/speakers")).json()).speakers;
  const wanted = speakers.find(item => item.id === recall("speaker")) || speakers[0];
  if (wanted) await selectSpeaker(wanted.id);
  else renderAll();
  pollStatus();
}

async function saveSpeaker(data) {
  const {speaker} = await post("/api/speakers/save", data);
  const index = speakers.findIndex(item => item.id === speaker.id);
  if (index < 0) speakers.push(speaker);
  else {
    // Keep local edits: only take the fields this call changed.
    for (const key of Object.keys(data)) if (key !== "tuning") speakers[index][key] = speaker[key];
  }
  return speakers.find(item => item.id === speaker.id);
}

async function flushTuning() {
  clearTimeout(saveTimer);
  if (!current || !saveTimer) return;
  saveTimer = null;
  await post("/api/speakers/save", {id: current.id, tuning});
}

async function addSpeaker(details) {
  const speaker = await saveSpeaker(details);
  const {preset} = await post("/api/dsp/preset", {name: "FLAT"});
  speaker.tuning = preset;
  await post("/api/speakers/save", {id: speaker.id, tuning: preset});
  await selectSpeaker(speaker.id);
  pollStatus();
  return speaker;
}

async function selectSpeaker(id) {
  try { await flushTuning(); } catch (error) { toast(error.message, "error"); }
  current = speakers.find(item => item.id === id) || null;
  tuning = current?.tuning || null;
  if (current && !tuning) {
    tuning = current.tuning = (await post("/api/dsp/preset", {name: "FLAT"})).preset;
  }
  undoStack = []; redoStack = []; lastType = {}; preview = null;
  settled = tuning ? JSON.stringify(tuning) : "";
  if (current) remember("speaker", current.id);
  $("#compare").value = "";
  renderAll();
  document.dispatchEvent(new Event("speakerchange"));
  if (current) { readLevel(); readSource(); }
}

function addDialog() {
  const ip = make("input", {placeholder: "192.168.1.50", maxLength: 15, spellcheck: false, required: true});
  const name = make("input", {placeholder: "For example: Bar left", maxLength: 48});
  ask({title: "Add a speaker", body: [make("label", {}, "IP address", ip), make("label", {}, "Name", name)],
    buttons: [["Cancel", null], ["Add speaker", true, "primary"]],
    onChoose: async () => {
      if (!ipPattern.test(ip.value.trim())) throw new Error("Enter an address like 192.168.1.50.");
      await addSpeaker({ip: ip.value.trim(), name: name.value.trim()});
    }});
  ip.focus();
}

function ledClass(status) {
  if (!status?.online) return "led";
  return "led " + (status.faults.length ? "fault" : status.ready === false ? "standby" : status.power);
}
function stateText(status) {
  if (!status) return "Checking…";
  if (!status.online) return "Offline";
  if (status.faults.length) return status.faults.join(", ");
  if (status.ready === false) return "Needs setup";
  return {play: "Playing", mute: "Muted", standby: "Standby", off: "Powered down"}[status.power] + (status.hot ? ", running hot" : "");
}
const tuningState = speaker => !speaker.sent ? "Not sent yet" : speaker.sent !== signature(speaker.tuning) ? "Changes not sent" : speaker.saved === speaker.sent ? "Sent and saved" : "Sent, not saved";

function renderRail() {
  $("#speaker-list").replaceChildren(...speakers.map(speaker => {
    const status = states.get(speaker.ip);
    const button = make("button", {type: "button"}, make("span", {className: ledClass(status)}), make("strong", {textContent: speaker.name}),
      make("span", {className: "num", textContent: status?.online ? level(status.output_db) : ""}),
      make("small", {textContent: speaker.ip + " · " + stateText(status)}));
    button.setAttribute("aria-current", String(speaker === current));
    button.addEventListener("click", () => selectSpeaker(speaker.id));
    return make("li", {}, button);
  }));
}

function renderBar() {
  $("#empty-state").hidden = Boolean(current);
  $("#workspace").hidden = !current;
  if (!current) return;
  const status = states.get(current.ip);
  $("#speaker-name").textContent = current.name;
  $("#speaker-ip").textContent = current.ip;
  const chip = $("#speaker-state");
  chip.textContent = stateText(status);
  chip.className = "chip " + (!status?.online ? "" : status.faults.length ? "bad" : status.power === "play" && status.ready !== false ? "ok" : "warn");
  $("#bar-level").textContent = status?.online ? level(status.output_db) : "–";
  const muted = status?.power === "mute";
  const standby = status?.power === "standby" && status.ready !== false;
  $("#mute").textContent = muted ? "Unmute" : standby ? "Play" : "Mute";
  $("#mute").classList.toggle("active", muted);
  $("#mute").disabled = busy || !status?.online || !(standby || ["play", "mute"].includes(status.power));
  const state = tuningState(current), listening = $("#compare").value;
  $("#send-state").textContent = listening ? "Listening with a block bypassed" : state;
  $("#send-state").className = "chip " + (state === "Sent and saved" && !listening ? "ok" : state === "Sent, not saved" && !listening ? "" : "warn");
  $("#send").disabled = $("#send-save").disabled = busy;
}

function renderMonitor() {
  $("#monitor-body").replaceChildren(...speakers.map(speaker => {
    const status = states.get(speaker.ip), online = status?.online;
    const open = make("button", {type: "button", textContent: "Tune"});
    open.addEventListener("click", async () => { await selectSpeaker(speaker.id); showView("tune"); });
    const mute = make("button", {type: "button", textContent: status?.power === "mute" ? "Unmute" : "Mute", disabled: !online || !["play", "mute"].includes(status.power)});
    mute.addEventListener("click", () => setPower([speaker], status.power === "mute" ? "play" : "mute"));
    return make("tr", {},
      make("td", {}, make("strong", {textContent: speaker.name}), make("small", {textContent: speaker.ip})),
      make("td", {}, make("span", {className: ledClass(status)}), stateText(status)),
      make("td", {textContent: online ? level(status.output_db) : "–"}),
      make("td", {textContent: online ? (status.clock_ok && status.pll_ok ? "Locked" : "Not locked") : "–"}),
      make("td", {textContent: speaker.tuning ? speaker.tuning.name : "–"}, make("small", {textContent: speaker.tuning ? tuningState(speaker) : ""})),
      make("td", {}, make("div", {className: "row"}, open, mute)));
  }));
}

// The chip gives flags, not measurements: no impedance, degrees, current or voltage.
function ampFacts(status) {
  const has = (...names) => names.filter(name => status.faults.includes(name));
  const wiring = has("Overcurrent", "Output overcurrent", "DC protection"), supply = has("Supply undervoltage", "Supply overvoltage");
  return [
    ["State", {play: "Playing", mute: "Muted", standby: "Standby", off: "Powered down"}[status.power], status.power === "play" ? "" : "warn"],
    ["Output level", level(status.output_db), ""],
    ["Temperature", has("Overtemperature").length ? "Overheated, output protected" : status.hot ? "Hot, close to its limit" : "OK", has("Overtemperature").length ? "bad" : status.hot ? "warn" : "ok"],
    ["Output and wiring", wiring.length ? wiring.join(", ") + ". Check for a short in the speaker or cable." : "No fault", wiring.length ? "bad" : "ok"],
    ["Supply", supply.length ? supply[0].replace("Supply u", "U").replace("Supply o", "O") : "OK", supply.length ? "bad" : "ok"],
    ["Audio clock", status.clock_ok && status.pll_ok ? "Locked" : "Not locked", status.clock_ok && status.pll_ok ? "ok" : "warn"],
  ];
}
function renderAmp() {
  const status = current && states.get(current.ip);
  const facts = status?.online ? ampFacts(status) : [["State", status ? "Offline" : "Checking…", "warn"]];
  $("#amp-facts").replaceChildren(...facts.map(([name, text, tone]) => make("div", {}, make("dt", {textContent: name}), make("dd", {textContent: text, className: tone}))));
}

// A restart loses the board's input mix, and the Dante output feed too if the last save was made without it.
const inputChecks = new Map();
async function keepInputs() {
  for (const speaker of [...speakers]) {
    const status = states.get(speaker.ip);
    // Before the saved tuning has loaded, it would overwrite the feed again.
    if (!(speaker.inputs || speaker.outputs) || !status?.online || status.ready === false || Date.now() - (inputChecks.get(speaker.id) || 0) < 15000) continue;
    inputChecks.set(speaker.id, Date.now());
    try {
      const {restored} = await post("/api/speakers/inputs", {ip: speaker.ip, inputs: speaker.inputs, outputs: speaker.outputs});
      if (restored.length) toast(speaker.name + " lost its " + restored.join(" and ") + ", probably in a restart. Put back now.");
    } catch { /* Tried again in 15 seconds. */ }
  }
}

let statusTimer;
async function pollStatus() {
  clearTimeout(statusTimer);
  if (speakers.length && !document.hidden && !busy) {
    try {
      const {status} = await post("/api/speakers/status", {ips: speakers.map(item => item.ip)});
      for (const item of status) {
        // One lost packet is not an outage: need two misses in a row.
        const before = states.get(item.ip);
        if (!item.online && before?.online && !before.missed) before.missed = true;
        else states.set(item.ip, item);
      }
      renderRail(); renderBar(); renderMonitor(); renderChain(); renderOutput();
      await keepInputs();
    } catch { /* The next poll tries again. */ }
  }
  statusTimer = setTimeout(pollStatus, 4000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollStatus(); });

async function setPower(list, state) {
  for (const speaker of list) {
    try { states.set(speaker.ip, (await post("/api/speakers/power", {ip: speaker.ip, state})).status); }
    catch (error) { toast(speaker.name + ": " + error.message, "error"); }
  }
  renderRail(); renderBar(); renderMonitor();
}

let lastFound = "";
async function discover() {
  try {
    const data = await (await fetch("/api/discover")).json();
    let changed = false;
    for (const device of data.devices) {
      const known = speakers.find(item => item.mac === device.mac) || speakers.find(item => item.ip === device.ip);
      if (known && (known.mac !== device.mac || known.ip !== device.ip || known.hostname !== device.hostname)) {
        try { await saveSpeaker({id: known.id, mac: device.mac, ip: device.ip, hostname: device.hostname}); changed = true; }
        catch { /* Another entry holds the address; leave both alone. */ }
      }
    }
    if (changed) { renderRail(); renderBar(); }
    const fresh = data.devices.filter(device => !speakers.some(item => item.ip === device.ip || item.mac === device.mac));
    const text = JSON.stringify([fresh, data.discovery_error, speakers.length]);
    if (text === lastFound) return;
    lastFound = text;
    $("#found-wrap").hidden = !fresh.length;
    $("#found-list").replaceChildren(...fresh.map(device => {
      const button = make("button", {type: "button", title: "Add this speaker"}, make("span", {className: "led"}),
        make("strong", {textContent: device.hostname || device.id}), make("span", {className: "num", textContent: "Add"}), make("small", {textContent: device.ip}));
      button.addEventListener("click", () => addSpeaker({ip: device.ip, mac: device.mac, hostname: device.hostname}).catch(error => toast(error.message, "error")));
      return make("li", {}, button);
    }));
    $("#discovery-note").textContent = data.discovery_error ? "Automatic discovery is blocked, probably by an Audiocom tool using the same port. You can still add speakers by IP address."
      : fresh.length || speakers.length ? "" : "Listening for speakers on the network…";
  } catch { $("#discovery-note").textContent = "Discovery is not available right now."; }
}

// ---------------------------------------------------------------------------
// Editing, undo and saving
// ---------------------------------------------------------------------------
function edited({fields = false} = {}) {
  if (fields) renderEditors();
  renderChain(); renderBar(); drawAll();
  clearTimeout(previewTimer);
  previewTimer = setTimeout(refreshPreview, 90);
  clearTimeout(historyTimer);
  historyTimer = setTimeout(settle, 350);
}
function settle() {
  clearTimeout(historyTimer);
  const now = JSON.stringify(tuning);
  if (now === settled) return;
  undoStack.push(settled);
  if (undoStack.length > 100) undoStack.shift();
  redoStack = [];
  settled = now;
  queueSave();
  renderHistory();
}
function queueSave() {
  clearTimeout(saveTimer);
  const speaker = current, value = tuning;
  saveTimer = setTimeout(() => {
    saveTimer = null;
    post("/api/speakers/save", {id: speaker.id, tuning: value}).catch(error => toast("Edits could not be stored: " + error.message, "error"));
  }, 700);
}
function renderHistory() { $("#undo").disabled = !undoStack.length; $("#redo").disabled = !redoStack.length; }
function step(from, to) {
  settle();
  if (!from.length) return;
  to.push(settled);
  settled = from.pop();
  tuning = current.tuning = JSON.parse(settled);
  queueSave(); renderHistory(); edited({fields: true});
}
function replaceTuning(next) {
  settle();
  tuning = current.tuning = next;
  edited({fields: true});
  settle();
}

async function refreshPreview() {
  if (!tuning) return;
  const request = ++previewRequest;
  try {
    // Outside the FIR block, show what the speaker plays: no FIR unless a check heard it work.
    const shown = block === "fir" || current.fir_check === "working" ? tuning : {...tuning, fir: {...tuning.fir, left: FLAT_FIR()}};
    const data = await post("/api/dsp/preview", {preset: shown, points: 384});
    if (request === previewRequest) { preview = data; drawResponse(); }
  } catch (error) { if (request === previewRequest) $("#response-hint").textContent = error.message; }
}

// ---------------------------------------------------------------------------
// Sending
// ---------------------------------------------------------------------------
async function working(message, action) {
  if (busy) return null;
  busy = true; renderBar();
  const note = toast(message, "busy");
  try { return await action(); }
  catch (error) { toast(error.message, "error"); return null; }
  finally { note.remove(); busy = false; renderBar(); pollStatus(); }
}

// A restarted board without a saved tuning loses its output mode, DSP and level.
async function restoreSetup(speaker, value, inDialog = false) {
  const [status] = (await post("/api/speakers/status", {ips: [speaker.ip]})).status;
  states.set(speaker.ip, status);
  if (!status.online || status.ready !== false) return false;
  if (inDialog) throw new Error("It has restarted and lost its setup. Open the speaker and press Send to set it up again.");
  if (!await confirmAsk("Set up " + speaker.name + " again?", ["It has restarted without a saved tuning, so it is at " + level(status.output_db) + " with its DSP and single-speaker output mode off.",
    "Its working setup is put back at −30 dB and this tuning is sent. Raise the output level afterwards."], "Set up and send")) return null;
  states.set(speaker.ip, (await post("/api/speakers/prepare", {ip: speaker.ip, preset: value})).status);
  return true;
}

async function sendTuning(speaker, value, bypass = "") {
  const restored = await restoreSetup(speaker, value, $("#dialog").open);
  if (restored === null) return false;
  if (!restored || bypass) await post("/api/dsp/apply", {ip: speaker.ip, preset: value, bypass, allow_unverified_fir: true});
  if (!bypass) await saveSpeaker({id: speaker.id, sent: signature(value), sent_at: new Date().toISOString()});
  return true;
}

// A send leaves the output as it was, so say when that means silence.
const silentNote = speaker => ({standby: " Its output is off, so press Play to hear it.", mute: " It is muted."})[states.get(speaker.ip)?.power] || "";

// FIR is experimental on this chip, so the server only accepts it at −30 dB.
async function readyForFir(speaker, value, bypass = "") {
  if (bypass === "fir" || isFlatFir(value.fir.left)) return true;
  const data = await post("/api/dsp/output-levels", {ip: speaker.ip});
  levels.set(speaker.ip, data.output_levels);
  if (data.output_levels.channels.every(channel => channel.gain_db === -30)) return true;
  const answer = await confirmAsk("Set " + speaker.name + " to −30 dB first?",
    ["This chip has not been shown to run FIR filters, so they are only sent at the −30 dB test level.", "The level is " + level(data.output_levels.channels[0].gain_db) + " now."], "Set to −30 dB and send");
  if (!answer) return false;
  await setLevel(speaker, -30);
  return true;
}

async function send(bypass = "") {
  settle();
  const speaker = current, value = clone(tuning);
  return working(bypass ? "Bypassing a block to listen…" : "Sending to " + speaker.name + ". The sound drops out briefly.", async () => {
    if (!await readyForFir(speaker, value, bypass)) return false;
    if (!await sendTuning(speaker, value, bypass)) return false;
    if (!bypass) { $("#compare").value = ""; toast(speaker.name + " is up to date. The settings were read back and match." + silentNote(speaker), silentNote(speaker) ? "error" : undefined); }
    return true;
  });
}

// Keeps the running tuning and output level for the next power-up.
async function saveMemory(speaker, value) {
  const data = await post("/api/dsp/output-levels", {ip: speaker.ip});
  const startup = data.output_levels.channels[0].gain_db;
  await post("/api/dsp/flash", {ip: speaker.ip, preset: value, startup_db: startup, confirm_flash_write: true});
  await saveSpeaker({id: speaker.id, saved: signature(value), saved_at: new Date().toISOString(), saved_db: startup});
}

async function sendAndSave() {
  settle();
  const speaker = current, value = clone(tuning);
  if (!isFlatFir(value.fir.left)) {
    await ask({title: "Turn the FIR off to save", body: "This chip has not been shown to run FIR filters, so they cannot be kept in the speaker's memory. Use Match with EQ bands, or turn the FIR off. Send still works for a listening test."});
    return;
  }
  const now = states.get(speaker.ip)?.output_db;
  if (!await confirmAsk("Send and save to " + speaker.name + "?", ["The tuning is applied now, checked, then kept in the speaker's memory in place of anything saved before. Keep the speaker powered until it finishes.",
    "After a power cut the speaker starts by itself with this tuning" + (now === undefined ? "." : " at its present output level, " + level(now) + "."),
    "After a restart the board can report 0 dB for about 11 seconds before the saved tuning loads, so keep the source down while it starts."], "Send and save")) return;
  await working("Sending and saving to " + speaker.name + ". The sound drops out briefly.", async () => {
    if (!await sendTuning(speaker, value)) return;
    $("#compare").value = "";
    await saveMemory(speaker, value);
    toast("Sent and saved to " + speaker.name + ". Restart the speaker once to confirm it loads." + silentNote(speaker));
  });
}

async function setLevel(speaker, db) {
  const before = (await post("/api/dsp/output-levels", {ip: speaker.ip})).output_levels;
  const data = await post("/api/dsp/output-levels/apply", {ip: speaker.ip, gain_db: db, baseline: before.baseline});
  levels.set(speaker.ip, data.output_levels);
  const status = states.get(speaker.ip);
  if (status) status.output_db = data.output_levels.channels[0].gain_db;
  renderOutput(true); renderBar(); renderRail(); renderChain();
  return data.output_levels;
}
async function readLevel() {
  const speaker = current;
  try { levels.set(speaker.ip, (await post("/api/dsp/output-levels", {ip: speaker.ip})).output_levels); }
  catch { levels.delete(speaker.ip); }
  if (speaker === current) renderOutput(true);
}
async function readSource() {
  const speaker = current;
  $("#source-name").textContent = "Reading…";
  try {
    const {current: route} = await post("/api/audio/route/read", {ip: speaker.ip});
    const routed = (route.sources || []).filter(item => item.source_device);
    sources.set(speaker.ip, route.sources?.length > 1 && routed.length ? routed.map(item => item.channel + ": " + item.source_channel + " @ " + item.source_device).join(", ")
      : route.source_device ? route.source_channel + " @ " + route.source_device
      : route.flows.some(flow => flow.identity) ? "AES67 stream" : "Nothing routed");
  } catch { sources.set(speaker.ip, ""); }
  if (speaker === current) renderSource();
}
function renderSource() {
  const source = current && sources.get(current.ip);
  $("#source-name").textContent = source || (source === "" ? "Could not be read" : "Not read");
  $("#cap-source").textContent = source || "Input";
}

// ---------------------------------------------------------------------------
// Copy and paste
// ---------------------------------------------------------------------------
const BLOCKS = [["input", "Input gain", ["gain_mixer"]], ["fir", "FIR", ["fir", "fir_rate"]], ["eq", "EQ", ["equalizer"]],
  ["dynamics", "Dynamics", ["mbdrc"]], ["limiter", "Limiter and clip", ["postprocessor"]]];

function mergeBlocks(source, target, chosen) {
  const next = clone(target);
  for (const [key, , paths] of BLOCKS) {
    if (!chosen.has(key)) continue;
    for (const path of paths) next[path] = clone(source[path]);
  }
  next.stages = {...next.stages};
  for (const stage of ["dynamics", "limiter"]) {
    if (!chosen.has(stage)) continue;
    if (source.stages?.[stage] === undefined) delete next.stages[stage];
    else next.stages[stage] = source.stages[stage];
  }
  next.name = chosen.size === BLOCKS.length ? source.name : target.name;
  if (chosen.size === BLOCKS.length) next.notes = source.notes;
  return next;
}

function copyTuning() {
  settle();
  clipboard = {id: current.id, name: current.name, tuning: clone(tuning)};
  toast("Copied the tuning from " + current.name + ".");
}

async function pasteDialog() {
  if (!clipboard) copyTuning();
  settle();
  const source = clipboard;
  const targets = speakers.filter(item => item.id !== source.id);
  if (!targets.length) {
    await ask({title: "Add another speaker first", body: "The tuning from " + source.name + " is copied and ready. Add the other speakers from the list on the left, then paste."});
    return;
  }
  const rows = targets.map(speaker => {
    const box = make("input", {type: "checkbox", checked: speakers.length === 2 || (current.id === speaker.id)});
    const note = make("small", {textContent: stateText(states.get(speaker.ip))});
    return {speaker, box, note, row: make("label", {}, box, speaker.name, note)};
  });
  const blocks = BLOCKS.map(([key, text]) => [key, make("input", {type: "checkbox", checked: true}), text]);
  const all = make("button", {type: "button", textContent: "Select all"});
  all.addEventListener("click", () => rows.forEach(item => { item.box.checked = true; }));
  const sendNow = make("input", {type: "checkbox", checked: true});
  const keep = make("input", {type: "checkbox"});
  sendNow.addEventListener("change", () => { keep.disabled = !sendNow.checked; if (keep.disabled) keep.checked = false; });
  const withLevel = make("input", {type: "checkbox"});
  const sourceLevel = states.get(speakers.find(item => item.id === source.id)?.ip)?.output_db;
  withLevel.disabled = sourceLevel === undefined;
  await ask({
    title: "Paste tuning from " + source.name,
    body: [make("div", {className: "panel-head"}, make("strong", {textContent: "To"}), all), make("div", {className: "pick"}, ...rows.map(item => item.row)),
      make("h3", {textContent: "What to paste"}),
      make("div", {className: "pick columns"}, ...blocks.map(([, box, text]) => make("label", {}, box, text)),
        make("label", {}, withLevel, "Output level" + (sourceLevel === undefined ? "" : " (" + level(sourceLevel) + ")"))),
      make("label", {className: "check"}, sendNow, "Send to the speakers now"),
      make("label", {className: "check"}, keep, "Save in their memory too, with their output level")],
    buttons: [["Cancel", null], ["Paste", true, "primary"]],
    onChoose: async () => {
      const picked = rows.filter(item => item.box.checked);
      const chosen = new Set(blocks.filter(([, box]) => box.checked).map(([key]) => key));
      if (!picked.length) throw new Error("Choose at least one speaker.");
      if (!chosen.size && !withLevel.checked) throw new Error("Choose at least one thing to paste.");
      if (keep.checked && !chosen.size) throw new Error("Choose at least one block to paste if you want it saved in memory.");
      if (keep.checked && chosen.has("fir") && !isFlatFir(source.tuning.fir.left)) throw new Error("FIR filters cannot be saved in memory. Untick FIR or the memory option.");
      let failed = 0;
      busy = true;
      try {
        for (const item of picked) {
          const {speaker, note} = item;
          note.className = ""; note.textContent = "Pasting…";
          try {
            if (chosen.size) {
              const base = speaker.tuning || (await post("/api/dsp/preset", {name: "FLAT"})).preset;
              const next = mergeBlocks(source.tuning, base, chosen);
              if (speaker === current) replaceTuning(next); else speaker.tuning = next;
              await post("/api/speakers/save", {id: speaker.id, tuning: next});
              if (sendNow.checked) { note.textContent = "Sending…"; await sendTuning(speaker, next); }
            }
            if (withLevel.checked) await setLevel(speaker, sourceLevel);
            if (keep.checked) { note.textContent = "Saving…"; await saveMemory(speaker, speaker.tuning); }
            note.className = "ok"; note.textContent = keep.checked ? "Sent and saved" : sendNow.checked || !chosen.size ? "Done" : "Pasted, not sent";
            item.box.checked = false;
          } catch (error) { failed += 1; note.className = "bad"; note.textContent = error.message; }
        }
      } finally { busy = false; renderAll(); pollStatus(); }
      if (failed) throw new Error(failed + " of " + picked.length + " did not finish. They are still ticked, so you can try again.");
      toast("Pasted to " + picked.length + (picked.length === 1 ? " speaker." : " speakers."));
    }});
}

// ---------------------------------------------------------------------------
// Block editors
// ---------------------------------------------------------------------------
function field(text, path, options = {}) {
  const raw = getPath(tuning, path);
  const value = options.as === "threshold" ? thresholdDb(raw) : options.as === "ms" ? raw * 1000 : raw;
  const input = make("input", {type: "number", value: num(value, 4), step: options.step ?? "any"});
  if (options.min !== undefined) input.min = options.min;
  if (options.max !== undefined) input.max = options.max;
  Object.assign(input.dataset, {path, as: options.as || ""});
  if (options.label === false) { input.setAttribute("aria-label", text); return input; }
  return make("label", {}, text, input);
}
function check(text, path, options = {}) {
  const input = make("input", {type: "checkbox", checked: Boolean(getPath(tuning, path))});
  Object.assign(input.dataset, {path, as: options.as || "bool"});
  if (options.label === false) { input.setAttribute("aria-label", text); return input; }
  return make("label", {className: "check"}, input, text);
}
// The chip stores how much is taken off, not a slope. Above the threshold it
// removes that share of the overshoot: 0 is none, 0.5 is 2:1, 1 is a limiter.
// Below the expander threshold it adds that much again: 0 is none, 1 is 1:2.
const RATIOS = {
  comp: {hint: "Enter a ratio from 1:1 to ∞:1, such as 4:1. Type inf for a limiter.",
    show: raw => (Math.abs(1 - raw) < .0005 ? "∞" : num(1 / (1 - raw), 2)) + ":1",
    read: text => {
      if (/^(inf(inity)?|∞)(:1)?$/i.test(text)) return 1;
      const ratio = /^\d*\.?\d+(:1)?$/.test(text) ? parseFloat(text) : NaN;
      return ratio >= 1 ? 1 - 1 / ratio : NaN;
    }},
  exp: {hint: "Enter a ratio from 1:1 to 1:6, such as 1:2.",
    show: raw => "1:" + num(1 + Number(raw), 2),
    read: text => {
      const match = /^(?:1:)?(\d*\.?\d+)$/.exec(text) || /^(\d*\.?\d+):1$/.exec(text), ratio = match ? Number(match[1]) : NaN;
      return ratio >= 1 && ratio <= 6 ? ratio - 1 : NaN;
    }},
};
const ratioText = (raw, as) => RATIOS[as].show(Number(raw));
function ratioField(text, path, as, options = {}) {
  const input = make("input", {type: "text", className: "ratio", value: ratioText(getPath(tuning, path), as), title: RATIOS[as].hint, autocomplete: "off", spellcheck: false});
  Object.assign(input.dataset, {path, as});
  if (options.label === false) { input.setAttribute("aria-label", text); return input; }
  return make("label", {}, text, input);
}
const DB = {min: -60, max: 18};
const expander = base => [field("Expander threshold (dB)", base + ".thresh2", {as: "threshold", min: -95.8125, max: 0}), ratioField("Expander ratio", base + ".ratio2", "exp"),
  field("Makeup attack (ms)", base + ".makeup_at", {as: "ms", min: .001, max: 5000}), field("Makeup release (ms)", base + ".makeup_rt", {as: "ms", min: .001, max: 5000})];

function renderEditors() {
  if (!tuning) return;
  $("#input-fields").replaceChildren(field("Mix level (dB)", "gain_mixer.left1", {min: -120, max: 18}), check("Invert polarity", "gain_mixer.signs.0", {as: "bit"}));
  $("#input2-fields").replaceChildren(field("Second input gain (dB)", "gain_mixer.left2", {min: -120, max: 18}), check("Invert polarity", "gain_mixer.signs.1", {as: "bit"}));
  $("#input-second").hidden = !($("#input-second").open = tuning.gain_mixer.left2 > -120);

  $("#eq-body").replaceChildren(...tuning.equalizer.left.bands.map((band, i) => {
    const base = "equalizer.left.bands." + i, off = Number(band.type) === BYPASS;
    const on = make("input", {type: "checkbox", checked: !off});
    on.dataset.bandOn = i; on.setAttribute("aria-label", "Band " + (i + 1) + " on");
    const shown = off ? band.off_type ?? 22 : Number(band.type);
    const type = make("select", {}, ...Object.keys(TYPES).filter(key => ![23, 24, 30].includes(Number(key)) || Number(key) === shown)
      .sort((a, b) => Object.values(TYPES).indexOf(TYPES[a]) - Object.values(TYPES).indexOf(TYPES[b])).map(key => new Option(TYPES[key], key)));
    type.value = String(shown); type.dataset.bandType = i; type.setAttribute("aria-label", "Band " + (i + 1) + " type");
    const gain = field("Band " + (i + 1) + " gain", base + ".gain_db", {min: -24, max: 18, step: "any", label: false});
    gain.disabled = !off && !GAIN_TYPES.has(Number(band.type));
    const row = make("tr", {className: (off ? "off" : "") + (i === selectedBand ? " selected" : "")}, make("td", {textContent: i + 1}), make("td", {}, on), make("td", {}, type),
      make("td", {}, field("Band " + (i + 1) + " frequency", base + ".fc", {min: 20, max: 20000, label: false})), make("td", {}, gain),
      make("td", {}, field("Band " + (i + 1) + " Q", base + ".q", {min: .05, max: 20, label: false})));
    row.dataset.band = i;
    return row;
  }));

  renderFir();

  const mb = tuning.mbdrc;
  const mode = make("select", {}, new Option("One full-range band", 0), new Option("Two bands", 1), new Option("Three bands", 2));
  mode.value = String(mb.mode); Object.assign(mode.dataset, {path: "mbdrc.mode", as: "int"});
  $("#crossover-fields").replaceChildren(make("label", {}, "Bands", mode), ...(mb.mode > 0 ? [field("Low split (Hz)", "mbdrc.low_fc", {min: 20, max: 20000})] : []), ...(mb.mode > 1 ? [field("High split (Hz)", "mbdrc.high_fc", {min: 20, max: 20000})] : []));
  const names = activeBands();
  $("#dynamics-body").replaceChildren(...names.map(([i, name]) => {
    const base = "mbdrc.bands." + i, cell = (text, key, options) => make("td", {}, field(name + " " + text, base + "." + key, {...options, label: false}));
    return make("tr", {}, make("td", {textContent: name}), make("td", {}, check(name + " band on", base + ".enabled", {label: false})),
      cell("threshold", "thresh1", {as: "threshold", min: -95.8125, max: 0}), make("td", {}, ratioField(name + " ratio", base + ".ratio1", "comp", {label: false})),
      cell("attack", "at", {as: "ms", min: .001, max: 5000}), cell("release", "rt", {as: "ms", min: .001, max: 5000}), cell("makeup", "makeup_gain_db", {min: -60, max: 42}));
  }));
  const mix = {0: "mix1_left_low", 1: "mix1_left_mid", 2: "mix1_left_high"};
  $("#dynamics-more").replaceChildren(...names.map(([i, name]) => make("fieldset", {}, make("legend", {textContent: name}),
    make("div", {className: "grid"}, ...expander("mbdrc.bands." + i), field("Band level (dB)", "mbdrc." + mix[i], DB)))),
    make("div", {className: "grid"}, field("Dynamics output (dB)", "mbdrc.gain_left", DB)));

  const post0 = "postprocessor.bands.0";
  $("#limiter-fields").replaceChildren(field("Threshold (dB)", post0 + ".thresh1", {as: "threshold", min: -95.8125, max: 0}), ratioField("Ratio", post0 + ".ratio1", "comp"),
    field("Attack (ms)", post0 + ".at", {as: "ms", min: .001, max: 5000}), field("Release (ms)", post0 + ".rt", {as: "ms", min: .001, max: 5000}), field("Makeup (dB)", post0 + ".makeup_gain_db", {min: -60, max: 42}));
  $("#limiter-more").replaceChildren(...expander(post0));
  $("#clip-fields").replaceChildren(field("Ceiling (dB)", "postprocessor.clipper_left_db", {min: -60, max: 0}));
  $("#dynamics-on").checked = stageOn("dynamics");
  $("#limiter-on").checked = stageOn("limiter");
}

// The chip folds unused split points: one band runs on the low path, two on low and high.
function activeBands() {
  return [[[0, "Full"]], [[0, "Low"], [2, "High"]], [[0, "Low"], [1, "Mid"], [2, "High"]]][Number(tuning.mbdrc.mode)] || [];
}

function renderFir() {
  const flat = isFlatFir(tuning.fir.left);
  $("#fir-on").checked = !flat;
  $("#fir-on").disabled = flat && !tuning.fir.parked;
  $("#fir-taps").value = tuning.fir.left.map(value => num(value, 8)).join("; ");
  $("#fir-rate").value = String(tuning.fir_rate);
  const result = current.fir_check, box = $("#fir-check-box");
  box.className = "callout" + (result === "working" ? " good" : result === "absent" ? " bad" : "");
  const [title, text] = result === "working" ? ["FIR is working on this speaker", "The check made the speaker go silent, so the chip runs the 128-tap stage."]
    : result === "absent" ? ["This speaker plays straight past the FIR", "Audio carried on with every tap at zero, so this chip stores the filter but does not run it. Use Match with EQ bands to get a similar response that does work."]
    : ["This chip stores FIR filters but does not seem to run them", "On an FS2105SE board, a 2 kHz high-pass and a 1 kHz low-pass both read back correctly and changed nothing by ear. Use Match with EQ bands instead. If this board has a different chip, check it: play music and listen for silence."];
  $("#fir-check-title").textContent = title;
  $("#fir-check-text").textContent = text;
  $("#fir-check").textContent = result ? "Check again" : "Check FIR on this speaker";
}

function renderOutput(force = false) {
  if (!current) return;
  const read = levels.get(current.ip), db = states.get(current.ip)?.output_db ?? read?.channels[0].gain_db;
  $("#output-now").textContent = db === undefined ? "–" : level(db);
  $("#output-note").textContent = db === undefined ? "Speaker not reachable" : current.saved_db == null || current.saved_db === db ? "" : "Starts up at " + level(current.saved_db) + ". Use Send and save to change that.";
  for (const id of ["#output-slider", "#output-db", "#output-apply", "#output-safe"]) $(id).disabled = db === undefined;
  if (force && db !== undefined) { $("#output-slider").value = db; $("#output-db").value = num(db, 4); }
}

function renderChain() {
  if (!tuning) return;
  const live = states.get(current.ip);
  const bands = tuning.equalizer.left.bands.filter(band => Number(band.type) !== BYPASS).length;
  const gain = tuning.gain_mixer.left1, clip = tuning.postprocessor.clipper_left_db, flat = isFlatFir(tuning.fir.left);
  const info = {
    input: [gain <= -120 ? "Muted" : signed(gain) + " dB" + (tuning.gain_mixer.signs[0] ? ", inverted" : ""), true],
    fir: [flat ? "Flat" : current.fir_check === "working" ? "On" : "Not heard", !flat],
    eq: [bands ? bands + (bands === 1 ? " band" : " bands") : "Flat", bands > 0],
    dynamics: [stageOn("dynamics") ? ["Full range", "2 bands", "3 bands"][tuning.mbdrc.mode] : "Off", stageOn("dynamics")],
    limiter: [stageOn("limiter") ? level(thresholdDb(tuning.postprocessor.bands[0].thresh1)) : "Off", stageOn("limiter")],
    output: [live?.online ? (live.power === "mute" ? "Muted" : level(live.output_db)) : "Offline", Boolean(live?.online && live.power === "play")],
    clip: [clip < 0 ? level(clip) : "0 dB", clip < 0],
    speaker: [!live?.online ? "Offline" : live.faults.length ? live.faults[0] : live.hot ? "Running hot" : "No faults", Boolean(live?.online)],
  };
  $("#chain [data-block=speaker]").classList.toggle("bad", Boolean(live?.online && live.faults.length));
  $("#chain [data-block=speaker]").classList.toggle("warn", Boolean(live?.online && !live.faults.length && live.hot));
  renderAmp();
  for (const button of $$("[data-block]")) {
    const [text, on] = info[button.dataset.block];
    button.querySelector("small").textContent = text;
    button.classList.toggle("off", !on);
    const chosen = button.dataset.block === block;
    button.setAttribute("aria-selected", String(chosen));
    button.tabIndex = chosen ? 0 : -1;
  }
}

function showBlock(name) {
  if (tuning && (name === "fir") !== (block === "fir") && !isFlatFir(tuning.fir.left)) { block = name; refreshPreview(); }
  block = name;
  for (const section of $$("#editors > section")) section.hidden = section.id !== "edit-" + name;
  $("#plot-taps").hidden = name !== "fir";
  $("#plot-dynamics").hidden = !["dynamics", "limiter"].includes(name);
  $("#plot-clip").hidden = name !== "clip";
  $("#plot-response").hidden = ["dynamics", "limiter", "clip"].includes(name);
  renderChain(); drawAll();
}
function showView(name) {
  view = name;
  for (const button of $$("[data-view]")) {
    if (button.dataset.view === name) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  }
  for (const key of ["tune", "measure", "monitor", "device"]) $("#view-" + key).hidden = key !== name;
  $("#speaker-bar").hidden = name === "monitor";
  if (name === "monitor") renderMonitor();
  drawAll();
  document.dispatchEvent(new CustomEvent("viewchange", {detail: name}));
}
function renderAll() {
  renderRail(); renderBar(); renderMonitor(); renderHistory();
  if (!current) return;
  renderSource(); renderEditors(); renderOutput(true); renderChain(); refreshPreview(); drawAll();
}

// ---------------------------------------------------------------------------
// Graphs
// ---------------------------------------------------------------------------
const colour = dspGraph.palette;
let plotMode = "magnitude";

function syncField(path, value, as) {
  setPath(tuning, path, value);
  const input = $$('[data-path="' + path + '"]')[0];
  if (input && input !== document.activeElement) input.value = RATIOS[as] ? ratioText(value, as) : num(as === "threshold" ? thresholdDb(value) : as === "ms" ? value * 1000 : value, 4);
}
function turnBandOn(i) {
  const band = tuning.equalizer.left.bands[i];
  if (Number(band.type) !== BYPASS) return;
  band.type = Number(band.off_type ?? 22);
  delete band.off_type;
}

function bandHandles() {
  const bands = tuning.equalizer.left.bands;
  return {
    levels: bands.filter(band => Number(band.type) !== BYPASS).map(band => Number(band.gain_db)),
    items(plot, xOf, frequency, magnitude) {
      // Off bands are small dots drawn first, so they never cover a band in use.
      return bands.map((band, i) => [band, i]).sort((a, b) => (Number(b[0].type) === BYPASS) - (Number(a[0].type) === BYPASS)).flatMap(([band, i]) => {
        const type = Number(band.type), off = type === BYPASS;
        if ([23, 24, 30].includes(type)) return [];
        const hasGain = off || GAIN_TYPES.has(type), startQ = Number(band.q), base = "equalizer.left.bands." + i;
        const describe = () => { selectedBand = i; $("#response-hint").textContent = "Band " + (i + 1) + ": " + Math.round(band.fc) + " Hz, " + (hasGain ? signed(Number(band.gain_db)) + " dB, " : "") + "Q " + num(band.q, 2); };
        return [{x: clamp(xOf(Number(band.fc)), plot.left, plot.right), y: clamp(magnitude.map(off || !hasGain ? 0 : Number(band.gain_db)), plot.top, plot.bottom),
          label: off && selectedBand !== i ? "" : String(i + 1), color: off ? colour.axis : colour.trace, hollow: off,
          wheel(direction) { turnBandOn(i); syncField(base + ".q", Number(clamp(Number(band.q) * 1.12 ** direction, .05, 20).toFixed(2))); describe(); edited({fields: true}); },
          move(p, drag) {
            const wasOff = Number(band.type) === BYPASS;
            turnBandOn(i);
            if (drag.shiftKey) syncField(base + ".q", Number(clamp(startQ * 2 ** ((drag.origin.y - p.y) / 45), .05, 20).toFixed(2)));
            else {
              syncField(base + ".fc", Math.round(frequency(p.x)));
              if (hasGain) syncField(base + ".gain_db", Number(clamp(magnitude.read(p.y), -24, 18).toFixed(1)));
            }
            describe(); edited({fields: wasOff});
          }}];
      });
    },
  };
}

function drawResponse() {
  if (!tuning || view !== "tune") return;
  const curves = preview ? [{...preview, frequencies: preview.freq, color: colour.trace, fill: true}] : [];
  dspGraph.response($("#response-canvas"), plotMode, curves, block === "eq" ? bandHandles() : null);
  if (block !== "eq") $("#response-hint").textContent = block === "fir" && current.fir_check !== "working" && !isFlatFir(tuning.fir.left) ? "Shows the FIR as designed. The chip does not seem to run it." : current.fir_check === "working" ? "Combined response of the input, FIR and EQ blocks." : "Combined response of the input and EQ blocks.";
  else if (!$("#response-hint").textContent.startsWith("Band")) $("#response-hint").textContent = "Drag a number to set frequency and gain. Scroll over it, or Shift-drag, to set Q. Drag a small dot to switch on another band.";
}

function drawTaps() {
  const plot = dspGraph.frame($("#tap-canvas"));
  if (!plot) return;
  const taps = tuning.fir.left, peak = Math.max(.05, ...taps.map(Math.abs));
  const x = dspGraph.scale(0, 127, plot.left, plot.right), y = dspGraph.scale(-peak, peak, plot.bottom, plot.top);
  plot.line(plot.left, y.map(0), plot.right, y.map(0), colour.zero);
  for (const tap of [0, 32, 64, 96, 127]) plot.text(tap, x.map(tap), plot.bottom + 16, "center");
  for (const value of [-peak, 0, peak]) plot.text(Number(value.toPrecision(2)), plot.left - 7, y.map(value) + 4, "right");
  dspGraph.handles(plot, taps.map((value, i) => {
    const px = x.map(i), py = y.map(value);
    plot.line(px, y.map(0), px, py, colour.target);
    return {x: px, y: py, color: colour.target, distance: p => p.y < plot.top || p.y > plot.bottom ? Infinity : Math.abs(p.x - px),
      move(p) {
        taps[i] = Number(clamp(y.read(p.y), -7.99, 7.99).toFixed(5));
        $("#tap-readout").textContent = "Tap " + i + ": " + taps[i];
        renderFir(); edited();
      }};
  }));
}

function drawDynamics() {
  const plot = dspGraph.frame($("#dynamics-canvas"));
  if (!plot) return;
  const limiter = block === "limiter";
  const stages = limiter ? [["postprocessor.bands.0", "Limiter", colour.limiter]]
    : activeBands().map(([i, name]) => ["mbdrc.bands." + i, name, [colour.low, colour.mid, colour.high][i]]);
  const chosen = stages.find(([path]) => path === drawDynamics.path) || stages[0];
  const [path, name, color] = chosen, {x, y} = dspGraph.transferAxes(plot, -96, 24);
  const model = key => { const drc = getPath(tuning, key); return {enabled: true, comp: drc.type1 ? thresholdDb(drc.thresh1) : 24, exp: drc.type2 ? thresholdDb(drc.thresh2) : -96, compShare: drc.ratio1, expShare: drc.ratio2, makeup: drc.makeup_gain_db}; };
  const inputs = Array.from({length: 193}, (_, i) => -96 + i / 2);
  for (const [key, , tint] of [...stages.filter(stage => stage !== chosen), chosen]) {
    const active = getPath(tuning, key).enabled && stageOn(limiter ? "limiter" : "dynamics");
    plot.plot(inputs.map(input => [x.map(input), y.map(dspGraph.dynamicsOutput(input, model(key)))]), tint, !active, key === path ? 2.6 : 1.3);
  }
  const drc = getPath(tuning, path), m = model(path), at = input => dspGraph.dynamicsOutput(input, m);
  const update = (key, value, text, as) => { syncField(path + "." + key, value, as); $("#dynamics-readout").textContent = name + ": " + text; edited(); };
  const mark = (input, label, move) => ({x: clamp(x.map(input), plot.left, plot.right), y: clamp(y.map(at(input)), plot.top, plot.bottom), color, label, move});
  const items = [];
  if (drc.type1) {
    items.push(mark(m.comp, "C", p => { const i = thresholdIndex(clamp(x.read(p.x), Math.min(0, m.exp + .1875), 0)); update("thresh1", i, "threshold " + level(thresholdDb(i)), "threshold"); }));
    const room = Math.min(18, -m.comp);
    if (room > 2) items.push(mark(m.comp + room, "R", p => {
      const ratio = room / clamp(y.read(p.y) - at(m.comp), .001, room), raw = ratio > 20 ? 1 : 1 - 1 / Number(ratio.toFixed(1));
      update("ratio1", raw, "ratio " + ratioText(raw, "comp"), "comp");
    }));
  }
  if (drc.type2) items.push(mark(m.exp, "E", p => { const i = thresholdIndex(clamp(x.read(p.x), -95.8125, Math.max(-95.8125, m.comp - .1875))); update("thresh2", i, "expander " + level(thresholdDb(i)), "threshold"); }));
  const middle = clamp((m.comp + m.exp) / 2, -95, -1);
  items.push(mark(middle, "G", p => { const gain = Number(clamp(y.read(p.y) - at(middle) + m.makeup, -60, 42).toFixed(1)); update("makeup_gain_db", gain, "makeup " + signed(gain) + " dB"); }));
  dspGraph.handles(plot, items);

  const time = dspGraph.frame($("#time-canvas"));
  if (!time) return;
  const left = 110, axis = dspGraph.scale(-3, Math.log10(5000), left, time.right);
  for (const ms of [.001, .1, 10, 1000]) time.text(ms + " ms", axis.map(Math.log10(ms)), time.bottom + 16, "center");
  dspGraph.handles(time, [["at", "Attack"], ["rt", "Release"], ["makeup_at", "Makeup attack"], ["makeup_rt", "Makeup release"]].map(([key, text], i) => {
    const row = time.top + (time.bottom - time.top) * i / 3;
    time.text(text, left - 9, row + 4, "right"); time.line(left, row, time.right, row);
    return {x: clamp(axis.map(Math.log10(Math.max(.001, drc[key] * 1000))), left, time.right), y: row, color, move(p) {
      const ms = Number((10 ** axis.read(clamp(p.x, left, time.right))).toPrecision(3));
      update(key, ms / 1000, text.toLowerCase() + " " + ms + " ms", "ms");
    }};
  }));
}

function drawClip() {
  const plot = dspGraph.frame($("#clip-canvas"));
  if (!plot) return;
  const ceiling = Number(tuning.postprocessor.clipper_left_db), {x, y} = dspGraph.transferAxes(plot, -60, 0);
  plot.plot([-60, ceiling, 0].map(db => [x.map(db), y.map(Math.min(db, ceiling))]), colour.limiter, false, 2.6);
  $("#clip-readout").textContent = ceiling < 0 ? "Ceiling " + level(ceiling) : "Not clipping below full scale";
  dspGraph.handles(plot, [{x: x.map(ceiling), y: y.map(ceiling), color: colour.limiter, label: "C", move(p) {
    syncField("postprocessor.clipper_left_db", Number(clamp(y.read(p.y), -60, 0).toFixed(1))); edited();
  }}]);
}
function drawAll() {
  if (!tuning || view !== "tune") return;
  drawResponse();
  if (block === "fir") drawTaps();
  if (block === "dynamics" || block === "limiter") drawDynamics();
  if (block === "clip") drawClip();
}

// ---------------------------------------------------------------------------
// Presets, files and speaker memory
// ---------------------------------------------------------------------------
let builtins = [];
async function loadPresets(choose) {
  const data = await (await fetch("/api/dsp/presets")).json();
  builtins = data.builtins.map(item => item.name);
  const group = (text, names) => { const element = make("optgroup", {label: text}); element.append(...names.map(name => new Option(name, name))); return element; };
  const notes = new Map(data.builtins.map(item => [item.name, item.notes]));
  $("#preset-select").replaceChildren(group("Whole tuning", builtins.slice(0, 1)), group("EQ only", builtins.slice(1)), ...(data.profiles.length ? [group("Saved", data.profiles)] : []));
  for (const option of $("#preset-select").options) option.title = notes.get(option.value) || "";
  if (choose) $("#preset-select").value = choose;
}
async function exportAs(format) {
  const data = await post("/api/dsp/export", {preset: tuning, format});
  const stem = (current.name + "-" + data.filename).replace(/[^\w.-]+/g, "-");
  download(stem, data.content_base64 ? new Blob([Uint8Array.from(atob(data.content_base64), c => c.charCodeAt(0))]) : data.content);
}
function comparisonReport(result) {
  return Object.entries(result.blocks).map(([name, item]) => ({left: "Speaker path", right: "Unused chip path", woofer: "Unused woofer path"}[name]) + ": " + (item.total - item.mismatches) + " of " + item.total + " settings match");
}

async function firCheck() {
  const speaker = current;
  const ready = await confirmAsk("Check FIR on " + speaker.name, ["Start some music through this speaker, then continue.",
    "The app sets every FIR tap to zero for up to 45 seconds. If the chip runs the FIR, the speaker goes silent. Everything is put back afterwards.", "The output level must be at −30 dB."], "Start check");
  if (!ready) return;
  const started = await working("Starting the FIR check…", async () => {
    const read = (await post("/api/dsp/output-levels", {ip: speaker.ip})).output_levels;
    if (read.channels.some(channel => channel.gain_db !== -30)) await setLevel(speaker, -30);
    return post("/api/dsp/fir/check", {ip: speaker.ip});
  });
  if (!started) return;
  const heard = await ask({title: "Can you still hear the music?", body: "Listen to " + speaker.name + " now.",
    buttons: [["Not sure", null], ["Yes, still playing", "absent"], ["No, it went silent", "working"]]});
  await working("Restoring the speaker…", () => post("/api/dsp/fir/restore", {ip: speaker.ip}));
  if (heard) await saveSpeaker({id: speaker.id, fir_check: heard});
  renderFir(); renderChain();
}

function setTaps(taps) { delete tuning.fir.parked; tuning.fir.left = taps; edited({fields: true}); settle(); }
function parseTaps(text) {
  const rows = text.trim().split(/\r?\n/);
  // A tap,coefficient CSV has an index column that must not be read as data.
  const values = (/^tap\s*,/i.test(rows[0]) ? rows.slice(1).map(row => row.split(",")[1]).join(" ") : text).split(/[;,\s]+/).filter(Boolean).map(Number);
  if (!values.length || values.some(value => !Number.isFinite(value))) throw new Error("Those coefficients contain something that is not a number.");
  if (values.length > 128) throw new Error("This filter has " + values.length + " taps. The chip holds 128.");
  if (values.some(value => Math.abs(value) > 8)) throw new Error("Coefficients must be between −8 and 8.");
  return [...values, ...Array(128 - values.length).fill(0)];
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------
const on = (selector, event, handler) => $(selector).addEventListener(event, async e => {
  try { await handler(e); } catch (error) { toast(error.message, "error"); }
});

on("#views", "click", e => { const button = e.target.closest("[data-view]"); if (button) showView(button.dataset.view); });
on("#add-speaker", "click", addDialog);
on("#empty-add", "click", addDialog);
on("#rename", "click", async () => {
  const input = make("input", {value: current.name, maxLength: 48, required: true});
  const speaker = current;
  const asked = ask({title: "Rename speaker", body: [make("label", {}, "Name", input), "This changes the name in this app only."], buttons: [["Cancel", null], ["Rename", true, "primary"]],
    onChoose: async () => { if (!input.value.trim()) throw new Error("Enter a name."); await saveSpeaker({id: speaker.id, name: input.value}); }});
  input.select();
  await asked; renderAll();
});
on("#remove-speaker", "click", async () => {
  if (!await confirmAsk("Remove " + current.name + "?", "Its tuning in this app is deleted too. Save it as a preset first if you want to keep it.", "Remove", true)) return;
  clearTimeout(saveTimer); saveTimer = null;
  speakers = (await post("/api/speakers/remove", {id: current.id})).speakers;
  if (clipboard?.id === current.id) clipboard.id = null;
  if (speakers.length) await selectSpeaker(speakers[0].id); else { current = tuning = null; renderAll(); }
});
on("#send", "click", () => send());
on("#compare", "change", async e => { if (await send(e.target.value) !== true) e.target.value = ""; renderBar(); });
on("#mute", "click", () => setPower([current], states.get(current.ip)?.power === "play" ? "mute" : "play"));
on("#mute-all", "click", () => setPower(speakers.filter(item => states.get(item.ip)?.power === "play"), "mute"));
on("#copy", "click", copyTuning);
on("#paste", "click", pasteDialog);
on("#monitor-paste", "click", pasteDialog);
on("#undo", "click", () => step(undoStack, redoStack));
on("#redo", "click", () => step(redoStack, undoStack));
document.addEventListener("keydown", e => {
  if (!(e.ctrlKey || e.metaKey) || $("#dialog").open || view !== "tune" || !tuning) return;
  if (e.target.matches("textarea, input:not([type=checkbox]):not([type=range])")) return;
  const key = e.key.toLowerCase();
  if (key === "z" && !e.shiftKey) { e.preventDefault(); step(undoStack, redoStack); }
  else if (key === "y" || (key === "z" && e.shiftKey)) { e.preventDefault(); step(redoStack, undoStack); }
});
on("#chain", "click", e => { const button = e.target.closest("[data-block]"); if (button) showBlock(button.dataset.block); });
on("#chain", "keydown", e => {
  const buttons = $$("[data-block]"), i = buttons.indexOf(e.target), move = {ArrowRight: 1, ArrowLeft: -1}[e.key];
  if (i < 0 || !move) return;
  e.preventDefault();
  const next = buttons[(i + move + buttons.length) % buttons.length];
  showBlock(next.dataset.block); next.focus();
});
on("#plot-mode", "click", e => {
  const button = e.target.closest("[data-mode]");
  if (!button) return;
  plotMode = button.dataset.mode;
  for (const item of $$("#plot-mode button")) item.setAttribute("aria-pressed", String(item === button));
  drawResponse();
});

on("#editors", "input", e => {
  const input = e.target, {path, as} = input.dataset;
  if (input.dataset.bandOn !== undefined) {
    const band = tuning.equalizer.left.bands[input.dataset.bandOn];
    if (input.checked) turnBandOn(input.dataset.bandOn);
    else { band.off_type = Number(band.type); band.type = BYPASS; }
    return edited({fields: true});
  }
  if (input.dataset.bandType !== undefined) {
    const band = tuning.equalizer.left.bands[input.dataset.bandType];
    if (Number(band.type) === BYPASS) band.off_type = Number(input.value); else band.type = Number(input.value);
    return edited({fields: true});
  }
  if (!path) return;
  if (input.type === "checkbox") setPath(tuning, path, as === "bit" ? Number(input.checked) : input.checked);
  else if (RATIOS[as]) {
    const raw = RATIOS[as].read(input.value.replace(/\s/g, ""));
    input.setCustomValidity(Number.isFinite(raw) ? "" : RATIOS[as].hint);
    if (!Number.isFinite(raw)) return;
    setPath(tuning, path, raw);
  } else {
    const value = Number(input.value);
    if (input.value === "" || !Number.isFinite(value) || !input.checkValidity()) return;
    setPath(tuning, path, as === "threshold" ? thresholdIndex(value) : as === "ms" ? value / 1000 : value);
  }
  if (path === "mbdrc.low_fc" || path === "mbdrc.high_fc") {
    if (tuning.mbdrc.low_fc >= tuning.mbdrc.high_fc) $("#dynamics-readout").textContent = "The low split should be below the high split.";
  }
  const stage = {mbdrc: "dynamics", postprocessor: "limiter"}[path.split(".")[0]];
  if (path.endsWith(".enabled") && input.checked) tuning.stages = {...tuning.stages, [stage]: true};
  edited({fields: path === "mbdrc.mode" || path.endsWith(".enabled")});
});
// Show the accepted value again after an out-of-range entry.
on("#editors", "change", e => {
  const {path, as} = e.target.dataset;
  if (path && !e.target.checkValidity()) { toast(RATIOS[as]?.hint || "That value is out of range.", "error"); renderEditors(); }
  else if (RATIOS[as]) e.target.value = ratioText(getPath(tuning, path), as);
});
on("#eq-body", "focusin", e => {
  const row = e.target.closest("tr");
  selectedBand = Number(row.dataset.band);
  for (const item of $$("#eq-body tr")) item.classList.toggle("selected", item === row);
  drawResponse();
});
on("#dynamics-body", "focusin", e => { const path = e.target.dataset.path; if (path) { drawDynamics.path = path.split(".").slice(0, 3).join("."); drawDynamics(); } });
on("#dynamics-on", "change", e => {
  tuning.stages = {...tuning.stages, dynamics: e.target.checked};
  if (e.target.checked && !tuning.mbdrc.bands.slice(0, 3).some(band => band.enabled)) for (const [i] of activeBands()) tuning.mbdrc.bands[i].enabled = true;
  edited({fields: true});
});
on("#limiter-on", "change", e => { tuning.stages = {...tuning.stages, limiter: e.target.checked}; tuning.postprocessor.bands[0].enabled = e.target.checked; edited({fields: true}); });
on("#eq-flat", "click", () => { for (const band of tuning.equalizer.left.bands) if (Number(band.type) !== BYPASS) { band.off_type = Number(band.type); band.type = BYPASS; } edited({fields: true}); });

on("#fir-on", "change", e => {
  if (e.target.checked) setTaps(tuning.fir.parked);
  else { const parked = tuning.fir.left; setTaps(FLAT_FIR()); tuning.fir.parked = parked; edited({fields: true}); }
});
function firInputs() {
  const kind = $("#fir-kind").value;
  for (const item of $$("#fir-design [data-for]")) {
    item.hidden = !item.dataset.for.split(" ").includes(kind);
    item.querySelector("input, select").disabled = item.hidden;
  }
  $("#fir-low-label").textContent = kind === "bandpass" ? "Lower corner (Hz)" : "Corner (Hz)";
}
on("#fir-kind", "change", firInputs);
on("#fir-design", "submit", async e => {
  e.preventDefault();
  const {taps} = await post("/api/dsp/fir/design", {kind: $("#fir-kind").value, rate: tuning.fir_rate, low_hz: $("#fir-low").valueAsNumber, high_hz: $("#fir-high").valueAsNumber, window: $("#fir-window").value, delay_tap: $("#fir-delay").valueAsNumber});
  setTaps(taps);
});
on("#fir-reset", "click", () => setTaps(FLAT_FIR()));
on("#fir-taps-apply", "click", () => setTaps(parseTaps($("#fir-taps").value)));
on("#fir-import", "click", () => $("#fir-file").click());
on("#fir-file", "change", async e => { const file = e.target.files[0]; e.target.value = ""; if (file) setTaps(parseTaps(await file.text())); });
on("#fir-rate", "change", e => { tuning.fir_rate = Number(e.target.value); edited(); });
on("#fir-to-eq", "click", async () => {
  if (isFlatFir(tuning.fir.left)) throw new Error("The FIR is flat, so there is nothing to match.");
  const result = await post("/api/dsp/fir/to-eq", {preset: tuning});
  if (!await confirmAsk("Use EQ instead of this FIR?", [result.used + " unused EQ bands can match the FIR to within " + result.rms_error_db + " dB on average, and " + result.max_error_db + " dB at worst, from 30 Hz to 18 kHz.",
    "The FIR is then set to flat. Its phase is not reproduced."], "Use EQ bands")) return;
  tuning.equalizer.left.bands = result.bands;
  setTaps(FLAT_FIR());
  showBlock("eq");
});
on("#fir-check", "click", firCheck);

on("#source-read", "click", readSource);
on("#output-slider", "input", e => { $("#output-db").value = e.target.value; });
on("#output-db", "input", e => { $("#output-slider").value = e.target.value; });
async function changeLevel(db) {
  const now = states.get(current.ip)?.output_db ?? levels.get(current.ip)?.channels[0].gain_db;
  if (db - now > 6 && !await confirmAsk("Turn " + current.name + " up by " + (db - now).toFixed(1) + " dB?", "From " + level(now) + " to " + level(db) + ". It gets louder straight away.", "Turn up")) return renderOutput(true);
  await setLevel(current, db);
}
on("#output-form", "submit", e => { e.preventDefault(); return changeLevel($("#output-db").valueAsNumber); });
on("#output-safe", "click", () => changeLevel(-30));

on("#preset-load", "click", async () => {
  const {preset} = await post("/api/dsp/preset", {name: $("#preset-select").value});
  const eqOnly = builtins.indexOf(preset.name) > 0 && $("#preset-select").selectedOptions[0]?.parentElement.label === "EQ only";
  replaceTuning(eqOnly ? mergeBlocks(preset, tuning, new Set(["eq"])) : preset);
  toast("Loaded " + preset.name + (eqOnly ? " into EQ. Everything else stays as it was." : ".") + " Send it when you are ready.");
});
on("#preset-save", "click", async () => {
  const input = make("input", {value: builtins.includes(tuning.name) ? current.name : tuning.name, maxLength: 64, required: true});
  const asked = ask({title: "Save tuning as a preset", body: make("label", {}, "Name", input), buttons: [["Cancel", null], ["Save", true, "primary"]],
    onChoose: async () => {
      const name = input.value.trim();
      if (!name) throw new Error("Enter a name.");
      if (builtins.includes(name)) throw new Error("That is a built-in name. Choose another.");
      const data = await post("/api/dsp/save", {preset: {...tuning, name}});
      tuning.name = data.name; settle();
      await loadPresets(data.name);
    }});
  input.select();
  if (await asked) toast("Preset saved.");
});
on("#preset-delete", "click", async () => {
  const name = $("#preset-select").value;
  if (builtins.includes(name)) throw new Error("Built-in starting points cannot be deleted.");
  if (await confirmAsk("Delete preset “" + name + "”?", "Speakers already using it are not affected.", "Delete", true)) { await post("/api/dsp/delete", {name}); await loadPresets(); }
});
on("#import-xml", "click", () => $("#xml-file").click());
on("#xml-file", "change", async e => {
  const file = e.target.files[0]; e.target.value = "";
  if (!file) return;
  const data = /\.json$/i.test(file.name) ? await post("/api/dsp/preset", {preset: JSON.parse(await file.text())}) : await post("/api/dsp/import", {filename: file.name, content_base64: await readBase64(file)});
  replaceTuning(data.preset); toast("Imported " + file.name + ".");
});
document.addEventListener("click", e => {
  const button = e.target.closest("[data-export]");
  if (button) exportAs(button.dataset.export).catch(error => toast(error.message, "error"));
  for (const menu of $$(".menu[open]")) if (!menu.contains(e.target) || e.target.closest(".menu button")) menu.open = false;
});
on("#readback", "click", async () => {
  if (!await confirmAsk("Check " + current.name + "?", "The speaker goes quiet for a few seconds while its settings are read.", "Check")) return;
  const data = await working("Reading settings from " + current.name + "…", () => post("/api/dsp/readback", {ip: current.ip, preset: tuning}));
  if (data) await ask({title: data.result.match ? "The speaker matches this tuning" : "The speaker has different settings", body: comparisonReport(data.result)});
});
on("#send-save", "click", sendAndSave);
on("#read-saved", "click", async () => {
  if (!await confirmAsk("Read " + current.name + "'s memory?", ["Stop the music first. The speaker has to restart, which takes about 20 seconds, and may start at a louder level.", "Its current settings are put back afterwards."], "Restart and read")) return;
  const data = await working("Restarting the speaker and reading its memory…", () => post("/api/dsp/flash/read", {ip: current.ip, preset: tuning, confirm_flash_read: true}));
  if (!data) return;
  if (await ask({title: data.comparison.match ? "Memory matches this tuning" : "Memory holds a different tuning", body: comparisonReport(data.comparison), buttons: [["Close", null], ["Download .cfg", "save", "primary"]]})) download(current.name + "-memory.cfg", data.cfg);
});

function setTheme(name) {
  document.documentElement.dataset.theme = name;
  $("#theme").textContent = name === "dark" ? "Light mode" : "Dark mode";
  remember("theme", name);
  dspGraph.theme(); drawAll();
  document.dispatchEvent(new Event("themechange"));
}
on("#theme", "click", () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
window.addEventListener("beforeunload", () => {
  if (!current || !tuning || JSON.stringify(tuning) === settled && !saveTimer) return;
  fetch("/api/speakers/save", {method: "POST", keepalive: true, headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: current.id, tuning})});
});

for (const canvas of ["#response-canvas", "#tap-canvas", "#dynamics-canvas", "#time-canvas", "#clip-canvas"].map($)) dspGraph.bind(canvas);
new ResizeObserver(() => drawAll()).observe($("#bench"));
setTheme(recall("theme") || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"));
firInputs();
showBlock("eq");
(async () => {
  try { await loadPresets(); await loadSpeakers(); }
  catch (error) { toast(error.message, "error"); }
  await discover();
  setInterval(discover, 3000);
})();
