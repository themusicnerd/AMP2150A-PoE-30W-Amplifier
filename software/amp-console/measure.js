"use strict";

// Sweep measurement, correction fitting and test music. Loaded after app.js.
let audioDevices = {inputs: [], outputs: []}, devicesLoaded = false, measuring = false, measureMode = "magnitude";
let calText = recall("micCalText") || "", calName = recall("micCalName") || "";
let latest = null, previous = null, sweep = null, fit = null;   // curves, last sweep, last suggestion
const targets = [{name: "Flat", points: [[20, 0], [20000, 0]]}, {name: "Gentle downward tilt", points: [[20, 3], [125, 3], [1000, 0], [4000, -1.5], [20000, -4]]}];
try { const saved = JSON.parse(recall("customTargets") || "[]"); if (Array.isArray(saved)) targets.push(...saved.map(item => ({...item, custom: true}))); } catch { /* ignore a damaged list */ }

function measureStatus(text, error = false) { $("#live-status").textContent = text; $("#live-status").classList.toggle("error", error); }
// The built-in sounds come from the app's own filters, and go between the plain targets and imported ones.
async function loadTargets() {
  const {targets: sounds} = await (await fetch("/api/dsp/presets")).json(), chosen = targets[Number($("#target").value)];
  const own = targets.findIndex(item => item.custom);
  targets.splice(own < 0 ? targets.length : own, 0, ...sounds);
  fillTargets(targets.indexOf(chosen)); drawMeasure();
}
function fillTargets(index = 0) { $("#target").replaceChildren(...targets.map((item, i) => Object.assign(new Option(item.name, i), {title: item.notes || ""}))); $("#target").value = String(index); }
function measureButtons() {
  for (const id of ["#measure-run", "#measure-import", "#audio-tone"]) $(id).disabled = measuring;
  $("#refit").disabled = measuring || !sweep;
  $("#use-fir").disabled = measuring || !fit?.fir;
  $("#use-eq").disabled = measuring || !fit?.bands?.length;
  $("#send-measure").disabled = measuring || !sweep;
}
function fitOptions() {
  const options = {design_rate: Number(tuning.fir_rate), target_points: targets[Number($("#target").value)].points};
  for (const input of $$("[data-fit]")) {
    if (!input.reportValidity()) throw new Error("Check the correction settings.");
    options[input.dataset.fit] = input.valueAsNumber;
  }
  if (options.min_hz >= options.max_hz) throw new Error("The correction range must run from low to high.");
  return options;
}

function drawMeasure() {
  if (view !== "measure") return;
  showLift();
  const target = targets[Number($("#target").value)] || targets[0], tilt = Number($('[data-fit="tilt_db_per_oct"]').value) || 0;
  const at = hz => {
    const points = target.points, right = points.findIndex(point => point[0] >= hz);
    if (right <= 0) return (right === 0 ? points[0] : points.at(-1))[1] - tilt * Math.log2(hz / 1000);
    const [f0, d0] = points[right - 1], [f1, d1] = points[right];
    return d0 + (d1 - d0) * Math.log(hz / f0) / Math.log(f1 / f0) - tilt * Math.log2(hz / 1000);
  };
  const middle = (latest?.frequencies || []).flatMap((hz, i) => hz >= 500 && hz <= 2000 ? [latest.magnitude_db[i] - at(hz)] : []).sort((a, b) => a - b);
  const offset = middle[Math.floor(middle.length / 2)] || 0, frequencies = Array.from({length: 180}, (_, i) => 20 * 1000 ** (i / 179));
  const curves = [{frequencies, magnitude_db: frequencies.map(hz => at(hz) + offset), color: colour.target, dashed: true}];
  if (previous) curves.push({...previous, ...previous.wide, color: colour.previous, phaseColor: colour.previous});
  if (latest) curves.push({...latest, ...latest.wide, color: colour.trace});
  dspGraph.response($("#measure-canvas"), measureMode, curves, {items(plot, xOf, frequency) {
    return ["min_hz", "max_hz"].map((name, i) => {
      const input = $('[data-fit="' + name + '"]'), hz = input.valueAsNumber;
      if (!Number.isFinite(hz)) return null;
      const x = xOf(clamp(hz, 20, 20000));
      plot.line(x, plot.top, x, plot.bottom, colour.guide);
      return {x, y: plot.top + 12, color: colour.guide, label: i ? "◂" : "▸", move(p) {
        const other = $('[data-fit="' + (i ? "min_hz" : "max_hz") + '"]').valueAsNumber;
        input.value = Math.round(i ? clamp(frequency(p.x), Math.max(100, other + 1), 20000) : clamp(frequency(p.x), 20, other - 1));
        drawMeasure();
      }};
    }).filter(Boolean);
  }});
}

function fillSelect(select, options) {
  const before = select.value;
  select.replaceChildren(...options.map(([text, value]) => new Option(text, value)));
  if (options.some(([, value]) => value === before)) select.value = before;
}
function inputChannels() {
  const device = audioDevices.inputs.find(item => String(item.index) === $("#audio-input").value);
  $("#audio-input-channel").disabled = usingPhone();
  fillSelect($("#audio-input-channel"), Array.from({length: Math.max(1, device?.channels || 1)}, (_, i) => ["Channel " + (i + 1), String(i)]));
}
function outputMode() {
  const direct = $("#audio-output").value === "aes67";
  $("#aes67-fields").hidden = !direct && !$("#test-music").open;
  $("#audio-output-channel").disabled = direct;
  showSource();
}
async function loadDevices() {
  const data = await (await fetch("/api/audio/devices")).json();
  audioDevices = {inputs: data.devices?.inputs || [], outputs: data.devices?.outputs || []};
  if (data.devices?.platform === "coreaudio") $("#music-hint").textContent = "Sends a stereo input as a mono AES67 source called “Amplifier Console - Test Source”. macOS does not let an app pick up what the Mac is playing, so play into a virtual device such as BlackHole 2ch and choose it here, or use a line input.";
  if (data.devices?.error) measureStatus("Audio devices could not be listed: " + data.devices.error, true);
  const first = !devicesLoaded;
  devicesLoaded = true;
  fillSelect($("#audio-input"), [...audioDevices.inputs.map(item => [item.name, String(item.index)]), ["Phone microphone", "phone"]]);
  fillSelect($("#audio-output"), [["The speaker, over AES67", "aes67"], ...audioDevices.outputs.map(item => [(/dante/i.test(item.name) ? "" : "This computer: ") + item.name, String(item.index)])]);
  fillSelect($("#music-device"), (data.music_devices || []).map(item => [item.name, String(item.index)]));
  if (first) {
    const pick = (list, ...tests) => tests.map(test => list.find(item => test.test(item.name))).find(Boolean);
    const mic = pick(audioDevices.inputs, /umik/i, /usb/i, /microphone/i), out = pick(audioDevices.outputs, /dante/i);
    $("#audio-input").value = recall("measureMic") === "phone" || !mic ? "phone" : String(mic.index);
    $("#audio-output").value = out && recall("measureOutput") !== "aes67" ? String(out.index) : "aes67";
  }
  inputChannels(); outputMode(); choosePhone(); pollSource();
  const dvs = data.dvs || {}, endpoint = dvs.endpoints?.[0];
  $("#dvs-open").hidden = !dvs.installed;
  $("#dvs-status").textContent = !dvs.installed ? "" : endpoint ? "Dante Virtual Soundcard is running as " + endpoint.name + "." : "Dante Virtual Soundcard is installed but not running. Open it and press Start to play through Dante.";
}

function aes67Settings() {
  return {dest_ip: $("#aes67-ip").value.trim(), port: $("#aes67-port").valueAsNumber, channels: 1, packet_ms: 1, interface_ip: $("#aes67-interface").value.trim(), target_ip: current.ip, auto_route: false};
}
function sweepParams() {
  const input = usingPhone() ? {index: "phone"} : audioDevices.inputs.find(item => String(item.index) === $("#audio-input").value), output = $("#audio-output").value;
  const device = audioDevices.outputs.find(item => String(item.index) === output);
  if (!input) throw new Error("Choose a microphone first.");
  if (usingPhone() && !phoneState.connected) throw new Error("Connect the phone first.");
  if (!output) throw new Error("Choose where to play the sweep.");
  const value = id => { const field = $(id); if (!field.reportValidity()) throw new Error("Check the sweep settings."); return field.valueAsNumber; };
  return {input_device: input.index, input_channels: input.channels || 1, input_channel: Number($("#audio-input-channel").value || 0),
    output_device: output === "aes67" ? output : Number(output), output_channels: device?.channels || 2, output_channel: $("#audio-output-channel").value,
    sample_rate: Number($("#audio-rate").value), duration: value("#audio-duration"), start_hz: value("#audio-start-hz"), end_hz: value("#audio-end-hz"), level_db: value("#audio-level"),
    pre_roll: value("#audio-preroll") / 1000, tail: value("#audio-tail") / 1000, cal_text: usingPhone() ? phoneMatch() : calText, cal_name: usingPhone() ? "Phone match" : calName, aes67: aes67Settings(), options: fitOptions()};
}
async function measure(message, action) {
  if (measuring) return;
  measuring = true; measureButtons(); measureStatus(message);
  try { await action(); } catch (error) { measureStatus(error.message, true); }
  finally { measuring = false; measureButtons(); drawMeasure(); }
}
function suggestion() {
  $("#fit-status").textContent = [fit?.bands?.length ? fit.bands.length + " EQ bands ready" : "", fit?.fir ? "FIR filter ready" : ""].filter(Boolean).join(", ") + ". Choose one to load it into the tuning.";
  const low = $('[data-fit="min_hz"]').valueAsNumber, gate = $('[data-fit="gate_ms"]').valueAsNumber;
  if (sweep && low < 1000 / gate) $("#fit-status").textContent += " A " + num(gate, 1) + " ms gate shows little detail below " + Math.round(1000 / gate) + " Hz. Raise the gate in Fit options, or correct above that.";
}
const runSweep = () => measure("Playing the sweep and recording…", async () => {
  const lifted = liftBands().length > 0, params = sweepParams(), mic = usingPhone() ? phoneState.phone.id : null;
  if (!await networkReady()) return measureStatus("Sweep cancelled.");
  measureStatus("Playing the sweep and recording…");
  const data = await post("/api/audio/measure", {preset: tuning, params});
  if (latest) previous = latest;
  latest = {frequencies: data.frequencies, magnitude_db: data.magnitude_db, phase_deg: data.phase_deg, wide: data.wide, mic, matched: !!(mic && params.cal_text)};
  sweep = data; fit = data; suggestion();
  const warnings = [...data.warnings, ...(lifted ? ["Quiet listening is on in this tuning. To correct the speaker, switch it off, send, and sweep again, or the correction will take the lift back out."] : [])];
  measureStatus("Recorded. The mic peaked at " + level(data.input_peak_db) + "." + (data.calibration ? mic ? " Phone match applied." : " Calibration applied." : "") + warnings.map(text => " " + text).join(""), warnings.length > 0);
});

on("#measure-run", "click", runSweep);
on("#measure-import", "click", () => $("#measure-file").click());
on("#measure-file", "change", async e => {
  const file = e.target.files[0]; e.target.value = "";
  if (file) await measure("Analysing " + file.name + "…", async () => {
    fit = await post("/api/dsp/measure", {preset: tuning, filename: file.name, data_base64: await readBase64(file), options: fitOptions()});
    suggestion(); measureStatus("Analysed " + file.name + ".");
  });
});
on("#refit", "click", () => measure("Recalculating…", async () => {
  fit = await post("/api/audio/refit", {preset: tuning, impulse: sweep.refit_impulse, rate: sweep.sweep.rate, options: fitOptions()});
  latest = {...latest, frequencies: fit.frequencies, magnitude_db: fit.magnitude_db, phase_deg: fit.phase_deg, wide: fit.wide};
  suggestion(); measureStatus("");
}));
on("#use-fir", "click", () => { setTaps([...fit.fir]); $("#fit-status").textContent = "FIR loaded into the tuning. Send it to hear it."; });
on("#use-eq", "click", async () => {
  const bands = tuning.equalizer.left.bands;
  if (bands.some(band => Number(band.type) !== BYPASS && !band.lift) && !await confirmAsk("Replace the current EQ?", "The suggested bands take the place of the ones in use. You can undo this.", "Replace EQ")) return;
  const suggested = [...fit.bands];
  tuning.equalizer.left.bands = bands.map(band => band.lift ? band : suggested.length ? {...suggested.shift(), coefs: [1, 0, 0, 0, 0]} : {...band, type: BYPASS, gain_db: 0});
  edited({fields: true}); settle();
  $("#fit-status").textContent = "EQ loaded into the tuning. Send it to hear it.";
});
// Quiet listening: a low shelf plus a high-pass, marked so a new correction leaves them in place.
function liftBands() { return tuning ? tuning.equalizer.left.bands.filter(band => band.lift && Number(band.type) !== BYPASS) : []; }
function showLift() {
  const active = liftBands(), shelf = active.find(band => band.lift === "shelf"), pass = active.find(band => band.lift === "pass");
  $("#lift-on").checked = active.length > 0;
  if (shelf && document.activeElement !== $("#lift-db")) $("#lift-db").value = shelf.gain_db;
  if (pass && document.activeElement !== $("#lift-hz")) $("#lift-hz").value = pass.fc;
}
function setLift(wanted) {
  const db = $("#lift-db"), hz = $("#lift-hz"), bands = tuning.equalizer.left.bands;
  if (wanted && (!db.reportValidity() || !hz.reportValidity())) return showLift();
  const slots = bands.flatMap((band, i) => band.lift ? [i] : []);
  for (let i = bands.length - 1; wanted && i >= 0 && slots.length < 2; i--) if (!bands[i].lift && Number(bands[i].type) === BYPASS) slots.push(i);
  if (wanted && slots.length < 2) { showLift(); throw new Error("Quiet listening needs two free EQ bands. Turn two off first."); }
  const plain = {gain_db: 0, q: .707, ripple: 1, coefs: [1, 0, 0, 0, 0]};
  const lift = [{...plain, type: 21, fc: hz.valueAsNumber * 3, gain_db: db.valueAsNumber, lift: "shelf"}, {...plain, type: 2, q: .9, fc: hz.valueAsNumber, lift: "pass"}];
  slots.forEach((slot, i) => { bands[slot] = wanted && lift[i] ? lift[i] : {...plain, type: BYPASS, fc: 1000}; });
  edited({fields: true}); settle(); showLift();
  $("#lift-status").textContent = (wanted ? "Bass lift loaded into the tuning." : "Bass lift taken out of the tuning.") + " Send it to hear it.";
}
on("#lift-on", "change", () => setLift($("#lift-on").checked));
for (const id of ["#lift-db", "#lift-hz"]) on(id, "change", () => { if (liftBands().length) setLift(true); });
on("#send-measure", "click", async () => { if (await send() === true) { await new Promise(resolve => setTimeout(resolve, 400)); await runSweep(); } });
on("#audio-tone", "click", () => measure("Playing a 1 kHz tone…", async () => {
  const output = $("#audio-output").value, device = audioDevices.outputs.find(item => String(item.index) === output);
  if (!output) throw new Error("Choose where to play the tone.");
  if (!await networkReady()) return measureStatus("Tone cancelled.");
  const target = output === "aes67" ? output : Number(output);
  await post("/api/audio/tone", {output_device: target, params: {output_device: target, output_channels: device?.channels || 2, output_channel: $("#audio-output-channel").value, sample_rate: Number($("#audio-rate").value), level_db: -18, duration: 1, freq: 1000, aes67: aes67Settings()}});
  measureStatus("Tone played.");
}));
on("#audio-refresh", "click", loadDevices);
on("#audio-input", "change", () => { remember("measureMic", $("#audio-input").value); inputChannels(); return choosePhone(); });
on("#audio-output", "change", () => { remember("measureOutput", $("#audio-output").value); outputMode(); return pollSource(); });
on("#dvs-open", "click", async () => { toast((await post("/api/audio/dvs/open", {open: true})).message); setTimeout(() => loadDevices().catch(() => {}), 3000); });
on("#measure-mode", "click", e => {
  const button = e.target.closest("[data-mode]");
  if (!button) return;
  measureMode = button.dataset.mode;
  for (const item of $$("#measure-mode button")) item.setAttribute("aria-pressed", String(item === button));
  drawMeasure();
});
on("#target", "change", drawMeasure);
for (const input of $$("[data-fit]")) input.addEventListener("input", drawMeasure);

on("#target-import", "click", () => $("#target-file").click());
on("#target-file", "change", async e => {
  const file = e.target.files[0]; e.target.value = "";
  if (!file) return;
  if (file.size > 128000) throw new Error("That target file is too large.");
  const points = (await file.text()).split(/\r?\n/).map(line => line.trim()).filter(line => line && !line.startsWith("#") && !/^(frequency|hz)/i.test(line))
    .map(line => line.split(/[\s,;]+/).slice(0, 2).map(Number)).sort((a, b) => a[0] - b[0]);
  if (points.length < 2 || points.length > 2048 || points.some(([hz, db], i) => !Number.isFinite(hz) || !Number.isFinite(db) || hz < 20 || hz > 24000 || Math.abs(db) > 60 || (i && points[i - 1][0] === hz))) {
    throw new Error("Use 2 to 2048 rows of frequency (20 to 24000 Hz) and level (−60 to +60 dB), with no repeated frequencies.");
  }
  targets.push({name: file.name.replace(/\.[^.]+$/, ""), points, custom: true});
  remember("customTargets", JSON.stringify(targets.filter(item => item.custom).map(({name, points}) => ({name, points}))));
  fillTargets(targets.length - 1); drawMeasure();
});
on("#target-export", "click", () => {
  const target = targets[Number($("#target").value)];
  download(target.name.replace(/[^\w-]+/g, "-") + ".csv", "frequency_hz,target_db\n" + target.points.map(point => point.join(",")).join("\n") + "\n", "text/csv");
});

function showCalibration() {
  if (!calText) { $("#cal-status").textContent = "No calibration file loaded."; return; }
  const points = calText.split(/\r?\n/).filter(line => { const [hz, db] = line.trim().split(/[;,\s]+/); return hz && db && Number.isFinite(Number(hz)) && Number.isFinite(Number(db)); }).length;
  $("#cal-status").textContent = "Using " + calName + ", " + points + " points.";
}
on("#cal-file", "change", async e => {
  const file = e.target.files[0];
  calText = file ? await file.text() : ""; calName = file ? file.name : "";
  remember("micCalText", calText); remember("micCalName", calName); showCalibration();
});

let musicTimer;
function showMusic(state) {
  for (const [id, key] of [["input-left", "input_left_dbfs"], ["input-right", "input_right_dbfs"], ["send", "send_peak_dbfs"]]) {
    const db = state.meters?.active ? state.meters[key] : null, meter = $("#m-" + id);
    meter.value = Number.isFinite(db) ? clamp(db, -60, 0) : -60;
    meter.nextElementSibling.textContent = !Number.isFinite(db) ? "–" : id === "send" && state.meters.send_clip ? "Clipping" : db <= -60 ? "Silent" : level(db);
  }
  $("#music-start").disabled = state.running || !$("#music-device").options.length;
  $("#music-stop").disabled = !state.running;
  $("#music-status").textContent = state.message || "";
}
async function pollMusic() {
  clearTimeout(musicTimer);
  if (view !== "measure" || !$("#test-music").open) return;
  let running = false;
  try { const state = await (await fetch("/api/audio/music")).json(); running = state.running; showMusic(state); } catch { /* try again below */ }
  musicTimer = setTimeout(pollMusic, running ? 120 : 1500);
}
on("#test-music", "toggle", () => { outputMode(); return pollMusic(); });
on("#music-start", "click", async () => {
  const {dest_ip, port, interface_ip, target_ip} = aes67Settings();
  if (!$("#music-level").reportValidity()) return;
  showMusic(await post("/api/audio/music/start", {device: $("#music-device").value, dest_ip, port, interface_ip, target_ip, auto_route: false, level_db: $("#music-level").valueAsNumber}));
  pollMusic();
});
on("#music-stop", "click", async () => { showMusic(await post("/api/audio/music/stop", {stop: true})); pollMusic(); });
const routeName = route => route?.source_device ? route.source_channel + " @ " + route.source_device : "nothing";
on("#route-save", "click", async () => { const data = await post("/api/audio/route/read", {ip: current.ip, save: true}); $("#route-status").textContent = "Remembered " + routeName(data.current) + "."; });
on("#route-restore", "click", async () => { const data = await post("/api/audio/route/restore", {ip: current.ip}); $("#route-status").textContent = "The speaker is back on " + routeName(data.current) + "."; readSource(); });

document.addEventListener("viewchange", async e => {
  if (e.detail !== "measure") return;
  drawMeasure(); pollMusic();
  if (!devicesLoaded) try { await loadDevices(); } catch (error) { measureStatus("Audio devices could not be listed: " + error.message, true); }
});
document.addEventListener("speakerchange", () => { latest = previous = sweep = fit = null; $("#fit-status").textContent = $("#lift-status").textContent = ""; measureStatus(""); measureButtons(); drawMeasure(); });
document.addEventListener("themechange", drawMeasure);
dspGraph.bind($("#measure-canvas"));
new ResizeObserver(drawMeasure).observe($("#measure-canvas"));
fillTargets(); showCalibration(); measureButtons();
loadTargets().catch(() => measureStatus("The built-in target curves could not be loaded.", true));
