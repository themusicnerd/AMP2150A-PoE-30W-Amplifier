"use strict";

// Board web-form settings and the FPGA gain/delay block. Loaded after app.js.
const deviceSections = {
  audio: "Dante channel counts and the digital audio format. Set the number of inputs and their levels under Input in the tuning screen.",
  network: "Hostname and IP address. Applying a change can restart the board.",
  aes67: "A separate Dolby receive mode. Turning it on can remove the speaker from Dante Controller. Leave it off for normal Dante and AES67 use.",
  dsp: "What the board reports about itself.",
};
const deviceLabels = {
  sRX: "Receive channels", sTX: "Transmit channels", sMCLK: "Master clock", sTDM: "TDM channels", sTdmClockType: "TDM clock type", sSampleAlig: "Sample alignment", sAudioStart: "Audio start",
  txtHostname: "Hostname", ipCfg: "Address mode", txtIpAddress: "IP address", txtNetmask: "Subnet mask", txtGateway: "Gateway",
  cRxEnable: "Dolby receive", cTxEnable: "Dolby transmit", PtpDoamainNum: "PTP domain", destMultIP: "Multicast address", sreUdpPort: "Source UDP port", PtpDestUdpPort: "Destination UDP port",
};
let deviceSection = "audio", deviceBaseline = null, deviceOwner = null, mixer = null;

const login = () => Object.fromEntries(new FormData($("#login")));
const board = (path, section, extra = {}) => post("/api/" + path, {ip: current.ip, ...login(), section, ...extra});
const deviceValues = () => Object.fromEntries([...$("#device-fields").querySelectorAll("[name]")].map(input => [input.name, input.type === "checkbox" ? input.checked : input.value]));
function deviceStatus(text, error = false) { $("#device-status").textContent = text; $("#device-status").classList.toggle("error", error); }
function deviceChanged() { $("#device-apply").disabled = !deviceBaseline || JSON.stringify(deviceValues()) === JSON.stringify(deviceBaseline); }

function clearDevice() {
  deviceBaseline = null; deviceOwner = null;
  $("#device-fields").replaceChildren(); $("#hardware").hidden = true; $("#device-mono").hidden = true;
  $("#device-form").hidden = false; $("#device-apply").hidden = deviceSection === "dsp";
  $("#device-intro").textContent = deviceSections[deviceSection];
  deviceStatus(""); deviceChanged();
}

function renderDevice(config) {
  deviceBaseline = {};
  $("#device-fields").replaceChildren(...Object.keys(deviceLabels).filter(name => config[name]).map(name => {
    const item = config[name];
    let input;
    if (["select", "radio"].includes(item.type)) {
      input = make("select", {}, ...item.options.map(option => new Option(item.type === "radio" ? (option.value === "1" ? "Automatic (DHCP)" : "Manual") : option.label.trim(), option.value)));
      input.value = item.value;
    } else if (item.type === "checkbox") input = make("input", {type: "checkbox", checked: item.value});
    else input = make("input", {value: item.value, required: true, spellcheck: false});
    input.name = name;
    deviceBaseline[name] = item.value;
    return item.type === "checkbox" ? make("label", {className: "check"}, input, deviceLabels[name]) : make("label", {}, deviceLabels[name], input);
  }));
  $("#device-mono").hidden = deviceSection !== "audio";
  deviceBaseline = deviceValues();
  deviceChanged();
}

async function readDevice() {
  if (!current) return;
  clearDevice();
  const speaker = current, section = deviceSection;
  deviceStatus("Reading from " + speaker.name + "…");
  try {
    const data = await board("read", section);
    if (speaker !== current || section !== deviceSection) return;
    deviceOwner = speaker.id;
    if (section === "dsp") {
      const info = data.diagnostics, status = states.get(speaker.ip);
      const facts = [["Board hostname", info.hostname], ["Amplifier chip", [info.chip_family, info.chip_id].filter(Boolean).join(" ") || "Not reported"], ["Mixer register", info.register],
        ["Dante clock", status?.online ? (status.clock_ok ? "Locked" : "Not locked") : "Not read"], ["Faults", status?.faults?.join(", ") || "None reported"]];
      $("#hardware").replaceChildren(...facts.map(([name, value]) => make("div", {}, make("dt", {textContent: name}), make("dd", {textContent: value}))));
      $("#hardware").hidden = false;
    } else renderDevice(data.fields);
    deviceStatus("");
  } catch (error) { if (speaker === current && section === deviceSection) deviceStatus(error.message, true); }
}

on("#device-tabs", "click", e => {
  const button = e.target.closest("[data-section]");
  if (!button) return;
  deviceSection = button.dataset.section;
  for (const item of $$("#device-tabs button")) item.setAttribute("aria-pressed", String(item === button));
  return readDevice();
});
on("#device-read", "click", readDevice);
on("#login", "submit", e => { e.preventDefault(); return readDevice(); });
on("#device-form", "input", deviceChanged);
on("#device-mono", "click", () => { $('#device-fields [name="sRX"]').value = "1"; $('#device-fields [name="sTX"]').value = "0"; deviceChanged(); });
on("#device-form", "submit", async e => {
  e.preventDefault();
  if (deviceOwner !== current.id || !deviceBaseline) return;
  const network = deviceSection === "network";
  if (!await confirmAsk("Apply to " + current.name + "?", network ? "The board may restart, and a new address means adding it again if it is not found automatically." : "This can interrupt the audio briefly.", "Apply")) return;
  deviceStatus("Applying… This can take up to a minute while the board changes over.");
  try {
    const data = await board("apply", deviceSection, {values: deviceValues(), baseline: deviceBaseline});
    if (data.fields) renderDevice(data.fields); else clearDevice();
    deviceStatus(data.message);
  } catch (error) { deviceStatus(error.message, true); }
});

// The board mixes its Dante channels ahead of the amplifier chip. Delay is stored in
// samples at 48 kHz, and the board manual's limit is 1440 (30 ms).
const inputRows = () => [...$("#input-gains").children].map(row => ({on: row.querySelector("[type=checkbox]").checked, gain: row.querySelector("[data-gain]").valueAsNumber, ms: row.querySelector("[data-delay]").valueAsNumber}));
const inputGains = () => inputRows().map(row => row.on ? row.gain : null);
const inputDelays = () => inputRows().map(row => Math.round((row.ms || 0) * 48));
const peakSum = gains => 20 * Math.log10(gains.reduce((sum, db) => sum + (db === null ? 0 : 10 ** (db / 20)), 0));
function clearMixer() {
  mixer = null;
  $("#input-count").replaceChildren(); $("#input-gains").replaceChildren();
  for (const id of ["#input-count", "#inputs-four", "#mixer-apply"]) $(id).disabled = true;
  $("#mixer-status").textContent = $("#mixer-sum").textContent = "";
}
function showSum() {
  const sum = peakSum(inputGains());
  $("#mixer-sum").textContent = Number.isNaN(sum) ? "Enter a gain for each input that is on." : sum === -Infinity ? "All inputs are off." : sum > .05 ? "If every input peaks at full scale together, the mix reaches +" + sum.toFixed(1) + " dB and clips. Fine when they take turns or run lower." : "The mix can't clip, even if every input peaks together.";
}
function showInputs(gains, delays) {
  $("#input-gains").replaceChildren(...gains.map((gain, i) => {
    const on = make("input", {type: "checkbox", checked: gain !== null});
    const level = make("input", {type: "number", min: -60, max: 16.9, step: .1, required: true, value: gain === null ? 0 : +gain.toFixed(1), disabled: gain === null});
    const delay = make("input", {type: "number", min: 0, max: 30, step: .01, required: true, value: num((delays[i] || 0) / 48, 2), disabled: gain === null});
    level.dataset.gain = delay.dataset.delay = i;
    on.addEventListener("change", () => { level.disabled = delay.disabled = !on.checked; showSum(); });
    return make("div", {className: "input-row"}, make("label", {className: "check"}, on, "Dante " + (i + 1)), make("label", {}, "Gain (dB)", level), make("label", {}, "Delay (ms)", delay));
  }));
  showSum();
}
function showMixer(data) {
  mixer = {...data, owner: current.id};
  $("#input-count").replaceChildren(...data.offered.map(n => new Option(n, n))); $("#input-count").value = data.count;
  showInputs(data.gains_db.slice(0, data.count), data.delays);
  for (const id of ["#input-count", "#mixer-apply"]) $(id).disabled = false;
  $("#inputs-four").disabled = !data.offered.includes(4);
}
on("#mixer-read", "click", async () => {
  const speaker = current;
  $("#mixer-status").textContent = "Reading…";
  try {
    const data = await board("read", "dsp");
    if (speaker !== current) return;
    if (!data.mixer) throw new Error(data.mixer_error);
    showMixer(data.mixer);
    $("#mixer-status").textContent = data.mixer.doubled.length ? "Dante " + data.mixer.doubled.join(" and ") + " also feeds the board's second output, so it can play louder than the rest. Apply inputs to switch that off." : "";
  } catch (error) { if (speaker === current) $("#mixer-status").textContent = error.message; }
});
on("#input-gains", "input", e => {
  showSum();
  if ("delay" in e.target.dataset) $("#mixer-status").textContent = Number.isFinite(e.target.valueAsNumber) ? "For this input, the same as moving the speaker back " + (e.target.valueAsNumber * .343).toFixed(2) + " m." : "";
});
on("#input-count", "change", () => {
  const count = Number($("#input-count").value), gains = inputGains().map(g => Number.isNaN(g) ? null : g);
  showInputs(Array.from({length: count}, (_, i) => i < gains.length ? gains[i] : 0), inputDelays());
});
on("#inputs-four", "click", () => { $("#input-count").value = "4"; showInputs([0, 0, 0, 0], inputDelays()); });
on("#mixer-form", "submit", async e => {
  e.preventDefault();
  if (!mixer || mixer.owner !== current.id) return;
  const speaker = current, gains_db = inputGains(), delays = inputDelays();
  const louder = gains_db.some((gain, i) => gain !== null && mixer.gains_db[i] !== null && gain - mixer.gains_db[i] > 6);
  if (gains_db.length !== mixer.count) {
    if (!await confirmAsk("Change to " + gains_db.length + " Dante input" + (gains_db.length === 1 ? "" : "s") + "?", "The audio stops while the board changes over. It may restart, and a speaker with no saved tuning starts at 0 dB, so turn the source down first. Its Dante sources may need setting again.", "Change inputs")) return;
  } else if (louder && !await confirmAsk("Turn up an input by more than 6 dB?", "It gets louder straight away.", "Turn up")) return;
  $("#mixer-status").textContent = "Applying…"; $("#mixer-apply").disabled = true;
  try {
    const data = await board("apply", "dsp", {values: {gains_db, delays}, baseline: mixer.baseline});
    await saveSpeaker({id: speaker.id, inputs: {gains_db, delays}});
    if (speaker.id !== current?.id) return;
    showMixer(data.mixer);
    $("#mixer-status").textContent = data.mixer.message;
  } catch (error) {
    // Show what the board holds now, so a second try starts from its real state.
    let held = null;
    try { held = (await board("read", "dsp")).mixer; } catch {}
    if (speaker !== current) return;
    if (held) showMixer(held); else $("#mixer-apply").disabled = false;
    $("#mixer-status").textContent = error.message;
  }
});

// Dante outputs: the speaker's processed signal and its input mix, sent back to the network.
function showReturn(data, text) {
  $("#return-on").disabled = !data || !data.available || data.on; $("#return-off").disabled = !data || !(data.on || data.count);
  $("#return-status").textContent = text ?? (!data ? "" : !data.available ? "This board does not offer two transmit channels." : data.on ? "On." : "Off.");
}
async function useReturn(action, extra) {
  const speaker = current;
  showReturn(null, action === "read" ? "Reading…" : "Applying. This can take up to a minute…");
  try {
    const data = await board(action, "outputs", extra);
    if (action === "apply") await saveSpeaker({id: speaker.id, outputs: extra.on});
    if (speaker.id === current?.id) showReturn(data.outputs, data.outputs.message);
  } catch (error) { if (speaker === current) showReturn(null, error.message); }
}
on("#return-read", "click", () => useReturn("read"));
for (const [id, state] of [["#return-on", true], ["#return-off", false]]) on(id, "click", async () => {
  if (await confirmAsk((state ? "Turn on" : "Turn off") + " the Dante outputs?", "Unplug the speaker first. The board changes its channel count and may restart, and a speaker with no saved tuning starts at 0 dB." + (state ? " Use Send and save afterwards to keep them after a restart." : ""), state ? "Turn on" : "Turn off")) return useReturn("apply", {on: state});
});

document.addEventListener("speakerchange", () => { showReturn(null); clearMixer(); clearDevice(); if (view === "device") readDevice(); });
document.addEventListener("viewchange", e => { if (e.detail === "device" && current && deviceOwner !== current.id) readDevice(); });
clearMixer(); clearDevice();
