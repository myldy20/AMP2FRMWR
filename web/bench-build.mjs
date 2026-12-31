// SPDX-License-Identifier: GPL-3.0-only
// Local rehearsal builds for one exact stock MP-300 image. No USB or network.
import { benchPlans } from "./bench-plans.mjs";
import { checkSendPlan, decode, readImage, sha } from "./patch.mjs";
import { profiles } from "./profiles.mjs";

const START = 124,
  A = 0xa7eaec,
  B = 0xa7ec72;
const base = profiles[benchPlans.input];
const expected = {
  ui: "58a801e3c0b547d863fd65dd227d4178799aed7f7d67e18afd4ce6f57f9e01cd",
  dual: "96fa671fdebf91dd694d1b1e08a3f09b632947ef7405823361bd0d9694e252a0",
};
function check(ok, reason = "Ошибка проверки сборки. Файл не создан.") {
  if (!ok) throw Error(reason);
}
function pick(mode) {
  check(mode === "ui" || mode === "dual", "Неизвестный режим.");
  const plan = benchPlans.targets[mode];
  check(
    plan.bin === expected[mode] && plan.size > 10000000 && plan.size < 13000000,
  );
  return plan;
}
export function editsFor(mode) {
  const plan = pick(mode);
  check(base?.base === "stock");
  checkSendPlan(base.base, base.send.changes);
  const edits = base.send.changes.filter(([pos]) => pos < A);
  check(
    edits.length === 100 && plan.edits.length === (mode === "ui" ? 0 : 376),
  );
  for (const [pos, value] of plan.edits) {
    check(
      Number.isInteger(pos) && pos >= A && pos < B && pos > edits.at(-1)[0],
    );
    check(Number.isInteger(value) && value >= 0 && value <= 255);
    edits.push([pos, value]);
  }
  return edits;
}
export async function readStock(bytes) {
  const src = await readImage(bytes);
  check(
    src.original === benchPlans.input,
    "Для тестового BIN подходит только оригинал Stomp 2.5.0.",
  );
  return src;
}

// The result is determined by the original, the new UI/DSP bytes, and
// LZO run lengths. Never import a user-supplied plan or mix patch variants.
export async function build(src, mode) {
  const plan = pick(mode);
  check(
    src?.original === benchPlans.input && base?.base === "stock",
    "Нужен исходный Stomp 2.5.0.",
  );
  const input = src.binary.slice(),
    payload = src.image.slice();
  check(
    (await sha(input)) === benchPlans.input &&
      (await sha(payload)) === base.image,
  );
  const edits = editsFor(mode);
  for (const [pos, value] of edits) {
    check(payload[pos] !== value);
    payload[pos] = value;
  }
  check(
    (await sha(payload)) === plan.image &&
      (await sha(payload.subarray(A, B))) === plan.dsp,
  );
  const out = new Uint8Array(plan.size);
  out.set(input.subarray(0, START));
  new DataView(out.buffer).setUint32(8, out.length, true);
  let cursor = START;
  for (const op of plan.tokens) {
    let bytes;
    if (typeof op === "string") {
      check(/^(?:[a-f0-9]{2}){1,128}$/.test(op));
      bytes = Uint8Array.from(op.match(/../g), (pair) => parseInt(pair, 16));
    } else {
      check(
        Array.isArray(op) &&
          (op.length === 2 || (op.length === 3 && op[2] === 1)),
      );
      const [pos, len] = op,
        from = op.length === 2 ? input : payload;
      check(
        Number.isInteger(pos) &&
          Number.isInteger(len) &&
          pos >= 0 &&
          len > 0 &&
          pos + len <= from.length,
      );
      bytes = from.subarray(pos, pos + len);
    }
    check(cursor + bytes.length <= out.length);
    out.set(bytes, cursor);
    cursor += bytes.length;
  }
  check(cursor === out.length && (await sha(out)) === expected[mode]);
  const round = decode(out.subarray(START), base.size);
  check((await sha(round)) === plan.image);
  for (let i = 0; i < payload.length; i++)
    if (round[i] !== payload[i])
      throw Error("Повторная распаковка не совпала.");
  const stem = "MP300-250-" + (mode === "ui" ? "A-UI" : "B-ABY") + "-v3-TEST";
  return {
    bin: out,
    stem,
    report: {
      model: "MP-300",
      base: "Hotone Stomp 2.5.0",
      variant: stem,
      bytes: out.length,
      source_bin_sha256: benchPlans.input,
      bin_sha256: plan.bin,
      unpacked_sha256: plan.image,
      output_block_sha256: plan.dsp,
      changed_arm_table_bytes: 100,
      changed_sharc_bytes: plan.edits.length,
      header_changes_only: "size at 0x08",
      round_trip: true,
      factory_bank_unchanged_in_file: true,
      hardware_verified: false,
      editor_acceptance_verified: false,
      recovery_verified: false,
      routing:
        mode === "ui"
          ? "Stock DSP, two extra controls only"
          : "A/B-Y, mixer after A4, A=0, B=100. FX Loop in A4, Mono L, Mix 100, SEND L/R On. A output to Output.",
      warning:
        "Unverified bench image. Check backup and manual recovery before attempting an update. Never loop SEND back to RETURN.",
    },
  };
}
