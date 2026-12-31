// SPDX-License-Identifier: GPL-3.0-only
import { readImage, experiment, MAX_FILE } from "./patch.mjs";
import { profiles } from "./profiles.mjs";
import { calibration, previewBus } from "./audition.mjs";

const $ = (id) => document.getElementById(id);
const label = (i) => (i < 6 ? "A" : "B") + ((i % 6) + 1);
let sendMode = false,
  width = 8,
  current = null,
  product = null,
  revision = 0;
function updateLayout() {
  for (const btn of document.querySelectorAll("[data-width]"))
    btn.setAttribute(
      "aria-pressed",
      String(Number(btn.dataset.width) === width),
    );
  $("widthLabel").textContent = width + "+" + (12 - width);
  $("grid").replaceChildren();
  for (let j = 0; j < 12; j++) {
    const cell = document.createElement("div");
    cell.textContent = label(j);
    cell.className =
      (j < width ? "a" : "b") + (j >= 6 && j < width ? " changed" : "");
    cell.setAttribute(
      "aria-label",
      label(j) + " — ветка " + (j < width ? "A" : "B"),
    );
    $("grid").append(cell);
  }
  $("aCount").textContent = "A · " + width + " из 12";
  $("bCount").textContent = "B · " + (12 - width) + " из 12";
  const end = width === 7 ? "B1" : "B1–" + label(width - 1);
  $("layoutText").textContent =
    width === 6
      ? "Заводская раскладка. У обеих веток по шесть ячеек."
      : "После A6 ветка A займёт " +
        end +
        ". Ветка B начнётся с " +
        label(width) +
        ". Подписи на экране останутся прежними.";
  const fits = Object.values(profiles)[0].layouts[width]?.eligible;
  $("compat").textContent =
    width === 6
      ? "Выбери другую раскладку, чтобы собрать патч."
      : "Совместимость после перестановки пустых ячеек — " +
        fits +
        " из 27 заводских пресетов с разветвлением. Патчер не переносит настройки автоматически.";
}
function status(text, isError = false) {
  $("feedback").textContent = text;
  $("feedback").classList.toggle("bad", isError);
  $("exports").hidden = !product;
}
async function render(file) {
  const ticket = ++revision;
  product = null;
  if (file) {
    current = null;
    $("pickTitle").textContent = file.name;
    $("pickSize").textContent = "Выбрать другой файл";
  }
  if (!current && !file) {
    status("");
    return;
  }
  status("Проверяю SHA-256 и образ…");
  try {
    if (file) {
      if (file.size > MAX_FILE) throw Error("Файл больше 32 МБ.");
      const result = await readImage(new Uint8Array(await file.arrayBuffer()));
      if (ticket !== revision) return;
      current = result;
    }
    const version =
      profiles[current.original].base === "stock"
        ? "Stomp 2.5.0"
        : "Dubshift 1.1";
    if (!sendMode && width === 6) {
      status(version + " проверена. Для 6+6 патч не требуется.");
      return;
    }
    const built = await experiment(current, sendMode ? "send" : width);
    if (ticket !== revision) return;
    product = built;
    status(
      version +
        " · " +
        built.report.layout +
        " · изменено " +
        built.report.changed_bytes +
        " байт. SHA-256 результата совпал.",
    );
  } catch (e) {
    if (ticket === revision) status(e.message, true);
  }
}
let pending = null;
async function upload(file) {
  if (!file) return;
  pending = file;
  await render(file);
  if (pending === file) pending = null;
}
for (const btn of document.querySelectorAll("[data-width]"))
  btn.addEventListener("click", () => {
    width = Number(btn.dataset.width);
    updateLayout();
    if (current || !pending) void render(null);
  });
$("firmware").onchange = (e) => {
  void upload(e.target.files[0]);
  e.target.value = "";
};
const drop = $("drop");
for (const ev of ["dragover", "dragleave", "drop"])
  drop.addEventListener(ev, (e) => {
    e.preventDefault();
    drop.classList.toggle("over", ev === "dragover");
    if (ev === "drop") void upload(e.dataTransfer.files[0]);
  });
function save(kind) {
  if (!product) return;
  const { report, ips } = product;
  const blob = new Blob(
    [kind === "json" ? JSON.stringify(report, null, 2) : ips],
    { type: kind === "json" ? "application/json" : "application/octet-stream" },
  );
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download =
    "MP300-" +
    report.base +
    "-" +
    report.layout +
    (report.monitor_controls ? "-v2" : "") +
    "-unpacked." +
    kind;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
$("saveIps").onclick = () => save("ips");
$("saveJson").onclick = () => save("json");
updateLayout();

// Local listening reference. A mono feed per instrument, weighted as in phones_mix.h.
let enabled = false,
  ctx = null,
  track = null,
  source = null,
  send = null,
  main = null,
  audioRev = 0;
function weights() {
  const db = Number($("gain").value);
  const gain = enabled ? Math.pow(10, db / 20) : 0;
  const w = gain / (1 + gain);
  $("gain").disabled = !enabled;
  $("mix").setAttribute("aria-checked", String(enabled));
  $("mix").firstElementChild.textContent = enabled ? "ON" : "OFF";
  $("value").textContent = String(db).replace("-", "−") + " дБ";
  const ratio = Math.round(100 * w);
  $("mainShare").textContent = "MAIN " + (100 - ratio) + "%";
  $("sendShare").textContent = "SEND " + ratio + "%";
  $("wMain").style.width = 100 - ratio + "%";
  if (ctx && main && send) {
    for (const [node, v] of [
      [main, 1 - w],
      [send, w],
    ]) {
      const t = ctx.currentTime;
      node.gain.cancelScheduledValues(t);
      node.gain.setValueAtTime(node.gain.value, t);
      node.gain.linearRampToValueAtTime(0.2 * v, t + 0.005);
    }
  }
}
$("mix").onclick = () => {
  enabled = !enabled;
  weights();
};
$("gain").oninput = weights;
function stop() {
  if (source) {
    source.onended = null;
    source.stop();
    source.disconnect();
    source = null;
  }
  if (main) main.disconnect();
  if (send) send.disconnect();
  main = send = null;
  $("play").textContent = "Слушать";
}
async function decodeStereo(f) {
  if (f.size > MAX_FILE) throw Error("Файл больше 32 МБ.");
  const data = await f.arrayBuffer(),
    header = new DataView(data);
  if (
    data.byteLength < 44 ||
    header.getUint32(0) !== 0x52494646 ||
    header.getUint32(8) !== 0x57415645 ||
    header.getUint32(12) !== 0x666d7420 ||
    ![1, 3, 65534].includes(header.getUint16(20, true)) ||
    header.getUint16(22, true) !== 2 ||
    header.getUint32(24, true) < 16000
  )
    throw Error("Нужен стереофайл WAV (PCM или float, от 16 кГц).");
  ctx ??= new AudioContext();
  const decoded = await ctx.decodeAudioData(data);
  if (decoded.numberOfChannels !== 2) throw Error("Нужны два канала.");
  return decoded;
}
$("listen").onchange = async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  const ticket = ++audioRev;
  stop();
  track = null;
  $("play").disabled = true;
  $("soundStatus").classList.remove("bad");
  $("soundStatus").textContent = "Читаю запись…";
  try {
    const decoded = await decodeStereo(f);
    if (ticket !== audioRev) return;
    track = decoded;
    $("play").disabled = false;
    $("soundStatus").textContent =
      f.name + " · " + track.duration.toFixed(1) + " с";
  } catch (e) {
    if (ticket !== audioRev) return;
    $("soundStatus").classList.add("bad");
    $("soundStatus").textContent = e.message;
  }
};
$("play").onclick = async () => {
  if (source) {
    stop();
    return;
  }
  if (!track) return;
  await ctx.resume();
  if (source || !track || $("audio").hidden) return;
  source = ctx.createBufferSource();
  source.buffer = track;
  const split = ctx.createChannelSplitter(2);
  main = ctx.createGain();
  send = ctx.createGain();
  main.gain.value = send.gain.value = 0;
  source.connect(split);
  split.connect(send, 0);
  split.connect(main, 1);
  main.connect(ctx.destination);
  send.connect(ctx.destination);
  weights();
  source.onended = () => {
    source = null;
    stop();
  };
  source.start();
  $("play").textContent = "Стоп";
};
// SEND L/R is a different experiment from the independent PHONES sketch.
let preview = null,
  userTrack = null,
  desk = false,
  take = 0,
  loading = false;
function resetAudition() {
  ++take;
  if (preview) {
    const { player, bus } = preview;
    player.onended = null;
    player.stop();
    bus.disconnect();
    preview = null;
  }
  $("comparePlay").textContent = "Слушать";
}
function balance() {
  const n = Number($("monBass").value);
  $("bassValue").textContent = String(n);
  $("gSplit").textContent = "Гитара " + (100 - n) + "%";
  $("bSplit").textContent = "Бас " + n + "%";
  $("monBass").setAttribute(
    "aria-valuetext",
    "Бас " + n + "%, гитара " + (100 - n) + "%",
  );

  preview?.bus.balance(n);
}
$("monBass").oninput = balance;
$("middle").onclick = () => {
  $("monBass").value = 50;
  balance();
};
balance();
function tap(value) {
  desk = value;
  $("monitorTap").setAttribute("aria-pressed", String(!desk));
  $("deskTap").setAttribute("aria-pressed", String(desk));
  $("tapInfo").textContent = desk
    ? "Бас слева, гитара справа. Mon Bass здесь ничего не меняет."
    : "В обоих ушах общий микс. Меняй долю баса во время прослушивания.";
  preview?.bus.desk(desk);
}
$("monitorTap").onclick = () => tap(false);
$("deskTap").onclick = () => tap(true);
tap(false);
function soundInfo(msg, bad = false) {
  $("compareStatus").textContent = msg;
  $("compareStatus").classList.toggle("bad", bad);
}
let recordingId = 0;
$("recording").onchange = async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  const id = ++recordingId;
  resetAudition();
  userTrack = null;
  $("useTones").hidden = true;
  loading = true;
  $("comparePlay").disabled = true;
  soundInfo("Читаю запись…");
  try {
    const decoded = await decodeStereo(f);
    if (id !== recordingId) return;
    userTrack = decoded;
    $("useTones").hidden = false;
    soundInfo(f.name + " · " + decoded.duration.toFixed(1) + " с");
  } catch (err) {
    if (id === recordingId)
      soundInfo(err.message + " Доступны тестовые тоны.", true);
  } finally {
    if (id === recordingId) {
      loading = false;
      $("comparePlay").disabled = false;
    }
  }
};
$("useTones").onclick = () => {
  resetAudition();
  userTrack = null;
  soundInfo("Тестовые тоны 110 и 440 Гц · 8 с");
  $("useTones").hidden = true;
};
$("comparePlay").onclick = async () => {
  if (preview) return resetAudition();
  if (loading) return;
  const id = ++take;
  try {
    ctx ??= new AudioContext();
    await ctx.resume();
    if (id !== take || !sendMode || loading) return;
    const player = ctx.createBufferSource();
    player.buffer = userTrack ?? calibration(ctx);
    const bus = previewBus(ctx, player, Number($("monBass").value), desk);
    bus.output.connect(ctx.destination);
    player.onended = () => {
      if (id === take) {
        bus.disconnect();
        preview = null;
        $("comparePlay").textContent = "Слушать";
      }
    };
    player.start();
    preview = { player, bus };
    $("comparePlay").textContent = "Стоп";
  } catch (err) {
    if (id === take)
      soundInfo("Не удалось запустить звук. " + err.message, true);
  }
};
window.addEventListener("pagehide", resetAudition);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    resetAudition();
    stop();
  }
});
function setTab(hash) {
  const audio = hash === "#phones";
  const split = hash === "#send";
  if (!audio) stop();
  if (!split) resetAudition();
  $("testResults").href =
    "https://github.com/myldy20/AMP2FRMWR/blob/main/lab/" +
    (split ? "ports" : "results") +
    ".json";
  $("audio").hidden = !audio;
  $("route").hidden = audio;
  $("parallelInfo").hidden = $("parallelCaution").hidden = split;
  $("sendInfo").hidden =
    $("sendGuide").hidden =
    $("sendCaution").hidden =
      !split;
  $("patchTitle").textContent = split
    ? "Патч SEND L/R v2 · IPS"
    : "Собрать патч IPS";
  $("routeTab").setAttribute("aria-pressed", String(!audio && !split));
  $("audioTab").setAttribute("aria-pressed", String(audio));
  $("sendTab").setAttribute("aria-pressed", String(split));
  if (sendMode !== split) {
    sendMode = split;
    if (current || !pending) void render(null);
  }
}
function navigate(hash) {
  setTab(hash);
  history.replaceState(null, "", hash);
}
$("audioTab").onclick = () => navigate("#phones");
$("routeTab").onclick = () => navigate("#routing");
$("sendTab").onclick = () => navigate("#send");
window.addEventListener("hashchange", () => setTab(location.hash));
setTab(location.hash);
window.addEventListener("pagehide", stop);
weights();
