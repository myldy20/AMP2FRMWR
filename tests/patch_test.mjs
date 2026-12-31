import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import {
  experiment,
  readImage,
  sha,
  decode,
  checkSendPlan,
} from "../web/patch.mjs";
import { profiles } from "../web/profiles.mjs";
import { monitorWeights } from "../web/audition.mjs";
assert.equal(Object.keys(profiles).length, 2);
const lab = JSON.parse(
  await readFile(new URL("../lab/ports.json", import.meta.url), "utf8"),
).monitor;
assert.ok(lab.exhaustive);
assert.equal(lab.level_block_combinations, 101 * 451);
assert.equal(lab.desk_words_checked, 101 * 451 * 64);
assert.equal(lab.full_vs_incremental, 103);
assert.equal(lab.factory_output_matches, 99);
assert.deepEqual(lab.ui.names.slice(4), ["SEND L/R", "Mon Bass"]);
for (let i = 0; i <= 100; i++) {
  const [b, g] = monitorWeights(i);
  assert.ok(Math.abs(b - i / 100) < 1e-7 && Math.abs(b + g - 1) < 1e-7);
}
for (const x of [0.5, -1, 101, NaN, Infinity, null, "50"])
  assert.throws(() => monitorWeights(x));

for (const base of Object.values(profiles)) {
  assert.equal(base.send.code, lab.code_sha256);
  assert.equal(base.send.tables.length, 64);
  const edits = base.send.changes;
  const { shift, arm, dsp } = checkSendPlan(base.base, edits);
  assert.equal(shift, base.base === "stock" ? 0 : 0x580);
  assert.deepEqual([arm, dsp], [100, 379]);
  assert.throws(() => checkSendPlan(base.base, edits.slice(1)));
  assert.throws(() =>
    checkSendPlan(base.base, [[0x111, 0], ...edits.slice(1)]),
  );
  assert.throws(() =>
    checkSendPlan(base.base === "stock" ? "dub11" : "stock", edits),
  );
  const scratch = new Uint8Array(156);
  for (const [i, [at, val]] of edits.entries()) {
    assert.ok(i === 0 || edits[i - 1][0] < at);
    if (at >= 0xa9100 + shift && at < 0xa919c + shift)
      scratch[at - 0xa9100 - shift] = val;
  }
  const ui = new DataView(scratch.buffer);
  assert.deepEqual(
    Array.from({ length: 6 }, (_, i) => ui.getUint16(2 * i, true)),
    [0, 1, 2, 3, 4, 5],
  );
  assert.equal(ui.getFloat32(60 + 16, true), 1);
  assert.equal(ui.getFloat32(60 + 20, true), 100);
  assert.equal(ui.getFloat32(84 + 16, true), 0);
  assert.equal(ui.getFloat32(84 + 20, true), 50);
  assert.equal(Buffer.from(scratch.slice(132, 140)).toString(), "SEND L/R");
  assert.equal(Buffer.from(scratch.slice(144, 152)).toString(), "Mon Bass");
  for (const w of [7, 8, 9]) {
    const p = base.layouts[w];
    assert.equal(p.changes.length, w === 7 ? 31 : 37);
    assert.equal(p.hash.length, 64);
  }
}
await assert.rejects(readImage(new Uint8Array(8)));
await assert.rejects(readImage(Uint8Array.from([80, 75, 0])));
assert.throws(() => decode(new Uint8Array([17, 0, 0]), 1));
assert.throws(() => decode(new Uint8Array([66, 2, 17, 0, 0]), 3));
assert.deepEqual(
  [...decode(new Uint8Array([21, 1, 2, 3, 4, 17, 0, 0]), 4)],
  [1, 2, 3, 4],
);
for (const path of process.argv.slice(2)) {
  const input = new Uint8Array(await readFile(path));
  const src = await readImage(input);
  const profile = profiles[src.original];
  const pre = await sha(src.image);
  for (const n of [7, 8, 9, "send"]) {
    const { ips, report } = await experiment(src, n);
    assert.equal(report.hardware_tested, false);
    assert.equal(report.flashable, false);
    assert.equal(await sha(src.image), pre);
    assert.equal(Buffer.from(ips.subarray(0, 5)).toString(), "PATCH");
    assert.equal(Buffer.from(ips.subarray(-3)).toString(), "EOF");
    const check = src.image.slice();
    const dv = new DataView(ips.buffer);
    for (let pos = 5; pos < ips.length - 3; pos += 6) {
      assert.equal(dv.getUint16(pos + 3), 1);
      check[dv.getUint32(pos) >>> 8] = ips[pos + 5];
    }
    const plan = n === "send" ? profile.send : profile.layouts[n];
    assert.equal(await sha(check), plan.hash);
    if (n === "send") {
      assert.equal(report.layout, "SEND-LR");
      assert.equal(report.monitor_controls.default_on, false);
      assert.equal(report.monitor_controls.default, 50);
      assert.equal(report.monitor_controls.preview_embedded, false);
      assert.equal(report.fx_tables_sha256, plan.tables);
      assert.equal(report.changed_arm_table_bytes, 100);
      assert.equal(report.changed_sharc_bytes, 379);
      const delta = profile.base === "dub11" ? 0x580 : 0;
      for (const pos of [0xa8a8c, 0xdf0ac]) assert.equal(check[pos + delta], 6);
      assert.equal(check[0xdf0ae + delta], 3);
      assert.equal(check[0xdf0b0 + delta], 3);
      assert.equal(report.independent_phones, false);
      assert.equal(await sha(check.slice(0xa7eaec, 0xa7ec72)), plan.code);
      assert.deepEqual(report.expected_send, ["bass", "mono guitar"]);
    }
    console.log(profile.base, n, ips.length, report.changed_bytes);
  }
  await assert.rejects(experiment(src, 6));
  src.image[15] ^= 1;
  await assert.rejects(experiment(src, 8));
  await assert.rejects(experiment(src, "send"));
}
console.log("Browser logic tests passed");

await import("./bench_test.mjs");
