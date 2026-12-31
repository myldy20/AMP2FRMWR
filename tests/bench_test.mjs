// SPDX-License-Identifier: GPL-3.0-only
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { benchPlans } from "../web/bench-plans.mjs";
import { build, editsFor, readStock } from "../web/bench-build.mjs";
import { profiles } from "../web/profiles.mjs";
import { decode, sha } from "../web/patch.mjs";
const log = JSON.parse(
  await readFile(new URL("../lab/dual.json", import.meta.url)),
);
assert.deepEqual(log.route.matching_topologies, [[-1, 4]]);
assert.equal(log.route.topologies_tested, 36);
assert.equal(log.route.factory_scene_packets_equal, 297);
assert.equal(log.route.B2_user_IR_commands_equal, 50);
assert.equal(log.monitor.level_block_combinations, 45551);
assert.equal(log.monitor.hardware_tested, false);
assert.equal(log.monitor.negative_controls, 17);
assert.equal(benchPlans.targets.dual.dsp, log.monitor.code_sha256);
assert.equal(profiles[benchPlans.input].base, "stock");
const modes = ["ui", "dual"];
assert.throws(() => editsFor("serial"));
for (const mode of modes) {
  const plan = benchPlans.targets[mode];
  const changes = editsFor(mode);
  assert.equal(changes.length, mode === "ui" ? 100 : 476);
  assert.deepEqual(changes.slice(0, 100), editsFor("ui"));
  assert.ok(
    changes.slice(100).every(([at]) => at >= 0xa7eaec && at < 0xa7ec72),
  );
  let total = 124;
  for (const item of plan.tokens) {
    if (typeof item === "string") {
      assert.match(item, /^(?:[0-9a-f]{2}){1,128}$/);
      total += item.length / 2;
    } else {
      const [pos, size, direct] = item;
      assert.ok(
        Number.isInteger(size) && size > 0 && Number.isInteger(pos) && pos >= 0,
      );
      assert.ok(direct === 1 || item.length === 2);
      assert.ok(
        pos + size <= (direct ? profiles[benchPlans.input].size : 11874527),
      );
      total += size;
    }
  }
  assert.equal(total, plan.size);
}
await assert.rejects(readStock(new Uint8Array([0])));
for (const path of process.argv.slice(2)) {
  const file = new Uint8Array(await readFile(path));
  const { readImage } = await import("../web/patch.mjs");
  const src = await readImage(file);
  if (profiles[src.original].base !== "stock") {
    await assert.rejects(readStock(file));
    for (const mode of modes) await assert.rejects(build(src, mode));
    continue;
  }
  const original = src.binary.slice();
  for (const mode of modes) {
    const result = await build(src, mode);
    assert.equal(result.report.hardware_verified, false);
    assert.equal(result.report.editor_acceptance_verified, false);
    const header = original.slice(0, 124);
    new DataView(header.buffer).setUint32(8, result.bin.length, true);
    assert.deepEqual(result.bin.subarray(0, 124), header);
    const back = decode(result.bin.subarray(124), src.image.length);
    const changes = editsFor(mode);
    let edited = 0;
    for (let i = 0; i < back.length; i++)
      if (back[i] !== src.image[i])
        assert.deepEqual([i, back[i]], changes[edited++]);
    assert.equal(edited, changes.length);
    assert.equal(await sha(result.bin), benchPlans.targets[mode].bin);
    assert.deepEqual(src.binary, original);
    await assert.rejects(readStock(result.bin));
    console.log(mode, edited, result.report.bin_sha256);
  }
  src.binary[0] ^= 1;
  await assert.rejects(build(src, "dual"));
  src.binary[0] ^= 1;
  src.image[0] ^= 1;
  await assert.rejects(build(src, "ui"));
  src.image[0] ^= 1;
  const controls = benchPlans.targets.dual.tokens;
  const idx = controls.findIndex((x) => typeof x === "string");
  const prior = controls[idx];
  controls[idx] = prior.startsWith("00")
    ? "01" + prior.slice(2)
    : "00" + prior.slice(2);
  await assert.rejects(build(src, "dual"));
  controls[idx] = prior;
}
console.log("Bench manifest tests passed");
