// SPDX-License-Identifier: GPL-3.0-only
import { profiles } from "./profiles.mjs";

const fail = (message) => {
  throw new Error(message);
};
const view = (bytes) =>
  new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
export const MAX_FILE = 32 * 1024 * 1024;

export async function sha(bytes) {
  const sum = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(sum, (n) => n.toString(16).padStart(2, "0")).join("");
}

// Read only the expected firmware member. Cap both compressed and expanded data.
async function unpackZip(input) {
  const d = view(input);
  const u16 = (i) => d.getUint16(i, true);
  const u32 = (i) => d.getUint32(i, true);
  const bad = () => fail("Архив повреждён. Выбери BIN из официального ZIP.");
  let e = input.length - 22;
  const limit = Math.max(0, e - 65535);
  while (e >= limit && u32(e) !== 0x06054b50) --e;
  if (e < limit || u16(e + 4) || u16(e + 6) || u16(e + 10) > 128) bad();
  let pos = u32(e + 16);
  let hit = null;
  for (let i = 0; i < u16(e + 10); ++i) {
    if (pos + 46 > e || u32(pos) !== 0x02014b50) bad();
    const len = u16(pos + 28);
    const name = new TextDecoder().decode(
      input.subarray(pos + 46, pos + 46 + len),
    );
    const size = u32(pos + 24);
    if (/\.bin$/i.test(name) && size >= 10000000 && size < 13000000) {
      if (hit || u16(pos + 8) & 1) bad();
      const local = u32(pos + 42);
      if (local + 30 > e || u32(local) !== 0x04034b50) bad();
      const at = local + 30 + u16(local + 26) + u16(local + 28);
      const stop = at + u32(pos + 20);
      if (stop > e) bad();
      hit = { data: input.subarray(at, stop), size, method: u16(pos + 10) };
    }
    pos += 46 + len + u16(pos + 30) + u16(pos + 32);
  }
  if (!hit) fail("В архиве нет подходящего BIN для MP-300.");
  if (hit.method === 0 && hit.size === hit.data.length) return hit.data;
  if (hit.method !== 8) bad();
  let stream;
  try {
    stream = new Blob([hit.data])
      .stream()
      .pipeThrough(new DecompressionStream("deflate-raw"));
  } catch {
    fail("Здесь нужна ручная распаковка ZIP. Выбери файл BIN.");
  }
  const reader = stream.getReader(),
    out = new Uint8Array(hit.size);
  let used = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    if (used + value.length > out.length) {
      await reader.cancel();
      bad();
    }
    out.set(value, used);
    used += value.length;
  }
  if (used !== out.length) bad();
  return out;
}

// Bounded LZO1X reader for the two whitelisted MP-300 streams.
// The stream always ends in a zero-distance M4. No unchecked out-of-range backreferences.
export function decode(src, size) {
  if (
    !(src instanceof Uint8Array) ||
    !Number.isInteger(size) ||
    size < 0 ||
    size > 20000000
  )
    fail("Неверный размер образа.");
  const out = new Uint8Array(size);
  let ip = 0,
    op = 0,
    state = 0;
  const bad = () => fail("Поток LZO повреждён.");
  const byte = () => (ip < src.length ? src[ip++] : bad());
  function literal(count) {
    if (ip + count > src.length || op + count > size) bad();
    out.set(src.subarray(ip, ip + count), op);
    ip += count;
    op += count;
    state = Math.min(count, 4);
  }
  function length(bits, mask) {
    if (bits) return bits;
    let n = mask;
    while (true) {
      const x = byte();
      if (x) return n + x;
      n += 255;
      if (n > size) bad();
    }
  }
  if (src[0] > 17) literal(byte() - 17);
  for (;;) {
    const token = byte();
    let count,
      back,
      trail = token & 3;
    if (token < 16 && state === 0) {
      literal(length(token, 15) + 3);
      continue;
    }
    if (token < 16) {
      count = state === 4 ? 3 : 2;
      back = (state === 4 ? 2049 : 1) + (token >> 2) + (byte() << 2);
    } else if (token >= 64) {
      count = 1 + (token >> 5);
      back = 1 + ((token >> 2) & 7) + (byte() << 3);
    } else {
      const m4 = token < 32;
      const mask = m4 ? 7 : 31;
      count = 2 + length(token & mask, mask);
      const dist = byte() | (byte() << 8);
      trail = dist & 3;
      back = (dist >> 2) + (m4 ? (token & 8) << 11 : 1);
      if (m4 && !back) {
        if (count !== 3 || op !== size || ip !== src.length) bad();
        return out;
      }
      if (m4) back += 16384;
    }
    if (back > op || op + count > size) bad();
    for (let j = 0; j < count; j++, op++) out[op] = out[op - back];
    literal(trail);
  }
}

export async function readImage(input) {
  if (!input.length || input.length > MAX_FILE)
    fail("Нужен ZIP или BIN до 32 МБ.");
  const binary =
    input[0] === 80 && input[1] === 75 ? await unpackZip(input) : input;
  const original = await sha(binary);
  const profile = profiles[original];
  if (!profile)
    fail(
      "SHA-256 не совпал. Подойдут Stomp V2.5.0 и Dubshift 1.1 без дополнительных изменений.",
    );
  const h = view(binary);
  if (
    h.getUint32(8, true) !== binary.length ||
    h.getUint32(0x24, true) !== profile.size
  )
    fail("Неожиданный заголовок MP-300.");
  const image = decode(binary.subarray(124), profile.size);
  if ((await sha(image)) !== profile.image) fail("Ошибка проверки распаковки.");
  return { original, image, binary };
}

// IPS records use one-byte writes at 24-bit positions. Firmware data stays local.
function ipsFromEdits(changes, size) {
  const bytes = [80, 65, 84, 67, 72];
  let previous = -1;
  for (const [at, value] of changes) {
    if (
      !Number.isInteger(at) ||
      at <= previous ||
      at >= size ||
      at >= 0x1000000 ||
      at === 0x454f46 ||
      !Number.isInteger(value) ||
      value < 0 ||
      value > 255
    )
      fail("Неверный адрес патча.");
    bytes.push(at >> 16, (at >> 8) & 255, at & 255, 0, 1, value);
    previous = at;
  }
  bytes.push(69, 79, 70);
  return Uint8Array.from(bytes);
}

// File offsets are relative to the stock scatter-load record. These are
// the only editable FX Loop fields in addition to the SHARC TX loop.
const uiFields = [
  [0xa8974, 4],
  [0xa8a8c, 2],
  [0xa8c30, 4],
  [0xa8d48, 4],
  [0xa8e60, 4],
  [0xa8f78, 4],
  [0xa9090, 4],
  [0xa9100, 156],
  [0xdf090, 4],
  [0xdf0ac, 2],
  [0xdf0cc, 8],
  [0xdf430, 8],
  [0xdf794, 8],
  [0xdfaf8, 8],
];

export function checkSendPlan(base, changes) {
  if (!["stock", "dub11"].includes(base)) fail("Неизвестная версия.");
  const shift = base === "stock" ? 0 : 0x580;
  let arm = 0,
    dsp = 0;
  for (const [pos] of changes) {
    if (pos >= 0xa7eaec && pos < 0xa7ec72) dsp++;
    else if (
      uiFields.some(
        ([start, len]) => pos >= start + shift && pos < start + shift + len,
      )
    )
      arm++;
    else fail("Правка за пределами таблиц FX Loop и блока SHARC.");
  }
  if (arm !== 100 || dsp !== 379) fail("Неполный набор правок SEND L/R.");
  return { shift, arm, dsp };
}

async function verifyTables(copy, shift, expected) {
  const a = copy.subarray(0xa8810 + shift, 0xa9200 + shift);
  const b = copy.subarray(0xdf058 + shift, 0xdfb00 + shift);
  const both = new Uint8Array(a.length + b.length);
  both.set(a);
  both.set(b, a.length);
  if ((await sha(both)) !== expected) fail("Не совпали таблицы FX Loop.");
}

export async function experiment(source, width) {
  const profile = profiles[source.original],
    monitor = width === "send",
    plan = monitor ? profile?.send : profile?.layouts[width];
  if (!plan || ![7, 8, 9, "send"].includes(width)) fail("Нет такого профиля.");
  if ((await sha(source.image)) !== profile.image)
    fail("Исходный образ изменился.");
  const region = monitor ? checkSendPlan(profile.base, plan.changes) : null;
  const ips = ipsFromEdits(plan.changes, source.image.length);
  const copy = source.image.slice();
  for (let p = 5; p < ips.length - 3; p += 6) {
    const at = (ips[p] << 16) + (ips[p + 1] << 8) + ips[p + 2];
    if (copy[at] === ips[p + 5]) fail("Лишняя запись IPS.");
    copy[at] = ips[p + 5];
  }
  if (monitor && (await sha(copy.subarray(0xa7eaec, 0xa7ec72))) !== plan.code)
    fail("Не совпал код выходного блока SHARC.");
  if (monitor) await verifyTables(copy, region.shift, plan.tables);
  const rebuilt = await sha(copy);
  if (rebuilt !== plan.hash)
    fail("Результат отличается от проверенного в лаборатории.");
  const report = {
    target: "MP-300",
    base: profile.base,
    layout: monitor ? "SEND-LR" : width + "+" + (12 - width),
    source_bin_sha256: source.original,
    unpacked_input_sha256: profile.image,
    unpacked_result_sha256: rebuilt,
    ips_sha256: await sha(ips),
    changed_bytes: plan.changes.length,
    applicable_to: "decompressed LZO1X payload only",
    phone_mix: false,
    ...(monitor
      ? {
          mode: "Serial with FX Loop in A4, enabled, Mono L, Mix 100",
          behavior:
            "Requires explicit SEND L/R On plus matching route and FX Loop settings.",
          monitor_controls: {
            location: "A4 / FX Loop",
            enable: "SEND L/R",
            default_on: false,
            balance: "Mon Bass",
            min: 0,
            max: 100,
            step: 1,
            default: 50,
            bass_weight: "w = Mon Bass / 100",
            send_independent_in_emulator: true,
            hardware_ui_verified: false,
            analog_outputs_verified: false,
            preview_embedded: false,
          },
          changed_arm_table_bytes: region.arm,
          changed_sharc_bytes: region.dsp,
          fx_tables_sha256: plan.tables,
          sharc_code_sha256: plan.code,
          independent_phones: false,
          expected_send: ["bass", "mono guitar"],
          expected_main_and_phones: [
            "guitar L*(1-w) + bass*w",
            "guitar R*(1-w) + bass*w",
          ],
          caution:
            "Do not connect SEND to RETURN. Route changes may remove guitar from SEND R. No hardware test.",
        }
      : {}),
    hardware_tested: false,
    flashable: false,
  };
  return { ips, report };
}
