"use strict";

// Phone microphone and network source on the Measure page. Loaded before measure.js.
let phoneState = {}, phoneTimer, phoneOpening = false, sourceState = {state: "off"}, sourceLink = null, sourceTimer;
const usingPhone = () => $("#audio-input").value === "phone", usingNetwork = () => $("#audio-output").value === "aes67";
async function get(path) {
  const response = await fetch(path), data = await response.json();
  if (!response.ok) throw new Error(data.error || "The request failed.");
  return data;
}

// ----- Phone -----------------------------------------------------------------
const phoneKey = () => "phoneMatch:" + (phoneState.phone?.id || "");
const phoneMatch = () => phoneState.phone?.id ? recall(phoneKey()) || "" : "";
function showPhone() {
  $("#phone-panel").hidden = !usingPhone();
  $("#cal-label").hidden = $("#cal-status").hidden = usingPhone();
  const {connected, links = [], phone = {}, paired, expired} = phoneState;
  $("#phone-pair").hidden = connected; $("#phone-on").hidden = !connected;
  if (links.length) {
    const wanted = $("#phone-network").value || recall("phoneNetwork"), link = links.find(item => item.address === wanted) || links[0];
    if ([...$("#phone-network").options].map(item => item.value).join() !== links.map(item => item.address).join()) $("#phone-network").replaceChildren(...links.map(item => new Option(item.address, item.address)));
    $("#phone-network").value = link.address; $("#phone-network-label").hidden = links.length < 2;
    const image = "/api/phone/qr/" + link.address + "/" + phoneState.code;
    if ($("#phone-qr").getAttribute("src") !== image) $("#phone-qr").src = image;
    $("#phone-url").textContent = link.url;
  }
  $("#phone-note").textContent = expired ? "This code has expired. Make a new one." : paired && !connected ? "The phone disconnected. Reopen its page, or make a new code." : "";
  $("#phone-name").textContent = (phone.name || "Phone") + " connected";
  $("#phone-level").value = phoneState.level ?? -60; $("#phone-db").textContent = phoneState.level == null ? "" : level(phoneState.level);
  const matched = phoneMatch();
  $("#phone-match-status").textContent = matched ? "Matched to your measurement mic." : "Not matched. Fine for comparing speakers. To match it, sweep with your measurement mic, then with the phone in the same spot.";
  $("#phone-match").disabled = measuring || !!matched || !matchable(); $("#phone-match").hidden = !!matched;
  $("#phone-unmatch").hidden = !matched;
}
async function pollPhone() {
  clearTimeout(phoneTimer);
  if (view !== "measure" || !usingPhone()) return;
  try { phoneState = await get("/api/phone"); } catch { /* try again below */ }
  showPhone();
  phoneTimer = setTimeout(pollPhone, 400);
}
async function choosePhone() {
  showPhone();
  if (!usingPhone() || phoneOpening) return;
  phoneOpening = true;
  try { phoneState = await post("/api/phone/open", {open: true}); }
  catch (error) { $("#phone-note").textContent = error.message; return; }
  finally { phoneOpening = false; }
  pollPhone();
}
// The match is the phone's response relative to the measurement mic, stored like a calibration file.
const matchable = () => latest?.mic === phoneState.phone?.id && !!latest?.mic && !latest.matched && previous && !previous.mic;
on("#phone-match", "click", () => {
  const at = hz => {
    const right = previous.frequencies.findIndex(value => value >= hz);
    if (right <= 0) return previous.magnitude_db.at(right ? -1 : 0);
    const f0 = previous.frequencies[right - 1], f1 = previous.frequencies[right], part = Math.log(hz / f0) / Math.log(f1 / f0);
    return previous.magnitude_db[right - 1] * (1 - part) + previous.magnitude_db[right] * part;
  };
  const rows = latest.frequencies.map((hz, i) => [hz, latest.magnitude_db[i] - at(hz)]), sorted = rows.map(row => row[1]).sort((a, b) => a - b), middle = sorted[Math.floor(sorted.length / 2)];
  remember(phoneKey(), rows.map(([hz, db]) => hz + " " + (db - middle).toFixed(2)).join("\n"));
  showPhone(); measureStatus("Phone matched between " + Math.round(rows[0][0]) + " and " + Math.round(rows.at(-1)[0]) + " Hz. Run the sweep again to use it.");
});
on("#phone-unmatch", "click", () => { remember(phoneKey(), ""); showPhone(); });
for (const id of ["#phone-code", "#phone-off"]) on(id, "click", async () => { phoneState = await post("/api/phone/new-code", {make: true}); showPhone(); });
on("#phone-network", "change", () => { remember("phoneNetwork", $("#phone-network").value); showPhone(); });

// ----- Network source --------------------------------------------------------
const inputList = numbers => (numbers.length > 1 ? "inputs " : "input ") + numbers.join(" and ");
function showSource() {
  $("#source-panel").hidden = !usingNetwork();
  const {state, message, name = "Amplifier Console - Test Source"} = sourceState, speaker = current?.name || "this speaker", panel = $("#source-panel");
  let title = "The sweep plays from " + speaker + " over the network", text = "Start the source, then connect it once in Dante Controller.";
  panel.classList.remove("good", "bad");
  if (state === "waiting") text = "Waiting for the network clock…";
  else if (state === "failed") { text = "The network source stopped. " + message; panel.classList.add("bad"); }
  else if (state === "on" && !sourceLink) text = "On. Checking which input it reaches…";
  else if (state === "on" && sourceLink.error) { text = "On, but the speaker's inputs could not be read. " + sourceLink.error; panel.classList.add("bad"); }
  else if (state === "on" && sourceLink.inputs.length) {
    title = "The sweep plays from " + speaker + " on Dante " + inputList(sourceLink.inputs); panel.classList.add("good");
    text = sourceLink.others.length ? "Stop anything playing on Dante " + sourceLink.others.map(item => item.channel + " (" + item.source_channel + " @ " + item.source_device + ")").join(", ") + " before you sweep." : "Nothing else is connected to this speaker.";
  } else if (state === "on") {
    const busy = new Set([...sourceLink.taken, ...sourceLink.others.map(item => item.channel)]), free = Array.from({length: sourceLink.channels}, (_, i) => i + 1).filter(number => !busy.has(number));
    title = "Not connected to " + speaker + " yet"; panel.classList.add("bad");
    text = "In Dante Controller, connect “" + name + "” to " + (free.length ? "a free input of this speaker: " + free.join(", ") + "." : "one of this speaker's inputs. They are all in use.") + " It stays connected for later sweeps.";
  }
  $("#source-title").textContent = title; $("#source-text").textContent = text;
  $("#source-toggle").textContent = ["on", "waiting"].includes(state) ? "Stop network source" : "Start network source";
}
async function pollSource() {
  clearTimeout(sourceTimer);
  if (view !== "measure" || !usingNetwork()) return;
  const ip = current?.ip;
  try {
    sourceState = await get("/api/audio/source");
    if (sourceState.state !== "on" || !ip) sourceLink = null;
    else try { const link = await post("/api/audio/source/check", {ip}); if (ip === current?.ip) sourceLink = link; } catch (error) { sourceLink = {error: error.message}; }
  } catch { /* try again below */ }
  showSource();
  sourceTimer = setTimeout(pollSource, sourceState.state === "waiting" ? 500 : 2500);
}
async function startSource() {
  sourceLink = null;
  sourceState = await post("/api/audio/source/start", aes67Settings()); showSource();
  for (let i = 0; i < 45 && sourceState.state === "waiting"; i++) { await new Promise(resolve => setTimeout(resolve, 350)); sourceState = await get("/api/audio/source"); }
  await pollSource();
  if (sourceState.state !== "on") throw new Error("The network source could not start. " + sourceState.message);
}
// Before a sweep or tone. False when the person decides not to play it.
async function networkReady() {
  if (!usingNetwork()) return true;
  await pollSource();
  if (sourceState.state !== "on") await startSource();
  if (sourceLink?.inputs?.length) return true;
  return await confirmAsk("Play without a confirmed connection?", sourceLink?.error ? "The app can't tell whether the network source reaches this speaker." : $("#source-text").textContent, "Play anyway") === true;
}
on("#source-toggle", "click", async () => {
  if (["on", "waiting"].includes(sourceState.state)) { sourceState = await post("/api/audio/source/stop", {stop: true}); sourceLink = null; showSource(); }
  else await startSource();
});
document.addEventListener("viewchange", () => { pollPhone(); pollSource(); });
document.addEventListener("speakerchange", () => { sourceLink = null; showSource(); pollSource(); });
