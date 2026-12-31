// SPDX-License-Identifier: GPL-3.0-only
import { readStock, build } from "./bench-build.mjs";
import { MAX_FILE } from "./patch.mjs";
const $ = (id) => document.getElementById(id);
let src,
  result,
  generation = 0,
  mode = "ui";
function status(msg, bad = false) {
  $("feedback").textContent = msg;
  $("feedback").classList.toggle("bad", bad);
}
function clearResult() {
  generation++;
  result = null;
  $("downloads").hidden = true;
  $("proof").textContent = "";
  $("build").disabled = !src;
}
function choose(next) {
  if (next === mode) return;
  mode = next;
  for (const x of ["ui", "dual"]) {
    $(x).setAttribute("aria-pressed", String(mode === x));
    $(x + "Note").hidden = mode !== x;
  }
  $("build").textContent =
    mode === "ui" ? "Собрать A · Меню" : "Собрать B · A/B-Y";
  clearResult();
  status(src ? "Оригинал проверен. Можно собрать выбранный вариант." : "");
}
$("ui").onclick = () => choose("ui");
$("dual").onclick = () => choose("dual");
async function open(file) {
  if (!file) return;
  src = null;
  clearResult();
  const id = generation;
  $("name").textContent = file.name;
  $("ui").disabled = $("dual").disabled = true;
  status("Проверяю модель, версию и SHA-256…");
  try {
    if (file.size > MAX_FILE) throw Error("Выбери ZIP или BIN до 32 МБ.");
    const parsed = await readStock(new Uint8Array(await file.arrayBuffer()));
    if (id !== generation) return;
    src = parsed;
    $("build").disabled = false;
    status("Оригинал MP-300 · 2.5.0 проверен.");
  } catch (e) {
    if (id === generation)
      status(e.message + " Нужна оригинальная 2.5.0.", true);
  } finally {
    if (id === generation) $("ui").disabled = $("dual").disabled = false;
  }
}
$("stock").onchange = (e) => {
  void open(e.target.files[0]);
  e.target.value = "";
};
for (const evt of ["dragover", "dragleave", "drop"])
  $("drop").addEventListener(evt, (e) => {
    e.preventDefault();
    $("drop").classList.toggle("over", evt === "dragover");
    if (evt === "drop") void open(e.dataTransfer.files[0]);
  });
$("build").onclick = async () => {
  if (!src) return;
  clearResult();
  $("build").disabled = true;
  const id = generation;
  status("Собираю BIN и повторно распаковываю его для сверки…");
  try {
    const built = await build(src, mode);
    if (id !== generation) return;
    result = built;
    status("Файл совпал с контрольной сборкой. На педали не проверен.");
    $("proof").textContent =
      built.stem + ".bin\nSHA-256  " + built.report.bin_sha256;
    $("downloads").hidden = false;
  } catch (e) {
    if (id === generation) status(e.message, true);
  } finally {
    if (id === generation) $("build").disabled = !src;
  }
};
function save(ext) {
  if (!result) return;
  const json = ext === "json";
  const blob = new Blob(
    [json ? JSON.stringify(result.report, null, 2) : result.bin],
    { type: json ? "application/json" : "application/octet-stream" },
  );
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = result.stem + "." + ext;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}
$("saveBin").onclick = () => save("bin");
$("saveReport").onclick = () => save("json");

// The selector is a wiring guide. It never edits a preset or the firmware.
function wiring(guitar) {
  const bass = guitar === "L" ? "R" : "L";
  for (const port of ["L", "R"])
    $("guitar" + port).setAttribute("aria-pressed", String(guitar === port));
  $("inputText").textContent =
    "В обоих узлах IN выбери Source = Input. Установи Input CH для A в " +
    bass +
    ", для B в " +
    guitar +
    ".";
  $("bassIn").textContent = "Бас · " + bass;
  $("guitarIn").textContent = "Гитара · " + guitar;
}
$("guitarL").onclick = () => wiring("L");
$("guitarR").onclick = () => wiring("R");
